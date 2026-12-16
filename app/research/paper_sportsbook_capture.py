"""Read-only direct sportsbook evidence for a reviewed event-page profile."""

from base64 import b64decode
from datetime import UTC, datetime
from fractions import Fraction as F
from hashlib import sha256
import json
import re
from time import monotonic
from urllib.parse import urlsplit

import httpx

from app.collection.mens_d1_source import FIRECRAWL_URL
from app.comparison.cashflows import exact_wire
from app.comparison.sgo_reference import american_probability
from app.storage.pregame_clock import KICKOFF_TOLERANCE
from app.storage.pregame_quote_evidence import HOSTS
from app.storage.store import hashed, stamp
from . import sportsbook_event_page

MAX_IMAGE_BYTES = 1024 * 1024
MAX_RESPONSE_BYTES = 4 * MAX_IMAGE_BYTES
PAGE_FIELDS = ('home', 'away', 'kickoff_at', 'market_label', 'first_price', 'second_price')
LINE_FIELDS = ('first_line', 'second_line')


def _fields(family):
    return PAGE_FIELDS + (() if family == 'moneyline' else LINE_FIELDS)


def _site_url(url, book):
    parsed = urlsplit(url or '')
    return parsed.scheme == 'https' and parsed.netloc in HOSTS.get(book, ()) and parsed.path not in ('', '/')


def _image_type(body):
    if body.startswith(b'\x89PNG\r\n\x1a\n'):
        return 'image/png'
    if body.startswith(b'\xff\xd8\xff'):
        return 'image/jpeg'
    raise ValueError('sportsbook_screenshot_unavailable')


def _bounded_body(response, maximum):
    response.raise_for_status()
    body = bytearray()
    deadline = monotonic() + 10
    for chunk in response.iter_bytes():
        if len(body) + len(chunk) > maximum or monotonic() > deadline:
            raise ValueError('sportsbook_response_capacity')
        body.extend(chunk)
    return bytes(body)


def _screenshot(client, value, asset_host):
    if not isinstance(value, str):
        raise ValueError('sportsbook_screenshot_unavailable')
    if value.startswith(('data:image/png;base64,', 'data:image/jpeg;base64,')):
        body = b64decode(value.partition(',')[2], validate=True)
    else:
        parsed = urlsplit(value)
        if not asset_host or parsed.scheme != 'https' or parsed.netloc != asset_host:
            raise ValueError('sportsbook_screenshot_host_unverified')
        # The account's reviewed screenshot host is distinct from the scrape
        # endpoint. Never forward credentials or follow redirects to media.
        with client.stream('GET', value, follow_redirects=False) as response:
            body = _bounded_body(response, MAX_IMAGE_BYTES)
    if len(body) > MAX_IMAGE_BYTES:
        raise ValueError('sportsbook_screenshot_capacity')
    return body


def firecrawl(url, profile, family, *, api_key, asset_host, client, now):
    selectors = profile['selectors']
    rules = {name: dict(selectors[name], type='list') for name in _fields(family)}
    with client.stream('POST', FIRECRAWL_URL, follow_redirects=False,
                       headers={'Authorization': f'Bearer {api_key}'},
                       json=dict(url=url, maxAge=0, storeInCache=False, proxy='basic', timeout=9000,
                                 onlyMainContent=False,
                                 formats=[dict(type='parse', rules=rules), dict(type='screenshot')])) as response:
        data = json.loads(_bounded_body(response, MAX_RESPONSE_BYTES))['data']
    captured_at = now()
    metadata = data['metadata']
    if metadata.get('statusCode') != 200 or metadata.get('partial'):
        raise ValueError('sportsbook_page_unavailable')
    # A result without an unambiguous rendered occurrence and pair remains a
    # gap. Retain the screenshot only after both data shapes are bounded.
    rendered_url = metadata.get('url') or metadata.get('sourceURL')
    if rendered_url != url:
        raise ValueError('sportsbook_event_redirected')
    values = data['parsed']
    if any(not isinstance(values.get(key), list) or len(values[key]) != 1 for key in rules):
        raise ValueError('sportsbook_page_identity_ambiguous')
    image = _screenshot(client, data.get('screenshot'), asset_host)
    return {key: values[key][0] for key in rules}, image, captured_at


def _public_firecrawl(decision, *, client, now):
    """Capture the sportsbook's rendered event and screenshot in one uncached read."""
    book, url = (decision['reference'][field] for field in ('book', 'url'))
    page_request = sportsbook_event_page.public_event_request(book, url)
    with client.stream('POST', FIRECRAWL_URL, follow_redirects=False,
                       json=dict(**page_request, maxAge=0, storeInCache=False, proxy='basic', timeout=16000,
                                 onlyMainContent=False, formats=['rawHtml', {'type': 'screenshot'}])) as response:
        if response.status_code == 429:
            raise ValueError('sportsbook_firecrawl_rate_limited')
        if response.status_code == 408:
            raise ValueError('sportsbook_firecrawl_timeout')
        if response.status_code in (401, 402, 403):
            raise ValueError('sportsbook_firecrawl_public_access_unavailable')
        data = json.loads(_bounded_body(response, MAX_RESPONSE_BYTES))['data']
    captured_at = now()
    metadata = data['metadata']
    if metadata.get('statusCode') != 200 or metadata.get('partial'):
        raise ValueError('sportsbook_page_unavailable')
    rendered = metadata.get('url') or metadata.get('sourceURL')
    kickoff, teams, prices = sportsbook_event_page.extract(decision, rendered, data['rawHtml'])
    for price in prices:
        price['price_american'] = _price(price['price_american'])
        if price['line'] is not None:
            price['line'] = _line(price['line'])
    # Public /scrape returned a signed GCS asset. Follow only that host
    # without caller credentials or redirects.
    image = _screenshot(client, data.get('screenshot'), 'storage.googleapis.com')
    evidence = dict(status='observed', book=book, event_id=decision['reference']['event_id'],
                    family=decision['market']['family'], period='full_game', kickoff_at=kickoff,
                    book_teams=teams, prices=prices, url=rendered, linked_event_url=url,
                    capture_revision=hashed(dict(url=rendered, teams=teams, kickoff=kickoff, prices=prices)),
                    captured_at=captured_at.isoformat(), method='firecrawl', access='public',
                    screenshot_sha256=sha256(image).hexdigest(), screenshot_content_type=_image_type(image))
    return evidence, image


def _page_values(page, profile, family):
    values = {}
    for name in _fields(family):
        rule = profile['selectors'][name]
        locator = page.locator(rule['selector'])
        if locator.count() != 1 or not locator.is_visible():
            raise ValueError('sportsbook_page_identity_ambiguous')
        output = rule.get('output', 'text')
        values[name] = (locator.inner_text(timeout=1000) if output == 'text'
                        else locator.get_attribute(output.removeprefix('@'), timeout=1000))
    return values


def playwright(url, profile, family, *, storage_state, now):
    """Read an authorized page or order-slip preview already exposed by its URL."""
    try:
        from playwright.sync_api import Error as PlaywrightError, sync_playwright
    except ImportError:
        raise ValueError('sportsbook_playwright_unavailable') from None
    try:
        with sync_playwright() as runner:
            browser = runner.chromium.launch(timeout=8000)
            context = browser.new_context(storage_state=storage_state)
            page = context.new_page()
            page.goto(url, wait_until='domcontentloaded', timeout=8000)
            shot = page.locator(profile['screenshot_selector'])
            shot.wait_for(state='visible', timeout=3000)
            if page.url != url:
                raise ValueError('sportsbook_event_redirected')
            values = _page_values(page, profile, family)
            image = shot.screenshot(type='jpeg', quality=75, timeout=3000)
            captured_at = now()
            if page.url != url or _page_values(page, profile, family) != values:
                raise ValueError('sportsbook_changed_during_capture')
            return values, image, captured_at
    except PlaywrightError:
        raise ValueError('sportsbook_page_unavailable') from None


def _text(value):
    if not isinstance(value, str) or not 0 < len(value) <= 300:
        raise ValueError('sportsbook_page_identity_unverified')
    return ' '.join(value.split()).casefold()


def _price(value):
    raw = _text(value).replace('−', '-')
    american_probability(raw)
    return raw


def _line(value):
    raw = _text(value).replace('−', '-')
    if not re.fullmatch(r'[+-]?\d{1,4}(?:\.\d{1,3})?', raw):
        raise ValueError('sportsbook_line_unverified')
    return exact_wire(F(raw))


def qualified_capture(decision, profile, values, image, *, url, captured_at):
    """Map only an exact rendered full-game occurrence with two opposing outcomes."""
    family = decision['market']['family']
    book = decision['reference']['book']
    kickoff = stamp(values['kickoff_at'])
    if (not _site_url(url, book) or url != decision['reference']['url']
            or _text(values['home']) != _text(decision['home']) or _text(values['away']) != _text(decision['away'])
            or abs(kickoff - stamp(decision['source_start_at'])) > KICKOFF_TOLERANCE
            or _text(values['market_label']) != _text(profile['full_game_market_label'])):
        raise ValueError('sportsbook_contract_unverified')
    sides = profile['sides']
    if set(sides) != ({'over', 'under'} if family == 'total' else {'home', 'away'}) or len(sides) != 2:
        raise ValueError('sportsbook_pair_unverified')
    prices = [
        dict(side=side, price_american=_price(values[f'{slot}_price']),
             line=_line(values[f'{slot}_line']) if family != 'moneyline' else None)
        for slot, side in zip(('first', 'second'), sides, strict=True)
    ]
    if len(image) > MAX_IMAGE_BYTES:
        raise ValueError('sportsbook_screenshot_capacity')
    return dict(status='observed', book=book, event_id=decision['reference']['event_id'],
                family=family, period='full_game', kickoff_at=kickoff.isoformat(), prices=prices,
                capture_revision=hashed(dict(url=url, values=values)), url=url,
                captured_at=captured_at.isoformat(), method=profile['method'],
                screenshot_sha256=sha256(image).hexdigest(), screenshot_content_type=_image_type(image))


def capture(decision, profile, *, api_key=None, asset_host=None, storage_state=None, now=None):
    if now is None:
        now = lambda: datetime.now(UTC)
    url = decision['reference']['url']
    if not _site_url(url, decision['reference']['book']):
        raise ValueError('sportsbook_event_url_unavailable')
    method, family = profile['method'], decision['market']['family']
    if method == 'firecrawl' and profile.get('public_event'):
        with httpx.Client(timeout=18, trust_env=False) as client:
            return _public_firecrawl(decision, client=client, now=now)
    if method == 'firecrawl' and api_key:
        with httpx.Client(timeout=10, trust_env=False) as client:
            values, image, captured = firecrawl(url, profile, family, api_key=api_key,
                                                 asset_host=asset_host, client=client, now=now)
    elif method == 'playwright' and storage_state:
        values, image, captured = playwright(url, profile, family, storage_state=storage_state, now=now)
    else:
        raise ValueError('sportsbook_capture_credentials_unavailable')
    return qualified_capture(decision, profile, values, image, url=url, captured_at=captured), image
