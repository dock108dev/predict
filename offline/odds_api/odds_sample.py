"""Explicit bounded multi-book sample; offline rows are not executable contracts.

Uses the existing reference sport keys and decimal probability conversion. No
startup hook, credential discovery, recurring collection or native-feed mutation.
"""
import asyncio
from hashlib import sha256
import json
import logging
from pathlib import Path
import os
import httpx
from app.reference.odds_observations import BOOKS, MARKETS, SPORT_KEYS, normalize
from app.reference.retained_receipts import now, save

PARAMS = dict(bookmakers=','.join(BOOKS), markets=','.join(MARKETS),
              oddsFormat='decimal', dateFormat='iso', includeLinks='true',
              includeSids='true', includeBetLimits='true')
LIMIT = 2 * 1024 * 1024
OUTPUT = Path(__file__).resolve().parents[2] / 'evidence/odds-api-five-books-20260929/live'


async def bounded_request(client, folder, key, endpoint, params, *,
                          body_limit=LIMIT, timeout_seconds=25, clock=now, before_dispatch=None,
                          receipt_name='result.json', reserved_credits=3):
    """Single dispatch, no redirect/retry; retain bounded bytes even on cancellation.

    A durable reservation precedes transport. An absent result means uncertain
    consumption, never permission to retry. Exceptions are retained by type only.
    """
    from .shared_odds_guard import require_mock_transport

    require_mock_transport(client._transport)
    from urllib.parse import unquote
    folder.mkdir()
    save(folder, 'attempt.json', dict(started_at=clock(), endpoint=endpoint, params=params,
         attempt_consumed=True, dispatch_state='reserved_dispatch_uncertain', retries=0,
         body_limit=body_limit, timeout_seconds=timeout_seconds,
         reserved_credits=reserved_credits))
    # Persist directory entries as well as the reservation file before dispatch.
    for directory in (folder.parent, folder):
        fd = os.open(directory, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    result = dict(status=None, headers={}, outcome='interrupted', body_complete=False)
    body = bytearray()
    try:
        async with asyncio.timeout(timeout_seconds):
            if before_dispatch is not None:
                before_dispatch()
            async with client.stream('GET', endpoint, params=dict(params, apiKey=key),
                                     headers={'Accept-Encoding':'identity'}) as response:
                result.update(status=response.status_code, headers={k:v for k,v in response.headers.items()
                              if k in ('x-requests-last','x-requests-used','x-requests-remaining','date')})
                async for chunk in response.aiter_bytes():
                    remaining = body_limit - len(body)
                    body.extend(chunk[:remaining])
                    if len(chunk) > remaining:
                        result['outcome'] = 'oversize'
                        break
                else:
                    result['body_complete'] = True
                    result['outcome'] = 'received' if response.status_code == 200 else 'http_failure'
    except Exception as exc:
        result.update(outcome='transport_failure', error_type=type(exc).__name__)
    finally:
        result.update(received_at=clock(), body_bytes=len(body), body_sha256=sha256(body).hexdigest())
        # Withhold echoes, including JSON/URL escaped forms and keyed URLs. Never
        # retain arbitrary headers, redirect locations, exceptions or request URLs.
        text = body.decode('utf-8', errors='replace')
        try:
            decoded = json.dumps(json.loads(text), ensure_ascii=False)
        except (ValueError, RecursionError):
            decoded = text
        candidates = [text, decoded, *result['headers'].values()]
        unsafe = False
        for value in candidates:
            for _ in range(3):
                if key in value or 'apikey' in value.lower() or 'api_key' in value.lower():
                    unsafe = True
                value = unquote(value)
        if unsafe:
            result.update(outcome='credential_echo_not_retained', headers={}, body_retained=False)
        else:
            with (folder/'response.json').open('xb') as f:
                f.write(body); f.flush(); os.fsync(f.fileno())
            result['body_retained'] = True
        save(folder, receipt_name, result)
    return result


async def request(client, folder, key, sport):
    url = f'https://api.the-odds-api.com/v4/sports/{SPORT_KEYS[sport]}/odds'
    result = await bounded_request(client, folder, key, url, PARAMS, receipt_name='transport.json')
    rows = []
    if result['outcome'] == 'received':
        try:
            rows = normalize((folder/'response.json').read_bytes(), sport, result['received_at'])
            save(folder, 'observations.json', rows)
        except Exception as exc:
            result.update(outcome='parse_failure', error_type=type(exc).__name__)
    result['observations'] = len(rows)
    result['book_counts'] = {b:sum(x['bookmaker']==b for x in rows) for b in BOOKS}
    result['events'] = len({x['source_event_id'] for x in rows})
    save(folder, 'result.json', result)
    return result


from .shared_odds_guard import shared_capture

@shared_capture
async def capture(folder, key, *, transport=None, sports=None):
    if not key or len(key) < 16:
        raise ValueError('Missing credential')
    sports = tuple(SPORT_KEYS) if sports is None else tuple(sports)
    if not sports or len(set(sports)) != len(sports) or any(s not in SPORT_KEYS for s in sports):
        raise ValueError('Invalid sport scope')
    folder.mkdir()  # exclusive: consumed even if interrupted; never reuse allowance
    save(folder, 'authorization.json', dict(started_at=now(), sports={s:SPORT_KEYS[s] for s in sports},
         bookmakers=BOOKS, markets=MARKETS, maximum_requests=len(sports), maximum_credits=3*len(sports),
         authorization='Owner supplied key and requested initial live data across six sports and five books',
         plan='free per owner; no purchase', retries=0, recurring=False))
    previous_logging = logging.root.manager.disable
    logging.disable(logging.CRITICAL)
    results = {}
    try:
        async with httpx.AsyncClient(transport=transport, trust_env=False, follow_redirects=False, timeout=25) as client:
            for sport in sports:
                result = await request(client, folder/sport, key, sport)
                results[sport] = result
                # Stop on failures or uncertain/unexpected billing. No hidden retries.
                try:
                    cost = int(result['headers']['x-requests-last'])
                    remaining = int(result['headers']['x-requests-remaining'])
                    quota_ok = 0 <= cost <= 3 and remaining >= 3
                except (KeyError, ValueError):
                    quota_ok = False
                if result['outcome'] != 'received' or not quota_ok:
                    break
    finally:
        logging.disable(previous_logging)
    save(folder, 'summary.json', dict(finished_at=now(), results=results,
         unattempted=[s for s in sports if s not in results],
         reported_credits=sum(int(r['headers'].get('x-requests-last',0)) for r in results.values()
                              if str(r['headers'].get('x-requests-last','')).isdigit())))
    return results


def main():
    from app.collection.current_policy import RETIRED_ODDS_REASON

    raise SystemExit(RETIRED_ODDS_REASON)


if __name__ == '__main__':
    main()
