"""Read committed Dashboard evidence for the T−10 paper decision owner."""

from dataclasses import dataclass
from fractions import Fraction as F
from time import monotonic

from .native_trading_dashboard import (
    BOOK_GAP,
    _current_market_heads,
    _current_reference,
    _dashboard_exclusion,
    _dashboard_row,
    _rank_dashboard_depth,
)
from .native_trading_values import DASHBOARD_MIN_DEPTH_USD, HORIZON
from .store import stamp


@dataclass(frozen=True)
class PaperOffers:
    offers: int = 0
    usable: int = 0
    example: dict | None = None
    witnesses: tuple[dict, ...] = ()
    candidates: tuple[dict, ...] = ()
    malformed: int = 0


def _paper_inputs(db, candidate_ids, witness_id):
    ids = list(candidate_ids)
    if witness_id and witness_id not in ids:
        ids.append(witness_id)
    if not ids:
        return {}
    # The occurrence already supplied exact head IDs. Keep the planner on
    # those indexed reads even when a busy slate leaves many retained images.
    rows = db.execute("""SELECT requested.id,saved."row" view,saved.book,
        saved.dashboard_depth committed_depth,saved.dashboard_calculation committed_calculation,
        CASE WHEN requested.id=ANY(%(candidates)s) THEN saved.record END record,
        CASE WHEN requested.id=ANY(%(candidates)s) THEN saved.reference END reference
        FROM unnest(%(ids)s::text[]) requested(id)
        JOIN LATERAL (
            SELECT payload FROM public.native_trading_snapshot WHERE id=requested.id LIMIT 1
        ) s ON true CROSS JOIN LATERAL jsonb_to_record(s.payload) saved(
            "row" jsonb, book jsonb, record jsonb, reference jsonb,
            dashboard_depth jsonb, dashboard_calculation jsonb
        )""", dict(ids=ids, candidates=list(candidate_ids))).fetchall()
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
            row['eligibility_reason'] = _dashboard_exclusion(row, stake=stake, shortest=shortest, longest=longest)
    except (ArithmeticError, KeyError, TypeError, ValueError):
        # A damaged display value cannot hide the exact sizing evidence or
        # prevent the ledger from retaining this observed price.
        row['eligibility_reason'] = 'dashboard_sizing_failed'
    quote = _dashboard_row(saved['view'], {
        **row, 'upcoming_unranked': 'eligibility_reason' in row,
    })
    return dict(snapshot_id=row['snapshot_id'], published_at=row['published_at'], game_link=row['game_link'],
                quote=quote, event_id=row['game_link']['sgo_event_id'], starts_at=row['occurrence_start'],
                reference=saved['reference'], reference_valid_until=row['reference_valid_until'],
                executable=row['paper_executable'], book=saved['book'], record=saved['record'])


def paper_offers(db, *, game, at, minimum_ev, timings=None):
    """Screen one occurrence under the caller's committed read snapshot."""
    timings = {} if timings is None else timings
    rows, _, mode, _, head_count = _current_market_heads(
        db, at=at, timings=timings, games=[game], paper=True,
        parameters=dict(at=at, until=at+HORIZON, show_all=False, show_upcoming=True,
                        qualified=True, fresh_only=False, sport=None, family=None, venue=None,
                        sort_age=False, pins=[]),
    )
    start = monotonic()
    rows.sort(key=lambda row: row['id'])
    usable, candidates, malformed = [], {}, 0
    for row in rows:
        row['paper_executable'] = bool(row['fresh'] and not row['execution_expired'] and row['posted_probability'])
        if not (row['paper_executable'] and row['paper_has_reference'] and _current_reference(row) is None):
            continue
        usable.append(row)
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
        if F(1, 4) <= price <= F(3, 4) and probability / price - 1 >= minimum_ev:
            candidates[row['snapshot_id']] = row
    examples = usable or rows
    example = next(iter(examples), None)
    observed = ((clock, row) for row in examples if (clock := _paper_observed_clock(row)))
    _, witness = max(observed, key=lambda item: item[0], default=(None, None))
    witness_id = witness['snapshot_id'] if witness else None
    timings['screen'] = (monotonic() - start) * 1000

    start = monotonic()
    inputs = _paper_inputs(db, candidates, witness_id)
    requested = {**candidates, **({witness_id: witness} if witness_id else {})}
    hydrated = {}
    for key, row in requested.items():
        try:
            hydrated[key] = _paper_offer(db, row, inputs[key], at=at, mode=mode)
        except (ArithmeticError, AttributeError, KeyError, TypeError, ValueError):
            malformed += int(key in candidates)
    timings.update(heads_screened=head_count, snapshots_hydrated=len(inputs), candidates=len(candidates),
                   hydration=(monotonic() - start) * 1000)
    return PaperOffers(offers=len(rows), usable=len(usable), malformed=malformed,
                       example=dict(offer_id=example['paper_offer_id'], revision=example['snapshot_id'])
                       if example else None,
                       witnesses=(hydrated[witness_id],) if witness_id in hydrated else (),
                       candidates=tuple(hydrated[key] for key in candidates if key in hydrated))
