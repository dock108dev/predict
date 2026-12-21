"""Use game results, trades, and coverage across the installed pages."""

import os
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

from playwright.sync_api import expect, sync_playwright

from app.dashboard.workspace_app import ASSETS, WORKSPACE_ASSETS
from app.dashboard.workspace_routes import PAGES


def test_upcoming_game_retry_leaves_the_error_visible_until_prices_recover():
    from datetime import datetime, timedelta, timezone

    now = datetime.now(timezone.utc)
    reads = 0

    def serve(route):
        nonlocal reads
        path = urlsplit(route.request.url).path
        if path.startswith("/view/current/") and Path(path).name in WORKSPACE_ASSETS:
            route.fulfill(path=ASSETS / Path(path).name)
        elif path == "/games":
            route.fulfill(path=ASSETS / PAGES[path])
        elif path == "/api/research/data-upcoming":
            reads += 1
            if reads == 1:
                route.fulfill(
                    status=503,
                    json={"error": "Stored data reads are busy. Retry shortly."},
                )
            else:
                delayed = reads in (2, 4)
                rows = (
                    []
                    if reads == 4
                    else [
                        dict(
                            id="fixture",
                            title="Away at Home",
                            sport="NBA",
                            starts_at=(now + timedelta(hours=1)).isoformat(),
                            markets=dict(
                                spread=dict(
                                    main=[
                                        dict(
                                            book="novig",
                                            side="away",
                                            line="2.5",
                                            american=110,
                                            reference=True,
                                        ),
                                        dict(
                                            book="fanduel",
                                            side="home",
                                            line="-2.5",
                                            american=-110,
                                            reference=True,
                                        ),
                                    ]
                                )
                            ),
                        ),
                    ]
                )
                route.fulfill(
                    json=dict(
                        rows=rows,
                        total=len(rows),
                        read_at=now.isoformat(),
                        offset=0,
                        page_size=25,
                        next_offset=None,
                        price_sources_delayed=["trading"] if delayed else [],
                        total_is_partial=delayed,
                    )
                )
        else:
            route.fulfill(json={})

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page()
        page.add_init_script("""
          window.EventSource = class {
            constructor() { window.gameStream = this; }
            close() {}
          };
        """)
        page.clock.install()
        page.route("**/*", serve)
        page.goto("http://predict.test/games?hours=24&odds_min=-110")
        status = page.locator("#data-upcoming-status")
        expect(page.get_by_label("Game time")).to_have_value("")
        expect(status).to_have_text("Stored data reads are busy. Retry shortly.")
        page.evaluate("gameStream.onmessage()")
        page.clock.fast_forward(1000)
        expect(status).to_have_text("Stored data reads are busy. Retry shortly.")
        assert reads == 1
        page.clock.fast_forward(5000)
        expect(status).to_have_text(
            "Trading prices delayed. 1 game from available prices"
        )
        expect(page.get_by_role("link", name="Away at Home")).to_be_visible()
        expect(
            page.get_by_text("Novig · SportsGameOdds quote", exact=True)
        ).to_be_visible()
        expect(
            page.get_by_text("FanDuel · Sportsbook reference", exact=True)
        ).to_be_visible()
        expect(page.locator("[data-upcoming-id]")).to_contain_text("-110")
        assert reads == 2
        page.get_by_role("button", name="Reload prices").click()
        expect(status).to_have_text("1 game")
        page.get_by_role("button", name="Reload prices").click()
        expect(status).to_have_text(
            "Trading prices delayed. Showing the last complete set of matches."
        )
        expect(page.locator("[data-upcoming-id]")).to_contain_text("-110")
        assert reads == 4
        browser.close()


def test_market_price_provenance_and_retired_watchlist_across_widths():
    from datetime import datetime, timedelta, timezone

    from browser_tests.test_pregame_current import offer

    now = datetime.now(timezone.utc)
    starts = (now + timedelta(hours=2)).isoformat()
    witnessed = now.isoformat()
    latest = "b" * 64
    depth = dict(
        fee_mode=dict(enabled=True),
        full_size_supported=True,
        size_status="full_size",
        status="full_size",
        intended_stake_usd="25",
        modeled_stake_usd="25",
        modeled_fee_usd="1.80",
        modeled_win_profit_usd="73.20",
        available_purchase_usd="96.25",
        modeled_net_ev="0.1735103734",
        valid_until=starts,
        reference_valid_until=starts,
    )
    row = dict(
        offer(),
        id="a" * 64,
        revision=latest,
        pull_id="native:" + latest,
        market_id="fixture|spread|full_game",
        game="Milwaukee Bucks at Orlando Magic",
        league="NBA",
        venue="novig",
        native_source={"provider": "novig"},
        kickoff=starts,
        eligible_until=starts,
        book_status="fresh",
        reference_book="fanduel",
        posted=dict(native_price_probability="0.25"),
        times=dict(received_at=witnessed),
        display=dict(posted_odds="+300", fair_odds="+235", net_ev="+17.35%"),
        liquidity=depth,
        dashboard_depth=depth,
        calculation=dict(status="positive", net_ev_percent="17.35103734"),
    )
    prices = [
        dict(venue=book, side=side, price_american=value, source_at=witnessed)
        for book, pair in [
            ("fanduel", ("+225", "-260")),
            ("draftkings", ("+200", "-250")),
        ]
        for side, value in zip(("home", "away"), pair, strict=True)
    ]
    reference = dict(
        book="fanduel",
        fair_odds="+235",
        probability="72/241",
        selected_outcome="home",
        candidate_probabilities={"fanduel": "72/241", "draftkings": "7/22"},
        prices=prices[:2],
        required_input_prices=prices,
        selection_policy="lowest-no-vig-two-trusted-books-2",
    )
    game = dict(
        id="fixture-game",
        title=row["game"],
        sport="NBA",
        starts_at=starts,
        markets=dict(
            moneyline=dict(main=[]),
            spread=dict(
                main=[
                    dict(
                        book="novig",
                        side="home",
                        label="Orlando Magic",
                        line="-1.5",
                        american=300,
                        fair_odds="+235",
                        ev=".1735",
                    )
                ]
            ),
            total=dict(main=[]),
        ),
    )
    reads = []

    def serve(route):
        url = urlsplit(route.request.url)
        reads.append(url.path)
        if url.path in PAGES:
            route.fulfill(path=ASSETS / PAGES[url.path], content_type="text/html")
        elif (
            url.path.startswith("/view/current/")
            and Path(url.path).name in WORKSPACE_ASSETS
        ):
            route.fulfill(path=ASSETS / Path(url.path).name)
        elif url.path == "/api/research/dashboard":
            route.fulfill(json=dict(rows=[row], total=1, read_at=witnessed, offset=0))
        elif url.path == "/api/research/market-export":
            route.fulfill(
                json=dict(
                    native_offer=dict(row=row, reference=reference, book={}),
                    provider_requests=0,
                )
            )
        elif url.path == "/api/research/dashboard-liquidity":
            route.fulfill(
                json=dict(
                    result=dict(liquidity=dict(reason="native_book_unverified")),
                    provider_requests=0,
                )
            )
        elif url.path == "/api/research/native-market-history":
            route.fulfill(
                json=dict(
                    points=[
                        dict(
                            observed_at=witnessed,
                            clock_basis="receipt",
                            price_probability="0.25",
                            posted_odds="+300",
                            revision=latest,
                        )
                    ],
                    bounded=False,
                )
            )
        elif url.path == "/api/research/data-upcoming":
            detail = "event" in parse_qs(url.query)
            listed_game = game
            if detail:
                listed_game = dict(
                    game,
                    members=[
                        dict(
                            id=game["id"],
                            event_id=game["id"],
                            provider="sportsgameodds",
                            start=starts,
                        )
                    ],
                )
            route.fulfill(
                json=dict(
                    rows=[listed_game],
                    total=1 if detail else 26,
                    read_at=witnessed,
                    offset=0,
                    page_size=25,
                    next_offset=None if detail else 25,
                )
            )
        elif url.path == "/api/research/game-research":
            assert parse_qs(url.query) == dict(
                event_id=["fixture-game"], kickoff=[starts]
            )
            route.fulfill(
                json=dict(
                    decisions=[
                        dict(
                            campaign_id="f" * 64,
                            campaign="Pregame paper study",
                            state="trade",
                            tickets=[
                                dict(
                                    id="ticket-example",
                                    side="home",
                                    label="Orlando Magic",
                                    line="-1.5",
                                    family="spread",
                                    venue="novig",
                                    posted_odds="+300",
                                )
                            ],
                        ),
                        dict(
                            campaign_id="e" * 64,
                            campaign="Observed screen",
                            state="pass",
                            evaluation="verified_pass",
                            tickets=[],
                        ),
                        dict(
                            campaign_id="b" * 64,
                            campaign="Missed screen",
                            state="pass",
                            evaluation="unevaluated",
                            tickets=[],
                        ),
                    ]
                )
            )
        else:
            route.fulfill(status=404)

    with sync_playwright() as runtime:
        browser = runtime.chromium.launch(
            executable_path=os.getenv("PREDICT_CI_CHROMIUM")
        )
        for width in (320, 768, 1360):
            page = browser.new_page(
                viewport={"width": width, "height": 900}, has_touch=width == 320
            )
            page.route("**/*", serve)
            page.goto("http://predict.fixture/")
            page.evaluate(
                """localStorage.setItem('predict-watchlist-v1', '[{"identity":"retained-entry"}]')"""
            )
            quote = page.locator("#dashboard-rows tr")
            for field, value in [
                ("posted", "+300"),
                ("effective", "+293"),
                ("fair", "FanDuel"),
                ("ev", "+17.35%"),
            ]:
                expect(quote.locator(".market-" + field)).to_contain_text(value)
            expect(quote.locator(".market-age")).to_be_hidden()
            assert page.evaluate("document.documentElement.scrollWidth === innerWidth")
            if width == 320:
                page.evaluate("document.documentElement.style.fontSize = '32px'")
                assert page.evaluate(
                    'document.querySelector("main").scrollWidth <= innerWidth'
                )
                assert page.evaluate(
                    "document.documentElement.scrollWidth === innerWidth"
                )
                page.evaluate("document.documentElement.style.fontSize = ''")
            opener = quote.get_by_role("button", name="View details", exact=False)
            opener.press("Enter")
            detail = page.get_by_role("dialog")
            detail.get_by_text("Sportsbook references (2)", exact=True).click()
            option = detail.get_by_role("row").filter(has_text="DraftKings")
            expect(option).to_contain_text("+200")
            expect(option).to_contain_text("-250")
            detail.get_by_text("Price history", exact=True).click()
            expect(detail.get_by_role("img")).to_have_attribute(
                "aria-label", "1 recorded venue price at 25%."
            )
            expect(
                detail.get_by_role("button", name="Save market", exact=True)
            ).to_have_count(0)
            detail.locator("#dashboard-inspector-details > summary").click()
            expect(
                detail.get_by_role("button", name="Follow offer", exact=True)
            ).to_be_visible()
            assert page.evaluate("document.documentElement.scrollWidth === innerWidth")
            detail.get_by_role("button", name="Close").click()
            expect(opener).to_be_focused()
            expect(
                page.get_by_role("link", name="Watchlist", exact=True)
            ).to_have_count(0)
            page.get_by_role("navigation", name="Main").get_by_role(
                "link", name="Games", exact=True
            ).click()
            expect(page.get_by_role("navigation", name="Game sections")).to_have_count(
                0
            )
            if width == 320:
                expect(page.locator(".data-positive-ev")).to_have_text("EV +17.35%")
                expect(page.get_by_role("button", name="Next games")).to_be_visible()
                page.evaluate("document.documentElement.style.fontSize = '32px'")
                assert page.evaluate(
                    "document.documentElement.scrollWidth === innerWidth"
                )
                page.evaluate("document.documentElement.style.fontSize = ''")
            page.get_by_role("link", name=row["game"]).click()
            expect(
                page.get_by_text("Some market details are unavailable.", exact=False)
            ).to_be_visible()
            page.get_by_text("Experiment participation", exact=True).click()
            expect(
                page.get_by_text("Paper trade recorded", exact=False)
            ).to_be_visible()
            expect(
                page.get_by_role("listitem").filter(has_text="Observed screen")
            ).to_contain_text("Verified pass")
            expect(
                page.get_by_role("listitem").filter(has_text="Missed screen")
            ).to_contain_text("Evaluation incomplete")
            expect(
                page.get_by_role("link", name="Orlando Magic -1.5 · Novig · +300")
            ).to_have_attribute(
                "href",
                "/experiments?campaign="
                + "f" * 64
                + "&view=ledger&trade=ticket-example",
            )
            expect(
                page.get_by_role("button", name="Save game", exact=True)
            ).to_have_count(0)
            expect(
                page.get_by_role("link", name="Saved prices for this game", exact=True)
            ).to_be_visible()
            assert (
                page.evaluate("localStorage.getItem('predict-watchlist-v1')")
                == '[{"identity":"retained-entry"}]'
            )
            page.close()
        browser.close()


def test_reference_block_stays_separate_from_native_books_and_retains_last_status():
    from datetime import datetime, timedelta, timezone

    now = datetime.now(timezone.utc)
    receipt = now - timedelta(minutes=5)
    reset = now + timedelta(minutes=25)
    reference = dict(
        state="blocked",
        reason_code="sgo_provider_interval_limit",
        interval="per-hour",
        metric="objects",
        interval_used=2000,
        interval_limit=2000,
        last_valid_receipt_at=receipt.isoformat(),
        observed_at=now.isoformat(),
        provider_reset_at=reset.isoformat(),
    )
    collection_responses = iter(
        [
            (200, reference),
            (200, reference),
            (503, None),
            (
                200,
                dict(
                    reference,
                    state="ready",
                    reason_code=None,
                    observed_at=receipt.isoformat(),
                ),
            ),
            (200, dict(reference, state="ready", reason_code=None)),
            (200, dict(reference, retry_at=reset.isoformat())),
            (
                200,
                dict(
                    reference, state="stale", reason_code="research_retention_capacity"
                ),
            ),
        ]
    )

    def serve(route):
        url = urlsplit(route.request.url)
        path = url.path
        if path == "/admin" and parse_qs(url.query).get("section") == [
            "market-coverage"
        ]:
            route.fulfill(path=ASSETS / "dashboard.html", content_type="text/html")
        elif path in PAGES:
            route.fulfill(path=ASSETS / PAGES[path], content_type="text/html")
        elif path == "/api/workspace/collection":
            status, reported = next(collection_responses)
            route.fulfill(
                status=status,
                json=dict(
                    state="Collecting",
                    last_pull_at=receipt.isoformat(),
                    sportsbook_reference=reported,
                ),
            )
        elif path == "/api/research/dashboard":
            route.fulfill(
                json=dict(
                    rows=[],
                    total=0,
                    offset=0,
                    read_at=now.isoformat(),
                    venue_books=[
                        dict(
                            venue="novig",
                            access={},
                            expiries=[dict(at=reset.isoformat(), count=1)],
                        )
                    ],
                )
            )
        elif path == "/api/research/workspace/paper-trades":
            route.fulfill(
                json=dict(campaign=None, campaigns=[], rows=[], has_next=False)
            )
        elif path.startswith("/view/current/") and Path(path).name in WORKSPACE_ASSETS:
            route.fulfill(path=ASSETS / Path(path).name)
        else:
            route.fulfill(status=404)

    with sync_playwright() as runtime:
        browser = runtime.chromium.launch(
            executable_path=os.getenv("PREDICT_CI_CHROMIUM")
        )
        page = browser.new_page(viewport={"width": 390, "height": 850})
        page.route("**/*", serve)
        page.goto("http://predict.fixture/")
        reference_issue = page.locator("#dashboard-reference-issue")
        expect(reference_issue).to_have_text("Sportsbook updates blocked")
        expect(page.get_by_role("region", name="Venue markets")).to_have_count(0)
        reference_issue.click()
        expect(
            page.get_by_role("heading", name="Market coverage", exact=True)
        ).to_be_visible()
        expect(page.get_by_role("table", name="Market coverage")).to_have_count(0)
        native_books = page.get_by_role("region", name="Venue markets")
        expect(native_books).to_contain_text("1 market with a stored price")
        banner = page.locator("[data-reference-collection]")
        expect(banner).to_contain_text("Sportsbook references blocked (SportsGameOdds)")
        expect(banner).to_contain_text(
            "Provider per-hour object limit blocks collection (2,000 of 2,000 used)"
        )
        expect(banner).to_contain_text("Last valid provider response")
        expect(banner).to_contain_text("Retry time unknown")
        collection = page.locator(".workspace-collection summary")
        collection.click()
        expect(banner).to_contain_text("Status refresh unavailable")
        expect(reference_issue).to_be_visible()
        expect(banner).to_contain_text("Retry time unknown")
        collection.click()
        collection.click()
        expect(banner).to_contain_text("Awaiting refreshed reference status")
        collection.click()
        collection.click()
        expect(banner).to_contain_text("Sportsbook references ready (SportsGameOdds)")
        expect(reference_issue).to_be_hidden()
        expect(native_books).to_contain_text("1 market with a stored price")

        page.get_by_role("link", name="Experiments", exact=True).click()
        expect(banner).to_have_count(0)
        details = page.locator(".workspace-collection")
        message = "Provider per-hour object limit blocks collection"
        expect(details).to_contain_text(message)
        expect(details.get_by_text(message, exact=False)).to_be_hidden()
        collection.click()
        expect(details).to_contain_text("Sportsbook references stale (SportsGameOdds)")
        expect(details).to_contain_text(
            "The latest scheduled pull could not reserve space for sportsbook receipts."
        )
        for width in (320, 393):
            page.set_viewport_size({"width": width, "height": 850})
            nav = page.get_by_role("navigation", name="Main")
            nav_bounds = nav.bounding_box()
            collection_bounds = collection.bounding_box()
            popover_bounds = page.locator(".workspace-collection > div").bounding_box()
            assert collection_bounds["y"] <= nav_bounds["y"]
            assert nav_bounds["x"] < collection_bounds["x"]
            for name, href in (("Admin", "/admin"),):
                item = nav.get_by_role("link", name=name, exact=True)
                expect(item).to_be_in_viewport()
                expect(item).to_have_attribute("href", href)
            assert 0 <= popover_bounds["x"]
            assert popover_bounds["x"] + popover_bounds["width"] <= width
            assert page.evaluate("document.documentElement.scrollWidth") == width
        browser.close()


def test_games_independent_deadlines_and_missed_ready_notice():
    from datetime import datetime, timedelta, timezone

    at = datetime.now(timezone.utc).replace(microsecond=0)

    def clock(seconds):
        return (at + timedelta(seconds=seconds)).isoformat()

    quote = dict(
        book="novig",
        side="away",
        label="Army",
        line="16.5",
        american=178,
        posted_probability="9/25",
        observed_quantity="20500",
        observed_purchase_usd="73.80",
        offer_id="a" * 64,
        market_id="market",
        pull_id="pull",
        revision="b" * 64,
        fair_odds="+150",
        ev="1/10",
        reference_checked_at=clock(0),
        quote_authority=dict(
            environment="production",
            eligible=True,
            book_valid_until=clock(4),
            reference_valid_until=clock(2),
        ),
    )

    def frame(seconds, *main):
        return dict(
            rows=[
                dict(
                    id="fixture",
                    title="Army at Rutgers",
                    sport="NCAAB",
                    starts_at=clock(3600),
                    markets=dict(spread=dict(main=main, alternates=[], references=[])),
                )
            ],
            read_at=clock(seconds),
            total=1,
            offset=0,
            page_size=25,
            next_offset=None,
            operation_id=f"{seconds:032x}",
        )

    def serve(route):
        path = urlsplit(route.request.url).path
        if path.startswith("/view/current/") and Path(path).name in WORKSPACE_ASSETS:
            route.fulfill(path=ASSETS / Path(path).name)
        elif path == "/games":
            route.fulfill(path=ASSETS / PAGES[path])
        elif path == "/api/research/data-upcoming":
            if packet is None:
                route.fulfill(status=304)
            else:
                route.fulfill(json=packet)
        else:
            route.fulfill(json={})

    with sync_playwright() as runtime:
        browser = runtime.chromium.launch()
        for width in (390, 1360):
            packet = frame(0, quote)
            page = browser.new_page(viewport={"width": width, "height": 844})
            page.add_init_script("window.EventSource = class {close(){}};")
            page.clock.install(time=at)
            page.route("**/*", serve)
            page.goto("http://predict.test/games?upcoming_game=fixture")
            line = page.locator(".data-main-line")
            expect(line).to_contain_text("20,500 contracts at 36¢")
            expect(line).to_contain_text("Fair +150")
            page.clock.fast_forward(2100)
            expect(line).to_contain_text("Saved fair")
            expect(line).not_to_contain_text("Saved depth")
            packet = None
            reload = page.get_by_role("button", name="Reload prices")
            with page.expect_response(lambda r: r.status == 304):
                reload.click()
            page.clock.fast_forward(2100)
            expect(line).to_contain_text("Saved depth · 20,500 contracts at 36¢")
            expect(line).to_contain_text("Saved price")
            moved = dict(
                quote,
                revision="c" * 64,
                posted_probability=".35",
                american=186,
                observed_quantity="16000",
                observed_purchase_usd="56",
                fair_odds=None,
                ev=None,
                quote_authority=dict(
                    environment="production",
                    eligible=False,
                    reason="reference_unavailable",
                    book_valid_until=clock(14),
                ),
            )
            packet = frame(8, moved)
            page.clock.fast_forward(4000)
            expect(line).to_contain_text("16,000 contracts at 35¢")
            expect(line).to_contain_text("EV unavailable")
            expect(line).not_to_contain_text("Saved")
            assert page.evaluate("document.documentElement.scrollWidth === innerWidth")
            packet = frame(1, quote)
            with page.expect_response("**/api/research/data-upcoming?*"):
                reload.click()
            expect(line).to_have_attribute("data-offer-revision", moved["revision"])
            packet = frame(10)
            reload.click()
            expect(line).to_have_count(0)
            page.close()
        browser.close()
