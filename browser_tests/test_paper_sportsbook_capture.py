"""Capture the rendered quote and its image through the read-only Playwright path."""

from html import escape
from urllib.parse import quote

from app.research import paper_sportsbook_capture as sportsbook
from app.storage.store import stamp


def test_authorized_preview_captures_the_two_sides_and_screenshot():
    at = stamp("2026-11-27T23:50:00Z")
    values = dict(
        home="Nevada",
        away="Sam Houston",
        kickoff_at="2026-11-28T00:00:00Z",
        market_label="Game Spread",
        first_line="+14.5",
        second_line="-14.5",
        first_price="-110",
        second_price="-120",
    )
    markup = (
        "<article>"
        + "".join(
            f'<p data-audit="{name}">{escape(value)}</p>'
            for name, value in values.items()
        )
        + "</article>"
    )
    url = "data:text/html," + quote(markup)
    profile = dict(
        method="playwright",
        screenshot_selector="article",
        selectors={name: dict(selector=f"[data-audit={name}]") for name in values},
    )
    observed, image, captured_at = sportsbook.playwright(
        url,
        profile,
        "spread",
        storage_state={"cookies": [], "origins": []},
        now=lambda: at,
    )
    assert observed == values
    assert sportsbook._image_type(image) == "image/jpeg"
    assert captured_at == at
