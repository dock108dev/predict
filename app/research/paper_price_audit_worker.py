"""Independent follow-up polling. A browser request never blocks paper decisions."""

import json

import httpx
from psycopg import Error

from app.collection.service_secrets import read_file
from app.diagnostics import failure
from app.storage.store import connect, stamp
from . import experiment, paper_price_audit as audit, paper_sportsbook_capture as sportsbook
from .sportsbook_event_page import LABELS as PUBLIC_EVENT_BOOKS

SPORTSBOOK_LOCK = 120150
DISPATCH_LOCK = 120151
POLL_SECONDS = 1


def _optional_secret(name):
    try:
        return read_file(name)
    except FileNotFoundError:
        return None


def _settings():
    config = json.loads(_optional_secret('paper-price-audit.json') or '{}')
    tolerance = config.get('pairing_tolerance_seconds', audit.PAIRING_SECONDS)
    if type(tolerance) not in (int, float) or not 0 < tolerance < float('inf'):
        raise ValueError('Invalid sportsbook pairing tolerance')
    maximum = config.get('firecrawl_request_limit', 0)
    if type(maximum) is not int or maximum < 0:
        raise ValueError('Invalid Firecrawl request allowance')
    return config, tolerance, maximum


def _gap(decision, at, reason, *, status='coverage_gap'):
    return dict(status=status, reason=reason, book=decision['reference']['book'],
                url=decision['reference']['url'], captured_at=at.isoformat())


def _paused(db, book, method):
    row = db.execute('''SELECT dispatch,global_stopped,paused_sources,EXISTS (
        SELECT 1 FROM public.data_runtime_command
        WHERE state='pending' AND action IN ('stop','pause') AND expires_at>clock_timestamp()
    ) AS pending_stop FROM public.data_runtime WHERE singleton''').fetchone()
    return (row is None or not row['dispatch'] or row['global_stopped'] or row['pending_stop']
            or set(row['paused_sources']).intersection((book, method, 'sportsgameodds')))


def _claim(db, row, at, method, maximum, *, public_event=False):
    key = (row['campaign_id'], row['ticket_id'])
    claim = db.execute('''SELECT 1 FROM public.paper_price_audit_capture_claim
        WHERE (campaign_id,ticket_id)=(%s,%s)''', key).fetchone()
    if claim:
        return 'sportsbook_request_interrupted'
    if method == 'firecrawl' and not public_event:
        used = db.execute("""SELECT count(*) AS used FROM public.paper_price_audit_capture_claim
            WHERE method='firecrawl'""").fetchone()['used']
        if used >= maximum:
            return 'sportsbook_firecrawl_allowance_exhausted'
    experiment._storage_runway(db, sportsbook.MAX_IMAGE_BYTES)
    db.execute('''INSERT INTO public.paper_price_audit_capture_claim VALUES (%s,%s,%s,%s)''', (*key, at, method))
    return None


def _capture(db, row, at, config, tolerance, maximum):
    decision = row['payload']
    book, base_url = (decision['reference'][name] for name in ('book', 'url'))
    if ((at - stamp(decision['observed_at'])).total_seconds() > tolerance
            or at >= stamp(decision['kickoff_at'])):
        result = _gap(decision, at, 'sportsbook_capture_late')
        result['pairing_seconds'] = (at - stamp(decision['observed_at'])).total_seconds()
        return result, None
    if not base_url:
        return _gap(decision, at, 'sportsbook_event_url_unavailable'), None
    profile = config.get('profiles', {}).get(book, {}).get(decision['market']['family'])
    public_event = (not profile and config.get('firecrawl_public') is True and book in PUBLIC_EVENT_BOOKS)
    if public_event:
        profile = dict(method='firecrawl', public_event=True)
    if not profile:
        return _gap(decision, at, 'sportsbook_capture_profile_unavailable'), None
    method = profile.get('method')
    if method not in ('firecrawl', 'playwright'):
        return _gap(decision, at, 'sportsbook_capture_profile_invalid'), None
    if _paused(db, book, method):
        return _gap(decision, at, 'sportsbook_capture_paused'), None
    api_key = (_optional_secret('firecrawl-price-audit') or '').strip() if method == 'firecrawl' and not public_event else None
    state = (_optional_secret(f'paper-audit-browser-{book}.json') if method == 'playwright' else None)
    if not (public_event or api_key or state):
        return _gap(decision, at, 'sportsbook_capture_credentials_unavailable'), None
    if reason := _claim(db, row, at, method, maximum, public_event=public_event):
        return _gap(decision, at, reason), None
    try:
        captured, image = sportsbook.capture(decision, profile, api_key=api_key,
            asset_host=config.get('firecrawl_screenshot_host'), storage_state=json.loads(state) if state else None)
        return audit.compare_sportsbook(decision, captured, tolerance_seconds=tolerance), image
    except (ValueError, KeyError, TypeError, ArithmeticError, httpx.HTTPError) as error:
        failure(__name__, 'sportsbook_capture', error)
        code = str(error) if type(error) is ValueError and str(error).startswith('sportsbook_') else None
        return _gap(decision, experiment.utc(), code or 'sportsbook_capture_unavailable'), None


def tick(db, stage, stop):
    lock = DISPATCH_LOCK if stage == 'dispatch' else SPORTSBOOK_LOCK
    if not db.execute('SELECT pg_try_advisory_lock(%s) AS held', (lock,)).fetchone()['held']:
        return
    try:
        for row in audit.pending(db, stage, baseline=stage == 'sportsbook'):
            if stop.is_set():
                return
            if stage == 'dispatch':
                with db.transaction():
                    db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
                    at = db.execute('SELECT clock_timestamp() AS at').fetchone()['at']
                    try:
                        submission = audit.observe_submission(db, row['payload'], at=at)
                    except (AttributeError, KeyError, ValueError, TypeError, ArithmeticError) as error:
                        failure(__name__, 'paper_audit_confirmation_inputs', error)
                        submission = audit.simulate_submission(row['payload'], None, at=at,
                                                               reason='exact_novig_inputs_invalid')
                    audit.save_stage(db, stage, row, at, submission)
            else:
                at = db.execute('SELECT clock_timestamp() AS at').fetchone()['at']
                try:
                    capture, image = _capture(db, row, at, *_settings())
                except (ValueError, TypeError, OSError) as error:
                    failure(__name__, 'sportsbook_capture_configuration_or_storage', error)
                    capture, image = _gap(row['payload'], at, 'sportsbook_capture_configuration_or_storage'), None
                capture.setdefault('tolerance_seconds', audit.PAIRING_SECONDS)
                audit.save_stage(db, stage, row, stamp(capture['captured_at']), capture, image)
    finally:
        db.execute('SELECT pg_advisory_unlock(%s)', (lock,))


def run(stop, stage, *, connector=connect):
    while not stop.is_set():
        try:
            with connector() as db:
                db.execute("SET application_name = 'predict-paper-price-audit'")
                db.execute("SET statement_timeout='4s'")
                while not stop.is_set():
                    try:
                        tick(db, stage, stop)
                    except (AttributeError, KeyError, ValueError, TypeError, ArithmeticError) as error:
                        failure(__name__, f'paper_price_audit_{stage}', error)
                    stop.wait(POLL_SECONDS)
        except Error as error:
            failure(__name__, f'paper_price_audit_{stage}', error)
            stop.wait(POLL_SECONDS)
