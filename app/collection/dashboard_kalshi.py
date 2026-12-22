"""Read-only Kalshi discovery from explicit game milestones and event tickers."""

import asyncio
import json
from collections import defaultdict
from datetime import timedelta
from fractions import Fraction as F
from functools import partial

from app.adapters.kalshi import REST_URL, identity
from app.comparison import execution_contract, scanner_kalshi
from app.comparison.native_scoring_scope import source_rules
from app.dashboard.session_projection import stable
from app.fees.engine import kalshi_terms
from app.fees.evidence import applies
from app.fees.product_schedules import for_offer
from app.storage.store import stamp

from .admission_enrichment import TEAM_KEYS, resolve_team
from .native_experiment_depth import ERRORS
from .native_fee_metadata import context
from .native_scope_bindings import series_binding
from .native_score_binding import bind

TYPES = dict(NFL='football_game', NCAAF='football_game', NBA='basketball_game',
             NCAAB='basketball_game', NHL='hockey_match', MLB='baseball_game')
NATIVE_LEAGUES = dict(NCAAF='NCAAFB', NCAAB='NCAAMB')
IDENTITY_AGE = timedelta(seconds=60)
DOCUMENT_BYTES = 3 * 1024 * 1024
PAGE_SIZE = 72
MAX_PAGES = 3
MAX_EVENTS = 16


def _catalog_gap(reason, *, scope='kalshi_catalog'):
    return scope + '_' + {
        'cutoff_passed': 'cutoff_passed',
        'native_book_capacity': 'capacity',
        'native_book_invalid': 'invalid',
        'source_paused': 'source_paused',
        'throttled': 'throttled',
    }.get(reason, 'unavailable')


def _compatible(event, expected):
    return (event['competition'] == expected[0] and stamp(event['scheduled_start']) == expected[1]
            and (event['home'], event['away']) == expected[2:])


def _role_proof(league, milestone, listed, bindings):
    details = milestone['details']
    ids = {side: details[side+'_team_id'] for side in ('home', 'away')}
    main = details['main_game_event_ticker']
    if main not in listed or bindings[main]['family'] != 'moneyline' or len(set(ids.values())) != 2:
        raise ValueError('native_event_roles_unverified')
    roles, labels = {}, {}
    for side, team_id in ids.items():
        options = {}
        for market in listed[main]['markets']:
            label = market.get('yes_sub_title')
            if (not isinstance(label, str) or market['event_ticker'] != main
                    or market.get('strike_type') != 'structured'
                    or (market.get('custom_strike') or {}).get(TEAM_KEYS[league]) != team_id
                    or not market['rules_primary'].startswith('If '+label+' wins ')
                    or not market['rules_primary'].endswith(', then the market resolves to Yes.')):
                continue
            canonical = resolve_team(dict(id=team_id, name=label), league, 'kalshi')
            if canonical:
                options[label] = canonical
        if len(options) != 1:
            raise ValueError('native_event_roles_unverified')
        labels[side], roles[side] = next(iter(options.items()))
    if roles['home'] == roles['away']:
        raise ValueError('native_event_roles_unverified')
    witness = dict(version='kalshi-structured-role-1', event_id=main, roles=roles,
                   witnesses=[dict(canonical=roles[s], native_id=ids[s], label=labels[s]) for s in roles])
    return roles, ids, labels, witness


def _outcomes(raw, cell, main, roles, ids, labels, witness, *, complements=False):
    family = cell['family']
    if family == 'moneyline':
        for side, label in labels.items():
            if ((raw.get('custom_strike') or {}).get(TEAM_KEYS[cell['sport']]) == ids[side]
                    and raw['strike_type'] == 'structured' and raw['yes_sub_title'] == label
                    and raw['rules_primary'].startswith('If '+label+' wins ')
                    and raw['rules_primary'].endswith(', then the market resolves to Yes.')):
                outcomes = [(side, None, 'yes')]
                # For a two-team game that must yield a winner, the other
                # team's YES and this team's NO are distinct native orders.
                # Never infer an opponent win from a possible tie.
                if (complements and cell['sport'] != 'NFL'
                        and raw['event_ticker'] == main and raw.get('market_type') == 'binary'
                        and not scanner_kalshi.HALF_TIE.search(raw.get('rules_secondary', ''))):
                    outcomes.append(('away' if side == 'home' else 'home', None, 'no'))
                return outcomes
        return []
    predicate = bind(raw, cell, revised=True, event=dict(id=main, native_role_evidence=witness))
    if not predicate:
        return []
    line = F(predicate['line'])
    if family == 'total':
        return [('over', line, 'yes'), ('under', line, 'no')]
    side = next((s for s in roles if roles[s] == predicate['participant']), None)
    if side is None:
        return []
    return [(side, line, 'yes'), ('away' if side == 'home' else 'home', -line, 'no')]


def _contract(raw, cell, expected):
    league, family = cell['sport'], cell['family']
    rule = next((r for r in source_rules(detached=False) if r['provider'] == 'kalshi'
                 and r['native_type'] == cell['series_ticker']), {})
    primary, secondary = raw['rules_primary'], raw.get('rules_secondary', '')
    text = (primary+' '+secondary).lower()
    available = rule.get('evidence_available') is True and not any(
        clause in text for clause in ('regulation only', 'excluding overtime', 'overtime is excluded',
                                      'shootout does not count', 'extra innings excluded'))
    equality = 'predicate'
    if family == 'moneyline':
        equality = ('half_face' if scanner_kalshi.HALF_TIE.search(secondary) else 'unknown') if league == 'NFL' else 'not_feasible'
    elif F(expected['signed_line']).denominator == 1:
        # No fair tie/push partition is inferred from a two-runner quote.
        equality = 'unknown'
    settlement = dict(available=available, rule_id=rule.get('source_sha256'),
        native_rules=dict(primary=primary,secondary=secondary),
        evidence=rule.get('evidence'), overtime=rule.get('overtime'),
        extra_innings=rule.get('extra_innings'), shootout=rule.get('shootout'), equality=equality,
        reason=None if available else 'native_settlement_equivalence_unverified')
    if 'Rule 84.4' in (rule.get('evidence') or {}).get('clause', ''):
        settlement['shootout_count'] = 'one_goal_to_winning_team'
    return dict(expected, phase='pregame', settlement=settlement)


def _fee(series, changes, history, *, review, event, market, at, evidence, dashboard_start=None):
    effective_at = max(stamp(r['received_at']) for r in evidence)
    value = context(series, changes, history, series['ticker'], event, effective_at.isoformat())
    observed = stamp(review['reviewed_at'])
    future = [stamp(r['scheduled_ts']) for r in value['series_changes']+value['event_changes']
              if stamp(r['scheduled_ts']) > effective_at]
    expiry = min([stamp(dashboard_start), *future]) if dashboard_start else min(
        [effective_at+IDENTITY_AGE, *future]
        + ([stamp(review['review_before'])] if review.get('review_before') else []))
    if not observed <= effective_at <= at < expiry:
        raise ValueError('kalshi_fee_review_unavailable')
    schedule = dict(venue='kalshi', product='event_contract', version=review['version'],
        coefficient=review['fee_rate'], effective_from=observed.isoformat(), effective_to=expiry.isoformat(),
        sources=[dict(url=review['source_url'], sha256=review['sha256'])])
    application = dict(venue='kalshi', environment='production', market_id=market, product='event_contract',
        trade_time=at.isoformat(), calculation_time=at.isoformat(), series_id=series['ticker'], event_id=event,
        kalshi_metadata=value, complete_order_history=True, balance_precision='0.0001',
        applicability_evidence=dict(receipts=[r['sha256'] for r in evidence]))
    terms = dict(context=application, registry=dict(schema=1, schedules=[schedule]), account_verified=False,
                 includes_intermediary_charges=False)
    fee = dict(model='kalshi_direct_taker_bound', terms=terms, schedule_revision=stable(value))
    if dashboard_start:
        resolved = kalshi_terms(application, application['trade_time'])
        multiplier = F(resolved['fee_multiplier'])
        if multiplier < 0 or resolved['fee_type'] not in ('quadratic', 'quadratic_with_maker_fees'):
            raise ValueError('kalshi_fee_terms_unsupported')
        fee.update(model=scanner_kalshi.DIRECT_ORDER_MODEL, coefficient=str(F(review['fee_rate']) * multiplier),
                   rounding_source='https://docs.kalshi.com/getting_started/fee_rounding')
        fee['book_terms_revision'] = stable([review['version'], review['fee_rate'],
            review['sha256'], fee['model'], resolved, min(future).isoformat() if future else None])
    return fee, expiry


def _grid(raw, event, market, side, listing, *, current=True):
    revision = stable(raw)
    observed = dict(status='observed', native_event_id=event, native_market_id=market,
        source=dict(body_sha256=listing['sha256']), material_sha256=revision, values=raw)
    source = dict(native_event_id=event, native_market_id=market, native_side=side)
    # Validate the published legal grid independently from execution. The
    # actual offers and every modeled fill are validated against it later.
    probe = next(F(b['start'])+F(b['step']) for b in raw['price_ranges']
                 if F(b['start'])+F(b['step']) < 1)
    grid, _ = scanner_kalshi._market_grid(dict(source=source, original=dict(
        value=str(probe if side == 'yes' else 1-probe))),
        dict(market=raw, selected_market_observation=observed, material_sha256=revision))
    # Kalshi retired fractional_trading_enabled for active markets on
    # 2026-04-17. An absent field no longer means whole contracts.
    # https://docs.kalshi.com/changelog.md
    if current and raw.get('status') == 'active':
        if raw.get('fractional_trading_enabled', True) is not True:
            raise ValueError('kalshi_quantity_terms_conflict')
        grid.update(increment='0.01', minimum='0.01')
    return grid, revision


class Catalog:
    def __init__(self):
        self.cache = {}

    async def get(self, client, path, params, cutoff, *, valid_through=None):
        key = path, tuple(sorted(params.items()))
        prior = self.cache.get(key)
        at = client.now()
        if prior and stamp(prior[1]['received_at'])+IDENTITY_AGE > max(at, valid_through or at):
            return prior
        body, evidence, reason = await client._read('kalshi', REST_URL+path, cutoff, params=params,
                                                    body_limit=DOCUMENT_BYTES)
        if reason:
            return None, evidence, reason
        if len(self.cache) >= 192:
            self.cache = {k:v for k,v in self.cache.items() if stamp(v[1]['received_at'])+IDENTITY_AGE > at}
            if len(self.cache) >= 192:
                self.cache.pop(next(iter(self.cache)))
        self.cache[key] = body, evidence, reason
        return body, evidence, reason

    async def read(self, client, league, events, *, cutoff, products, discover_window=None,
                   valid_through=None, participants=None, discovery_gaps=None):
        """Bind exact markets, optionally requiring terms through the later paper cutoff."""
        def unavailable(reason):
            if discovery_gaps is not None:
                discovery_gaps['kalshi'] = reason
            return {}

        if discover_window is None and (not events or not any(r['quote']['venue'] == 'kalshi' for rows in events.values() for _,_,r in rows)):
            return {}
        get = partial(self.get, client, cutoff=cutoff)
        if valid_through is not None:
            get = partial(get, valid_through=valid_through)
        times = {stamp(rows[0][2]['event']['scheduled_start']) for rows in events.values() if rows}
        start, end = discover_window if discover_window else (min(times), max(times))
        cursor, previous, prospects = '', None, []
        for _ in range(MAX_PAGES):
            body, evidence, failure = await get('/milestones', dict(category='Sports',
                type=TYPES[league], minimum_start_date=start.isoformat(), limit=PAGE_SIZE, cursor=cursor))
            if failure:
                return unavailable(_catalog_gap(failure))
            try:
                rows = body['milestones']
                if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
                    return unavailable('kalshi_catalog_invalid')
                starts = [stamp(row['start_date']) for row in rows]
                cursor = body['cursor']
            except ERRORS:
                return unavailable('kalshi_catalog_invalid')
            if starts != sorted(starts) or starts and previous and starts[0] < previous:
                return unavailable('kalshi_catalog_order_unverified')
            prospects.extend((row, evidence) for row, kickoff in zip(rows, starts, strict=True)
                if (start <= kickoff < end or start == end == kickoff if discover_window else kickoff in times)
                and row.get('category') == 'Sports' and row.get('type') == TYPES[league]
                and isinstance(row.get('details'), dict)
                and row['details'].get('league') == NATIVE_LEAGUES.get(league, league)
                and row['details'].get('status') == 'scheduled')
            if not cursor or starts and starts[-1] > end:
                break
            if starts:
                previous = starts[-1]
        else:
            return unavailable('kalshi_catalog_capacity')

        if not prospects:
            return unavailable('kalshi_catalog_occurrence_unobserved')
        if len(prospects) > MAX_EVENTS:
            return unavailable('kalshi_catalog_capacity')
        candidates = await asyncio.gather(*(self._event(get, league, events, row, receipt,
                                                       discover=discover_window is not None, participants=participants,
                                                       complements=discover_window is not None and valid_through is None)
                                              for row, receipt in prospects))
        exact = defaultdict(list)
        for outcome, _ in candidates:
            for cid, match in outcome.items():
                exact[cid].extend(match)
        if not exact:
            return unavailable(next((failure for _, failure in candidates if failure),
                                    'kalshi_catalog_occurrence_unobserved'))
        selected = {cid: rows[0] for cid, rows in exact.items() if len(rows) == 1}
        if not selected:
            return unavailable('kalshi_catalog_occurrence_ambiguous')
        by_event = defaultdict(list)
        for cid, row in selected.items():
            by_event[row[1]['event_ticker'], row[2]['series_ticker']].append((cid, row))
        output = await asyncio.gather(*(self._bindings(get, client, products, entries, event, series, valid_through)
                                        for (event,series), entries in by_event.items()))
        return {cid: binding for group in output for cid, binding in group.items()}

    async def _event(self, get, league, events, milestone, witness, *, discover=False, participants=None,
                     complements=False):
        try:
            choices = {}
            for ticker in dict.fromkeys(milestone['related_event_tickers']):
                cell = series_binding(ticker.split('-', 1)[0])
                if cell and cell['sport'] == league and cell['period'] == 'full_game' and cell['family'] in (
                        'moneyline', 'spread', 'total'):
                    choices[identity(ticker)] = cell
            if not 1 <= len(choices) <= 6:
                return {}, 'kalshi_catalog_related_events_unverified'
            body, listing, reason = await get('/events', dict(tickers=','.join(sorted(choices)),
                with_nested_markets='true', limit=len(choices)))
            if reason:
                return {}, _catalog_gap(reason)
            if body['cursor']:
                return {}, 'kalshi_catalog_capacity'
            # Preserve fixed-point strikes as strings for the shared native witness hash.
            rows = json.loads(json.dumps(body['events'], default=str))
            listed = {r['event_ticker']: r for r in rows}
            if (len(listed) != len(body['events']) or set(listed)-choices.keys()
                    or any(row['series_ticker'] != choices[t]['series_ticker'] for t,row in listed.items())):
                return {}, 'kalshi_catalog_related_events_unverified'
            roles, ids, labels, role_witness = _role_proof(league, milestone, listed, choices)
            # An SGO source-local identifier may still resolve via reviewed aliases.
            # Only compare already canonical roles here. Replay rechecks the link.
            if participants and any(isinstance(expected, str) and expected.startswith(league + ':') and roles[side] != expected
                                    for side, expected in zip(('home', 'away'), participants, strict=True)):
                return {}, None
            start = stamp(milestone['start_date'])
            occurrence = league, start, roles['home'], roles['away']
            identity_rows = dict(milestone=milestone.get('id'), kickoff=milestone['start_date'],
                native_team_ids=ids, roles=roles, source_sha256=witness['sha256'], observed_at=witness['received_at'])
            records = defaultdict(list)
            for records_for_game in events.values():
                for cid, _, record in records_for_game:
                    if record['quote']['venue'] == 'kalshi' and _compatible(record['event'], occurrence):
                        try:
                            expected = execution_contract.expected(record)
                            records[(expected['family'], expected['selected_side'],
                                None if expected['signed_line'] is None else F(expected['signed_line']))].append((cid,expected))
                        except ERRORS:
                            continue
            matches = defaultdict(list)
            for ticker, row in listed.items():
                cell = choices[ticker]
                include_no = complements and len(row['markets']) == 2
                for raw in row['markets']:
                    if raw['event_ticker'] != ticker or raw.get('status') != 'active':
                        continue
                    try:
                        outcomes = _outcomes(raw, cell, role_witness['event_id'], roles, ids, labels, role_witness,
                                             complements=include_no)
                    except ERRORS:
                        continue
                    for side, line, native_side in outcomes:
                        selections = records[cell['family'], side, line]
                        if discover:
                            from .native_trading_identity import native_event, record, expected as exact

                            event = native_event('kalshi', ticker, league, start, roles, labels,
                                proof=dict(role_witness, schedule=identity_rows),
                                occurrence_id=role_witness['event_id'], occurrence_links=choices)
                            row = record('kalshi', event, raw['ticker'], native_side, native_side,
                                cell['family'], side, line, settlement=_contract(raw, cell,
                                    dict(signed_line=None if line is None else str(line)))['settlement'],
                                main=True if ticker == role_witness['event_id'] else None)
                            expectation = exact(row)
                            selections = [*selections, (expectation['contract_id'], dict(expectation, _record=row))]
                        for cid, expected in selections:
                            matches[cid].append((expected, raw, cell, native_side, listing, witness, identity_rows))
            return matches, None if matches else 'kalshi_catalog_markets_unverified'
        except ERRORS as error:
            reason = ('kalshi_catalog_roles_unverified' if str(error) == 'native_event_roles_unverified'
                      else 'kalshi_catalog_invalid')
            return {}, reason

    async def _bindings(self, get, client, products, entries, event, series, valid_through):
        results = await asyncio.gather(
            get('/series/'+identity(series), {}),
            get('/series/fee_changes', dict(series_ticker=series, show_historical='true')),
            get('/events/fee_changes', dict(event_ticker=event, limit=100, cursor='')))
        at = client.now()
        review = for_offer(products, dict(venue='kalshi'), at)
        output = {}
        for cid, (expected, raw, cell, side, listing, witness, occurrence) in entries:
            expected = dict(expected)
            discovered = expected.pop('_record', None)
            market = identity(raw['ticker'])
            contract = _contract(raw, cell, expected)
            base = dict(venue='kalshi', event_id=event, market_id=market, route=market,
                outcome_id=side, native_side=side, opposite_outcome_id='no' if side=='yes' else 'yes',
                levels=[], receipts=[], complete=False, contract=contract,
                scheduled_start=expected['starts_at'], contract_id=cid,
                identity_receipts=[witness, listing, occurrence], binding_method='public_milestone_and_exact_strike')
            if discovered is not None:
                base['_record'] = discovered
            dashboard = discovered is not None and valid_through is None
            grid = None
            try:
                identity_until = min(stamp(listing['received_at']), stamp(witness['received_at']))+IDENTITY_AGE
                if valid_through is not None and identity_until <= valid_through:
                    raise ValueError('kalshi_catalog_identity_expired')
                grid, revision = _grid(raw, event, market, side, listing, current=dashboard)
                fee_failure = next((reason for _, _, reason in results if reason), None)
                if fee_failure and valid_through is not None:
                    raise ValueError(_catalog_gap(fee_failure, scope='kalshi_fee_catalog'))
                if (not review or review.get('unavailable_reason') or fee_failure
                        or (not dashboard and not applies(review, at))):
                    raise ValueError('kalshi_fee_review_unavailable')
                (series_row, changes, history), evidence, _ = zip(*results, strict=True)
                if series_row['series']['contract_terms_url'] != next(
                        r['contract_terms_url'] for r in source_rules(detached=False)
                        if r['provider']=='kalshi' and r['native_type']==series):
                    raise ValueError('kalshi_governing_terms_changed')
                fee, expiry = _fee(series_row['series'], changes, history, review=review, event=event,
                    market=market, at=at, evidence=evidence,
                    dashboard_start=expected['starts_at'] if dashboard else None)
                terms_clock = min(expiry, identity_until)
                if valid_through is not None and terms_clock <= valid_through:
                    raise ValueError('kalshi_fee_terms_expire_before_cutoff')
                output[cid] = dict(base, reason=None, market_revision=revision, payout_usd='1',
                    quantity_increment=grid['increment'], quantity_minimum=grid['minimum'],
                    price_bands=grid['price_ranges'], fee=fee, terms_valid_until=terms_clock.isoformat(),
                    identity_receipts=[*base['identity_receipts'],*evidence])
                if dashboard and expiry < stamp(expected['starts_at']):
                    output[cid]['lifecycle_valid_until'] = expiry.isoformat()
            except ERRORS as error:
                reason = str(error) if isinstance(error, ValueError) and str(error).startswith('kalshi_') else 'kalshi_market_terms_unavailable'
                if discovered is not None and grid is not None:
                    output[cid] = dict(base,reason=None,market_revision=revision,payout_usd='1',
                        quantity_increment=grid['increment'],quantity_minimum=grid['minimum'],
                        price_bands=grid['price_ranges'],fee=dict(reason=reason),
                        terms_valid_until=identity_until.isoformat())
                    if dashboard and fee_failure and review and not review.get('unavailable_reason'):
                        output[cid]['retain_prior_fee'] = True
                else:
                    output[cid] = dict(base, reason=reason)
        return output
