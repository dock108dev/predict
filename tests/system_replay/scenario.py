"""Verify the same signed-in source-to-screen journey against either startup."""

import asyncio
from datetime import datetime
from fractions import Fraction
from hashlib import sha256
import json
import re
import sqlite3
from time import monotonic
from urllib.parse import parse_qs, urlencode, urlsplit

from playwright.async_api import async_playwright, expect

from tests.system_replay.fixture import (
    EVENT_ID,
    INITIAL_USAGE,
    LEDGER,
    PASSWORD,
    USERNAME,
    arm,
    entries,
    write_json,
)


PAINTS = """
(offer => {
  const frames = window.replayFrames = [];
  const delivery = window.replayDelivery = [];
  new PerformanceObserver(list => {
    for (const {name, detail} of list.getEntries()) {
      if (name.startsWith('predict-')) delivery.push({name, detail});
    }
  }).observe({entryTypes: ['mark']});
  const seen = new Set();
  const fetch = window.fetch;
  window.fetch = async function(input, ...args) {
    const response = await fetch.call(this, input, ...args);
    if (!response.ok || !String(input).includes('/api/research/dashboard-liquidity') ||
        !JSON.parse(args[0]?.body || '{}').follow) return response;
    const json = response.json;
    response.json = async function(...options) {
      const packet = await json.apply(this, options);
      window.replayFollow = packet.result;
      window.replayFollowReads = (window.replayFollowReads || 0) + 1;
      return packet;
    };
    return response;
  };
  function frame() {
    const row = document.querySelector(
      `#dashboard-rows tr:has(td[data-label="Bet"] button[data-exact-quote*="${offer}"])`);
    const follow = document.querySelector('#dashboard-followed-current');
    const nodes = [
      ['dashboard', row?.querySelector('[data-label="Recorded EV"]'),
       row?.querySelector('button[data-exact-quote]')?.dataset.exactQuote],
      ['follow', follow, follow?.dataset.currentExact],
    ];
    for (const [surface, element, identity] of nodes) {
      const bounds = element?.getBoundingClientRect();
      if (!bounds?.height || document.hidden || bounds.bottom <= 0 || bounds.top >= innerHeight ||
          bounds.right <= 0 || bounds.left >= innerWidth) continue;
      const message = element.innerText;
      let exact = identity;
      const preview = window.replayFollow?.preview_offer;
      if (surface === 'follow' && !exact && preview &&
          message.includes('No exact sportsbook reference') && !/% EV/.test(message) &&
          window.replayFollow.liquidity.modeled_net_ev === null) {
        exact = JSON.stringify([preview.market_id, preview.pull_id, preview.id, preview.revision]);
      }
      if (!exact) continue;
      const key = JSON.stringify([surface, exact, message]);
      if (seen.has(key)) continue;
      seen.add(key);
      frames.push({surface, exact, message, at: performance.timeOrigin + performance.now()});
    }
    requestAnimationFrame(frame);
  }
  requestAnimationFrame(frame);
})
"""


def replay_ms(value):
    if isinstance(value, (int, float)):
        return value * 1000
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    return value.timestamp() * 1000


def exact(row):
    return json.dumps(
        [row[key] for key in ("market_id", "pull_id", "id", "revision")],
        separators=(",", ":"),
    )


def named(row):
    return dict(
        market_id=row["market_id"],
        pull_id=row["pull_id"],
        offer_id=row["id"],
        revision=row["revision"],
    )


def row_selector(offer):
    return f'#dashboard-rows tr:has(td[data-label="Bet"] button[data-exact-quote*="{offer["id"]}"])'


async def poll(read, description, *, timeout=30):
    deadline = monotonic() + timeout
    while monotonic() < deadline:
        result = await asyncio.to_thread(read)
        if result:
            return result
        await asyncio.sleep(0.10)
    raise AssertionError(f"Timed out waiting for {description}")


def runtime(backend):
    from app.collection.runtime_status import read_runtime

    with backend.connect() as db:
        value = read_runtime(db)
    if value["active"] and value["service_state"] == "running":
        return {key: value[key] for key in ("runtime_id", "owner_pid", "heartbeat_at")}


def event_hits(backend):
    return [
        entry
        for entry in entries(backend.workdir / "provider-events.jsonl")
        if entry["kind"] != "usage"
    ]


def ledger(backend):
    path = backend.workdir / LEDGER
    if not path.is_file():
        return []
    with sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True) as db:
        db.row_factory = sqlite3.Row
        return [
            dict(row)
            for row in db.execute(
                """SELECT t.reservation_id,t.http_status,t.response_sha256,t.provider_request_id,
                      t.dispatch_at,t.response_at,t.original_id,r.charged,r.status
               FROM sgo_request_trace t JOIN sgo_object_reservation r ON r.id=t.reservation_id
               ORDER BY t.dispatch_at"""
            )
        ]


def publication(backend, offer_id, transition):
    hit = next(
        (
            value
            for value in event_hits(backend)
            if value.get("transition") == transition
        ),
        None,
    )
    if hit is None:
        return None
    traces = [
        trace for trace in ledger(backend) if trace["response_sha256"] == hit["digest"]
    ]
    preparations = entries(backend.workdir / "admission.jsonl")
    preparation = next(
        (entry for entry in preparations if entry["receipt_sha256"] == hit["digest"]),
        None,
    )
    if not traces or not preparation:
        return None
    assert len(traces) == 1, traces
    (trace,) = traces
    assert (trace["http_status"], trace["charged"], trace["provider_request_id"]) == (
        200,
        1,
        hit["request_id"],
    )
    attempt = trace["reservation_id"]
    receipt_id = "sgo:" + attempt
    with backend.connect() as db:
        payload = db.execute(
            """SELECT s.payload FROM native_trading_offer o
               JOIN native_trading_snapshot s ON s.id=o.snapshot_id WHERE o.id=%s""",
            (offer_id,),
        ).fetchone()["payload"]
        if payload.get("sgo_delivery", {}).get("receipt_id") != receipt_id:
            return None
        receipt = db.execute(
            """SELECT p.request_scope,r.receipt_sha256,r.received_at
               FROM market_pull_receipt r JOIN market_pull p USING(pull_id)
               WHERE r.attempt_id=%s""",
            (attempt,),
        ).fetchone()
        audit = db.execute(
            """SELECT destinations FROM receipt_audit_item WHERE receipt_id=%s AND locator=%s""",
            (receipt_id, EVENT_ID),
        ).fetchone()
        admitted = db.execute(
            """SELECT admitted_at FROM delivery_clock
               WHERE provider='sportsgameodds' AND league='NBA' AND received_at=%s""",
            (receipt["received_at"],),
        ).fetchone()
        evidence = []
        for quote_id, identity in payload["sgo_delivery"]["inputs"].items():
            quote = db.execute(
                """SELECT bookmaker_id, facts FROM sgo_quote_revision WHERE id=%s AND revision=%s""",
                (quote_id, identity["revision"]),
            ).fetchone()
            if quote:
                evidence.append(
                    dict(
                        id=quote_id,
                        revision=identity["revision"],
                        bookmaker=quote["bookmaker_id"],
                        source_at=quote["facts"]["source_at"],
                        available=quote["facts"]["available"],
                        odds=quote["facts"]["price_american"],
                    )
                )
    delivery = payload["sgo_delivery"]
    assert receipt["receipt_sha256"] == delivery["receipt_sha256"] == hit["digest"]
    assert receipt["request_scope"]["eventIDs"] == hit["query"]["eventIDs"] == EVENT_ID
    assert datetime.fromisoformat(delivery["received_at"]) == receipt["received_at"]
    assert delivery["inputs"].keys() <= {
        link["id"] for link in audit["destinations"]["links"]
    }
    return payload["row"], dict(
        receipt_id=receipt_id,
        receipt_sha256=hit["digest"],
        references=evidence,
        native=dict(event_id=payload["book"].get("event_id"), kickoff=payload["row"]["kickoff"],
                    family=payload["row"]["family"], side=payload["row"]["side"], line=payload["row"]["line"],
                    market_id=payload["book"].get("market_id"), outcome_id=payload["book"].get("outcome_id"),
                    sequence=payload["book"].get("sequence"), received_at=payload["book"].get("received_at"),
                    ask=(payload["book"].get("levels") or [None])[0]),
        writer_wait_ms=preparation["sql_lock_wait_seconds"] * 1000,
        preparation=preparation,
        clocks=dict(
            dispatch_ms=replay_ms(trace["dispatch_at"]),
            received_ms=replay_ms(receipt["received_at"]),
            admitted_ms=replay_ms(admitted["admitted_at"]),
            committed_ms=replay_ms(preparation["sql_committed_at"]),
        ),
    )


def newer_publication(backend, offer_id, revision):
    with backend.connect() as db:
        row = db.execute(
            """SELECT current.id FROM native_trading_offer o
               JOIN native_trading_snapshot current ON current.id=o.snapshot_id
               JOIN native_trading_snapshot expected ON expected.id=%s
               WHERE o.id=%s AND current.created_at>expected.created_at""",
            (revision, offer_id),
        ).fetchone()
    return row["id"] if row else None


def assert_source(command, row, evidence):
    moved = next(
        (
            quote
            for quote in evidence["references"]
            if quote["bookmaker"] == "fanduel"
            and quote["source_at"] == command["source_at"]
        ),
        None,
    )
    assert moved, evidence
    if command["transition"] == "reprice":
        checked = datetime.fromisoformat(row["reference_checked_at"])
        assert abs(replay_ms(checked) - evidence["clocks"]["received_ms"]) < 0.01
        assert moved["available"] and moved["odds"] == "+120"
        # Authored independent prices +120 and -110, de-vigged as a pair,
        # against the executable Novig price of 30 cents. Fees are disabled.
        home, away = Fraction(100, 220), Fraction(110, 210)
        expected_ev = home / (home + away) / Fraction(30, 100) - 1
        assert Fraction(row["calculation"]["net_ev_ratio"]) == expected_ev
    else:
        assert moved["available"] is False
        assert row["display"]["net_ev"] is None


def exact_quote(observed, expected):
    assert observed == exact(expected), (
        f"Stale or substituted offer identity: {observed!r}"
    )


async def negative_revision(tab, base, initial, changed, saved):
    """Serve the earlier genuine Dashboard packet with HTTP 200 in a second tab."""
    endpoint = "**/api/research/dashboard?*"
    intercepted = []

    async def stale(route):
        intercepted.append(route.request.url)
        await route.fulfill(status=200, json=saved)

    await tab.route(endpoint, stale)
    try:
        page = await tab.goto(base + "/")
        health = await tab.request.get(base + "/api/health")
        await expect(tab.locator(row_selector(initial))).to_be_attached()
        actual = (
            await tab.locator(row_selector(initial))
            .locator("button[data-exact-quote]")
            .get_attribute("data-exact-quote")
        )
        assert page.status == health.status == 200 and intercepted
        exact_quote(actual, initial)
        try:
            exact_quote(actual, changed)
        except AssertionError:
            return dict(
                page_status=200,
                health_status=200,
                dashboard_status=200,
                stale_revision=initial["revision"],
                expected_revision=changed["revision"],
                oracle="rejected",
            )
        raise AssertionError(
            "Exact-revision oracle accepted the stale Dashboard response"
        )
    finally:
        await tab.unroute(endpoint, stale)


async def check_data(tab, base, expected):
    async with tab.expect_response(
        lambda response: (
            response.ok and urlsplit(response.url).path == "/api/research/data-upcoming"
        )
    ) as pending:
        page = await tab.goto(base + "/data")
    assert page.status == 200
    response = await pending.value
    packet = await response.json()
    assert packet["provider_requests"] == packet["scheduled_calculations"] == 0
    await expect(
        tab.locator(f'[data-offer-revision="{expected["revision"]}"]')
    ).to_be_visible()
    offer = next(
        value
        for game in packet["rows"]
        if game["id"] == EVENT_ID
        for value in game["markets"]["spread"]["main"]
        if value["offer_id"] == expected["id"]
    )
    assert offer["revision"] == expected["revision"]
    if expected["display"]["net_ev"] is not None:
        assert Fraction(offer["ev"]) == Fraction(
            expected["calculation"]["net_ev_ratio"]
        )
    else:
        assert offer["ev"] is None


async def check_view(tab, expected, *, withdrawn=False):
    row = tab.locator(row_selector(expected))
    evidence = row.locator('td[data-label="Bet"] button[data-exact-quote]')
    await expect(evidence).to_have_attribute(
        "data-exact-quote", exact(expected), timeout=20000
    )
    exact_quote(await evidence.get_attribute("data-exact-quote"), expected)
    follow = tab.locator("#dashboard-followed-current")
    ev = row.locator('td[data-label="Recorded EV"]')
    if withdrawn:
        await expect(ev).to_contain_text("Saved EV")
        await expect(follow).to_contain_text("No exact sportsbook reference")
        await expect(follow).not_to_contain_text("% EV")
        await tab.wait_for_function(
            "revision => window.replayFollow?.preview_offer?.revision === revision && "
            "window.replayFollow?.liquidity?.modeled_net_ev === null",
            arg=expected["revision"],
        )
    else:
        await expect(follow).to_have_attribute(
            "data-current-exact", exact(expected), timeout=20000
        )
        await expect(ev).to_contain_text(expected["display"]["net_ev"])
        if expected["display"]["net_ev"] == "+54.87%":
            await tab.wait_for_function(
                """([revision, receivedAt]) => window.replayFollow?.preview_offer?.revision === revision &&
                     window.replayFollow.preview_offer.reference_checked_at === receivedAt""",
                arg=[expected["revision"], expected["reference_checked_at"]],
            )
            await expect(follow).to_contain_text("FanDuel +120")
            await expect(follow).to_contain_text("Sportsbook price")
            await expect(follow).to_contain_text("Sportsbook checked")
    await expect(ev).to_be_in_viewport()
    await expect(follow).to_be_in_viewport()
    assert await tab.evaluate("document.documentElement.scrollWidth === innerWidth")


async def sign_in(browser, base):
    unsigned = await browser.new_context(ignore_https_errors=True)
    assert (await unsigned.request.get(base + "/")).status == 401
    await unsigned.close()
    login = await browser.new_context(
        ignore_https_errors=True,
        http_credentials=dict(username=USERNAME, password=PASSWORD),
    )
    response = await login.request.get(base + "/")
    assert response.status == 200
    state = await login.storage_state()
    await login.close()
    assert any(
        cookie["name"] == "__Host-predict_owner"
        and cookie["httpOnly"]
        and cookie["secure"]
        for cookie in state["cookies"]
    ), "Owner proxy must issue its real session cookie"
    return state


async def run_scenario(*, backend, report_dir, revision, profile="ordinary"):
    """Assert source accounting, durable publication, and the normal browser views."""
    from tests.system_replay_workload import ReplayWorkload

    report_dir.mkdir(parents=True, exist_ok=True)
    report_file = report_dir / "system-replay.json"
    report = dict(
        schema="system-replay-1",
        revision=revision,
        profile=profile,
        status="FAIL",
        lifecycle={},
        samples=[],
        stage="startup",
    )
    workload = ReplayWorkload(backend.connect, profile)
    base = backend.base_url.rstrip("/")
    initial = json.loads((backend.workdir / "fixture.json").read_text())["initial"]
    try:
        collector = await poll(
            lambda: runtime(backend), "normal running collector identity"
        )
        await poll(
            lambda: [
                entry
                for entry in entries(backend.workdir / "provider-events.jsonl")
                if entry["kind"] == "usage"
            ],
            "initial account usage read",
        )
        assert not event_hits(backend), event_hits(backend)
        report["lifecycle"]["startup"] = dict(
            collector=collector, postgres_major=16, initial_revision=initial["revision"]
        )
        await asyncio.to_thread(workload.seed, EVENT_ID)
        report["stage"] = "initial_browser"
        async with async_playwright() as pw, await pw.chromium.launch() as browser:
            state = await sign_in(browser, base)
            report["lifecycle"]["startup"]["signed_in_proxy"] = True
            report["viewport"] = dict(
                browser=browser.version,
                phone=dict(width=390, height=844),
                desktop=dict(width=1280, height=900),
            )
            context = await browser.new_context(
                storage_state=state,
                ignore_https_errors=True,
                viewport=dict(width=390, height=844),
                is_mobile=True,
                has_touch=True,
                accept_downloads=True,
            )
            tab = await context.new_page()
            await tab.add_init_script(PAINTS + "(" + json.dumps(initial["id"]) + ")")
            external = []
            tab.on(
                "request",
                lambda request: (
                    external.append(request.url)
                    if not request.url.startswith(base + "/")
                    else None
                ),
            )
            async with tab.expect_response(
                lambda response: (
                    response.ok
                    and urlsplit(response.url).path == "/api/research/dashboard"
                )
            ) as pending:
                page = await tab.goto(base + "/")
            assert page.status == 200
            initial_packet = await (await pending.value).json()
            assert (
                initial_packet["provider_requests"]
                == initial_packet["scheduled_calculations"]
                == 0
            )
            row = tab.locator(row_selector(initial))
            await row.get_by_role("button", name=re.compile(r"^Follow")).click()
            await row.evaluate("element => element.scrollIntoView({block: 'center'})")
            await check_view(tab, initial)
            original = tab.locator("#dashboard-followed-original")
            original_text = await original.inner_text()
            assert re.search(r"Original .*\b\d{4}, \d{1,2}:\d{2}", original_text), (
                original_text
            )
            export = base + "/api/research/market-export?" + urlencode(named(initial))
            original_response = await tab.request.get(export)
            assert original_response.ok
            original_body = await original_response.body()
            assert not event_hits(backend), event_hits(backend)

            for transition in ("reprice", "withdrawal"):
                report["stage"] = transition
                await tab.bring_to_front()
                with workload.transition(transition) as before_response:
                    provider = getattr(backend, "provider", None)
                    if provider is not None:
                        provider.before_response = before_response
                    command = arm(backend.workdir, transition)
                    try:
                        current, proof = await poll(
                            lambda: publication(backend, initial["id"], transition),
                            f"{transition} receipt, exact SQL witness and offer revision",
                        )
                    finally:
                        if provider is not None:
                            provider.before_response = None
                assert current["revision"] not in {
                    initial["revision"],
                    *(sample["offer_revision"] for sample in report["samples"]),
                }, current
                samples = [
                    dict(
                        proof,
                        transition=transition,
                        surface=surface,
                        offer_id=current["id"],
                        offer_revision=current["revision"],
                        disposition="missing",
                        clocks=dict(
                            proof["clocks"],
                            due_ms=replay_ms(command["due_at"]),
                            visible_ms=None,
                        ),
                    )
                    for surface in ("dashboard", "follow")
                ]
                report["samples"].extend(samples)
                assert_source(command, current, proof)
                await check_view(tab, current, withdrawn=transition == "withdrawal")
                ev = current["display"]["net_ev"]
                expected_text = (
                    dict(dashboard=ev, follow=f"{ev} EV")
                    if ev is not None
                    else dict(
                        dashboard="Saved EV",
                        follow="No exact sportsbook reference",
                    )
                )
                args = [exact(current), expected_text]
                await tab.wait_for_function(
                    """([exact, text]) => new Set(window.replayFrames.filter(
                           frame => frame.exact === exact && frame.message.includes(text[frame.surface])
                         ).map(frame => frame.surface)).size === 2""",
                    arg=args,
                )
                # The product records a separate, double-animation-frame viewport
                # witness. Keep the first matching revision only, never a scope
                # representative or a later response that happened to be ready.
                marks = await tab.evaluate("""async () => {
                    await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
                    return replayDelivery;
                }""")
                for sample in samples:
                    visible = await tab.evaluate(
                        """([exact, surface, text]) => window.replayFrames.find(frame =>
                             frame.exact === exact && frame.surface === surface &&
                             frame.message.includes(text))""",
                        [
                            exact(current),
                            sample["surface"],
                            expected_text[sample["surface"]],
                        ],
                    )
                    sample.update(
                        disposition="visible",
                        text=visible["message"],
                        source_at=command["source_at"],
                        ev=current["display"]["net_ev"],
                    )
                    sample["clocks"]["visible_ms"] = visible["at"]
                    clocks = sample["clocks"]
                    matching = next((item["detail"] for item in marks
                                     if item["name"] == f"predict-{sample['surface']}-visible"
                                     and current["revision"] in item["detail"]["revisions"]
                                     and item["detail"].get("response_at")
                                     and replay_ms(item["detail"]["response_at"]) <= visible["at"]), None)
                    sample["delivery"] = matching
                    if matching:
                        exact_row = next((quote for quote in matching.get("novig", ())
                                          if quote["revision"] == current["revision"]), {})
                        if exact_row.get("ready_at"):
                            clocks["ready_ms"] = replay_ms(exact_row["ready_at"])
                        for boundary in ("request", "served", "response"):
                            if value := matching.get(boundary + "_at"):
                                clocks[boundary + "_ms"] = replay_ms(value)
                    assert (
                        clocks["due_ms"]
                        <= clocks["dispatch_ms"]
                        <= clocks["received_ms"]
                    )
                    assert (
                        clocks["received_ms"]
                        <= clocks["admitted_ms"]
                        <= clocks["committed_ms"]
                    )
                    assert clocks["visible_ms"] >= clocks["committed_ms"]

                hits_before = event_hits(backend)
                desktop = await browser.new_context(
                    storage_state=state,
                    ignore_https_errors=True,
                    viewport=dict(width=1280, height=900),
                )
                try:
                    validation_tab = await desktop.new_page()
                    await validation_tab.add_init_script(
                        PAINTS + "(" + json.dumps(current["id"]) + ")"
                    )
                    await check_data(validation_tab, base, current)
                    assert (await validation_tab.goto(base + "/")).ok
                    desktop_row = validation_tab.locator(row_selector(current))
                    await desktop_row.get_by_role(
                        "button", name=re.compile(r"^Follow")
                    ).click()
                    await desktop_row.evaluate(
                        "element => element.scrollIntoView({block: 'center'})"
                    )
                    await check_view(
                        validation_tab, current, withdrawn=transition == "withdrawal"
                    )
                    if transition == "reprice":
                        report["stage"] = "stale_rejection"
                        # A fresh document removes the working Follow state before
                        # substituting the earlier real Dashboard response.
                        negative_tab = await desktop.new_page()
                        report["lifecycle"][
                            "stale_revision_negative"
                        ] = await negative_revision(
                            negative_tab, base, initial, current, initial_packet
                        )
                finally:
                    await desktop.close()
                assert event_hits(backend) == hits_before

                if transition == "reprice":
                    report["stage"] = "web_replacement"
                    before_identity = await poll(
                        lambda: runtime(backend), "collector before web replacement"
                    )
                    await tab.bring_to_front()
                    follow_reads = await tab.evaluate("window.replayFollowReads")
                    async with tab.expect_response(
                        lambda response: (
                            response.ok
                            and urlsplit(response.url).path
                            == "/api/research/dashboard-updates"
                        ),
                        timeout=30000,
                    ):
                        replacement = await backend.replace_web()
                    assert (
                        replacement["before"]
                        and replacement["before"] != replacement["after"]
                    )
                    after_identity = await poll(
                        lambda: runtime(backend), "collector after web replacement"
                    )
                    same = ("runtime_id", "owner_pid")
                    assert all(
                        collector[key] == before_identity[key] == after_identity[key]
                        for key in same
                    )
                    assert (await tab.request.get(base + "/api/health")).status == 200
                    await tab.wait_for_function(
                        "([count, revision]) => window.replayFollowReads > count && "
                        "window.replayFollow?.preview_offer?.revision === revision",
                        arg=[follow_reads, current["revision"]],
                        timeout=30000,
                    )
                    await check_view(tab, current)
                    report["lifecycle"]["web_replacement"] = dict(
                        web=replacement,
                        collector_before=before_identity,
                        collector_after=after_identity,
                        recovered_revision=current["revision"],
                        session_cookie_retained=True,
                    )
                    assert event_hits(backend) == hits_before

            report["stage"] = "original_and_accounting"
            assert await original.inner_text() == original_text
            async with tab.expect_download() as original_download:
                await tab.locator("#dashboard-followed-export").click()
            original_path = await (await original_download.value).path()
            assert original_path.read_bytes() == original_body
            renewed_original = await tab.request.get(export)
            assert (
                renewed_original.ok and await renewed_original.body() == original_body
            )
            history = await context.new_page()
            history_url = "/data?" + urlencode(
                dict(
                    market=initial["market_id"],
                    pull=initial["pull_id"],
                    offer=initial["id"],
                    revision=initial["revision"],
                    sport=initial["league"],
                    family=initial["family"],
                )
            )
            assert (await history.goto(base + history_url)).ok
            source = history.locator('details:has(summary:text-is("Source records"))')
            await source.get_by_text("Source records", exact=True).click()
            await expect(
                source.get_by_text("Published Dashboard EV", exact=True)
            ).to_be_visible()
            await expect(
                source.get_by_text("Published in Predict", exact=True)
            ).to_be_visible()
            original_ev = "+" + initial["display"]["net_ev"].lstrip("+")
            await expect(source.get_by_text(original_ev, exact=True)).to_be_visible()
            await expect(
                source.get_by_text("Captured sportsbook comparison", exact=True)
            ).to_be_visible()
            exact_export = source.get_by_role(
                "link", name="Export this exact observation"
            )
            link = await exact_export.get_attribute("href")
            assert parse_qs(urlsplit(link).query) == {
                key: [value] for key, value in named(initial).items()
            }
            async with history.expect_download() as downloaded:
                await exact_export.click()
            saved_path = await (await downloaded.value).path()
            assert saved_path.read_bytes() == original_body
            await history.close()
            await tab.bring_to_front()
            assert not external, external
            requests = event_hits(backend)
            assert [item.get("transition") for item in requests] == [
                "reprice",
                "withdrawal",
            ], requests
            reservations = ledger(backend)
            assert len(reservations) == 2 and all(
                item["charged"] == 1 for item in reservations
            ), reservations
            usages = [
                entry["used"]
                for entry in entries(backend.workdir / "provider-events.jsonl")
                if entry["kind"] == "usage"
            ]
            assert INITIAL_USAGE in usages and INITIAL_USAGE + 1 in usages
            report["lifecycle"].update(
                original=dict(
                    revision=initial["revision"],
                    text=original_text,
                    export_sha256=sha256(original_body).hexdigest(),
                ),
                accounting=dict(
                    event_requests=requests,
                    reservations=reservations,
                    reported_usage=usages,
                    passive_event_dispatches=0,
                ),
                viewport_widths=[390, 1280],
            )
        report.update(status="PASS", stage="complete")
        return report
    except BaseException as error:
        report["error"] = f"{type(error).__name__}: {error}"
        for sample in report["samples"]:
            if sample["disposition"] == "missing":
                try:
                    newer = await asyncio.to_thread(
                        newer_publication,
                        backend,
                        sample["offer_id"],
                        sample["offer_revision"],
                    )
                except Exception as diagnostic_error:
                    sample["supersession_check_error"] = type(diagnostic_error).__name__
                else:
                    if newer:
                        sample.update(
                            disposition="superseded", superseding_revision=newer
                        )
        raise
    finally:
        report["workload"] = workload.evidence()
        write_json(report_file, report)
