"""Navigation and inspection helpers for the Dashboard browser journeys."""

from urllib.parse import parse_qs, urlencode, urlparse

INSPECTOR_DETAILS = "#dashboard-inspector-details > summary"


def market_coverage_url(url):
    parsed = urlparse(url)
    filters = parse_qs(parsed.query)
    filters.pop("board_offset", None)
    return parsed._replace(
        path="/admin",
        query=urlencode(dict(filters, section=["market-coverage"]), doseq=True),
        fragment="",
    ).geturl()
