"""Read committed Dashboard evidence for the T−10 paper decision owner."""

from collections import Counter
from dataclasses import dataclass, field
from fractions import Fraction as F
from time import monotonic

from .native_trading_dashboard import (
    _current_market_heads,
    _rank_dashboard_depth,
    _reference_state_matches,
)
from .native_trading_eligibility import BOOK_GAP, current_reference_reason, dashboard_exclusion
from .native_trading_projection import dashboard_row
from .native_trading_values import DASHBOARD_MIN_DEPTH_USD, HORIZON, verified_main_line
from .store import stamp


@dataclass(frozen=True)
class PaperOffers:
    offers: int = 0
    usable: int = 0
    example: dict | None = None
    witnesses: tuple[dict, ...] = ()
    candidates: tuple[dict, ...] = ()
    malformed: int = 0
    verified_main: int = 0
    rejections: dict = field(default_factory=dict)
    examples: dict = field(default_factory=dict)
    current_production: dict | None = None


def _paper_inputs(db, candidate_ids, witness_id, *, confirmations=False):
    ids = list(candidate_ids)
    if witness_id and witness_id not in ids:
        ids.append(witness_id)
    if not ids:
        return {}
    # The occurrence already supplied exact head IDs. Keep the planner on
    # those indexed reads even when a busy slate leaves many retained images.
    rows = db.execute(f"""SELECT requested.id,saved."row" view,saved.book,
        saved.dashboard_depth committed_depth,saved.dashboard_calculation committed_calculation,
        CASE WHEN requested.id=ANY(%(candidates)s) THEN saved.record END record,
        CASE WHEN requested.id=ANY(%(candidates)s) THEN saved.reference END reference,
        CASE WHEN %(confirmations)s AND requested.id=ANY(%(candidates)s) THEN (
          SELECT jsonb_agg(jsonb_build_object(
            'input_id',current_input.id,'input_revision',current_input.revision,
            'checked_at',to_timestamp(COALESCE(current_input.checked_order,current_input.received_order)),
            'receipt_sha256',COALESCE(current_input.checked_receipt_sha256,current_input.facts->>'receipt_sha256'))
            ORDER BY current_input.id)
          FROM jsonb_array_elements(COALESCE(NULLIF(saved.reference->'required_input_prices','null'::jsonb),
              saved.reference->'prices')) witness
          JOIN public.sgo_quote_revision current_input
            ON current_input.id=witness->>'input_id' AND current_input.is_current
            AND ({_reference_state_matches()})
        ) END reference_confirmations
        FROM unnest(%(ids)s::text[]) requested(id)
        JOIN LATERAL (
            SELECT payload FROM public.native_trading_snapshot WHERE id=requested.id LIMIT 1
        ) s ON true CROSS JOIN LATERAL jsonb_to_record(s.payload) saved(
            "row" jsonb, book jsonb, record jsonb, reference jsonb,
            dashboard_depth jsonb, dashboard_calculation jsonb
        )""", dict(ids=ids, candidates=list(candidate_ids), confirmations=confirmations)).fetchall()
    return {row['id']: row for row in rows}


def _paper_observed_clock(row):
    # Match the legacy quote projection, which clears the displayed price
    # when the book is neither fresh nor carried through a stream gap.
    if not (row['active'] and (row['fresh'] or row['book_reason'] == BOOK_GAP)
            and row['posted_odds'] and row['paper_received_at']):
        return None
    try:
        return stamp(row['paper_received_at'])
    except (TypeError, ValueError):
        return None


def _paper_offer(db, row, saved, *, at, mode):
    row = {**row, **{name: saved[name] for name in ('committed_depth', 'committed_calculation')}}
    stake, shortest, longest = F(DASHBOARD_MIN_DEPTH_USD), F(1), F(0)
    try:
        _rank_dashboard_depth(db, [row], at=at, mode=mode, stake=stake, shortest=shortest, longest=longest)
        if not row.get('dashboard_depth'):
            row['eligibility_reason'] = dashboard_exclusion(row, stake=stake, shortest=shortest, longest=longest)
    except (ArithmeticError, KeyError, TypeError, ValueError):
        # A damaged display value cannot hide the exact sizing evidence or
        # prevent the ledger from retaining this observed price.
        row['eligibility_reason'] = 'dashboard_sizing_failed'
    quote = dashboard_row(saved['view'], {
        **row, 'upcoming_unranked': 'eligibility_reason' in row,
    })
    return dict(offer_id=row['id'], snapshot_id=row['snapshot_id'], published_at=row['published_at'],
                game_link=row['game_link'], lifecycle_until=row['ranked_until'], observed=row['observed'],
                quote=quote, event_id=row['game_link']['sgo_event_id'], starts_at=row['occurrence_start'],
                reference=saved['reference'], reference_valid_until=row['reference_valid_until'],
                reference_confirmations=saved['reference_confirmations'],
                quote_authority=row.get('quote_authority'), line_role=row['line_role'],
                requires_execution_authority=row.get('requires_execution_authority', False),
                executable=row['paper_executable'], book=saved['book'], record=saved['record'])


def current_paper_revision(db, *, game, offer, at):
    """Revalidate the selected exact revision using the board's current authority."""
    rows, *_ = _current_market_heads(
        db, at=at, timings={}, games=[game], ids=[offer['offer_id']], paper=True, observed=True,
        parameters=dict(at=at, until=at+HORIZON, show_all=False, show_upcoming=True,
                        qualified=True, fresh_only=False, sport=None, family=None, venue=None,
                        sort_age=False, pins=[]),
    )
    if offer.get('requires_execution_authority'):
        return any(row['snapshot_id'] == offer['snapshot_id'] and row['quote_authority']['eligible']
                   and row['line_role'] == 'main' for row in rows)
    return any(row['snapshot_id'] == offer['snapshot_id'] and row['fresh'] and row['posted_probability']
               and row['paper_has_reference'] and current_reference_reason(row) is None for row in rows)


def paper_offers(db, *, game, at, minimum_ev, timings=None, observed=False, venue=None, post_only=False,
                 require_execution_authority=False, odds_min=F(1, 4), odds_max=F(3, 4)):
    """Screen one occurrence under the caller's committed read snapshot."""
    timings = {} if timings is None else timings
    rows, _, mode, _, head_count = _current_market_heads(
        db, at=at, timings=timings, games=[game], paper=True, observed=observed,
        parameters=dict(at=at, until=at+HORIZON, show_all=False, show_upcoming=True,
                        qualified=True, fresh_only=False, sport=None, family=None, venue=venue,
                        sort_age=False, pins=[]),
    )
    start = monotonic()
    rows.sort(key=lambda row: row['id'])
    usable, candidates, malformed, verified_main = [], {}, 0, 0
    rejections, examples = Counter(), {}

    def reject(reason, row):
        if observed:
            rejections[reason] += 1
            examples.setdefault(reason, row['snapshot_id'])

    for row in rows:
        row['requires_execution_authority'] = require_execution_authority
        if require_execution_authority:
            authority = row['quote_authority']
            row['paper_executable'] = authority['eligible']
            if not authority['eligible']:
                reject(authority['reason'], row)
                continue
        else:
            row['paper_executable'] = bool(row['fresh'] and not row['execution_expired'] and row['posted_probability'])
        if not row['paper_executable']:
            reject('offer_invalidated' if row['book_reason'] or not row['active'] else
                   'insufficient_size' if row['book_observed'] else 'no_accepted_offer', row)
            continue
        if not require_execution_authority and (not row['paper_has_reference'] or current_reference_reason(row)):
            reject('reference_unavailable', row)
            continue
        usable.append(row)
        if observed:
            main = (row['line_role'] == 'main' if require_execution_authority
                    else verified_main_line(row['line_role'], {'main_line_evidence': row['paper_reference_main']}))
            if (not main
                    or row['paper_period'] != 'full_game' or row['paper_family'] not in ('moneyline', 'spread', 'total')):
                reject('unverified_main_line', row)
                continue
            verified_main += 1
        if not row['paper_reference_object']:
            malformed += 1
            continue
        try:
            price, probability = F(row['paper_price']), F(row['paper_probability'])
            if not 0 < price < 1 or not 0 < probability < 1:
                raise ValueError('Invalid committed price or probability')
        except (ArithmeticError, TypeError, ValueError):
            malformed += 1
            continue
        if post_only:
            # The maker price is below this ask. The ask's EV and odds band
            # cannot screen it out before both observed sides are available.
            candidates[row['snapshot_id']] = row
        elif not odds_min <= price <= odds_max:
            reject('odds_outside_range', row)
        elif probability / price - 1 < minimum_ev:
            reject('ev_below_minimum', row)
        else:
            candidates[row['snapshot_id']] = row
    witness_rows = usable or rows
    example = next(iter(witness_rows), None)
    received = ((clock, row) for row in witness_rows if (clock := _paper_observed_clock(row)))
    _, witness = max(received, key=lambda item: item[0], default=(None, None))
    witness_id = witness['snapshot_id'] if witness else None
    timings['screen'] = (monotonic() - start) * 1000

    start = monotonic()
    inputs = _paper_inputs(db, candidates, witness_id, confirmations=require_execution_authority)
    requested = {**candidates, **({witness_id: witness} if witness_id else {})}
    hydrated = {}
    for key, row in requested.items():
        try:
            hydrated[key] = _paper_offer(db, row, inputs[key], at=at, mode=mode)
        except (ArithmeticError, AttributeError, KeyError, TypeError, ValueError):
            malformed += int(key in candidates)
    timings.update(heads_screened=head_count, snapshots_hydrated=len(inputs), candidates=len(candidates),
                   hydration=(monotonic() - start) * 1000)
    current_production = None
    if require_execution_authority:
        current_production = dict(count=len(usable))
        if usable:
            latest = max(usable, key=lambda row: (row['published_at'], row['id']))
            authority = latest['quote_authority']
            current_production.update(
                offer_id=latest['id'], revision=latest['snapshot_id'], family=latest['family'],
                visible_at=at.isoformat(), published_at=latest['published_at'].isoformat(),
                book_until=authority['book_valid_until'].isoformat(),
                reference_until=authority['reference_valid_until'].isoformat())
    return PaperOffers(offers=len(rows), usable=len(usable), malformed=malformed, verified_main=verified_main,
                       rejections=dict(rejections),
                       examples=examples,
                       example=dict(offer_id=example['paper_offer_id'], revision=example['snapshot_id'])
                       if example else None,
                       witnesses=(hydrated[witness_id],) if witness_id in hydrated else (),
                       candidates=tuple(hydrated[key] for key in candidates if key in hydrated),
                       current_production=current_production)
