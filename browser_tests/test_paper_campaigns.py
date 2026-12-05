"""Owner can configure a week, compare EV screens and revise it without a CLI."""

import os
import re
from datetime import datetime, timezone
from fractions import Fraction
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from playwright.sync_api import expect, sync_playwright

from app.research.paper import money
from app.research.paper_campaigns import WIN_10_CAMPAIGN, analysis, configuration
from app.research.paper_depth import (
    VERSION as DEPTH_POLICY,
    summarize as summarize_depth,
)
from app.research.paper_results import _summary
from app.research.paper_venue_coverage import game_rows, summarize
from browser_tests.test_paper_results import FIRST, report
from browser_tests.test_research_workspace import research_http_fixture
from browser_tests.test_pregame_current import ASSETS
from tests.test_paper_campaigns import config, fixed_config, native_fixed_config, ticket


def test_default_experiments_shows_only_committed_paper_trades():
    campaign = dict(id='a' * 64, name='Win $25 · Official Liquidity')
    game = dict(title='Stetson at Miami (FL)', league='NCAAB', target_at='2026-12-05T21:50:00Z',
                pull_id='b' * 64, game_id='c' * 64, tickets=[dict(
                    label='Stetson', family='spread', line='28.5', venue='polymarket_us',
                    posted_odds='+245', ev='1143/10000', stake_usd='10.20')])
    responses = iter([[], [game], None])
    requests = []

    def serve(route):
        path = urlsplit(route.request.url).path
        if path.startswith('/view/current/'):
            route.fulfill(path=ASSETS / Path(path).name)
        elif path == '/experiments':
            route.fulfill(path=ASSETS / 'experiment-workspace.html')
        elif path == '/api/research/workspace/paper-trades':
            requests.append(path)
            rows = next(responses)
            if rows is None:
                route.fulfill(status=503, json={'error':'Busy'})
            else:
                route.fulfill(json=dict(rows=rows, campaign=campaign, campaigns=[campaign], has_next=False))
        else:
            if path.startswith('/api/research/workspace/'):
                requests.append(path)
            route.fulfill(status=404)

    with research_http_fixture(serve) as base, sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport=dict(width=390, height=844))
        page.clock.install()
        page.goto(base + '/experiments')
        expect(page.get_by_text('No T−10 paper trades recorded yet.')).to_be_visible()
        expect(page.get_by_role('link', name='Open experiment audit')).to_have_attribute(
            'href', f"/experiments?campaign={campaign['id']}&view=audit")
        page.clock.fast_forward(11000)
        rows = page.get_by_role('list', name='Recorded paper trades')
        for value in ('Stetson at Miami (FL)', 'Stetson +28.5', '+245', '11.43% EV', '$10.20'):
            expect(rows).to_contain_text(value)
        assert page.locator('body').evaluate('(body) => body.scrollWidth') == 390
        page.clock.fast_forward(11000)
        expect(page.locator('#experiments-status')).to_contain_text('Showing the last saved paper trades.')
        expect(rows).to_contain_text('Stetson at Miami (FL)')
        assert requests == ['/api/research/workspace/paper-trades'] * 3
        browser.close()


def test_prepared_landing_keeps_loading_unavailable_and_empty_distinct():
    replies = iter([
        dict(snapshot_state='preparing'),
        dict(snapshot_state='unavailable'),
        dict(snapshot_state='ready', snapshot_version='a', campaigns=[], result=None),
    ])

    def serve(route):
        path = urlsplit(route.request.url).path
        if path.startswith('/view/current/'):
            route.fulfill(path=ASSETS / Path(path).name)
        elif path == '/experiments':
            route.fulfill(path=ASSETS / 'experiment-workspace.html')
        elif path == '/api/research/workspace/landing':
            route.fulfill(json=next(replies))
        else:
            route.fulfill(status=404)

    with research_http_fixture(serve) as base, sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport=dict(width=390, height=844))
        page.clock.install()
        page.goto(base + '/experiments?view=by-day')
        view = page.locator('#experiment-view')
        status = page.locator('#experiments-status')
        expect(status).to_have_text('Preparing campaign results…')
        expect(view).to_have_attribute('aria-busy', 'true')
        expect(view.locator('.landing-skeleton')).to_have_attribute('aria-hidden', 'true')

        page.clock.fast_forward(11000)
        expect(status).to_have_text('Campaign results are temporarily unavailable.')
        expect(view.locator('.landing-skeleton')).to_have_count(0)
        retry = page.get_by_role('button', name='Retry results')
        retry.focus()
        expect(retry).to_have_css('outline-style', 'solid')
        retry.press('Enter')

        empty = page.get_by_role('heading', name='No active experiments')
        expect(empty).to_be_visible()
        expect(empty).to_be_focused()
        expect(page.get_by_role('link', name='Create experiment')).to_be_visible()
        expect(view).to_have_attribute('aria-busy', 'false')
        expect(view.locator('.landing-skeleton')).to_have_count(0)
        expect(retry).to_have_count(0)
        browser.close()


def test_prepared_overview_and_by_day_share_saved_failure_and_visible_decisions():
    started = '2026-12-04T00:50:00Z'
    built = '2026-12-05T01:49:00Z'
    checked = '2026-12-05T01:48:29Z'
    saved_at = '2026-12-04T23:53:29Z'
    campaign_id = 'a' * 64
    campaign = dict(configuration(native_fixed_config()), id=campaign_id)
    coverage = dict(tracked=45, usable=2, blocked=38, pending=5)
    summary = _summary([])
    day = dict(date='2026-12-04', state='failed', replay_error='replay_research_retention_full', checked_at=checked,
               saved=dict(saved_at=saved_at, run_id='b'*64, summary=summary, **coverage),
               decisions=dict(evidence_failure=10))
    result = dict(campaign_id=campaign_id, mode='fixed_profit', variant='best_venue', start='2026-12-03',
                  end='2026-12-04', days=[day], saved_summary=summary, saved_days=1, coverage=coverage,
                  saved_reasons=[['official_executable_depth_unavailable', 38]],
                  live=dict(since=started, counts=dict(evidence_failure=10),
                            reasons=[['fee_schedule_unverified', 10]], preview=[]))
    frames = [dict(snapshot_state='ready', snapshot_version='a', snapshot_built_at=built,
                   campaigns=[campaign], result=result)]
    reads = []

    def serve(route):
        address = urlsplit(route.request.url)
        path = address.path
        if path.startswith('/view/current/'):
            route.fulfill(path=ASSETS / Path(path).name)
        elif path == '/experiments':
            route.fulfill(path=ASSETS / 'experiment-workspace.html')
        elif path == '/api/research/workspace/landing':
            version = parse_qs(address.query).get('version', [None])[0]
            reads.append((path, version))
            if version == frames[-1]['snapshot_version'] and frames[-1]['snapshot_state'] == 'ready':
                route.fulfill(status=304)
            else:
                route.fulfill(json=frames[-1])
        else:
            if path.startswith('/api/research/workspace/'):
                reads.append((path, None))
            route.fulfill(status=404)

    with research_http_fixture(serve) as base, sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        phone = browser.new_page(viewport=dict(width=390, height=844))
        phone.clock.install()
        phone.goto(base + '/experiments?view=audit')
        outcome = phone.get_by_role('region', name='Campaign outcome')
        expect(outcome.get_by_text('No paper trades selected')).to_be_visible()
        expect(outcome).to_contain_text('2 of 45 games with usable inputs · 38 blocked games · 5 games awaiting capture')
        expect(outcome).to_contain_text('0 verified passes')
        expect(outcome).to_contain_text('Research retention is full')
        expect(outcome).to_contain_text('earlier result saved Dec 4, 6:53 PM EST')
        assert phone.locator('body').evaluate('(body) => body.scrollWidth') == 390

        desktop = browser.new_page(viewport=dict(width=1280, height=850))
        desktop.goto(base + '/experiments?view=by-day')
        row = desktop.get_by_role('region', name='Results by date').get_by_role('row').last
        expect(row).to_contain_text('Replay failed · Research retention is full')
        expect(row).to_contain_text('Earlier result saved Dec 4, 6:53 PM EST')
        expect(desktop.get_by_text('Rolling capture health')).to_be_hidden()

        response = dict(frames[-1], snapshot_version='b', result=dict(result,
                        live=dict(result['live'], counts=dict(result['live']['counts'], **{'pass': 1}))))
        frames.append(response)
        phone.clock.fast_forward(11000)
        expect(outcome).to_contain_text('1 verified pass')
        frames.append(dict(response, snapshot_state='delayed'))
        phone.clock.fast_forward(11000)
        expect(phone.get_by_role('status').filter(has_text='Refresh delayed')).to_be_visible()
        expect(outcome).to_contain_text('earlier result saved Dec 4, 6:53 PM EST')
        frames.append(response)
        phone.clock.fast_forward(11000)
        expect(phone.get_by_role('status').filter(has_text='Refresh delayed')).to_be_hidden()
        expect(outcome).to_contain_text('1 verified pass')
        assert reads == [('/api/research/workspace/landing', version) for version in (None, None, 'a', 'b', 'b')]
        browser.close()


def test_capture_health_shows_issues_and_keeps_the_last_audit_through_refresh_failure():
    endpoint = "/api/research/workspace/campaigns"
    campaign_id, run_id, game_id = "a" * 64, "b" * 64, "d" * 64
    start, cutoff, end = (
        "2026-11-29T21:00:00Z",
        "2026-11-30T20:50:00Z",
        "2026-11-30T21:00:00Z",
    )
    deadline = "2026-11-30T20:51:00Z"
    saved = dict(
        configuration(
            native_fixed_config(retained_replay_start_at="2026-11-29T11:50:00-05:00")
        ),
        id=campaign_id,
    )
    counts = dict(
        tracked=4, healthy=1, issues=1, open=1, cancelled=1, pending_evidence=1
    )
    sportsbook_gap = dict(
        game_id=game_id,
        title="Chicago Bulls at Miami Heat",
        source="sportsgameodds",
        state="sportsbook_gap",
        reason="sgo_provider_interval_limit",
        detail="sportsbook_refused",
        saved_state="published",
        run_id=run_id,
        game_date="2026-11-30",
    )
    native_gap = dict(
        game_id="e" * 64,
        title="Vegas Golden Knights at Seattle Kraken",
        state="native_gap",
        reason="official_depth_receipt_unavailable",
        saved_state="unavailable",
    )
    health = dict(
        available=True,
        campaign_id=campaign_id,
        hours=24,
        as_of=end,
        window=dict(start_at=start, end_at=end),
        counts=counts,
        empty=False,
        venue_evidence=dict(
            novig=dict(audited_games=1, observed_candidates=9),
            kalshi=dict(
                audited_games=1, observed_candidates=3, source_gaps=dict(stale=1)
            ),
        ),
        groups=[
            dict(
                target_at=cutoff,
                deadline_at=deadline,
                counts=counts,
                examples=[sportsbook_gap],
            )
        ],
        truncated=dict(groups=False, examples=False, counts=False),
    )
    older = dict(
        target_at="2026-11-29T20:50:00Z", counts=dict(issues=1), examples=[native_gap]
    )
    week = dict(
        health,
        hours=168,
        window=dict(start_at="2026-11-23T21:00:00Z", end_at=end),
        counts=dict(counts, issues=2, tracked=5),
        groups=[*health["groups"], older],
        truncated=dict(groups=False, examples=True, counts=False),
    )
    empty = dict(
        week,
        empty=True,
        counts=dict(tracked=0, healthy=0, issues=0, open=0, cancelled=0),
        groups=[],
        venue_evidence={},
        truncated={},
    )
    responses = {
        24: iter([(200, health), (503, {})]),
        168: iter([(200, week), (503, {}), (200, empty)]),
    }
    first_decision_base = dict(
        schedule_id="a" * 64,
        target_at=cutoff,
        deadline_at=deadline,
        decision_deadline_at="2026-11-30T20:51:30Z",
        decided_at="2026-11-30T20:50:32Z",
    )
    decisions = [
        dict(
            first_decision_base,
            game_id="b" * 64,
            title="Houston at Oklahoma City",
            state="evidence_failure",
            reason="fee_schedule_unverified",
        ),
        dict(
            first_decision_base,
            game_id="c" * 64,
            title="New Orleans at Minnesota",
            state="source_failure",
            reason="research_retention_capacity_before_dispatch",
        ),
    ]
    reads = []

    def serve(route):
        address = urlsplit(route.request.url)
        path = address.path
        if path == "/experiments":
            route.fulfill(path=ASSETS / "experiment-workspace.html")
        elif path.startswith("/view/current/"):
            route.fulfill(path=ASSETS / Path(path).name)
        elif path == "/api/workspace/collection":
            route.fulfill(json={})
        elif path == endpoint:
            route.fulfill(json=dict(campaigns=[saved]))
        elif path == f"{endpoint}/{campaign_id}/capture-health":
            hours = int(parse_qs(address.query)["hours"][0])
            reads.append(hours)
            status, report = next(responses[hours])
            route.fulfill(status=status, json=report)
        elif path == f"{endpoint}/{campaign_id}/first-decisions":
            route.fulfill(json=dict(campaign_id=campaign_id, decisions=decisions))
        elif path.endswith("/trades"):
            route.fulfill(
                json=dict(
                    trades=[],
                    summary=dict(tickets=0),
                    capture_counts=dict(partial=1, pending=2),
                )
            )
        elif path == f"{endpoint}/{campaign_id}":
            route.fulfill(json=dict(days=[], mode="fixed_profit"))
        else:
            route.fulfill(status=404)

    with research_http_fixture(serve) as base, sync_playwright() as runtime:
        browser = runtime.chromium.launch(
            executable_path=os.getenv("PREDICT_CI_CHROMIUM")
        )
        page = browser.new_page(viewport={"width": 390, "height": 850})
        page.clock.install()
        page.goto(f"{base}/experiments?campaign={campaign_id}&view=trades")
        first = page.get_by_role("region", name="First paper decisions")
        expect(first).to_have_count(0)
        expect(page.get_by_role("group", name="Campaign results")).to_contain_text(
            "Some games lacked the evidence needed to qualify"
        )
        expect(page.locator(".experiment-coverage-note")).to_contain_text(
            "1 with incomplete trade evidence · 2 awaiting capture"
        )
        await_audit = page.get_by_role('region', name='T−10 capture health')
        expect(await_audit).to_have_count(0)
        page.goto(f"{base}/experiments?campaign={campaign_id}&view=audit")
        first = page.get_by_role("region", name="First paper decisions")
        expect(first.get_by_role("status")).to_contain_text(
            "0 paper trades · 0 verified passes · 1 lacked evidence · 1 sportsbook capture failure"
        )
        expect(first.get_by_text("Houston at Oklahoma City")).to_be_hidden()
        first.get_by_text("Why games were skipped").click()
        expect(
            first.get_by_text("Venue fee could not be verified", exact=False)
        ).to_be_visible()
        expect(
            first.get_by_text(
                "Research storage limit reached before capture", exact=False
            )
        ).to_be_visible()
        panel = page.get_by_role("region", name="T−10 capture health")
        expect(panel.get_by_role("status")).to_contain_text("1 capture gap")
        expect(panel.get_by_role("status")).to_contain_text("1 awaiting saved evidence")
        expect(panel).to_contain_text("Chicago Bulls at Miami Heat")
        expect(panel).to_contain_text("SportsGameOdds sportsbook references")
        expect(panel).to_contain_text("SportsGameOdds provider limit reached")
        expect(panel).to_contain_text("Capture deadline Nov 30, 2026, 3:51:00 PM EST")
        expect(panel.get_by_role("link", name="Open saved game")).to_have_attribute(
            "href", re.compile(f"run={run_id}.*game={game_id}")
        )
        expect(
            panel.get_by_role("link", name="Open capture audit JSON")
        ).to_have_attribute("href", re.compile(r"capture-health\?hours=24$"))
        panel.get_by_text("Venue coverage in this window", exact=True).click()
        venue_rows = panel.get_by_role("region", name="Venue capture coverage by range")
        expect(venue_rows.get_by_role("row").filter(has_text="Kalshi")).to_contain_text(
            "Stale · 1 game"
        )
        expect(venue_rows.get_by_role("row").filter(has_text="Novig")).to_contain_text(
            "9"
        )

        panel.get_by_label("Capture history").select_option("168")
        expect(panel.get_by_role("status")).to_contain_text("2 capture gaps")
        expect(panel).to_contain_text("Vegas Golden Knights at Seattle Kraken")
        expect(panel).to_contain_text("Official book receipt unavailable")
        expect(panel).to_contain_text("report reached its display limit")
        expect(
            panel.get_by_role("link", name="Open capture audit JSON")
        ).to_have_attribute("href", re.compile(r"capture-health\?hours=168$"))

        page.clock.fast_forward(30_100)
        expect(panel).to_contain_text("Showing the last successful audit")
        expect(panel.get_by_role("status")).to_contain_text("2 capture gaps")
        page.clock.fast_forward(30_100)
        expect(panel.get_by_role("status")).to_contain_text(
            "No tracked games reached a T−10 check"
        )
        expect(
            panel.get_by_text("Showing the last successful audit", exact=False)
        ).to_be_hidden()

        page.get_by_role("link", name="Games and coverage", exact=True).click()
        expect(panel).to_have_count(0)
        assert reads == [24, 168, 168, 168]
        browser.close()


@pytest.mark.parametrize(
    ("engine", "device", "width"),
    [
        pytest.param("chromium", None, 390, id="chromium-phone"),
        pytest.param("webkit", "iPhone 15", 393, id="webkit-iphone-15"),
        pytest.param("webkit", "iPhone 13 Mini", 320, id="webkit-narrow"),
    ],
)
def test_official_campaign_shows_same_game_venue_coverage_before_results(
    engine, device, width
):
    endpoint = "/api/research/workspace"
    campaign_id, run_id = "a" * 64, "b" * 64
    day, title = "2026-11-29", "Test Away at Test Home"
    saved = dict(configuration(native_fixed_config()), id=campaign_id)
    entry = dict(
        game_id="test-game",
        title=title,
        status="captured",
        native_depth_status="official_depth_replayed",
        target_at=f"{day}T20:50:00Z",
        native_source_gaps={
            "prophetx": "prophetx_production_affiliate_key_and_tournament_ids_required",
            "polymarket_us:spread": "throttled",
        },
        native_retention_audit=dict(
            venues={
                "novig": dict(
                    observed_candidates=4,
                    full_size_in_band_candidates=2,
                    qualifying_candidates=1,
                    exclusions={},
                ),
                "kalshi": dict(
                    observed_candidates=3,
                    full_size_in_band_candidates=2,
                    qualifying_candidates=0,
                    exclusions={"stale": 1},
                    control_exclusion_reason="net_ev_below_minimum",
                ),
                "polymarket_us": dict(
                    observed_candidates=3,
                    full_size_in_band_candidates=0,
                    qualifying_candidates=0,
                    exclusions={"throttled": 3},
                ),
            }
        ),
    )
    selection = dict(game_id=entry["game_id"], venue="novig")
    games = list(game_rows([entry], [selection], [selection]))
    summary = summarize(games)

    def serve(route):
        path = urlsplit(route.request.url).path
        if path == "/experiments":
            route.fulfill(path=ASSETS / "experiment-workspace.html")
        elif path.startswith("/view/current/"):
            route.fulfill(path=ASSETS / Path(path).name)
        elif path == "/api/workspace/collection":
            route.fulfill(json={})
        elif path == f"{endpoint}/campaigns":
            route.fulfill(json=dict(campaigns=[saved]))
        elif path.endswith("/trades"):
            route.fulfill(json=dict(trades=[], venue_coverage=summary))
        elif "/days/" in path:
            route.fulfill(
                json=dict(
                    config=saved,
                    modes=dict(fixed_profit=dict(run_id=run_id, snapshots=[])),
                )
            )
        elif path.endswith("/results"):
            route.fulfill(json=dict(status=dict(state="collecting")))
        elif path == f"{endpoint}/runs/{run_id}":
            route.fulfill(
                json=dict(
                    run=dict(id=run_id, date=day),
                    definition=dict(
                        campaign_id=campaign_id, sizing_mode="fixed_profit"
                    ),
                    report=dict(
                        policy=saved, portfolios=dict(best_venue=dict(count=1))
                    ),
                    venue_coverage=dict(summary=summary, games=games),
                )
            )
        else:
            route.fulfill(status=404)

    def expect_coverage_fits(section):
        assert section.evaluate("""section => {
          const right = section.getBoundingClientRect().right;
          const text = document.createTreeWalker(section.querySelector('tbody'), NodeFilter.SHOW_TEXT);
          const range = document.createRange();
          while (text.nextNode()) {
            range.selectNodeContents(text.currentNode);
            if ([...range.getClientRects()].some(rect => rect.right > right + 1)) return false;
          }
          return section.scrollWidth <= section.clientWidth + 1 && right <= innerWidth;
        }""")

    with research_http_fixture(serve) as base, sync_playwright() as runtime:
        browser_type = getattr(runtime, engine)
        if engine == "webkit" and not Path(browser_type.executable_path).exists():
            pytest.skip("WebKit is unavailable in the Chromium-only browser lane")
        executable_path = (
            os.getenv("PREDICT_CI_CHROMIUM") if engine == "chromium" else None
        )
        browser = browser_type.launch(executable_path=executable_path)
        page = browser.new_page(
            **{
                **(
                    runtime.devices[device]
                    if device
                    else {"is_mobile": True, "has_touch": True}
                ),
                "viewport": {"width": width, "height": 850},
                "color_scheme": "dark",
            }
        )
        page.goto(f"{base}/experiments?campaign={campaign_id}&view=trades")
        page.get_by_text("Review coverage", exact=True).click()
        aggregate = page.get_by_role("region", name="Venue coverage summary")
        expect(
            aggregate.get_by_role("row", name=re.compile("Novig"))
            .get_by_role("cell")
            .nth(4)
        ).to_have_text("1")
        expect(
            aggregate.get_by_role("row", name=re.compile("Polymarket US"))
        ).to_contain_text("Throttled · 3 sides")
        expect_coverage_fits(aggregate)
        exclusions = aggregate.get_by_role("row", name=re.compile("ProphetX")).locator(
            "details"
        )
        exclusions.locator("summary").click()
        expect(exclusions.get_by_role("listitem")).to_have_text(
            "Production affiliate key and tournament IDs required · 1 game"
        )
        expect_coverage_fits(aggregate)
        page.goto(
            f"{base}/experiments?campaign={campaign_id}&view=daily&ledger_view=games&date={day}"
        )
        page.get_by_text("Compare venues for a game").click()
        page.get_by_role("link", name=title, exact=True).click()
        details = page.get_by_role("region", name="Same-game venue coverage")
        expect(
            page.get_by_role("heading", name=f"Venue coverage for {title}")
        ).to_be_visible()
        expect(details.get_by_role("row", name=re.compile("Kalshi"))).to_contain_text(
            "Below EV floor"
        )
        expect(
            details.get_by_role("row", name=re.compile("Polymarket US"))
        ).to_contain_text("No usable full-size offer")
        expect(
            details.get_by_role("row", name=re.compile("Polymarket US"))
        ).to_contain_text("Spread · Throttled")
        expect(details.get_by_role("row", name=re.compile("ProphetX"))).to_contain_text(
            "Production affiliate key and tournament IDs required"
        )
        expect_coverage_fits(details)
        browser.close()


def test_active_experiments_picker_keeps_retired_campaigns_in_history():
    endpoint = "/api/research/workspace/campaigns"
    retired = dict(
        configuration(fixed_config(name="Retired Win $10")),
        id="a" * 64,
        retirement=dict(cutoff_at="2026-11-28T20:00:00Z"),
    )
    active = dict(
        configuration(
            fixed_config(name="Win $25 · Native Liquidity", target_profit_usd="25")
        ),
        id="b" * 64,
    )
    scheduled = dict(
        configuration(fixed_config(name="Retires later")),
        id="c" * 64,
        retirement=dict(cutoff_at="2026-11-28T23:00:00Z"),
    )
    campaigns = [retired, active, scheduled]

    def serve(route):
        path = urlsplit(route.request.url).path
        if path == "/experiments":
            route.fulfill(path=ASSETS / "experiment-workspace.html")
        elif path.startswith("/view/current/"):
            route.fulfill(path=ASSETS / Path(path).name)
        elif path == "/api/workspace/collection":
            route.fulfill(json={})
        elif path == endpoint:
            route.fulfill(json=dict(campaigns=campaigns))
        elif path in {f"{endpoint}/{campaign['id']}/trades" for campaign in campaigns}:
            route.fulfill(json=dict(trades=[]))
        else:
            route.fulfill(status=404)

    with research_http_fixture(serve) as base, sync_playwright() as runtime:
        browser = runtime.chromium.launch(
            executable_path=os.getenv("PREDICT_CI_CHROMIUM")
        )
        page = browser.new_page(viewport={"width": 390, "height": 850})
        page.clock.set_fixed_time(datetime(2026, 11, 28, 22, tzinfo=timezone.utc))
        page.goto(f"{base}/experiments?view=trades")
        picker = page.get_by_label("Experiment", exact=True)
        expect(picker).to_have_value(active["id"])
        expect(picker.get_by_role("option")).to_have_text(
            [active["name"], scheduled["name"]]
        )
        picker.select_option(scheduled["id"])
        expect(page.get_by_text("Retirement scheduled ·", exact=False)).to_be_visible()

        page.clock.set_fixed_time(datetime(2026, 11, 28, 23, tzinfo=timezone.utc))
        page.goto(f"{base}/experiments?view=trades")
        expect(page.get_by_role("heading", name=active["name"])).to_be_visible()
        expect(picker).to_have_count(0)
        expect(page.get_by_role("link", name="Edit experiment")).to_be_visible()
        page.get_by_text("History & evidence", exact=True).click()
        page.get_by_text("Retired experiments", exact=True).click()
        expect(
            page.get_by_role("link", name=scheduled["name"], exact=True)
        ).to_be_visible()
        page.get_by_role("link", name=retired["name"], exact=True).click()
        expect(page.get_by_role("heading", name=retired["name"])).to_be_visible()
        expect(page.get_by_text("Retired ·", exact=False)).to_be_visible()
        expect(page.get_by_role("link", name="Edit experiment")).to_have_count(0)

        page.goto(
            f"{base}/experiments?campaign={retired['id']}&variant=all_venues&mode=kelly"
        )
        expect(page.get_by_label("Sizing", exact=True)).to_have_value("kelly")
        expect(page.get_by_label("Portfolio", exact=True)).to_have_value("all_venues")
        page.get_by_role("link", name="Back to active experiments").click()
        expect(page.get_by_role("heading", name=active["name"])).to_be_visible()

        campaigns.remove(active)
        page.reload()
        expect(page.get_by_text("No active experiments.", exact=True)).to_be_visible()
        expect(page.get_by_role("link", name="Create experiment")).to_be_visible()
        page.get_by_text("Retired experiments", exact=True).click()
        expect(
            page.get_by_role("link", name=retired["name"], exact=True)
        ).to_be_visible()
        browser.close()


def test_create_all_sports_with_an_exclusive_alternate_price_cutoff():
    endpoint = "/api/research/workspace/campaigns"
    identity = "d" * 64
    saved = []

    def serve(route):
        target = urlsplit(route.request.url)
        if target.path == "/experiments":
            route.fulfill(path=ASSETS / "experiment-workspace.html")
        elif target.path.startswith("/view/current/"):
            route.fulfill(path=ASSETS / Path(target.path).name)
        elif target.path == "/api/workspace/collection":
            route.fulfill(json={})
        elif target.path == endpoint and route.request.method == "POST":
            saved.append(dict(configuration(route.request.post_data_json), id=identity))
            route.fulfill(json=saved[-1])
        elif target.path == endpoint:
            route.fulfill(json=dict(campaigns=saved))
        elif target.path == f"{endpoint}/{identity}":
            route.fulfill(json=dict(days=[], mode="fixed_profit"))
        elif target.path == f"{endpoint}/{identity}/trades":
            route.fulfill(json=dict(trades=[]))
        else:
            route.fulfill(status=404)

    with research_http_fixture(serve) as base, sync_playwright() as runtime:
        browser = runtime.chromium.launch(
            executable_path=os.getenv("PREDICT_CI_CHROMIUM")
        )
        page = browser.new_page(viewport={"width": 390, "height": 850})
        page.goto(f"{base}/experiments?view=create")
        page.get_by_label("Experiment name").fill("Win $25 · All sports")
        page.get_by_label("Game scope").select_option("all-sports")
        page.get_by_label("First game date").fill("2026-11-23")
        page.get_by_label("Last game date").fill("2026-12-07")
        alternate = page.get_by_label("Alternate-line odds below", exact=False)
        expect(alternate).to_be_hidden()
        page.get_by_label("Eligible markets").select_option("main_spreads_totals")
        alternate.fill("+400")
        page.get_by_label("Target win profit ($)").fill("25")
        page.get_by_label("Minimum stake ($)").fill("")
        page.get_by_label("Best venue only").uncheck()
        page.get_by_role("button", name="Review", exact=True).click()
        preview = page.get_by_role("region", name="Review experiment")
        expect(preview).to_contain_text("alternates priced below +400")
        expect(preview).to_contain_text("No minimum")
        page.get_by_role("button", name="Save and run").click()
        expect(page).to_have_url(re.compile(f"campaign={identity}&variant=all_venues$"))
        expect(page.get_by_role("heading", name="Win $25 · All sports")).to_be_visible()
        assert saved[0]["start_date"] == "2026-11-23"
        assert saved[0]["end_date"] == "2026-12-07"
        assert saved[0]["minimum_ev"] == "1/25"
        assert saved[0]["target_profit_usd"] == "25"
        assert saved[0]["alternate_odds_below"] == "400"
        assert saved[0]["portfolios"] == ["all_venues"]
        assert "minimum_stake_usd" not in saved[0] and "portfolio_rule" not in saved[0]
        browser.close()


def test_win25_depth_companion_preserves_quote_campaign_and_shows_capacity():
    endpoint = "/api/research/workspace/campaigns"
    day, original_id, depth_id = "2026-11-23", "e" * 64, "f" * 64
    original_config = fixed_config(
        name="Win $25 · All sports",
        end_date=day,
        scope="all-sports",
        market_scope="main_spreads_totals",
        alternate_odds_below="400",
        target_profit_usd="25",
        kelly_comparison=False,
        portfolios=["best_venue"],
        portfolio_rule="main_first_one_per_game",
    )
    for field in ("kelly_multiplier", "reference_bankroll_usd"):
        original_config.pop(field)
    original = dict(configuration(original_config), id=original_id)
    campaigns = [original]
    partial = dict(
        status="partial_size",
        eligible=False,
        reason=None,
        intended_stake_usd="25/3",
        available_native_quantity="2000",
        available_purchase_usd="5",
        available_gross_win_profit_usd="15",
    )
    pick = dict(
        frozen_quote_id="frozen quote",
        venue="novig",
        family="spread",
        portfolio_selection=dict(line_role="alternate", distance_points="6"),
        posted_odds="+300",
        cash_commitment_usd="25/3",
        expected_profit_exact_usd="1",
        depth=partial,
    )
    observation = dict(
        game_date=day,
        game_title="Away at Home",
        label="Home",
        line="-16.5",
        venue="novig",
        posted_odds="+300",
        depth=partial,
    )
    analysis_data = summarize_depth(
        [
            dict(
                status="captured",
                depth_receipt_id="decision",
                depth_comparison=dict(
                    picks=dict(
                        quoted=pick,
                        novig_band=None,
                        no_novig_alternates=None,
                        depth=None,
                    ),
                    quoted_candidates=1,
                    depth_candidates=1,
                    main_line_control=None,
                ),
            )
        ]
    )
    bundle = dict(
        trades=[], depth_analysis=analysis_data, depth_candidates=[observation]
    )
    published = dict(
        date=day,
        capture_state="retained",
        state="published",
        result_state="no_selected_tickets",
        depth_analysis=analysis_data,
    )

    def serve(route):
        path = urlsplit(route.request.url).path
        if path == "/experiments":
            route.fulfill(path=ASSETS / "experiment-workspace.html")
        elif path.startswith("/view/current/"):
            route.fulfill(path=ASSETS / Path(path).name)
        elif path == "/api/workspace/collection":
            route.fulfill(json={})
        elif path == endpoint and route.request.method == "POST":
            body = route.request.post_data_json
            assert "supersedes" not in body
            campaigns.append(dict(configuration(body), id=depth_id))
            route.fulfill(json=campaigns[-1])
        elif path == endpoint:
            route.fulfill(json=dict(campaigns=campaigns))
        elif path == f"{endpoint}/{depth_id}/trades":
            route.fulfill(json=bundle)
        elif path == f"{endpoint}/{depth_id}":
            route.fulfill(
                json=dict(
                    mode="fixed_profit",
                    days=[published],
                    depth_analysis=analysis_data,
                    as_of="2026-11-24T05:00:00Z",
                )
            )
        else:
            route.fulfill(status=404)

    with research_http_fixture(serve) as base, sync_playwright() as runtime:
        browser = runtime.chromium.launch(
            executable_path=os.getenv("PREDICT_CI_CHROMIUM")
        )
        page = browser.new_page(viewport={"width": 390, "height": 850})
        page.goto(f"{base}/experiments?campaign={original_id}&view=revise")
        page.get_by_label("Experiment name").fill("Win $25 public book pilot")
        page.get_by_label("Paper execution").select_option(DEPTH_POLICY)
        page.get_by_role("button", name="Review", exact=True).click()
        preview = page.get_by_role("region", name="Review experiment")
        expect(preview).to_contain_text("NCAAB full-game spreads and totals")
        expect(preview).to_contain_text("separate experiment alongside the original")
        page.get_by_role("button", name="Save and run").click()
        expect(
            page.get_by_role("heading", name="Public book comparison")
        ).to_be_visible()
        assert campaigns[-1]["leagues"] == ["NCAAB"]
        assert campaigns[0]["id"] == original_id
        expect(
            page.get_by_text("0 of 1 quoted picks had full displayed size", exact=False)
        ).to_be_visible()
        page.get_by_text("Public book observations (1)", exact=True).click()
        row = page.get_by_role("row", name=re.compile("Away at Home"))
        expect(row).to_contain_text("Partial size")
        expect(row).to_contain_text("2000")
        expect(
            page.get_by_role("link", name="Export trades and public book evidence")
        ).to_have_attribute("href", re.compile(r"/trades\?.*export=1$"))
        page.get_by_role("link", name="Results by day").click()
        expect(
            page.get_by_role("columnheader", name="Full size / quoted picks")
        ).to_be_visible()
        expect(
            page.get_by_role("row", name=re.compile("Nov 23, 2026"))
        ).to_contain_text("0 / 1")
        browser.close()


def test_win10_campaign_to_date_and_day_results_show_only_fixed_profit():
    day = "2026-11-24"
    other, fixed_run, kelly_run, grade = (character * 64 for character in "abcd")
    config = configuration(fixed_config(name="Win $10 campaign"))
    campaigns = [
        dict(config, id=WIN_10_CAMPAIGN),
        dict(config, id=other, name="Paired experiment"),
    ]
    result = analysis([ticket("trade", ".08")], config["bucket_edges"], "best_venue")
    endpoint = "/api/research/workspace/campaigns"
    run_path = f"/api/research/workspace/runs/{fixed_run}"
    saved_report = report(FIRST)
    export = f"{run_path}/results?variant=best_venue&version={grade}&export=report"

    def serve(route):
        path = urlsplit(route.request.url).path
        if path == "/experiments":
            route.fulfill(path=ASSETS / "experiment-workspace.html")
        elif path.startswith("/view/current/"):
            route.fulfill(path=ASSETS / Path(path).name)
        elif path == "/api/workspace/collection":
            route.fulfill(json=dict(state="Collecting"))
        elif path == endpoint:
            route.fulfill(json=dict(campaigns=campaigns))
        elif path == run_path:
            route.fulfill(
                json=dict(
                    run=dict(id=fixed_run, date=day),
                    definition=dict(
                        campaign_id=WIN_10_CAMPAIGN, sizing_mode="fixed_profit"
                    ),
                    report=dict(
                        policy=dict(execution="paper_only"),
                        portfolios=saved_report["portfolios"],
                    ),
                )
            )
        elif path == f"{run_path}/results":
            route.fulfill(
                json=dict(
                    report=saved_report,
                    version=dict(id=grade),
                    status=dict(state="graded"),
                    links=dict(report=export),
                )
            )
        elif path.startswith(endpoint + "/") and "/days/" in path:
            records = {
                mode: dict(
                    run_id=run,
                    result_state="graded",
                    result_id=grade,
                    analysis=result,
                    snapshots=[dict(id=run, recorded_at=f"{day}T23:00:00Z")],
                )
                for mode, run in (("fixed_profit", fixed_run), ("kelly", kelly_run))
            }
            route.fulfill(json=dict(config=config, modes=records))
        elif path.endswith("/trades"):
            route.fulfill(json=dict(trades=[]))
        elif path.startswith(endpoint + "/"):
            query = parse_qs(urlsplit(route.request.url).query)
            assert query["comparison"] == ["0"]
            mode, variant = query["mode"][0], query["variant"][0]
            published = dict(
                date=day,
                run_id=fixed_run,
                result_state="graded",
                analysis=result,
                selection=dict(
                    tickets=1,
                    stake_usd="10.00",
                    expected_profit_usd="0.80",
                    expected_roi_percent="8.00",
                ),
            )
            waiting = dict(
                date="2026-11-25",
                run_id="e" * 64,
                result_pending=True,
                selection=dict(
                    tickets=1,
                    stake_usd="20.00",
                    expected_profit_usd="2.20",
                    expected_roi_percent="11.00",
                ),
            )
            route.fulfill(
                json=dict(
                    mode=mode,
                    as_of="2026-11-25T20:00:00Z",
                    days=[
                        published,
                        waiting,
                        dict(date="2026-11-26", replay_state="scheduled"),
                    ],
                    selection=dict(
                        tickets=2,
                        stake_usd="30.00",
                        expected_profit_usd="3.00",
                        expected_roi_percent="10.00",
                    ),
                    weekly=result,
                    variant=variant,
                )
            )
        else:
            route.fulfill(status=404)

    with research_http_fixture(serve) as base, sync_playwright() as runtime:
        browser = runtime.chromium.launch(
            executable_path=os.getenv("PREDICT_CI_CHROMIUM")
        )
        page = browser.new_page(viewport={"width": 390, "height": 850})
        page.goto(f"{base}/experiments?view=trades")
        expect(
            page.get_by_role("link", name="All trades", exact=True)
        ).to_have_attribute("aria-current", "page")
        page.get_by_role("link", name="Results by day", exact=True).click()
        dates = page.get_by_role("region", name="Results by date")
        expect(dates.locator("tbody tr")).to_have_count(2)
        expect(dates.get_by_role("link", name="Nov 24, 2026")).to_be_visible()
        pnl = page.locator(".experiment-campaign-pnl")
        expect(pnl.locator("strong")).to_have_text("-$10.00")
        expect(pnl).to_contain_text("1 / 2 graded")
        totals = page.locator(".experiment-totals")
        expect(totals).not_to_have_attribute("open", "")
        page.get_by_text("Campaign totals", exact=True).click()
        table = totals.get_by_role("table").first
        headers = table.get_by_role("columnheader")
        expect(headers).to_have_text(["Paper results", "Win $10"])
        expect(
            page.get_by_role("link", name="Results by day", exact=True)
        ).to_have_attribute("aria-current", "page")
        expect(
            table.get_by_role("row", name=re.compile("^Selected trades"))
        ).to_contain_text("2")
        expect(
            table.get_by_role("row", name=re.compile("^Ungraded trades"))
        ).to_contain_text("1")
        expect(table.get_by_role("row", name=re.compile("^Stake"))).to_contain_text(
            "$30.00"
        )
        expect(table.get_by_role("row", name=re.compile("^ROI"))).to_contain_text(
            "on $10.00 graded stake"
        )
        expect(
            table.get_by_role("row", name=re.compile("^Expected paper profit"))
        ).to_contain_text("$3.00")
        expect(
            table.get_by_role("row", name=re.compile("^Expected ROI"))
        ).to_contain_text("10.00%")
        expect(
            table.get_by_role("row", name="P/L vs expected (graded)")
        ).to_contain_text("-$10.80")
        expect(page.get_by_role("link", name="Nov 26, 2026")).to_have_count(0)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        dates.get_by_role("link", name="Nov 24, 2026").click()
        expect(page.locator(".result-ledger-table tbody tr")).to_have_count(1)
        expect(totals).not_to_have_attribute("open", "")
        page.get_by_text("Daily totals", exact=True).click()
        expect(headers).to_have_text(["Paper results", "Win $10"])
        expect(page.get_by_label("Game date (Eastern)")).to_have_value(day)
        expect(
            table.get_by_role("row", name=re.compile("^Expected ROI"))
        ).to_contain_text("8.00%")
        page.get_by_text("History & evidence", exact=True).click()
        page.get_by_text("Experiment rules", exact=True).click()
        expect(page.get_by_text("Kelly comparison", exact=True)).to_have_count(0)
        page.get_by_text("Saved snapshots", exact=True).click()
        expect(page.locator(f'a[href*="run={kelly_run}"]')).to_have_count(0)
        expect(page.get_by_role("link", name="Export graded report")).to_have_attribute(
            "href", export
        )

        page.get_by_label("Experiment", exact=True).select_option(other)
        page.get_by_text("Campaign totals", exact=True).click()
        expect(headers).to_have_text(["Paper results", "Win $10", "Kelly"])
        browser.close()


def test_schedule_week_ev_comparisons_and_revision_form():
    identity, revision, older = "a" * 64, "c" * 64, "d" * 64
    cfg = configuration(config())
    results = analysis([ticket("trade", ".08")], cfg["bucket_edges"], "best_venue")
    saved = []
    errors = []

    def serve(route):
        path = urlsplit(route.request.url).path
        if path == "/research":
            route.fulfill(path=ASSETS / "research-workspace.html")
        elif path.startswith("/view/current/"):
            route.fulfill(path=ASSETS / Path(path).name)
        elif path == "/api/research/workspace":
            route.fulfill(json=dict(definitions=[], runs=[], campaigns=[]))
        elif path == "/api/workspace/status":
            route.fulfill(json={})
        elif (
            path == "/api/research/workspace/campaigns"
            and route.request.method == "POST"
        ):
            saved.append(route.request.post_data_json)
            route.fulfill(json=dict(id=revision if len(saved) > 1 else identity, **cfg))
        elif path in {
            f"/api/research/workspace/campaigns/{campaign}"
            for campaign in (identity, revision)
        }:
            selected = path.rsplit("/", 1)[-1]
            route.fulfill(
                json=dict(
                    id=selected,
                    config=dict(cfg, supersedes=identity)
                    if selected == revision
                    else cfg,
                    weekly=results,
                    reported_days=1,
                    days=[
                        dict(
                            date="2026-11-23",
                            state="published",
                            result_state="graded",
                            run_id="b" * 64,
                            retrospective=True,
                            captures=dict(captured=1),
                            analysis=results,
                            snapshots=[
                                dict(id=older, recorded_at="2026-11-23T22:40:00Z")
                            ],
                        ),
                        dict(date="2026-11-29", state="scheduled"),
                    ],
                )
            )
        else:
            route.fulfill(status=404)

    with research_http_fixture(serve) as base, sync_playwright() as runtime:
        browser = runtime.chromium.launch(
            executable_path=os.getenv("PREDICT_CI_CHROMIUM")
        )
        page = browser.new_page(viewport=dict(width=390, height=820))
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(base + "/research?section=experiments")
        page.get_by_role("link", name="Create experiment", exact=True).click()
        page.get_by_label("Experiment name", exact=True).fill("NCAAB week")
        page.get_by_label("First game date").fill("2026-11-23")
        page.get_by_label("Last game date").fill("2026-11-29")
        expect(page.get_by_label("Target win profit ($)")).to_have_value("10")
        expect(page.get_by_label("Full Kelly used (%)")).to_be_hidden()
        page.get_by_label("Sizing method").select_option("kelly")
        expect(page.get_by_label("Target win profit ($)")).to_be_hidden()
        expect(page.get_by_label("Full Kelly used (%)")).to_have_value("2.5")
        page.get_by_role("button", name="Review", exact=True).click()
        expect(page.get_by_role("region", name="Review experiment")).to_contain_text(
            "2.5% of full Kelly"
        )
        page.get_by_role("button", name="Save and run").click()
        expect(
            page.get_by_role("heading", name="Daily results", exact=True)
        ).to_be_visible()
        expect(
            page.get_by_role("navigation", name="Report period").get_by_role(
                "link", name="Weekly"
            )
        ).to_have_attribute("aria-current", "page")
        assert saved[0]["kelly_multiplier"] == "0.025"
        assert saved[0]["bucket_edges"] == ["0.04", "0.08", "0.15", "0.25"]
        expect(
            page.get_by_role("heading", name="EV buckets", exact=True)
        ).to_be_visible()
        expect(
            page.get_by_role(
                "heading", name="What if the minimum EV changed?", exact=True
            )
        ).to_be_visible()
        expect(
            page.get_by_role("link", name="2026-11-23", exact=True)
        ).to_have_attribute("href", re.compile("run="))
        expect(page.get_by_role("row").filter(has_text="2026-11-29")).to_contain_text(
            "Awaiting evidence"
        )
        page.get_by_role("link", name="2026-11-29", exact=True).click()
        expect(
            page.get_by_role("navigation", name="Report period").get_by_role(
                "link", name="Daily"
            )
        ).to_have_attribute("aria-current", "page")
        expect(
            page.get_by_role("status").filter(
                has_text="Awaiting retained capture evidence"
            )
        ).to_be_visible()
        expect(page.get_by_label("Game date (Eastern)")).to_have_value("2026-11-29")
        page.reload()
        expect(page.get_by_label("Game date (Eastern)")).to_have_value("2026-11-29")
        page.get_by_role("link", name="Weekly", exact=True).click()
        expect(
            page.get_by_role("heading", name="Daily results", exact=True)
        ).to_be_visible()
        expect(page.get_by_role("link", name="Daily", exact=True)).to_have_attribute(
            "href", re.compile("date=2026-11-29")
        )
        page.get_by_text("Previous snapshots (1)", exact=True).click()
        expect(page.get_by_role("link", name=re.compile(older[:12]))).to_have_attribute(
            "href", re.compile(f"run={older}")
        )
        page.get_by_role("link", name="All qualifying venues", exact=True).click()
        expect(
            page.get_by_role("link", name="All qualifying venues", exact=True)
        ).to_have_attribute("aria-current", "true")
        page.get_by_role("button", name="Edit as a new version").click()
        expect(page.get_by_label("Full Kelly used (%)")).to_have_value("2.5")
        page.reload()
        expect(page.get_by_label("Full Kelly used (%)")).to_have_value("2.5")
        page.get_by_label("Minimum EV (%)").fill("4.19")
        page.get_by_label("EV bucket boundaries (%)").fill("4.19, 8, 15, 25")
        page.get_by_role("button", name="Review", exact=True).click()
        page.get_by_role("button", name="Save and run").click()
        expect(
            page.get_by_role("link", name="Open previous experiment version")
        ).to_have_attribute(
            "href", re.compile(f"campaign={identity}.*variant=all_venues")
        )
        assert saved[1]["supersedes"] == identity
        assert saved[1]["minimum_ev"] == saved[1]["bucket_edges"][0] == "0.0419"
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        assert not errors
        browser.close()


def test_create_fixed_profit_compare_same_bet_and_repeat_with_another_target():
    endpoint = "/api/research/workspace"
    first_id, second_id, next_version = "a" * 64, "b" * 64, "c" * 64
    fixed_run, kelly_run, other_run, revised_run = (letter * 64 for letter in "def0")
    first_date, other_date = "2026-11-23", "2026-11-20"
    configs, posts, exports, errors = {}, [], [], []
    unavailable_fee = "captured_fee_inputs_unavailable"
    unavailable_increment = "fixed_profit_quantity_increment_unavailable"
    change_counts = {
        "jointly_qualifying_quotes": 0,
        "fixed_profit_only_qualifying_quotes": 1,
        "kelly_only_qualifying_quotes": 1,
        "jointly_selected_quotes": 0,
        "fixed_profit_only_selected_quotes": 1,
        "kelly_only_selected_quotes": 1,
        "venue_changes": 1,
    }

    def selected_trade(cfg, mode):
        selected = report(FIRST)["portfolios"]["best_venue"]["tickets"][0]
        target = Fraction(cfg["target_profit_usd"])
        stake = Fraction("75.32")
        if mode == "fixed_profit":
            ideal = target / 3
            stake = Fraction(round(ideal * 1000), 1000)
            achieved = stake * 3
            selected["posted_odds"] = "+300"
            selected["sizing"] = dict(
                mode=mode,
                rule="nearest-positive-net-win-lower-commitment-1",
                target_profit_usd=str(target),
                modeled_win_profit_usd=str(achieved),
                profit_difference_usd=str(achieved - target),
                ideal_purchase_usd=str(ideal),
            )
        ev = Fraction(2, 25)
        selected.update(
            id=mode + "-selected",
            equivalent_bet_id="same-bet",
            screen_ev=str(ev),
            ev=str(ev),
            frozen_quote_id=mode + "-quote",
            venue="novig" if mode == "fixed_profit" else "kalshi",
            stake_exact_usd=str(stake),
            stake_usd=money(stake),
            pnl_exact_usd=str(-stake),
            pnl_usd=money(-stake),
            return_exact_usd="0",
            expected_profit_exact_usd=str(ev * stake),
            expected_profit_usd=money(ev * stake),
        )
        return selected

    def excluded_quote(run):
        if run in (fixed_run, kelly_run):
            return dict(
                frozen_quote_id="unpriced-in-both-modes",
                offer_index=2,
                reason=unavailable_fee,
            )
        return dict(
            frozen_quote_id="missing-increment",
            offer_index=2,
            reason=unavailable_increment,
        )

    def serve(route):
        target = urlsplit(route.request.url)
        path = target.path
        query = {key: values[0] for key, values in parse_qs(target.query).items()}
        if path == "/research":
            route.fulfill(path=ASSETS / "research-workspace.html")
        elif path.startswith("/view/current/"):
            route.fulfill(path=ASSETS / Path(path).name)
        elif path == endpoint:
            route.fulfill(
                json=dict(definitions=[], runs=[], campaigns=list(configs.values()))
            )
        elif path == "/api/workspace/status":
            route.fulfill(json={})
        elif path == f"{endpoint}/campaigns" and route.request.method == "POST":
            body = dict(route.request.post_data_json)
            posts.append(body)
            identity = (first_id, second_id, next_version)[len(posts) - 1]
            origin = body.get("supersedes")
            cfg = configuration(
                {key: value for key, value in body.items() if key != "supersedes"}
            )
            if origin:
                cfg["supersedes"] = origin
            configs[identity] = dict(id=identity, **cfg)
            route.fulfill(json=configs[identity])
        elif path.startswith(f"{endpoint}/campaigns/"):
            identity = path.rsplit("/", 1)[-1]
            cfg = configs[identity]
            variant = query["variant"]
            mode = query.get("mode", "fixed_profit")
            result = analysis([selected_trade(cfg, mode)], cfg["bucket_edges"], variant)
            if query.get("export"):
                exports.append((identity, mode, variant))
            run_id = {
                first_id: kelly_run if mode == "kelly" else fixed_run,
                second_id: other_run,
                next_version: revised_run,
            }[identity]
            days = [
                dict(
                    date=cfg["start_date"],
                    state="published",
                    result_state="graded",
                    run_id=run_id,
                    captures=dict(captured=1),
                    analysis=result,
                )
            ]
            if cfg["start_date"] != cfg["end_date"]:
                days.append(dict(date=cfg["end_date"], state="scheduled"))
            route.fulfill(
                json=dict(
                    id=identity,
                    variant=variant,
                    mode=mode,
                    config=cfg,
                    weekly=result,
                    reported_days=1,
                    days=days,
                    available_modes=["fixed_profit", "kelly"]
                    if cfg["kelly_comparison"]
                    else ["fixed_profit"],
                    comparison=change_counts if cfg["kelly_comparison"] else None,
                )
            )
        elif path.startswith(f"{endpoint}/runs/"):
            identity = path.split("/")[5]
            mode = "kelly" if identity == kelly_run else "fixed_profit"
            cfg = configs[
                {other_run: second_id, revised_run: next_version}.get(
                    identity, first_id
                )
            ]
            saved_report = report(FIRST)
            selected = selected_trade(cfg, mode)
            for portfolio in saved_report["portfolios"].values():
                portfolio.update(tickets=[selected], summary=_summary([selected]))
            definition = dict(
                version="fixture",
                campaign_id=cfg["id"],
                sizing_mode=mode,
                kelly_comparison=cfg["kelly_comparison"],
            )
            if path.endswith("/results"):
                data = dict(
                    report=saved_report, status=dict(state="graded", stale=False)
                )
                route.fulfill(json=data)
            elif path.endswith("/offers"):
                excluded = excluded_quote(identity)
                route.fulfill(
                    json=dict(
                        run_id=identity,
                        games=[
                            dict(
                                offers=[
                                    dict(
                                        offer_index=excluded["offer_index"],
                                        sizing=dict(
                                            state="excluded",
                                            frozen_quote_id=excluded["frozen_quote_id"],
                                            reason=excluded["reason"],
                                        ),
                                    ),
                                ]
                            )
                        ],
                    ),
                    headers={
                        "Content-Disposition": 'attachment; filename="offers.json"'
                    },
                )
            elif "/tickets/" in path:
                route.fulfill(
                    json=dict(
                        ticket=selected,
                        evidence=dict(trade=dict(sizing=selected.get("sizing"))),
                    )
                )
            else:
                changes = [
                    dict(
                        frozen_quote_id=selected["frozen_quote_id"],
                        equivalent_bet_id=selected["equivalent_bet_id"],
                        label=selected["label"],
                        family=selected["family"],
                        line=selected["line"],
                        venue=selected["venue"],
                        **{
                            mode: dict(
                                qualifies=True,
                                selected=True,
                                ev=selected["ev"],
                                venue=selected["venue"],
                                ticket_id=selected["id"],
                            ),
                            "kelly" if mode == "fixed_profit" else "fixed_profit": dict(
                                qualifies=False, reason="sized_ev_below_minimum"
                            ),
                        },
                    )
                ]
                views = {
                    variant: dict(counts=change_counts, changes=changes)
                    for variant in cfg["portfolios"]
                }
                route.fulfill(
                    json=dict(
                        run=dict(
                            id=identity, date=cfg["start_date"], title=cfg["name"]
                        ),
                        definition=definition,
                        report=dict(
                            policy=dict(
                                execution="paper_only",
                                sizing_mode=mode,
                                target_profit_usd=cfg["target_profit_usd"],
                            ),
                            portfolios=saved_report["portfolios"],
                            games=[
                                dict(
                                    status="captured",
                                    sizing_exclusions=[excluded_quote(identity)],
                                ),
                                dict(
                                    status="captured",
                                    sizing_exclusions=[
                                        dict(
                                            excluded_quote(identity),
                                            frozen_quote_id="second-quote-with-same-reason",
                                        )
                                    ],
                                ),
                            ],
                        ),
                        sizing_runs=dict(fixed_profit=fixed_run, kelly=kelly_run)
                        if cfg["kelly_comparison"]
                        else {mode: identity},
                        sizing_comparison=views if cfg["kelly_comparison"] else {},
                    )
                )
        else:
            route.fulfill(status=404)

    with research_http_fixture(serve) as base, sync_playwright() as runtime:
        browser = runtime.chromium.launch(
            executable_path=os.getenv("PREDICT_CI_CHROMIUM")
        )
        page = browser.new_page(viewport={"width": 1280, "height": 850})
        page.on("pageerror", lambda error: errors.append(str(error)))

        def create(name, start, end, target):
            page.get_by_role("navigation", name="Research sections").get_by_role(
                "link", name="Experiments", exact=True
            ).click()
            page.get_by_role("link", name="Create experiment", exact=True).click()
            page.get_by_label("Experiment name").fill(name)
            page.get_by_label("First game date").fill(start)
            page.get_by_label("Last game date").fill(end)
            expect(page.get_by_label("Game scope")).to_have_value("mens-d1")
            expect(page.get_by_label("Target win profit ($)")).to_have_value("10")
            page.get_by_label("Target win profit ($)").fill(target)

        def review_and_save():
            page.get_by_role("button", name="Review", exact=True).click()
            expect(page.get_by_role("region", name="Review experiment")).to_be_visible()
            page.get_by_role("button", name="Save and run").click()

        def inspect_exclusions(reason, run, code):
            disclosure = page.get_by_text("Sizing exclusions", exact=True)
            container = disclosure.locator("..")
            row = container.get_by_role("row", name=re.compile(reason))
            expect(row).to_be_hidden()
            disclosure.click()
            expect(row.get_by_role("cell", name="2", exact=True)).to_be_visible()
            destination = container.get_by_role(
                "link", name="Export dated offer ledger"
            ).get_attribute("href")
            assert destination == f"{endpoint}/runs/{run}/offers"
            ledger = page.request.get(base + destination)
            assert ledger.ok
            assert ledger.json()["games"][0]["offers"][0]["sizing"]["reason"] == code

        page.goto(base + "/research?section=experiments")
        create("Men’s D1 Win $10", first_date, "2026-11-29", "10")
        page.get_by_label("Compare with Kelly").check()
        expect(page.get_by_label("Reference bankroll ($)")).to_have_value("10000")
        expect(page.get_by_label("Full Kelly used (%)")).to_have_value("2.5")
        review_and_save()
        modes = page.get_by_role("navigation", name="Sizing mode")
        expect(modes.get_by_role("link", name="Win $10", exact=True)).to_have_attribute(
            "aria-current", "page"
        )
        expect(
            page.get_by_role("heading", name="Win profit and Kelly comparison")
        ).to_be_visible()
        page.get_by_role("link", name="All qualifying venues", exact=True).click()
        page.get_by_role("link", name=first_date, exact=True).click()
        inspect_exclusions(
            "Captured fee inputs unavailable", fixed_run, unavailable_fee
        )
        page.get_by_role("link", name="East Carolina -14.5").click()
        page.get_by_label("Grade", exact=True).select_option("loss")
        inspector = page.get_by_role("complementary", name="Trade inspector")
        expect(inspector).to_contain_text("-1/1000 USD exact")
        page.get_by_text("Sizing qualification and venue changes", exact=True).click()
        expect(page.get_by_role("cell", name="sized ev below minimum")).to_be_visible()
        modes.get_by_role("link", name="Kelly", exact=True).click()
        expect(page.get_by_label("Game date (Eastern)")).to_have_value(first_date)
        assert f"run={kelly_run}" in page.url
        expect(page.get_by_label("Grade", exact=True)).to_have_value("loss")
        expect(inspector).to_contain_text("Kalshi")
        expect(inspector).to_contain_text(
            "Showing a different venue for the same exact bet"
        )
        inspect_exclusions(
            "Captured fee inputs unavailable", kelly_run, unavailable_fee
        )
        page.reload()
        expect(modes.get_by_role("link", name="Kelly", exact=True)).to_have_attribute(
            "aria-current", "page"
        )
        expect(
            page.get_by_role("link", name="All qualifying venues", exact=True)
        ).to_have_attribute("aria-current", "true")
        expect(inspector).to_contain_text("Kalshi")
        page.go_back()
        expect(modes.get_by_role("link", name="Win $10", exact=True)).to_have_attribute(
            "aria-current", "page"
        )
        expect(inspector).to_contain_text("Novig")
        expect(page.get_by_label("Grade", exact=True)).to_have_value("loss")
        assert posts[0]["kelly_comparison"] and posts[0]["kelly_multiplier"] == "0.025"

        create("Controlled $7.50 replay", other_date, other_date, "7.50")
        page.get_by_label("Best venue only").uncheck()
        review_and_save()
        expect(
            page.get_by_role("heading", name="Controlled $7.50 replay")
        ).to_be_visible()
        expect(
            page.get_by_role("heading", name="Week / experiment total")
        ).to_be_visible()
        expect(
            page.get_by_role("article").filter(has_text="Week / experiment total")
        ).to_contain_text("$2.50")
        expect(modes).to_have_count(0)
        expect(
            page.get_by_role("link", name="Best venue only", exact=True)
        ).to_have_count(0)
        week_export = page.get_by_role(
            "link", name="Export daily, weekly and EV analysis"
        ).get_attribute("href")
        assert page.request.get(base + week_export).ok
        assert exports == [(second_id, "fixed_profit", "all_venues")]
        page.get_by_role("link", name=other_date, exact=True).click()
        inspect_exclusions(
            "Captured quantity increment unavailable", other_run, unavailable_increment
        )
        page.get_by_role("link", name="Weekly", exact=True).click()
        page.get_by_role("button", name="Edit as a new version").click()
        expect(page.get_by_label("Target win profit ($)")).to_have_value("7.5")
        page.reload()
        expect(page.get_by_label("First game date")).to_have_value(other_date)
        page.get_by_label("Target win profit ($)").fill("8.25")
        review_and_save()
        expect(
            page.get_by_role("link", name="Open previous experiment version")
        ).to_have_attribute("href", re.compile(second_id))
        assert posts[1]["portfolios"] == ["all_venues"]
        assert posts[1]["target_profit_usd"] == "7.50"
        assert "kelly_multiplier" not in posts[1]
        assert (
            posts[2]["target_profit_usd"] == "8.25"
            and posts[2]["supersedes"] == second_id
        )
        page.set_viewport_size({"width": 390, "height": 820})
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        assert not errors
        browser.close()
