"""A foreground Experiments tab receives committed outcomes without navigation."""

import asyncio
import json
import os
from datetime import datetime, timedelta, timezone
from queue import Queue
from threading import Event, Semaphore, Thread
from unittest import skipUnless
from unittest.mock import patch

from aiohttp.test_utils import TestServer
from playwright.async_api import async_playwright, expect

from app.dashboard import prepared_worker
from app.dashboard.prepared_views import PreparedViews
from app.dashboard.workspace_app import create_app
from app.research import experiment, paper_first_decisions, paper_result_worker
from app.storage import database_roles
from app.storage.store import connect, hashed, stamp
from tests.current_fixture import InjectedTestProvider
from tests.latest_board_fixture import SOCKET
from tests.test_current_state import owner
from tests.test_paper_first_decision_wave_sql import (
    WaveFixture,
    committed_rows,
    fixture_capture,
    observed_official_commits,
    publish_turn,
    stage_pair,
    witness,
)


OBSERVE_PAINT = """() => {
    const shown = new Map();
    window.firstDecisionPaints = shown;
    const collect = () => requestAnimationFrame(() => requestAnimationFrame(() => {
        for (const row of document.querySelectorAll('[data-first-decision-game]')) {
            const key = row.dataset.firstDecisionGame;
            const rect = row.getBoundingClientRect();
            if (!shown.has(key) && !document.hidden && !row.closest('details:not([open])') &&
                rect.height > 0 && rect.bottom > 0 && rect.top < innerHeight) {
                shown.set(key, {at: new Date().toISOString(), state: row.dataset.firstDecisionState});
            }
        }
    }));
    new MutationObserver(collect).observe(document.documentElement, {subtree: true, childList: true});
    collect();
}"""


@skipUnless(SOCKET, "Disposable PostgreSQL required")
class FirstDecisionBrowser(WaveFixture):
    async def test_experiments_paints_first_paper_outcomes_without_manual_replay(self):
        target = experiment.utc().replace(microsecond=0) - timedelta(seconds=4)
        campaign, claims = self.prepare_wave(
            target, ["Trade", "Pass"], offsets={"Pass": 2}
        )
        collector = self.restart_collector()
        with self.connect() as db:
            database_roles.enable(db)
        provider = InjectedTestProvider()
        provider.database_mode = True
        provider.status = lambda: {}
        prepared = PreparedViews(self.stage_path.parent / "prepared")
        prepared.root.mkdir()
        server = TestServer(create_app(provider, owner(), prepared=prepared))
        await server.start_server()
        self.addAsyncCleanup(server.close)
        stop = Event()
        evaluated, published = Queue(), Queue()
        allow_commit = Semaphore(0)

        def evaluate_then_commit(connector, pending):
            # The evaluator's returned row and its timestamp exist before the
            # outer transaction releases the outcome to any other connection.
            with connector() as db:
                with db.transaction():
                    row = paper_first_decisions.record_first_decision(db, pending)
                    if row is None:
                        return
                    evaluated.put((row, experiment._dbclock(db)))
                    if not allow_commit.acquire(timeout=8):
                        raise AssertionError(
                            "test reader did not release the decision commit"
                        )
            published.put(row["game_id"])

        def start_worker():
            worker = Thread(
                target=paper_result_worker.run_first_decisions,
                args=(stop,),
                kwargs={"connector": lambda: connect(self.name)},
            )
            worker.start()
            self.addCleanup(worker.join, 6)
            self.addCleanup(stop.set)
            self.addCleanup(allow_commit.release, len(claims))

        path = "/experiments?view=audit"
        with (
            patch.dict(os.environ, {"PREDICT_DB_ROLE": database_roles.WEB}),
            patch(
                "app.dashboard.research_workspace_api.connect",
                side_effect=lambda: connect(self.name),
            ),
        ):
            def connector():
                return connect(self.name)

            build = prepared_worker._builders()["experiments"]
            source = prepared_worker._builder_connector("experiments", connector)
            prepared.publish("experiments", build(source, {}, {}))
            preparation = Thread(
                target=prepared_worker.run,
                args=(stop, prepared),
                kwargs={"connector": connector, "builders": {"experiments": build}},
            )
            preparation.start()
            self.addCleanup(preparation.join, 6)
            self.addCleanup(stop.set)
            async with async_playwright() as pw:
                browser = await pw.chromium.launch(
                    executable_path=os.getenv("PREDICT_CI_CHROMIUM")
                )
                page = await browser.new_page(viewport=dict(width=1440, height=950))
                errors, requests = [], []
                api_reply = asyncio.get_running_loop().create_future()

                async def capture_api_reply(response):
                    if response.ok and "/api/research/workspace/landing" in response.url:
                        value = await response.json()
                        decisions = (value.get("result") or {}).get("live", {}).get("preview", [])
                        if (
                            len(decisions) == len(claims)
                            and not api_reply.done()
                        ):
                            api_reply.set_result(decisions)

                page.on("pageerror", lambda error: errors.append(str(error)))
                page.on("request", lambda req: requests.append((req.method, req.url)))
                page.on("response", capture_api_reply)
                await page.goto(str(server.make_url(path)))
                await page.evaluate(OBSERVE_PAINT)
                section = page.get_by_role("region", name="First paper decisions")
                await expect(section).to_contain_text(
                    "No first paper decisions recorded"
                )

                with self.connect() as db:
                    for label, claim in claims.items():
                        stage_pair(collector, claim, label.lower())
                        received = experiment._dbclock(db)
                        checkpoint = fixture_capture(db, claim, received)
                        witness(db, claim, checkpoint, received)
                await publish_turn(collector)
                with self.connect() as db:
                    official_seen = observed_official_commits(db)
                self.assertEqual(len(official_seen), 2)
                decision_observations = {}
                with patch.object(
                    paper_result_worker, "_decide", side_effect=evaluate_then_commit
                ):
                    start_worker()
                    for _ in claims:
                        decision, evaluated_at = await asyncio.to_thread(
                            evaluated.get, True, 8
                        )
                        game = decision["game_id"]
                        with self.connect() as db:
                            self.assertNotIn(
                                game,
                                {
                                    row["game_id"]
                                    for row in committed_rows(db, campaign)
                                },
                            )
                        allow_commit.release()
                        # Wait for the commit before servicing another web
                        # request so this reader witnesses it before the browser.
                        self.assertEqual(published.get(timeout=8), game)
                        with self.connect() as db:
                            observed = next(
                                row
                                for row in committed_rows(db, campaign)
                                if row["game_id"] == game
                            )
                        self.assertEqual(observed["decided_at"], decision["decided_at"])
                        self.assertEqual(observed["state"], decision["state"])
                        decision_observations[game] = (
                            evaluated_at,
                            observed["first_commit_observed_at"],
                        )
                earliest_deadline = min(stamp(claim["deadline_at"]) for claim in claims.values())
                visible_by = earliest_deadline + paper_first_decisions.VISIBLE_BUDGET
                remaining_ms = max(1, int((visible_by - experiment.utc()).total_seconds() * 1000))
                await expect(section).to_contain_text("2 recorded decisions", timeout=remaining_ms)
                for claim in claims.values():
                    row = section.locator(
                        f'[data-first-decision-game="{claim["game_id"]}"]'
                    )
                    await expect(row).to_be_visible()
                    await expect(row.locator("details")).to_contain_text(
                        "First visible deadline"
                    )
                await page.wait_for_function(
                    "() => window.firstDecisionPaints.size === 2"
                )
                painted = await page.evaluate(
                    "Object.fromEntries(window.firstDecisionPaints)"
                )
                with self.connect() as db:
                    rows = committed_rows(db, campaign)
                self.assertEqual(len(rows), 2)
                self.assertEqual({row["state"] for row in rows}, {"trade", "pass"})
                self.assertEqual(
                    {row["target_at"] for row in rows},
                    {target, target + timedelta(seconds=2)},
                )
                api_rows = {
                    row["game_id"]: row for row in await asyncio.wait_for(api_reply, 5)
                }
                for row in rows:
                    game = row["game_id"]
                    visible = stamp(painted[game]["at"])
                    evaluated_at, committed_at = decision_observations[game]
                    deadline = stamp(api_rows[game]["decision_deadline_at"])
                    self.assertEqual(row["state"], painted[game]["state"])
                    self.assertLessEqual(
                        row["source_commit_at"], row["official_recorded_at"]
                    )
                    self.assertLessEqual(
                        row["official_recorded_at"], official_seen[game]
                    )
                    self.assertLessEqual(official_seen[game], row["decided_at"])
                    self.assertLessEqual(row["decided_at"], evaluated_at)
                    self.assertLess(evaluated_at, committed_at)
                    # Browser's Date carries millisecond precision.
                    self.assertLessEqual(
                        stamp(committed_at.isoformat(timespec="milliseconds")), visible
                    )
                    self.assertEqual(
                        deadline, row["deadline_at"] + timedelta(seconds=30)
                    )
                    self.assertLessEqual(visible, deadline)
                    row.update(
                        official_commit_observed_at=official_seen[game],
                        evaluated_at=evaluated_at,
                        first_commit_observed_at=committed_at,
                        first_visible_at=visible,
                        decision_deadline_at=deadline,
                    )
                self.assertEqual(errors, [])
                self.assertTrue(all(method == "GET" for method, _ in requests))
                self.assertFalse(any("/api/research/workspace/campaigns" in url for _, url in requests))
                self.assertEqual(
                    sum(url == str(server.make_url(path)) for _, url in requests), 1
                )
                requests.clear()
                await page.goto(str(server.make_url('/experiments')))
                await expect(page.get_by_role('heading', name='T−10 paper trades')).to_be_visible()
                ledger = page.get_by_role('list', name='Recorded paper trades')
                trade, = [row for row in rows if row['state'] == 'trade']
                await expect(ledger.locator('.experiment-paper-row')).to_have_count(1)
                await expect(ledger).to_contain_text(trade['payload']['title'])
                pull = hashed([trade['source_event_id'], 'pull'])
                await expect(ledger.get_by_role('link', name='View capture')).to_have_attribute(
                    'href', f"/data?evidence=pulls&pull={pull}&tracked_game={trade['game_id']}"
                )
                await expect(page.get_by_role('region', name='First paper decisions')).to_have_count(0)
                workspace = [url.split('?', 1)[0].rsplit('/', 1)[-1] for _, url in requests
                             if '/api/research/workspace/' in url]
                self.assertEqual(workspace, ['paper-trades'])
                await browser.close()
        if os.environ.get("PREDICT_FIRST_WAVE_REPORT"):
            payload = json.dumps(
                dict(
                    observed_at=datetime.now(timezone.utc),
                    fixture="reconstructed_browser",
                    outcomes=rows,
                ),
                default=str,
            )
            print("FIRST_WAVE_TIMING " + payload, flush=True)
