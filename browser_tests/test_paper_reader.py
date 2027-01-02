"""Public-safe history examples. Every response is local to the browser."""

from datetime import datetime, timezone
import re
from browser_tests.test_resume import screen, API, STUDY, portfolio, purchase
from playwright.sync_api import expect

DAY = "2026-12-10T17:39:"


def reference(over="+220", under="-310"):
    prices = [
        dict(
            venue="fanduel", side=side, price_american=price, provider="sportsgameodds"
        )
        for side, price in [("over", over), ("under", under)]
        if price
    ]
    return dict(
        book="fanduel",
        prices=prices,
        probability=("65/307" if over == "+340" else "205/701") if under else None,
        selected_outcome="over",
        selection_policy="lowest-no-vig-two-trusted-books-2",
    )


def example(kind="filled", n=1, game="a"):
    filled = kind == "filled"
    priced_first = filled or kind == "partial"
    stamp = DAY + f"{(50 + n) % 60:02}.988Z"
    rules = dict(minimum_ev_bps=300, max_odds=300, min_odds=-300, risk_cents=1000)
    identity = dict(
        sport="ice_hockey",
        league="NHL",
        family="total",
        side="over",
        selection_label="Over",
        line="7.5",
        venue="kalshi",
        period="full_game",
        kickoff="2026-12-10T21:00:00Z" if game == "a" else "2026-12-11T21:00:00Z",
        canonical_game_id=game,
        line_role="alternate",
    )
    markets = dict(
        ev=".0304",
        quantity="34.91",
        cost="9.91",
        target_profit_usd="25",
        fee=".48",
        effective_odds="+252",
        local="consistent",
        rules=rules,
    )
    terms = dict(
        modeled_net_ev=".0304",
        modeled_stake_usd="10",
        modeled_expected_profit_usd=".304",
        modeled_win_profit_usd="25.23",
        modeled_native_quantity="35.23",
        modeled_average_price=".27",
        modeled_purchase_usd="9.51",
        modeled_fee_usd=".49",
        effective_odds="+252",
        posted_odds="+270",
    )
    a = purchase(n, state="loss", **terms)
    a.update(
        identity,
        missing_terms=False,
        game="Harbor at Summit",
        episode=str(n),
        paper_rules=rules,
        original_reference=reference(),
        checked_reference=reference() if priced_first else None,
        markets=markets,
        detected_at=stamp,
        market_observed_at=stamp,
        committed_at=stamp,
        exchange_sent_at=DAY + "54.811Z",
        exchange_disposition="confirmed",
        sportsbook_status="confirmed" if priced_first else None,
        exchange_response_at=DAY + "55.575Z",
        sportsbook_requested_at=DAY + "55.771Z",
        sportsbook_received_at=DAY + "55.894Z" if priced_first else None,
        persisted_at=DAY + "57.570Z",
        paper_finished_at=DAY + "58.987Z" if filled else None,
        grade_staked_usd="10",
        grade_expected_usd=".304",
        grade_state="loss" if filled else None,
        grade_pnl_usd="-10" if filled else None,
        grade_home_score=2,
        grade_away_score=3,
        grade_difference_usd="-10.30",
        grade_history=[
            dict(
                grade=dict(state="loss", pnl_usd="-10"),
                recorded_at="2026-12-10T23:00:00Z",
            )
        ]
        if filled
        else [],
        grades=[],
        paper_status="filled" if filled else "skipped",
        both=True,
        qualified=priced_first,
        selected=filled,
        conclusive=priced_first,
        outcome=kind,
        reason="confirmed" if filled else "interrupted",
    )
    for prefix in ("original", "checked"):
        a.update(
            {
                prefix + "_" + key: value
                if priced_first or prefix == "original"
                else None
                for key, value in terms.items()
            }
        )
        a[prefix + "_modeled_net_ev_pct"] = (
            "3.04" if priced_first or prefix == "original" else None
        )
    candidates = []
    for i in (0, 1):
        priced = filled or kind == "partial" and i == 0
        c = dict(
            identity,
            id=str(n + i),
            observation_id=str(n + i),
            role="alternate",
            original_reference=reference() if i == 0 else reference("+340", "-550"),
            reason=["reference_revision_changed", "sgo_ordinary_busy"][i],
        )
        if i:
            c.update(line="8.5")
        if priced:
            c.update(
                reason="effective_odds_out_of_range" if i else None,
                effective_odds=["+252", "+398"][i],
                probability=["205/701", "65/307"][i],
                ev=[".0304", ".0544"][i],
                risk="10",
                expected=[".30", ".54"][i],
            )
        candidates.append(c)
    comparison = dict(
        candidates=candidates,
        reason="nearest_then_even" if filled else "comparison_incomplete",
        winner=str(n) if filled else None,
        cutoff=DAY + "54.197Z",
    )
    a["main_decision"] = comparison
    d = dict(
        id=str(n),
        name=a["game"],
        game=game,
        episode=str(n),
        observation=a,
        members=[a],
        status=kind,
        grade=a["grade_state"],
        committed_at=stamp,
        comparison=comparison,
        rule_id=0,
        contenders=2,
        verified=int(filled),
    )
    rev = dict(
        id=n,
        observed_at=stamp,
        received_at=stamp,
        source_at=stamp,
        role="alternate",
        price=".27",
        quantity="88",
        markets=markets,
        reference=reference(),
        terms=terms,
        purchase_range=True,
        attempts=[a],
        offer_id=str(n),
    )
    item = dict(
        identity,
        opportunity_id=n,
        game=game,
        name=a["game"],
        filled=filled,
        verified=filled,
        covered=True,
        outcome=kind,
        reason=comparison["reason"],
        revision_count=1,
        attempt_count=1,
        revisions=[rev],
    )
    return d, item


def report(kind="filled", panel="offers"):
    examples = [example(kind), example("blocked", 2), example("blocked", 3, "rematch")]
    ds, items = zip(*examples)
    row = ds[0]["observation"]
    data = portfolio(
        datetime(2026, 12, 10, 23, 5, tzinfo=timezone.utc),
        *([row] if kind == "filled" else []),
    )
    data.update(page=1, start="2026-12-10", end="2026-12-10")
    data["paper"].update(decisions=ds, decision_count=3)
    data["paper"]["portfolio"]["performance"]["single"] = row
    data["paper"]["portfolio"]["settled"]["rows"] = [row]
    metrics = {
        key: dict(numerator=1, denominator=3)
        for key in [
            "discovery_completeness",
            "verification_coverage",
            "purchase_range_verification_coverage",
            "verification_conclusiveness",
            "execution_success",
        ]
    }
    data["market_opportunities"] = dict(
        rows=items,
        decisions={d["episode"]: d["comparison"] for d in ds},
        counts=dict(
            opportunities=3,
            covered=3,
            verified=1,
            qualified=1,
            filled=int(kind == "filled"),
            settled=int(kind == "filled"),
            pending_results=0,
            unresolved=0,
        ),
        panel=panel,
        cut=data["cut"],
        filters={},
        page=1,
        results=dict(
            pnl_usd="-10",
            expected_usd=".304",
            difference_usd="-10.304",
            actual_roi=-1,
            expected_roi=0.0304,
            graded=1,
            staked_usd="10",
        ),
        frontier={},
        splits=[],
        metrics=metrics,
    )
    return data


def serve(page):
    from urllib.parse import parse_qs, urlsplit

    history = []

    def read(route):
        query = parse_qs(urlsplit(route.request.url).query)
        history.append(query)
        data = report(panel=query.get("panel", ["offers"])[0])
        route.fulfill(json=data)

    page.route("**" + API + "?*", read)
    page.route(
        "**/api/paper-trading/state",
        lambda route: route.fulfill(
            json=dict(
                enabled=True,
                worker="fresh",
                collection="On",
                blockers=[],
                schedules=[],
                as_of=DAY + "59.213Z",
            )
        ),
    )
    d, _ = example()
    a = d["observation"]
    page.route(
        "**/api/paper-trading/support?*",
        lambda route: route.fulfill(
            json=dict(
                as_of=DAY + "59Z",
                observation=dict(
                    id=parse_qs(urlsplit(route.request.url).query)["observation"][0],
                    disposition="confirmed",
                    detected_at=a["detected_at"],
                    original=dict(row=a, reference=reference()),
                    result=dict(reference=reference()),
                    paper=dict(
                        status="filled", grade=dict(state="loss", pnl_usd="-10")
                    ),
                ),
            )
        ),
    )
    return history


def test_total_through_settlement_and_support(screen):
    from browser_tests.test_predict_usability import market_to_paper

    page = screen
    serve(page)
    market_to_paper(page)
    page.locator(".market-interval").first.press("Enter")
    pane = page.locator(".reading-pane")
    expect(pane).to_contain_text("Ice hockey")
    expect(pane).to_contain_text("NHL")
    for price in [
        "+220",
        "-310",
        "+270",
        "+252",
        "29.24%",
        "+242",
        "+398",
        "Above the +300 limit",
    ]:
        expect(pane).to_contain_text(price)
    button = pane.get_by_role("button", name="Fair odds")
    button.press("Enter")
    dialog = page.get_by_role("dialog")
    expect(dialog).to_contain_text("31.25%")
    expect(dialog).to_contain_text("75.61%")
    page.keyboard.press("Escape")
    expect(button).to_be_focused()
    pane.get_by_role("link", name="Game decisions").press("Enter")
    expect(page.locator(".paper-decision").first).to_have_attribute(
        "aria-pressed", "true"
    )
    pane.get_by_role("link", name="View trade").press("Enter")
    expect(page.locator(".portfolio-trade").first).to_have_attribute(
        "aria-pressed", "true"
    )
    pane.get_by_role("button", name="Trade details").press("Enter")
    for value in ["$9.91", "$25.00", "$10.00", "+$0.30", "-$10.00", "-$10.30"]:
        expect(dialog).to_contain_text(value)
    page.keyboard.press("Escape")
    page.get_by_role("link", name="Results", exact=True).press("Enter")
    assert "cut=" + "a" * 64 in page.url
    expect(page.locator(".results-summary")).to_contain_text("-103.04 pp")
    expect(page.locator(".experiment-figure")).to_have_count(0)
    pane.get_by_role("button", name="Timeline").press("Enter")
    times = dialog.locator("time").all_text_contents()
    assert "Original grade" in dialog.inner_text()
    assert times == sorted(times) and "17:39:55.894" in times
    source = page.url
    dialog.get_by_role("link", name="Open exact record in Support").press("Enter")
    expect(page.locator("#evidence")).to_contain_text("Observation 1")
    page.get_by_role("link", name="Return to Paper Trading").press("Enter")
    expect(page).to_have_url(source)
    expect(pane).to_contain_text("Loss")
    # The explicit return adds a new page. Walk back through the visited
    # entries and check the original price and opener after the round trip.
    returned = []
    for _ in range(10):
        page.go_back()
        if page.url == "http://predict.fixture/":
            break
        if (
            "selected=" in page.url
            and "/paper-trading?" in page.url
            and "/admin?" not in page.url
        ):
            selected = page.locator(".reader-entry[aria-pressed=true]")
            expect(selected).to_have_count(1)
            returned.append(selected.get_attribute("data-key"))
    assert returned == ["1", "1", "1.1"]
    expect(page.get_by_role("link", name="View game")).to_be_focused()
    expect(page.locator("#dashboard-reference-comparison .pair-panel")).to_contain_text(
        "+220"
    )


def test_exact_attempt_background_and_return(screen):
    page = screen
    history = serve(page)
    page.goto(STUDY + "offers&search=Harbor")
    expect(page.locator(".reader-list section")).to_have_count(2)
    second = page.locator(".market-interval").nth(1)
    second.press("Enter")
    pane = page.locator(".reading-pane")
    expect(pane).to_contain_text("Incomplete comparison")
    expect(pane.locator(".main-contender")).to_have_count(2)
    expect(pane).not_to_contain_text("Unavailable")
    expect(pane).not_to_contain_text("+398")
    expect(pane.get_by_role("button", name="Trade details")).to_have_count(0)
    selected = page.url
    page.reload()
    expect(second).to_have_attribute("aria-pressed", "true")
    assert history[-1]["locate"] == ["2"] and history[-1]["search"] == ["Harbor"]
    with page.expect_request("**" + API + "?*"):
        page.evaluate("hide(true);hide(false)")
    expect(page.locator("#feedback")).to_have_text("")
    expect(page).to_have_url(selected)
    page.set_viewport_size(dict(width=320, height=730))
    pane.get_by_role("button", name="All offers").press("Enter")
    expect(second).to_be_focused()
    second.press("Enter")
    page.go_back()
    expect(second).to_be_focused()
    page.goto(STUDY + "offers&selected=999.0")
    expect(page.locator("#report")).to_contain_text("no longer in this selection")
    expect(page.locator('[aria-pressed="true"]')).to_have_count(0)


def test_changed_reply_expiry_and_failed_execution(screen):
    page = screen
    serve(page)
    data = report()
    ledger = data["market_opportunities"]
    first, second, third = ledger["rows"]
    a = first["revisions"][0]["attempts"][0]
    reply = reference("+240", "-340")
    reply.update(book="draftkings", probability="110/399")
    for side in reply["prices"]:
        side["venue"] = "draftkings"
    a.update(
        checked_reference=reply,
        original_modeled_net_ev=".0364",
        checked_modeled_net_ev=".0192",
        outcome="economic_skip",
        paper_status="skipped",
        grade_state=None,
        explanation="edge_below_threshold",
    )
    ledger["decisions"]["1"].update(winner=None, reason="no_verified_choice")
    ledger["decisions"]["1"]["candidates"][0].update(
        ev=".0192", reason="edge_below_threshold"
    )
    second["revisions"][0].update(attempts=[], close_reason="valuation_expired")
    failed = third["revisions"][0]["attempts"][0]
    failed.update(
        outcome="execution_failed",
        paper_status="unfilled",
        paper_reason="insufficient_depth",
        conclusive=True,
    )
    ledger["decisions"].pop("3")
    page.route("**" + API + "?*", lambda r: r.fulfill(json=data))
    page.goto(STUDY + "offers")
    rows = page.locator(".reader-entry")
    pane = page.locator(".reading-pane")
    for index, text in enumerate(
        ("checked 1.92%", "Expired before a fresh request", "Execution failed")
    ):
        rows.nth(index).press("Enter")
        expect(pane).to_contain_text(text)
        expect(pane.get_by_role("button", name="Trade details")).to_have_count(0)
        if index == 0:
            expect(pane).to_contain_text("3.64%")
            expect(pane).to_contain_text("3.00%")
            expect(pane).to_contain_text("FanDuel +220 -310 → DraftKings +240 -340")
        else:
            expect(pane).not_to_contain_text("DraftKings")
        if index == 1:
            pane.get_by_role("button", name="Timeline").click()
            expect(page.locator("dialog")).not_to_contain_text("requested")
            page.keyboard.press("Escape")
        if page.viewport_size["width"] <= 800:
            pane.locator(".return-list").click()


def test_changed_period_reorders_attempts_without_changing_selection(screen):
    page = screen
    serve(page)
    data = report(panel="decisions")
    decisions = data["paper"]["decisions"]
    page.route("**" + API + "?*", lambda r: r.fulfill(json=data))
    page.goto(STUDY + "decisions&search=Harbor")
    rows = page.locator(".paper-decision")
    rows.nth(1).press("Enter")
    selected = page.locator('[data-key="2"]')
    next_period, _ = example("filled", 4)
    next_period["observation"]["run_id"] = "continuation"
    data["paper"].update(decisions=[next_period, *decisions], decision_count=4)
    data.update(cut="b" * 64, page=2)
    with page.expect_request("**" + API + "?*") as refresh:
        page.locator("#refresh").click()
    assert "locate=2" in refresh.value.url and "search=Harbor" in refresh.value.url
    expect(rows).to_have_count(4)
    expect(selected).to_have_attribute("aria-pressed", "true")
    assert "page=2" in page.url and "cut=" + "b" * 64 in page.url
    expect(page.locator(".reading-pane")).to_contain_text("Incomplete comparison")
    expect(page.locator(".reading-pane")).not_to_contain_text("Loss")
    if page.viewport_size["width"] <= 800:
        page.locator(".return-list").press("Enter")
    expect(selected).to_be_focused()


def test_zero_and_many_results_follow_comparable_rows(screen):
    page = screen
    serve(page)
    at = datetime(2026, 12, 10, 22, tzinfo=timezone.utc)
    data = portfolio(at)
    page.route("**" + API + "?*", lambda r: r.fulfill(json=data))
    page.goto(STUDY + "results")
    expect(page.locator("#report")).to_contain_text("No matching wins or losses")
    expect(page.locator("canvas")).to_have_count(0)
    data = portfolio(
        at,
        purchase(1, state="win"),
        purchase(2, state="loss"),
        purchase(3, state="push"),
        purchase(4),
    )
    page.reload()
    expect(page.locator(".results-summary")).to_contain_text("2 of 4 trades compared")
    slider = page.get_by_role("slider")
    expect(slider).to_have_attribute("max", "2")
    expect(slider).to_have_attribute("aria-valuetext", re.compile(r"\$19\.52 actual"))
    slider.press("Home")
    expect(page.locator("output")).to_contain_text("$25.00 actual")
    page.locator(".portfolio-values summary").press("Enter")
    expect(page.locator(".portfolio-values tbody tr")).to_have_count(2)
    assert page.locator(".portfolio-values a").first.bounding_box()["height"] >= 44
    assert "portfolio=comparable" in page.get_by_role(
        "link", name="Comparable CSV"
    ).get_attribute("href")


def test_scroll_and_focus_after_drilling_into_a_long_list(screen):
    page = screen
    serve(page)
    data = report(panel="decisions")
    rows = [example("filled", n)[0] for n in range(1, 20)]
    data["paper"].update(decisions=rows, decision_count=len(rows))
    page.route("**" + API + "?*", lambda r: r.fulfill(json=data))
    page.goto(STUDY + "decisions&search=Harbor")
    entry = page.locator(".paper-decision").nth(11)
    entry.evaluate("el=>el.scrollIntoView({block:'center'})")
    entry.focus()
    before = entry.bounding_box()["y"]
    entry.press("Enter")
    selected = page.url
    page.locator(".reading-pane").get_by_role("button", name="Timeline").click()
    page.get_by_role("link", name="Open exact record in Support").click()
    page.get_by_role("link", name="Return to Paper Trading").click()
    expect(page).to_have_url(selected)
    expect(entry).to_have_attribute("aria-pressed", "true")
    if page.viewport_size["width"] <= 800:
        page.locator(".return-list").press("Enter")
    expect(entry).to_be_focused()
    page.wait_for_function(
        "y=>Math.abs(document.querySelectorAll('.paper-decision')[11].getBoundingClientRect().top-y)<2",
        arg=before,
    )
