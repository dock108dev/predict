"""Bounded Data navigation, exact evidence and shared checkpoint inspection."""

from copy import deepcopy
import json
from pathlib import Path
from threading import Event
from urllib.parse import parse_qs, urlencode, urlparse

from playwright.sync_api import expect, sync_playwright

from browser_tests.test_pregame_current import ASSETS
from browser_tests.test_research_workspace import record, research_http_fixture


def test_native_data_keeps_exact_odds_when_saved_sizing_and_ev_are_unavailable():
    # Fields from the retained HCU at Louisiana Under 133.5 export.
    row = dict(
        game="HCU at UL",
        league="NCAAB",
        side="under",
        selection_label="Under",
        line="267/2",
        family="total",
        venue="novig",
        kickoff="2026-12-03T01:00:00Z",
        posted=dict(native_price_probability="0.52"),
        display=dict(posted_odds="-108", fair_odds="-145", net_ev=None),
        calculation=dict(status="unavailable", net_ev_percent=None),
        liquidity=dict(reason="truncated", full_size_supported=False),
    )
    reference = dict(
        book="caesars",
        selected_outcome="under",
        fair_odds="-145",
        probability="391/661",
        prices=[
            dict(venue="caesars", side="over", price_american="+130"),
            dict(venue="caesars", side="under", price_american="-170"),
        ],
    )
    exact = dict(
        market="canonical:pregame:fixture|total|full_game",
        pull="native:" + "b" * 64,
        offer="a" * 64,
        revision="b" * 64,
    )
    row.update(
        market_id=exact["market"],
        pull_id=exact["pull"],
        id=exact["offer"],
        revision=exact["revision"],
    )
    export_query = dict(
        market_id=[exact["market"]],
        pull_id=[exact["pull"]],
        offer_id=[exact["offer"]],
        revision=[exact["revision"]],
    )
    saved = dict(
        row=row,
        reference=reference,
        book={},
        calculated_at="2026-12-03T00:05:23.776541+00:00",
    )
    packet = dict(native_offer=saved, provider_requests=0, scheduled_calculations=0)

    def serve(route):
        location = urlparse(route.request.url)
        if location.path == "/data":
            route.fulfill(path=ASSETS / "data.html")
        elif location.path.startswith("/view/current/"):
            route.fulfill(path=ASSETS / Path(location.path).name)
        elif location.path == "/api/research/market-export":
            assert parse_qs(location.query) == export_query
            route.fulfill(
                json=packet,
                headers={"Content-Disposition": 'attachment; filename="exact.json"'},
            )
        else:
            route.fulfill(status=404)

    with research_http_fixture(serve) as base, sync_playwright() as runtime:
        browser = runtime.chromium.launch()
        page = browser.new_page(
            viewport={"width": 390, "height": 660}, accept_downloads=True
        )
        page.goto(base + "/data?" + urlencode(exact))
        detail = page.locator("#game-content")
        expect(detail.get_by_role("heading", name="Under 133.5")).to_be_visible()
        detail.get_by_text("Source records", exact=True).click()
        strip = detail.locator(".data-odds-strip")
        expect(strip).to_contain_text("-170")
        expect(strip).to_contain_text("Caesars")
        expect(strip).to_contain_text("-145")
        expect(detail.locator(".market-inspector-summary")).to_contain_text(
            "Insufficient proven depth"
        )
        assert detail.locator('dt:has-text("Saved EV") + dd').inner_text() == "—"
        with page.expect_download() as downloaded:
            detail.get_by_role("link", name="Export this exact observation").click()
        assert json.loads(Path(downloaded.value.path()).read_bytes()) == packet

        saved["reference"] = None
        page.reload()
        detail.get_by_text("Source records", exact=True).click()
        expect(strip.locator("dt")).to_have_text(["Venue odds"])
        expect(strip).to_contain_text("-108")
        expect(detail).not_to_contain_text("-170")
        expect(
            detail.get_by_text(
                "No verified sportsbook comparison was captured", exact=False
            )
        ).to_be_visible()
        browser.close()


def test_missing_score_scope_and_settings_diagnostics_on_mobile():
    tracked_game = "a" * 64
    score_reads = []
    diagnostic_reads = []

    def serve(route):
        url = urlparse(route.request.url)
        if url.path in ("/api/admin/storage", "/api/workspace/mens-d1/status"):
            diagnostic_reads.append(url.path)
        if url.path in ("/data", "/games", "/settings", "/admin"):
            asset = {"/games": "data.html", "/admin": "settings.html"}.get(
                url.path, url.path[1:] + ".html"
            )
            route.fulfill(path=ASSETS / asset)
        elif url.path.startswith("/view/current/"):
            route.fulfill(path=ASSETS / Path(url.path).name)
        elif url.path == "/api/research/data/results":
            query = parse_qs(url.query)
            score_reads.append(query)
            rows = (
                []
                if query.get("tracked_game")
                else [
                    dict(
                        id="fixture-result",
                        title="Away at Home",
                        league="NCAAB",
                        event={},
                        outcome=dict(
                            data=dict(home_score=79, away_score=68, final=True)
                        ),
                    )
                ]
            )
            route.fulfill(json=dict(rows=rows, offset=0))
        elif url.path == "/api/admin/status":
            route.fulfill(
                json=dict(
                    dispatch_enabled=True,
                    config=dict(aggregate_provider="sportsgameodds"),
                    data_runtime=dict(healthy=True, paused_sources=["kalshi"]),
                    sources=[
                        dict(provider="kalshi"),
                        dict(
                            provider="sportsgameodds",
                            worker_behavior="accounting_hold",
                            next_action="Inspect the pending accounting hold.",
                        ),
                    ],
                    quota=dict(reserved=2, held_uncertain_credits=2),
                )
            )
        elif url.path == "/api/admin/activity-mode":
            route.fulfill(json=dict(settings=dict(monitor_interval_seconds=1800)))
        elif url.path == "/api/workspace/status":
            route.fulfill(
                json=dict(
                    storage={},
                    fee_mode=dict(enabled=False),
                    reference_scope=dict(books=[]),
                    readiness=dict(
                        blockers=[dict(message="Capture storage is full.")],
                        state="blocked",
                        retention=dict(
                            tracked_games=512, active_games=47, max_active_games=512
                        ),
                    ),
                )
            )
        elif url.path == "/api/workspace/mens-d1/status":
            route.fulfill(
                json=dict(
                    source="college_basketball_data",
                    state="paused",
                    reason="account_hold",
                    credits=dict(held=1),
                    storage={},
                    jobs=[],
                    overdue_jobs=1,
                )
            )
        elif url.path == "/api/workspace/collection":
            route.fulfill(
                json=dict(state="Collecting", problem="Waiting on a credit hold")
            )
        else:
            route.fulfill(status=404)

    with research_http_fixture(serve) as base, sync_playwright() as runtime:
        browser = runtime.chromium.launch()
        page = browser.new_page(
            viewport=dict(width=390, height=844), is_mobile=True, has_touch=True
        )
        page.goto(base + "/data?evidence=populations&tracked_game=" + tracked_game)
        expect(page.get_by_role("link", name="Game scores")).to_have_count(0)
        expect(page.locator("#data-sporting-results")).to_contain_text(
            "No retained odds-provider score for this game."
        )
        page.locator("#data-result-filters select[name=sport]").select_option("NCAAB")
        page.get_by_role("button", name="Apply filters").click()
        expect(page.locator("#data-sporting-results")).to_contain_text(
            "No retained odds-provider score for this game."
        )
        assert score_reads[-1] == dict(tracked_game=[tracked_game], sport=["NCAAB"])
        page.goto(base + "/data?evidence=populations")
        result = page.get_by_role("row").filter(has_text="Away at Home")
        result.get_by_text("68–79", exact=False).click()
        expect(result.get_by_text("Source record", exact=True)).to_be_visible()
        expect(result.locator("pre")).to_be_hidden()

        page.goto(base + "/admin?section=operations")
        expect(page.get_by_role("button", name="Stop collection")).to_be_enabled()
        expect(page.locator("#retention-readiness")).to_have_text(
            "Capture storage is full."
        )
        assert not diagnostic_reads
        assert not page.locator("#diagnostics").evaluate("element => element.open")
        page.get_by_role("link", name="Inspect source feeds").click()
        expect(page.locator("#source-rows")).to_contain_text("Credit hold")
        expect(
            page.locator("#source-rows tr").filter(has_text="Kalshi")
        ).to_contain_text("Paused")
        page.get_by_text("API usage and holds", exact=True).click()
        expect(page.locator("#credits")).to_contain_text(
            "CollegeBasketballData API unconfirmed calls1"
        )
        expect(page.locator("#credits")).not_to_contain_text("The Odds API")
        assert diagnostic_reads == ["/api/workspace/mens-d1/status"]
        page.get_by_text("Storage and archive", exact=True).click()
        storage = page.locator("#storage-state")
        expect(
            storage.get_by_text("Retained tracked games", exact=True)
        ).to_be_visible()
        expect(storage.get_by_text("512", exact=True)).to_be_visible()
        expect(storage.get_by_text("47 of 512", exact=True)).to_be_visible()
        page.get_by_role("link", name="Inspect unresolved request evidence").click()
        expect(page.locator("#hold-evidence")).to_contain_text('"reserved_exposure": 2')
        page.goto(base + "/admin?section=operations#mens-d1-jobs")
        expect(
            page.get_by_role("link", name="Open Men’s D1 reconciliation")
        ).to_be_visible()
        expect(page.locator("#mens-d1-problem")).to_contain_text("1 past-due job")
        assert page.evaluate(
            "document.documentElement.scrollWidth === window.innerWidth"
        )
        page.goto(base + "/admin?section=calculations")
        expect(page.get_by_role("checkbox", name="Include fees")).not_to_be_checked()
        page.goto(base + "/admin?section=preferences")
        expect(page.get_by_role("checkbox", name="Include fees")).to_have_count(0)
        appearance = page.get_by_label("Appearance")
        expect(appearance).to_be_visible()
        appearance.select_option("dark")
        expect(page.locator("body")).to_have_css("color-scheme", "dark")
        dark_background = page.locator("body").evaluate(
            "body => getComputedStyle(body).backgroundColor"
        )
        page.get_by_role("link", name="Games", exact=True).click()
        expect(page.locator("body")).to_have_css("color-scheme", "dark")
        expect(page.locator("body")).to_have_css("background-color", dark_background)
        browser.close()


def test_data_game_exact_export_checkpoint_and_back():
    experiment = json.loads(
        Path("tests/fixtures/experiment-workspace.json").read_text()
    )
    game = dict(
        id="canonical:game",
        title="Away at Home",
        sport="NCAAB",
        start_at="2026-11-23T01:00:00Z",
        identity_status="canonical",
        records=2,
        books=["polymarket", "prophetx"],
        source_events=[dict(provider="sportsgameodds", event_id="source-event")],
        latest_received_at="2026-11-22T20:00:00Z",
        experiment=dict(id="game-captured", revision=experiment["detail"]["revision"]),
    )
    rows = [record("negative"), record("unavailable")]
    for row in rows:
        row.update(
            game_id=game["id"],
            sport="NCAAB",
            main_role="alternate"
            if row["calculation"]["status"] == "negative"
            else "main",
        )
    reference = record("positive")
    reference.update(
        id="sgo:reference",
        revision="captured-reference",
        game_id=game["id"],
        sport="NCAAB",
        main_role="main",
        original_bookmaker_id="fanduel",
        represented_venue="fanduel",
    )
    rows.append(reference)
    historical = record("positive")
    historical.update(
        id="sgo:historical-exchange",
        revision="captured-historical-exchange",
        game_id=game["id"],
        sport="NCAAB",
        main_role="main",
        original_bookmaker_id="matchbook",
        represented_venue="matchbook",
    )
    rows.append(historical)
    details = {
        row["id"]: dict(
            row,
            captured_at="2026-11-22T20:00:00Z",
            source_input=dict(price_american="+120"),
            original_response=dict(
                state="not_recorded", reason="Historical original absent"
            ),
            calculation_payload=None,
            fee_input=None,
            price_payload=None,
            reproduction="Exact stored source input",
            checkpoint_bet_id="case-pn",
        )
        for row in rows
    }
    requests, errors = [], []

    def serve(route):
        url = urlparse(route.request.url)
        query = {key: value[0] for key, value in parse_qs(url.query).items()}
        requests.append((route.request.method, url.path, query))
        if url.path == "/data":
            route.fulfill(path=ASSETS / (url.path[1:] + ".html"))
        elif url.path.startswith("/view/current/"):
            route.fulfill(path=ASSETS / Path(url.path).name)
        elif url.path == "/api/research/games":
            route.fulfill(
                json=dict(
                    token="frozen-read",
                    captured_at="2026-11-22T20:00:00Z",
                    rows=[game],
                    total=1,
                    offset=0,
                    next_offset=None,
                    counts=dict(canonical_games=1, source_local_games=0),
                )
            )
        elif url.path in ("/api/research/game", "/api/research/catalog"):
            selected = [rows[1]] if query.get("contract_id") == "old-contract" else rows
            route.fulfill(
                json=dict(
                    game=game,
                    token="frozen-read",
                    rows=selected,
                    total=len(selected),
                    offset=0,
                    next_offset=None,
                )
            )
        elif url.path == "/api/research/input":
            assert query["token"] == "frozen-read"
            value = details[query["id"]]
            assert query["revision"] == value["revision"]
            route.fulfill(json=value)
        elif url.path == "/api/research/experiment":
            value = (
                experiment["export"]
                if query.get("export")
                else experiment["detail"]
                if query.get("id")
                else experiment["listing"]
            )
            route.fulfill(json=deepcopy(value))
        elif url.path == "/api/research/read":
            route.fulfill(json=dict(released=True))
        else:
            route.fulfill(status=404)

    with research_http_fixture(serve) as base, sync_playwright() as runtime:
        browser = runtime.chromium.launch()
        page = browser.new_page(
            viewport=dict(width=960, height=700), accept_downloads=True
        )
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(
            base + "/data?view=history&sport=NCAAB&date=2026-11-22"
            "&provider=sportsgameodds&reference_scope=selected"
        )
        expect(page.locator("#catalog-status")).to_contain_text("1 game")
        expect(
            page.get_by_role("navigation", name="Main").get_by_role("link")
        ).to_have_text(["Markets", "Games", "Paper Trading", "Admin"])
        expect(page.get_by_role("navigation", name="Game sections")).to_have_count(0)
        expect(page.get_by_role("link", name="Men’s D1 reconciliation")).to_have_count(
            0
        )
        expect(page.get_by_role("link", name="Tables", exact=True)).to_have_count(0)
        expect(
            page.get_by_role("link", name="Create experiment from these filters")
        ).to_have_count(0)
        page.get_by_role("link", name="Open game", exact=True).click()
        expect(page.locator("#game-detail")).to_be_visible()
        expect(page.locator("#game-content")).to_contain_text("Role: alternate")
        expect(page.locator("#game-content")).to_contain_text("Role: main")
        expect(
            page.locator("#game-content").get_by_role("link", name="Odds pulls")
        ).to_have_attribute("href", "/data?evidence=pulls&event_id=source-event")
        expect(
            page.locator("#game-content").get_by_role("link", name="Captures")
        ).to_have_attribute(
            "href",
            "/data?evidence=checkpoints&id=game-captured&revision="
            + experiment["detail"]["revision"]
            + "&event_id=source-event",
        )
        page.locator('[data-record="' + rows[1]["id"] + '"] button').click()
        dialog = page.locator("#input-detail")
        expect(dialog).to_be_visible()
        expect(dialog).to_contain_text("fee_unknown")
        expect(dialog).to_contain_text("Original price+120")
        with page.expect_download() as download:
            dialog.get_by_role("link", name="Export this exact input & result").click()
        exported = json.loads(Path(download.value.path()).read_text())
        assert exported["revision"] == rows[1]["revision"]
        assert exported["calculation"]["net_ev_percent"] is None
        dialog.get_by_role("link", name="Compare this exact bet").click()
        comparison = page.locator("#experiment-detail")
        expect(comparison).to_be_visible()
        expect(comparison).to_contain_text("Exact bet IDcase-pn")
        expect(comparison).to_contain_text("Screening exact EV")
        page.go_back()
        expect(dialog).to_be_visible()
        expect(comparison).not_to_be_visible()
        assert "sport=NCAAB" in page.url and "date=2026-11-22" in page.url
        page.reload()
        expect(dialog).to_be_visible()
        expect(dialog).to_contain_text("fee_unknown")
        page.get_by_role("button", name="Close", exact=True).click()
        page.locator('[data-record="sgo:reference"] button').click()
        expect(dialog).to_contain_text("Reference only")
        expect(dialog).not_to_contain_text("5. Calculation result")
        expect(page.locator('[data-record="sgo:reference"]')).to_contain_text(
            "Reference only"
        )
        expect(page.locator('[data-record="sgo:reference"]')).not_to_contain_text(
            "Net EV:"
        )
        page.get_by_role("button", name="Close", exact=True).click()
        page.locator('[data-record="sgo:historical-exchange"] button').click()
        expect(dialog).to_contain_text("Trading market context")
        expect(dialog).not_to_contain_text("Reference only")
        expect(page.locator('[data-record="sgo:historical-exchange"]')).to_contain_text(
            "calculation unavailable"
        )
        page.goto(base + "/data?id=old-contract")
        expect(dialog).to_be_visible()
        assert "bet=sgo%3Aunavailable" in page.url
        page.get_by_role("button", name="Close", exact=True).click()
        page.goto(base + "/data?evidence=checkpoints&event_id=source-event")
        expect(page.locator("#experiment-status")).to_contain_text("4 retained cases")
        expect(page.locator("#catalog")).to_be_hidden()
        assert any(
            path == "/api/research/games"
            and query.get("reference_scope") == "selected"
            and query.get("provider") == "sportsgameodds"
            for _, path, query in requests
        )
        assert any(
            path == "/api/research/catalog"
            and query.get("reference_scope") == "all"
            and not query.get("provider")
            for _, path, query in requests
        )
        assert any(
            path == "/api/research/experiment"
            and query.get("event_id") == "source-event"
            for _, path, query in requests
        )
        assert not errors, errors
        assert all(
            method == "GET" or path == "/api/research/read"
            for method, path, _ in requests
        )
        assert all(
            "/api/research/" in path
            or "/view/" in path
            or path in ("/data", "/favicon.ico", "/api/workspace/collection")
            for _, path, _ in requests
        )
        browser.close()


def test_market_bookmark_refuses_a_replaced_exact_offer():
    captured_at = "2026-11-22T20:00:00Z"
    selected = dict(
        id="offer-one",
        revision="saved-revision",
        main_role="main",
        family="spread",
        side="home",
        outcome="Home",
        line="-2.5",
        venue="novig",
        price="2.71",
        price_units="percent",
        calculation=dict(status="positive", net_ev_percent="2"),
        reference=dict(
            book="fanduel",
            probability="200/403",
            selected_outcome="home",
            prices=[
                dict(venue="fanduel", side="away", price_american="-180"),
                dict(venue="fanduel", side="home", price_american="+150"),
            ],
        ),
    )
    market = dict(
        id="canonical:game|spread|full_game",
        pull_id="saved-pull",
        title="Away at Home",
        event_id="source-event",
        family="spread",
        sport="NCAAB",
        state="complete",
        start_at="2026-11-23T01:00:00Z",
        received_at=captured_at,
        headline=selected,
    )
    exact_reads, errors = [], []
    available_revision = selected["revision"]

    def serve(route):
        url = urlparse(route.request.url)
        query = {key: values[0] for key, values in parse_qs(url.query).items()}
        if url.path == "/data":
            route.fulfill(path=ASSETS / "data.html")
        elif url.path.startswith("/view/current/"):
            route.fulfill(path=ASSETS / Path(url.path).name)
        elif url.path == "/api/research/markets":
            assert (
                query["sport"] == "NCAAB" and query["calculation_status"] == "positive"
            )
            latest = dict(
                selected,
                revision=available_revision,
                reference=dict(book="fanduel", probability="200/403"),
                reference_price_american="+150",
            )
            route.fulfill(
                json=dict(
                    rows=[dict(market, headline=latest)],
                    total=1,
                    offset=0,
                    token="stored-state",
                    captured_at=captured_at,
                )
            )
        elif url.path == "/api/research/market":
            exact_reads.append(
                {
                    key: query[key]
                    for key in ("market_id", "pull_id", "offer_id", "revision")
                }
            )
            if query["revision"] != available_revision:
                route.fulfill(
                    status=422,
                    json=dict(
                        error="Exact offer revision differs from captured evidence."
                    ),
                )
            else:
                route.fulfill(
                    json=dict(row=market, selected_offer=selected, offers=[selected])
                )
        elif url.path == "/api/research/read":
            route.fulfill(json=dict(released=True))
        else:
            route.fulfill(status=404)

    with research_http_fixture(serve) as base, sync_playwright() as runtime:
        browser = runtime.chromium.launch()
        page = browser.new_page()
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(base + "/data?sport=NCAAB&calculation_status=positive")
        expect(page.locator("#catalog-status")).to_contain_text(
            "1 market · positive EV filter"
        )
        row = page.locator("#catalog-rows tr")
        expect(row.locator('[data-label="Venue odds"]')).to_contain_text(
            "36.90x (+3590)"
        )
        expect(row.locator('[data-label="Fair odds"]')).to_contain_text("+102")
        expect(row.locator('[data-label="Sportsbook odds"]')).to_contain_text("+150")
        expect(row.locator('[data-label="Sportsbook odds"]')).to_contain_text("FanDuel")
        expect(row.get_by_role("link", name="See price")).to_have_count(0)
        page.get_by_role("link", name="+2.00%", exact=True).click()
        inspector = page.get_by_role("dialog")
        expect(inspector).to_contain_text("Stored screening EV +2.00%")
        odds = inspector.locator(".data-odds-strip")
        expect(odds).to_contain_text("36.90x (+3590)")
        expect(odds).to_contain_text("+150")
        expect(odds).to_contain_text("+102")
        expect(odds).not_to_contain_text("-180")
        bookmarked = page.url
        page.reload()
        expect(inspector).to_contain_text("Stored screening EV +2.00%")
        available_revision = "newer-revision"
        page.reload()
        expect(inspector).to_contain_text(
            "The exact selection has not been substituted."
        )
        assert page.url == bookmarked
        assert (
            exact_reads
            == [
                dict(
                    market_id=market["id"],
                    pull_id=market["pull_id"],
                    offer_id=selected["id"],
                    revision=selected["revision"],
                )
            ]
            * 3
        )
        assert not errors, errors
        browser.close()


def test_market_filter_transition_withholds_previous_rows_and_keeps_mobile_return():
    release_total = Event()
    game = dict(
        title="Memphis Grizzlies at Los Angeles Lakers",
        event_id="lakers-fixture",
        sport="NBA",
        start_at="2026-11-23T01:00:00Z",
        received_at="2026-11-22T20:00:00Z",
        pull_id="stored-pull",
        state="complete",
    )
    spread = dict(game, id="lakers-spread", family="spread")
    total = dict(game, id="lakers-total", family="total")

    def serve(route):
        address = urlparse(route.request.url)
        query = parse_qs(address.query)
        if address.path == "/data":
            route.fulfill(path=ASSETS / "data.html")
        elif address.path.startswith("/view/current/"):
            route.fulfill(path=ASSETS / Path(address.path).name)
        elif address.path == "/api/research/markets":
            family = query.get("family", ["spread"])[0]
            if family == "moneyline":
                route.fulfill(
                    status=503, json=dict(error="Stored data reads are busy.")
                )
                return
            if family == "total":
                release_total.wait(timeout=8)
            row = total if family == "total" else spread
            route.fulfill(
                json=dict(
                    rows=[row],
                    total=1,
                    offset=0,
                    token=family,
                    captured_at=game["received_at"],
                )
            )
        elif address.path == "/api/research/market":
            route.fulfill(json=dict(row=spread, offers=[], history=[]))
        else:
            route.fulfill(json={})

    with research_http_fixture(serve) as base, sync_playwright() as runtime:
        browser = runtime.chromium.launch()
        page = browser.new_page(
            viewport={"width": 390, "height": 620}, is_mobile=True, has_touch=True
        )
        page.goto(
            f"{base}/data?view=captures&event_id=lakers-fixture&search=Lakers&family=spread"
        )
        filters = page.locator("#catalog-filters")
        spread_row = page.locator('[data-market="lakers-spread"]')
        open_history = spread_row.get_by_role("link", name="Offers & history")
        open_history.scroll_into_view_if_needed()
        list_y = page.evaluate("scrollY")
        assert list_y > 0
        open_history.click()
        page.get_by_role("button", name="Back to markets").click()
        expect(open_history).to_be_focused()
        assert abs(page.evaluate("scrollY") - list_y) <= 1
        expect(filters.get_by_label("Game", exact=True)).to_have_value("Lakers")

        market = filters.locator("#family")
        market.select_option("total")
        filters.get_by_role("button", name="Apply filters").click()
        expect(page.locator("#catalog-status")).to_have_text("Reading stored data…")
        expect(spread_row).to_have_count(0)
        release_total.set()
        expect(page.locator('[data-market="lakers-total"]')).to_be_visible()
        market.select_option("moneyline")
        filters.get_by_role("button", name="Apply filters").click()
        expect(page.locator("#catalog-status")).to_contain_text("Stored reads are busy")
        expect(page.locator("#catalog-rows tr")).to_have_count(0)
        expect(market).to_have_value("moneyline")
        expect(page.locator("#next")).to_be_disabled()
        browser.close()


def test_saved_capture_exact_export_restores_automatic_and_manual_links():
    row = dict(
        id="saved-row",
        game_title="Saved Away at Home",
        venue="kalshi",
        side="home",
        line="-4.5",
        original=dict(value="0"),
        times=dict(
            source_at="2026-11-22T19:55:00Z", received_at="2026-11-22T20:00:00Z"
        ),
    )
    detail = dict(
        row=row,
        captured_at="2026-11-22T20:00:00Z",
        inspection=dict(reason="reference_unavailable"),
        originals=dict(received="stored bytes"),
    )
    seen = []

    def serve(route):
        url = urlparse(route.request.url)
        query = {key: value[0] for key, value in parse_qs(url.query).items()}
        seen.append((url.path, query))
        if url.path == "/data":
            route.fulfill(path=ASSETS / "data.html")
        elif url.path.startswith("/view/current/"):
            route.fulfill(path=ASSETS / Path(url.path).name)
        elif url.path in ("/api/odds-replay", "/api/comparison-snapshot"):
            route.fulfill(
                json=dict(
                    rows=[row],
                    total=1,
                    result_id="saved-capture",
                    captured_at=detail["captured_at"],
                    replay=dict(id="saved-capture", captured_at=detail["captured_at"]),
                )
            )
        elif url.path.endswith("/details"):
            route.fulfill(json=detail)
        else:
            route.fulfill(status=404)

    with research_http_fixture(serve) as base, sync_playwright() as runtime:
        browser = runtime.chromium.launch()
        page = browser.new_page(accept_downloads=True)
        for url, api in (
            (
                "/data?game_key=saved-game&game_capture=saved-capture",
                "/api/odds-replay",
            ),
            (
                "/data?game_key=saved-game&result_id=saved-capture",
                "/api/comparison-snapshot",
            ),
        ):
            page.goto(base + url)
            expect(page.locator("#game-content")).to_contain_text(
                "Saved capture evidence"
            )
            assert any(path == api for path, _ in seen)
            page.get_by_role("button", name="Inspect exact saved observation").click()
            expect(page.locator("#input-detail")).to_contain_text("Source price0")
            assert "saved_bet=saved-row" in page.url
            page.reload()
            expect(page.locator("#input-detail")).to_be_visible()
            with page.expect_download() as downloaded:
                page.get_by_role(
                    "link", name="Export this exact saved observation"
                ).click()
            assert json.loads(Path(downloaded.value.path()).read_text()) == detail
            page.get_by_role("button", name="Close", exact=True).click()
            expect(page.locator("#input-detail")).not_to_be_visible()
            page.wait_for_url(lambda url: "saved_bet=" not in url)
            page.go_back()
            assert "saved_bet=saved-row" in page.url, page.url
            expect(page.locator("#input-detail")).to_be_visible()
        browser.close()


def test_saved_session_exact_cutoff_survives_reload_and_close():
    detail = dict(
        game=dict(
            title="Verified saved game",
            product_identity=dict(line="-4.5"),
            sides={"kalshi:yes:exact": dict(participant="Home", native_label="YES")},
        ),
        point=dict(at="2026-11-22T20:00:00Z", cards=[]),
        source_rows=[dict(price=0)],
        references=[],
        selected_contract="kalshi:yes:exact",
        request_assumptions={},
    )

    def serve(route):
        url = urlparse(route.request.url)
        query = {key: value[0] for key, value in parse_qs(url.query).items()}
        if url.path == "/data":
            route.fulfill(path=ASSETS / "data.html")
        elif url.path.startswith("/view/current/"):
            route.fulfill(path=ASSETS / Path(url.path).name)
        elif url.path == "/api/workspace/session":
            assert (
                query["session"] == "received~game"
                and query["cutoff"] == "fixed-cutoff"
            )
            selected = deepcopy(detail)
            selected["selected_contract"] = query.get("contract")
            route.fulfill(
                json=dict(
                    session_id="received",
                    cutoff="fixed-cutoff",
                    captured_at="2026-11-22T20:00:00Z",
                    state="saved",
                    selected=selected,
                    games=[],
                    calculation_note="No new calculation",
                    provider_requests=0,
                    scheduled_calculations=0,
                )
            )
        else:
            route.fulfill(status=404)

    with research_http_fixture(serve) as base, sync_playwright() as runtime:
        browser = runtime.chromium.launch()
        page = browser.new_page(accept_downloads=True)
        page.goto(
            base
            + "/data?session=received~game&hash=received&cutoff=fixed-cutoff&contract=kalshi%3Ayes%3Aexact"
        )
        expect(page.locator("#input-detail")).to_be_visible()
        expect(page.locator("#input-detail")).to_contain_text("fixed-cutoff")
        page.reload()
        expect(page.locator("#input-detail")).to_be_visible()
        with page.expect_download() as download:
            page.get_by_role("link", name="Export this exact saved evidence").click()
        value = json.loads(Path(download.value.path()).read_text())
        assert value["inspection_selection"] == dict(
            session_id="received", cutoff="fixed-cutoff", contract="kalshi:yes:exact"
        )
        assert (
            value["source_evidence"]["cutoff"] == "fixed-cutoff"
            and value["source_evidence"]["selected"]["source_rows"][0]["price"] == 0
        )
        page.get_by_role("button", name="Close", exact=True).click()
        page.wait_for_url(lambda url: "contract=" not in url)
        assert (
            "session=received%7Egame" in page.url or "session=received~game" in page.url
        )
        assert "cutoff=fixed-cutoff" in page.url
        page.go_back()
        expect(page.locator("#input-detail")).to_be_visible()
        browser.close()
