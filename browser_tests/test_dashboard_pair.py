"""Keep two exact Dashboard sides through separate drawers and rechecks."""

import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from browser_tests.test_pregame_current import offer


ASSETS = (
    Path(__file__).resolve().parents[1] / "app/dashboard/opportunity_static/current"
)


def test_compare_two_pinned_quotes_in_dashboard_evidence():
    from playwright.sync_api import expect, sync_playwright

    at = datetime(2026, 11, 29, 5, 10, tzinfo=timezone.utc)
    expires = (at + timedelta(seconds=20)).isoformat()
    kickoff = (at + timedelta(hours=1)).isoformat()
    game = "Minnesota at Chicago"

    def quote(side, label, price):
        return dict(
            offer(),
            id=side,
            bet_id=side,
            market_id="same-event|moneyline|full_game",
            pull_id=f"native:{side}-saved",
            revision=f"{side}-saved",
            game=game,
            venue="kalshi",
            selection_label=label,
            family="moneyline",
            side=side,
            native_source={"provider": "kalshi"},
            posted={"native_price_probability": price},
            book_status="fresh",
            eligible_until=expires,
            calculation={"status": "unavailable", "net_ev_percent": None},
            liquidity={"status": "full_size", "valid_until": expires},
        )

    chicago, minnesota = (
        quote("home", "Chicago", ".31"),
        quote("away", "Minnesota", ".71"),
    )
    shown = [chicago, minnesota]
    by_revision = {row["revision"]: row for row in shown}
    requests = []

    def key(row):
        return dict(
            offer_id=row["id"],
            **{name: row[name] for name in ("market_id", "pull_id", "revision")},
        )

    def comparison(leg, *, interrupted=False):
        result = dict(
            identity=key(leg),
            reason="native_book_gap" if interrupted else None,
            venue="kalshi",
            event_id="event",
            market_id=leg["id"],
            outcome_id="yes",
            received_at=at.isoformat(),
            kickoff=kickoff,
            valid_until=kickoff,
            saved_price=leg["posted"]["native_price_probability"],
            settlement={
                "available": True,
                "rule_id": "completed-nba-fixture",
                "overtime": "included",
                "equality": "not_possible",
            },
        )
        if not interrupted:
            result["fill"] = dict(
                status="supported",
                supported_payout_usd="20",
                available_native_quantity="20",
                modeled_native_quantity="10",
                quantity_unit="native_contracts",
                modeled_stake_usd="3.10" if leg is chicago else "7.10",
                cashflows={
                    "win": {"total_fee_usd": "0"},
                    "loss": {"total_fee_usd": "0"},
                },
            )
        return result

    def serve(route):
        url = urlparse(route.request.url)
        if url.path == "/":
            route.fulfill(path=ASSETS / "dashboard.html", content_type="text/html")
        elif url.path == "/api/research/dashboard":
            route.fulfill(
                json=dict(
                    rows=shown,
                    total=2,
                    offset=0,
                    read_at=at.isoformat(),
                    source_authority="official_venue_apis",
                )
            )
        elif url.path == "/api/research/market":
            row = by_revision[parse_qs(url.query)["revision"][0]]
            book = dict(
                market_id=row["id"],
                event_id="event",
                outcome_id="yes",
                valid_until=expires,
                received_at=at.isoformat(),
                levels=[
                    {
                        "price": row["posted"]["native_price_probability"],
                        "quantity": "20",
                    }
                ],
            )
            route.fulfill(
                json=dict(
                    native_offer=dict(book=book, row=row, game_link={}),
                    liquidity=row["liquidity"],
                    liquidity_evidence=book,
                    read_at=at.isoformat(),
                )
            )
        elif url.path == "/api/research/dashboard-liquidity":
            row = by_revision[route.request.post_data_json["revision"]]
            route.fulfill(
                json=dict(
                    read_at=at.isoformat(),
                    provider_requests=0,
                    result=dict(
                        liquidity=row["liquidity"],
                        liquidity_evidence=None,
                        preview_offer=row,
                    ),
                )
            )
        elif url.path == "/api/research/dashboard-pair":
            requests.append(route.request.post_data_json)
            interrupted = len(requests) == 2
            result = dict(
                status="unavailable" if interrupted else "modeled",
                at=at.isoformat(),
                fee_mode={"enabled": False},
                requested_gross_payout_per_leg_usd="10",
                saved_overlap={"start": at.isoformat(), "end": kickoff},
                legs=[
                    comparison(chicago),
                    comparison(minnesota, interrupted=interrupted),
                ],
            )
            if interrupted:
                result["reason"] = "one_or_both_legs_unavailable"
            else:
                result.update(
                    minimum_modeled_payout_usd="10",
                    combined_funding_usd="10.20",
                    minimum_modeled_profit_usd="-.20",
                )
            route.fulfill(
                json=dict(result=result, provider_requests=0, orders_submitted=0)
            )
        elif (asset := ASSETS / Path(url.path).name).is_file():
            route.fulfill(path=asset)
        else:
            route.fulfill(status=404)

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 390, "height": 844})
        page.set_default_timeout(6000)
        page.clock.install(time=at)
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.route("**/*", serve)
        page.goto("http://predict.fixture/?board_view=all")
        dialog = page.get_by_role("dialog")
        rows = page.locator("#dashboard-rows > tr")
        try:
            expect(rows).to_have_count(2)
        except AssertionError:
            raise AssertionError(
                (errors, page.locator("#dashboard-status").inner_text())
            ) from None

        def select(team):
            rows.get_by_role(
                "button", name=re.compile(rf"^{team} · .*View details$")
            ).click()
            dialog.locator("#dashboard-inspector-details > summary").click()
            comparison = dialog.get_by_text("Compare opposing legs", exact=True)
            comparison.click()
            section = comparison.locator("..")
            try:
                section.get_by_role(
                    "button", name="Keep this quote", exact=True
                ).click()
            except AssertionError:
                raise AssertionError((errors, dialog.inner_text())) from None
            return section

        first = select("Chicago")
        expect(first.get_by_role("button", name="Check both legs")).to_have_count(0)
        dialog.get_by_role("button", name="Close", exact=True).click()
        second = select("Minnesota")
        expect(
            second.get_by_text("Chicago · Minnesota at Chicago · Kalshi", exact=False)
        ).to_be_visible()
        second.get_by_role("button", name="Check both legs").click()
        expect(
            second.get_by_text("Lowest modeled net receipt", exact=True)
        ).to_be_visible()
        expect(second.get_by_text("Total cash committed", exact=True)).to_be_visible()
        expect(second.get_by_text("$10.20", exact=True)).to_be_visible()
        expect(second.get_by_text("Highest modeled loss", exact=True)).to_be_visible()
        expect(second.get_by_text("$0.20", exact=True)).to_be_visible()
        expect(second.get_by_text("Fees excluded.", exact=False)).to_be_visible()
        page.clock.fast_forward(21_000)
        expect(
            second.get_by_text("Lowest modeled net receipt", exact=True)
        ).to_be_visible()
        expect(
            second.get_by_text("The saved books no longer overlap.", exact=True)
        ).to_have_count(0)
        second.get_by_role("button", name="Check both legs").click()
        away = second.get_by_role(
            "heading", name="Minnesota · Minnesota at Chicago · Kalshi", exact=True
        ).locator("..")
        expect(
            away.get_by_text(
                "Current size unavailable during a venue feed interruption.", exact=True
            )
        ).to_be_visible()
        expect(
            second.get_by_text("Lowest modeled net receipt", exact=True)
        ).to_be_hidden()
        second.get_by_text("Earlier completed-game comparison", exact=True).click()
        expect(
            second.get_by_text("Lowest modeled net receipt", exact=True)
        ).to_be_visible()
        assert (
            requests
            == [dict(legs=[key(chicago), key(minnesota)], payout_target="10")] * 2
        )
