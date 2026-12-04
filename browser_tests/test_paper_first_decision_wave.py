"""A foreground Experiments tab receives committed outcomes without navigation."""

import json
import os
from datetime import datetime, timedelta, timezone
from threading import Event, Thread
from unittest import skipUnless
from unittest.mock import patch

from aiohttp.test_utils import TestServer
from playwright.async_api import async_playwright, expect

from app.dashboard.workspace_app import create_app
from app.research import experiment, paper_result_worker
from app.storage import database_roles
from app.storage.store import connect, stamp
from tests.current_fixture import InjectedTestProvider
from tests.latest_board_fixture import SOCKET
from tests.test_current_state import owner
from tests.test_paper_first_decision_wave_sql import (
    WaveFixture, committed_rows, fixture_capture, observed_official_commits, publish_turn, stage_pair, witness,
)


OBSERVE_PAINT = """() => {
    const shown = new Map();
    window.firstDecisionPaints = shown;
    const collect = () => requestAnimationFrame(() => requestAnimationFrame(() => {
        for (const row of document.querySelectorAll('[data-first-decision-game]')) {
            const key = row.dataset.firstDecisionGame;
            if (!shown.has(key) && !document.hidden && row.getClientRects().length) {
                shown.set(key, {at: new Date().toISOString(), state: row.dataset.firstDecisionState});
            }
        }
    }));
    new MutationObserver(collect).observe(document.documentElement, {subtree: true, childList: true});
    collect();
}"""


@skipUnless(SOCKET, 'Disposable PostgreSQL required')
class FirstDecisionBrowser(WaveFixture):
    async def test_experiments_paints_first_paper_outcomes_without_manual_replay(self):
        target = experiment.utc().replace(microsecond=0) - timedelta(seconds=4)
        campaign, claims = self.prepare_wave(target, ['Trade', 'Pass'], offsets={'Pass': 2})
        collector = self.restart_collector()
        with self.connect() as db:
            database_roles.enable(db)
        provider = InjectedTestProvider()
        provider.database_mode = True
        provider.status = lambda: {}
        server = TestServer(create_app(provider, owner()))
        await server.start_server()
        self.addAsyncCleanup(server.close)
        stop = Event()

        def start_worker():
            worker = Thread(target=paper_result_worker.run_first_decisions, args=(stop,),
                            kwargs={'connector': self.connect})
            worker.start()
            self.addCleanup(worker.join, 6)
            self.addCleanup(stop.set)

        path = f'/experiments?campaign={campaign}&view=trades'
        with (patch.dict(os.environ, {'PREDICT_DB_ROLE': database_roles.WEB}),
              patch('app.dashboard.research_workspace_api.connect', side_effect=lambda: connect(self.name))):
            async with async_playwright() as pw:
                browser = await pw.chromium.launch(executable_path=os.getenv('PREDICT_CI_CHROMIUM'))
                page = await browser.new_page(viewport=dict(width=1440, height=950))
                errors, requests = [], []
                page.on('pageerror', lambda error: errors.append(str(error)))
                page.on('request', lambda req: requests.append((req.method, req.url)))
                await page.goto(str(server.make_url(path)))
                await page.evaluate(OBSERVE_PAINT)
                section = page.get_by_role('region', name='First paper decisions')
                await expect(section).to_contain_text('No first paper decisions recorded')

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
                start_worker()
                await expect(section).to_contain_text('2 recorded')
                for claim in claims.values():
                    row = section.locator(f'[data-first-decision-game="{claim["game_id"]}"]')
                    await expect(row).to_be_visible()
                await page.wait_for_function('() => window.firstDecisionPaints.size === 2')
                painted = await page.evaluate('Object.fromEntries(window.firstDecisionPaints)')
                with self.connect() as db:
                    rows = committed_rows(db, campaign)
                self.assertEqual(len(rows), 2)
                self.assertEqual({row['state'] for row in rows}, {'trade', 'pass'})
                self.assertEqual({row['target_at'] for row in rows}, {target, target + timedelta(seconds=2)})
                for row in rows:
                    game = row['game_id']
                    visible = stamp(painted[game]['at'])
                    self.assertEqual(row['state'], painted[game]['state'])
                    self.assertLessEqual(row['source_commit_at'], row['official_recorded_at'])
                    self.assertLessEqual(row['official_recorded_at'], official_seen[game])
                    self.assertLessEqual(official_seen[game], row['decided_at'])
                    self.assertLessEqual(row['decided_at'], visible)
                    self.assertLessEqual(visible, row['deadline_at'] + timedelta(seconds=30))
                    row.update(official_commit_observed_at=official_seen[game], first_visible_at=visible)
                self.assertEqual(errors, [])
                self.assertTrue(all(method == 'GET' for method, _ in requests))
                self.assertEqual(sum(url == str(server.make_url(path)) for _, url in requests), 1)
                await browser.close()
        if os.environ.get('PREDICT_FIRST_WAVE_REPORT'):
            payload = json.dumps(dict(
                observed_at=datetime.now(timezone.utc), fixture='reconstructed_browser', outcomes=rows
            ), default=str)
            print('FIRST_WAVE_TIMING ' + payload, flush=True)
