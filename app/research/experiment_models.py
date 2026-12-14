"""Bounded model-conditional projections. Original execution is independent of these models."""

from collections import Counter, OrderedDict, defaultdict
from fractions import Fraction
from math import ceil, exp, fsum, log, log1p, sqrt
from random import Random
from statistics import NormalDist
from threading import Lock

from . import paper

MODEL_VERSION = 'frozen-binary-cashflow-1'
MAX_MODEL_GAMES = 1024
EXACT_GAMES = 12
DRAWS = 8192
LEVEL = 0.95
CACHE_SIZE = 8
_cache = OrderedDict()
_cache_lock = Lock()


def unavailable(reason, **fields):
    return dict(state='unavailable', reason=reason, **fields)


def _available(**fields):
    return dict(state='available', reason=None, **fields)


def _calibration(tickets):
    bins = [[] for _ in range(5)]
    seen = set()
    binary = []
    by_reference = defaultdict(list)
    for item in sorted(tickets, key=lambda item: (item.decision_at, item.id)):
        terms = item.terms
        identity = (item.occurrence, terms.get('family'), terms.get('period'), terms.get('line'), terms.get('side'))
        if not item.binary or identity in seen:
            continue
        seen.add(identity)
        probability = float(item.probability)
        if not 0 < probability < 1:
            continue
        point = (probability, item.state == 'win', item.game)
        binary.append(point)
        bins[min(4, int(probability * 5))].append(point)
        reference = (terms.get('reference_math') or {}).get('book')
        if reference:
            by_reference[reference].append(point)
    if not binary:
        return unavailable('No settled win or loss has a retained decision-time win probability.', n=0, bins=[])
    rows = []
    for index, points in enumerate(bins):
        if not points:
            continue
        group_sizes = Counter(game for _, _, game in points)
        stats = _calibration_scores(points)
        rate = stats['observed_win_rate']
        # Arbitrary within-game correlation. A prespecified five-bin union
        # bound covers the bin means at this reporting snapshot.
        width = sqrt(sum(size**2 for size in group_sizes.values()) * log(2*len(bins)/(1-LEVEL))/2) / len(points)
        rows.append(dict(min=index/5, max=(index+1)/5, **stats,
                         observed_rate_lower=max(0, rate-width), observed_rate_upper=min(1, rate+width)))
    return _available(**_calibration_scores(binary), bins=rows, level=LEVEL,
                      by_reference=[dict(book=book, **_calibration_scores(points)) for book, points in sorted(by_reference.items())],
                      population='Unique selected game/market/side with retained win/loss and probability',
                      assumption='Five fixed bins. Snapshot uncertainty allows dependence within games and '
                      'assumes independent games. Selected book cohorts can differ.')


def _calibration_scores(points):
    count = len(points)
    return dict(n=count, unique_games=len({game for _, _, game in points}),
                brier_score=fsum((probability-won)**2 for probability, won, _ in points)/count,
                log_loss=-fsum(log(probability) if won else log1p(-probability) for probability, won, _ in points)/count,
                observed_win_rate=sum(won for _, won, _ in points)/count,
                expected_win_rate=fsum(probability for probability, _, _ in points)/count)


def _verified_binary(tickets):
    selected = [item for item in tickets if item.comparable]
    count = len(selected)
    if not count:
        return [], 'No paired, settled trades are available.'
    if count > MAX_MODEL_GAMES:
        return [], 'This campaign exceeds the interactive binary model limit.'
    if len({item.game for item in selected}) != count:
        return [], 'Multiple tickets share a game and the retained records lack a joint outcome model.'
    result = []
    for item in sorted(selected, key=lambda item: (item.settled_at or item.target_at, item.game, item.id)):
        if not item.binary or set(item.returns) != {'win', 'loss'}:
            return [], 'The saved population has nonbinary settlements or incomplete outcome terms.'
        win, loss = (item.returns[state] - item.cash for state in ('win', 'loss'))
        probability = item.probability
        expected = probability * win + (1 - probability) * loss
        if (not 0 < float(probability) < 1 or win <= loss
                or item.pnl != Fraction(paper.money(win if item.state == 'win' else loss))
                or item.expected != Fraction(paper.money(expected))):
            return [], 'Saved probabilities and cashflows do not reproduce the paired ledger grades.'
        result.append((item, (float(probability), float(win), float(loss), float(item.cash))))
    return result, None


def _percentile(ordered, probability):
    accumulated = 0
    for value, mass in ordered:
        accumulated += mass
        if accumulated >= probability:
            return value
    return ordered[-1][0]


def _histogram(ordered):
    low, high = ordered[0][0], ordered[-1][0]
    if low == high:
        return [dict(lower_usd=paper.money(Fraction(low, 100)), upper_usd=paper.money(Fraction(high, 100)), probability=1.0)]
    width = max(1, ceil((high - low) / 16))
    bins = [0.0] * ceil((high - low) / width)
    for value, mass in ordered:
        bins[min((value - low) // width, len(bins) - 1)] += mass
    return [dict(lower_usd=paper.money(Fraction(low + index * width, 100)),
                 upper_usd=paper.money(Fraction(min(high, low + (index + 1) * width), 100)), probability=mass)
            for index, mass in enumerate(bins)]


def _simulation_input(validated):
    return [(probability, int(100 * Fraction(paper.money(item.returns['win'] - item.cash))),
             int(100 * Fraction(paper.money(item.returns['loss'] - item.cash))))
            for item, (probability, _, _, _) in validated]


def _predictive(validated, seed):
    terms = _simulation_input(validated)
    count = len(terms)
    actual = int(100 * sum(item.pnl for item, _ in validated))
    if count <= EXACT_GAMES:
        method = 'exact_enumeration'
        masses = {0: Fraction(1)}
        for (item, _), (_, win, loss) in zip(validated, terms, strict=True):
            probability = item.probability
            next_masses = Counter()
            for total, mass in masses.items():
                next_masses[total + win] += mass * probability
                next_masses[total + loss] += mass * (1 - probability)
            masses = next_masses
    else:
        method = 'seeded_monte_carlo'
        random = Random(seed).random
        counts = Counter(sum(win if random() < probability else loss for probability, win, loss in terms)
                         for _ in range(DRAWS))
        masses = {total: frequency / DRAWS for total, frequency in counts.items()}
    ordered = sorted(masses.items())
    dollars = lambda cents: paper.money(Fraction(cents, 100))
    variance = fsum(probability * (1 - probability) * ((win - loss) / 100)**2
                    for probability, win, loss in terms)
    expectation = fsum(probability * win + (1-probability) * loss for probability, win, loss in terms) / 100
    return _available(n=count, method=method, level=LEVEL, seed=seed if count > EXACT_GAMES else None,
                      draws=DRAWS if count > EXACT_GAMES else None,
                      probability_error_95=sqrt(log(40) / (2 * DRAWS)) if count > EXACT_GAMES else None,
                      population='Paired settled binary tickets, one per game, independent games assumed',
                      assumption='Conditional on the recorded win probabilities and the binary settlement cohort.',
                      lower_usd=dollars(_percentile(ordered, Fraction(1, 40))), median_usd=dollars(_percentile(ordered, Fraction(1, 2))),
                      upper_usd=dollars(_percentile(ordered, Fraction(39, 40))), standard_deviation_usd=sqrt(variance),
                      modeled_mean_usd=expectation, standardized_deviation=(actual/100 - expectation)/sqrt(variance) if variance else None,
                      profit_probability=min(1.0, fsum(mass for value, mass in ordered if value > 0)),
                      actual_percentile_lower=min(1.0, fsum(mass for value, mass in ordered if value < actual)),
                      actual_percentile_upper=min(1.0, fsum(mass for value, mass in ordered if value <= actual)),
                      histogram=_histogram(ordered))


def _frequentist(tickets, validated):
    # Reporting around a settlement gap can select which evidence enters the sequence.
    last_decision = max(item.decision_at for item, _ in validated)
    if any(not item.comparable and item.decision_at <= last_decision for item in tickets):
        return unavailable('An earlier decision still lacks a paired settlement. The sequential population has a gap.',
                           n=len(validated))
    # A two-sided normal-mixture Hoeffding boundary for the cumulative
    # martingale residual. The range is known from each frozen trade.
    variance_proxy = fsum(((win - loss) / 2)**2 for _, (_, win, loss, _) in validated)
    scale = 25.0**2
    alpha = 1 - LEVEL
    width = sqrt((variance_proxy + scale) * (log1p(variance_proxy / scale) - 2 * log(alpha)))
    realized = fsum(float(item.returns[item.state] - item.cash) for item, _ in validated)
    modeled = fsum(probability * win + (1 - probability) * loss
                   for _, (probability, win, loss, _) in validated)
    capital = fsum(cash for _, (_, _, _, cash) in validated)
    support_lower = fsum(loss for _, (_, _, loss, _) in validated) / capital
    support_upper = fsum(win for _, (_, win, _, _) in validated) / capital
    low = max(support_lower, (realized - width) / capital)
    high = min(support_upper, (realized + width) / capital)
    status = 'supports' if low > 0 else 'contradicts' if high < 0 else 'inconclusive'
    return _available(n=len(validated), level=LEVEL, roi_lower=low, roi_upper=high,
                      roi_delta_lower=low - modeled/capital, roi_delta_upper=high - modeled/capital,
                      method='normal_mixture_hoeffding_confidence_sequence', zero_edge_assessment=status,
                      assumption='Conditional binary outcome model, predictable frozen payouts, '
                      'decision-time order without settlement gaps. Exploratory campaign evidence.')


def _logistic(value):
    if value >= 0:
        return 1 / (1 + exp(-value))
    weight = exp(value)
    return weight / (1 + weight)


def _log_logistic(value):
    return -log1p(exp(-value)) if value >= 0 else value - log1p(exp(value))


def _root(function, low, high, *, steps=52):
    for _ in range(steps):
        middle = (low + high) / 2
        if function(middle) > 0:
            low = middle
        else:
            high = middle
    return (low + high) / 2


def _prior(name, center, spread, rows, roi, observed, break_even):
    def score(offset):
        return fsum(won - _logistic(logit + offset) for logit, won in observed) - (offset - center) / spread**2

    # The Bernoulli contribution is bounded by the sample size, so these
    # endpoints bracket the unique mode even for very extreme predictions.
    span = len(rows) * spread**2 + 1
    mode = _root(score, center - span, center + span)
    left = mode - 10 * spread
    step = spread / 50
    grid = [left + step * index for index in range(1001)]
    if break_even is not None and grid[0] < break_even < grid[-1]:
        grid = sorted({*grid, break_even})
    log_mass = [fsum(_log_logistic((logit + value) if won else -(logit + value)) for logit, won in observed)
                - ((value - center) / spread)**2 / 2 for value in grid]
    peak = max(log_mass)
    density = [exp(value - peak) for value in log_mass]
    mass = [0.0] * len(grid)
    tail = 0.0
    for index, (low, high) in enumerate(zip(grid, grid[1:])):
        half_width = (high - low) / 2
        lower_mass, upper_mass = density[index] * half_width, density[index+1] * half_width
        mass[index] += lower_mass
        mass[index+1] += upper_mass
        if break_even is not None and low >= break_even:
            tail += lower_mass + upper_mass
    total = fsum(mass)
    distribution = [(roi(value), weight/total) for value, weight in zip(grid, mass)]
    positive_probability = float(roi(mode) > 0) if break_even is None else min(1.0, tail/total)
    return dict(name=name, log_odds_center=center, log_odds_sd=spread,
                mean_roi=fsum(value*weight for value, weight in distribution),
                roi_lower=_percentile(distribution, 0.025), roi_upper=_percentile(distribution, 0.975),
                probability_positive_roi=positive_probability)


def _bayesian(validated):
    rows = [(log(p) - log1p(-p), win, loss, cash, item.state == 'win')
            for item, (p, win, loss, cash) in validated]
    capital = fsum(row[3] for row in rows)

    def roi(offset):
        return fsum(loss + (win-loss) * _logistic(logit + offset)
                    for logit, win, loss, _, _ in rows) / capital

    priors = [('weakly_informative', 0.0, 1.0), ('model_centered', 0.0, 0.25)]
    # The skeptical center is defined by the frozen trade mix, before using
    # realized results. It exists only when a break-even shift is possible.
    break_even = _root(lambda shift: -roi(shift), -512, 512) if roi(-512) < 0 < roi(512) else None
    if break_even is not None:
        priors.insert(0, ('break_even_centered', break_even, 0.35))
    observed = [(logit, won) for logit, _, _, _, won in rows]
    return _available(n=len(rows), level=LEVEL, method='bayesian_log_odds_offset',
                      assumption='One common adjustment to the saved log odds. Conditional on binary settlement, '
                      'independent games and the observed stake/price mix.',
                      priors=[_prior(name, center, spread, rows, roi, observed, break_even) for name, center, spread in priors])


def _maturity(validated):
    terms = [model for _, model in validated]
    capital = fsum(cash for _, _, _, cash in terms)
    count = len(terms)
    effective = (capital/sqrt(fsum(cash**2 for _, _, _, cash in terms)))**2
    standard_error = sqrt(fsum(p * (1 - p) * (win-loss)**2 for p, win, loss, _ in terms)) / capital
    normal = NormalDist()
    multiplier = (normal.inv_cdf(0.975) + normal.inv_cdf(0.8))**2
    return _available(n=count, effective_game_count=min(float(count), effective),
                      planning=[dict(effect_roi=effect, required_games=ceil(count * multiplier * (standard_error/effect)**2))
                                for effect in (0.01, 0.03, 0.05)],
                      assumption='Fixed-horizon planning scenarios only. 80% power, two-sided 5% level, '
                      'independent games and exposure mix like the observed binary cohort.')


def analyze(tickets, population):
    with _cache_lock:
        if population in _cache:
            _cache.move_to_end(population)
            return _cache[population]
    calibration = _calibration(tickets)
    selected, reason = _verified_binary(tickets)
    if reason:
        analyses = {name: unavailable(reason, n=0) for name in ('predictive', 'frequentist', 'bayesian', 'maturity')}
    else:
        analyses = dict(predictive=_predictive(selected, population[:16]), frequentist=_frequentist(tickets, selected),
                        bayesian=_bayesian(selected), maturity=_maturity(selected))
    analyses.update(model_version=MODEL_VERSION, calibration=calibration)
    with _cache_lock:
        _cache[population] = analyses
        while len(_cache) > CACHE_SIZE:
            _cache.popitem(last=False)
    return analyses
