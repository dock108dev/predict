"""Two durable, single-attempt checks in the existing observation journal.

The exchange owns disposition pending -> checking. Sportsbook claims have
a separate marker. A short row lock joins their results, never network I/O.
"""
from datetime import timedelta

from psycopg.types.json import Jsonb

from app.comparison import availability_result, availability_sportsbook, main_first
from app.comparison.source_clock import exchange_expiry
from .store import encoded, stamp
from . import availability as ledger


def combined(job):
    return job['original'].get('verification') == 'combined'


def reviewer_pull_id(run_id, observation_id):
    """Local reservation anchor only. Does not imply a send or membership."""
    return f'paper.{run_id}.{observation_id}'


def claim_event(db, *, extend=None):
    """Claim one event or finish the same cohort at the dispatch boundary."""
    from .native_trading import PUBLICATION_BATCH

    anchor = extend[0]['id'] if extend else None
    limit = PUBLICATION_BATCH - len(extend or ())
    if limit <= 0:
        return []
    with db.transaction():
        # One sportsbook reader. SKIP LOCKED also lets a finishing exchange
        # release its row without blocking unrelated events or Stop.
        rows = db.execute("""WITH candidates AS MATERIALIZED (
                SELECT o.id, coalesce(o.original#>>'{markets,purchase_range}','false') AS priority
                FROM public.availability_observation o
                JOIN public.availability_run r ON r.id=o.run_id
                WHERE o.disposition IN ('pending','checking') AND r.stopped_at IS NULL
                  AND o.original->>'verification'='combined'
                  AND NOT (COALESCE(o.result,'{}') ? 'sportsbook_claimed_at')
            ), anchor AS (
                SELECT run_id, original FROM public.availability_observation
                WHERE id=COALESCE(%s, (SELECT id FROM candidates ORDER BY priority DESC,id LIMIT 1))
            ), batch AS (
                SELECT o.id FROM public.availability_observation o
                JOIN candidates c ON c.id=o.id
                JOIN anchor a ON o.run_id=a.run_id
                WHERE (o.original#>>'{game_link,sgo_event_id}', o.original#>>'{game_link,sgo_start}',
                       o.original#>>'{row,league}') IS NOT DISTINCT FROM
                      (a.original#>>'{game_link,sgo_event_id}', a.original#>>'{game_link,sgo_start}',
                       a.original#>>'{row,league}')
                  AND (%s OR (o.deadline>statement_timestamp()
                            AND o.committed_at+%s>statement_timestamp()))
                  AND o.disposition IN ('pending','checking')
                  AND NOT (COALESCE(o.result,'{}') ? 'sportsbook_claimed_at')
                ORDER BY o.id LIMIT %s FOR UPDATE OF o SKIP LOCKED
            )
            UPDATE public.availability_observation o SET result=COALESCE(o.result,'{}') ||
                jsonb_build_object('sportsbook_claimed_at',clock_timestamp())
            FROM batch WHERE o.id=batch.id RETURNING o.*""",
            (anchor, anchor is None, ledger.WINDOW, limit)).fetchall()
    rows.sort(key=lambda row: row['id'])
    if extend is not None:
        # The joined thread completes this mutation even on cancellation.
        # Its caller must retain interruption evidence for every durable claim.
        extend.extend(rows)
    return rows


def leg_clocks(exchange, sportsbook, trigger, saved):
    """Require actual outbound clocks and responses inside this comparison."""
    try:
        return (trigger < stamp(sportsbook['requested_at']) <= stamp(sportsbook['received_at']) <= saved
                and trigger < stamp(exchange['sent_at']) <= stamp(exchange['response_at']) <= saved)
    except (KeyError, AttributeError, TypeError, ValueError):
        return False


def _verdict(job, evidence, at, reason):
    exchange, sportsbook = evidence['exchange'], evidence['sportsbook']
    if reason:
        return availability_result.unknown(reason)
    try:
        verdict = availability_sportsbook.combine(
            job['original'], exchange, sportsbook, trigger_at=job['committed_at'], at=at)
        if job['original'].get('markets') and verdict['disposition'] in (
                'confirmed', 'price_moved', 'insufficient_depth', 'edge_below_threshold'):
            # Apply the same dispatch proof to economic rejections as to
            # winners. An unproven rejection could eliminate a competitor.
            if not leg_clocks(exchange, sportsbook, job['committed_at'], at):
                return availability_result.unknown('combined_evidence_invalid')
        return verdict
    except (ArithmeticError, AttributeError, KeyError, TypeError, ValueError):
        return availability_result.unknown('combined_evidence_invalid')


def compact_requests(requests):
    keys = ('consumer', 'endpoint', 'receipt_id', 'requested_at', 'received_at', 'status', 'retry_after', 'sha256')
    return [{key: req[key] for key in keys if key in req} for req in requests]


def _compact(evidence, terminal):
    """Keep dispatch and billing facts even when the pricing evidence cannot fit."""
    # The workers generate IDs and timestamps locally. Each exchange leg
    # has at most a book and a status/listing request. Drop provider payloads.
    def fields(row, keys):
        return {key: row[key] for key in keys if key in row}

    facts = fields(evidence, ('sportsbook_claimed_at', 'stage'))
    if terminal:
        facts.update(fields(evidence, ('decision', 'disposition', 'reason', 'timely', 'flags')))
    else:
        facts.update(availability_result.unknown('verification_capacity'))
    clocks = ('persisted_at', 'timely')
    if 'exchange' in evidence:
        facts['exchange'] = dict(fields(evidence['exchange'], (*clocks, 'sent_at', 'response_at')),
                                 disposition='inconclusive', reason='verification_capacity')
    if 'requests' in evidence:
        facts['requests'] = compact_requests(evidence['requests'])
    if 'sportsbook' in evidence:
        facts['sportsbook'] = dict(fields(evidence['sportsbook'], (*clocks, 'requested_at', 'received_at',
            'pricing_started_at', 'priced_at', 'request_id', 'receipt_sha256', 'event_id', 'credits',
            'http_status', 'retry_at')), status='unverified', reason='verification_capacity')
    return facts


def save(db, job, leg, value):
    """Write one independent verdict even when its peer failed or Stop won."""
    from .availability_jobs import allowed

    with db.transaction():
        row = db.execute("""SELECT disposition, result, deadline FROM public.availability_observation
            WHERE id=%s FOR UPDATE""", (job['id'],)).fetchone()
        evidence = row['result'] or {}
        if leg in evidence:
            return
        terminal = row['disposition'] not in ('pending', 'checking')
        at = db.execute('SELECT clock_timestamp() AS at').fetchone()['at']
        main = job['original'].get('paper_policy') == main_first.POLICY
        check_until = job['committed_at'] + ledger.WINDOW
        cutoff = check_until
        if main:
            # The verifier's five seconds are inclusive. Quote expiry and
            # the five-minute close are exclusive, including during pricing.
            cutoff = min(cutoff, row['deadline'] - timedelta.resolution)
        value = dict(value, persisted_at=at.isoformat(), timely=at <= check_until)
        if leg == 'exchange':
            evidence.update(requests=value['requests'])
        if not terminal:
            reason = allowed(db, job, sportsbook=leg == 'sportsbook')
            if reason:
                # A control changed after dispatch. Keep the returned evidence
                # for audit without turning it into a successful verification.
                if leg == 'exchange':
                    value.update(availability_result.unknown(reason))
                else:
                    value.update(status='unverified', reason=reason)
        evidence[leg] = value
        complete = not terminal and 'exchange' in evidence and 'sportsbook' in evidence
        disposition = None
        exchange_until = None
        if complete:
            verdict = _verdict(job, evidence, at, reason)
            disposition = verdict['disposition']
            if main and disposition in ('confirmed', 'price_moved', 'insufficient_depth', 'edge_below_threshold'):
                # The independent book can expire while the verdict waits for SQL.
                book = evidence['exchange']['book']
                exchange_until = exchange_expiry(book, stamp(book['valid_until']))
            evidence = dict(verdict, **{k: v for k, v in evidence.items()
                                        if k in ('exchange', 'sportsbook', 'sportsbook_claimed_at', 'requests')})
            for field in ('stage', 'cooldown'):
                if field in evidence['exchange']:
                    evidence[field] = evidence['exchange'][field]
        if main:
            from .main_measurements import RESULT_LIMIT
            # Leave room for clocks and the decision. An oversized response
            # can never authorize a fill, including after restart.
            if len(encoded(evidence)) > RESULT_LIMIT - 16 * 1024:
                if job['original'].get('markets'):
                    evidence = _compact(evidence, terminal)
                elif terminal:
                    return
                else:
                    evidence = dict(availability_result.unknown('verification_capacity'),
                                    **{leg: dict(reason='verification_capacity')})
                if not terminal:
                    disposition = 'inconclusive'
                exchange_until = None
        # Sample after pricing, inside the write itself. Keep both leg
        # verdicts but make the stored overall verdict agree with the row.
        db.execute("""WITH sample AS MATERIALIZED (
                SELECT clock_timestamp() AS at, %s::timestamptz AS cutoff,
                       %s::timestamptz AS check_until, %s::timestamptz AS exchange_until,
                       %s::text AS leg, %s::text AS verdict, %s::jsonb AS evidence
            ), marked AS (
                SELECT *, jsonb_set(evidence,ARRAY[leg], (evidence->leg) ||
                    jsonb_build_object('persisted_at',at,'timely',at<=check_until)) AS saved
                FROM sample
            )
            UPDATE public.availability_observation o SET
                sent_at=COALESCE(o.sent_at,(m.saved#>>'{exchange,sent_at}')::timestamptz),
                response_at=COALESCE(o.response_at,(m.saved#>>'{exchange,response_at}')::timestamptz),
                persisted_at=CASE WHEN verdict IS NULL THEN o.persisted_at ELSE at END,
                disposition=CASE WHEN verdict IS NULL THEN o.disposition
                    WHEN at>cutoff THEN 'late'
                    WHEN at>=exchange_until THEN 'inconclusive' ELSE verdict END,
                result=CASE WHEN verdict IS NULL THEN saved
                    WHEN at>cutoff THEN saved || jsonb_build_object(
                        'timely',false,'disposition','late','edge_survives',NULL,
                        'reason',CASE WHEN at<=check_until THEN 'observation_expired' ELSE leg || '_late' END)
                    WHEN at>=exchange_until THEN saved || jsonb_build_object(
                        'timely',true,'disposition','inconclusive','reason','stale','edge_survives',NULL)
                    ELSE saved || jsonb_build_object('timely',true) END
            FROM marked m WHERE o.id=%s""",
            (cutoff, check_until, exchange_until, leg, disposition, Jsonb(evidence), job['id']))
    if main and disposition:
        from .main_decisions import resolve
        resolve(db)
