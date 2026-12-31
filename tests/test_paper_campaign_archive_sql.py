"""Archiving is opt-in and must not erase the evidence behind operator controls."""

from tests import legacy_campaign_fixture
from datetime import timedelta
from unittest import skipUnless

import psycopg

from app.research import execution_framework as execution, experiment, experiment_analytics
from app.research import novig_week_report, paper_campaigns as campaigns, paper_capture_health, paper_ledger, workspace
from tests.latest_board_fixture import SOCKET, LatestBoardFixture


def archive(db, identity):
    db.execute('INSERT INTO public.paper_campaign_archive(campaign_id) VALUES (%s)', (identity,))


@skipUnless(SOCKET, 'Disposable PostgreSQL required')
class PaperCampaignArchiveSQL(LatestBoardFixture):
    async def asyncSetUp(self):
        with self.connect() as db:
            db.execute('TRUNCATE public.paper_campaign CASCADE')

    async def test_archived_family_disappears_from_ledger_reports_and_deep_links(self):
        with self.connect() as db:
            self.assertEqual(campaigns.novig_week_status(db)['state'], 'unconfigured')
            run = legacy_campaign_fixture.activate_novig_week(db)
            parent = run['id']
            saved = execution.save_preview(db, parent)['configuration']
            campaigns.retire(db, parent, dict(cutoff_at=None))
            self.assertEqual(campaigns.novig_week_status(db)['state'], 'stopped')
            self.assertEqual(paper_ledger.read_paper_trades(db)['campaign']['id'], parent)
            archive(db, parent)
            self.assertEqual(campaigns.index(db), [])
            self.assertEqual(campaigns.discovery(db), dict(campaigns=[], successors={}))
            self.assertEqual(paper_ledger.read_paper_trades(db),
                             dict(campaign=None, campaigns=[], rows=[], has_next=False, novig_week_archived=True))
            self.assertEqual(novig_week_report.read(db, export=True)['state'], 'archived')
            self.assertEqual(campaigns.novig_week_status(db)['state'], 'archived')
            for variant in run['variants']:
                for read in (paper_ledger.read_paper_trades, paper_ledger.read_first_decisions,
                             experiment_analytics.read, paper_capture_health.read, campaigns.novig_week_status):
                    with self.subTest(reader=read.__name__, variant=variant['key']):
                        with self.assertRaises(workspace.UnknownSelection):
                            read(db, variant['id'])
                with self.assertRaises(workspace.UnknownSelection):
                    novig_week_report.read(db, campaign_id=variant['id'], export=True)
            with self.assertRaises(workspace.UnknownSelection):
                legacy_campaign_fixture.activate_novig_week(db)
            with self.assertRaises(workspace.UnknownSelection):
                legacy_campaign_fixture.restart_novig_week(db, parent)
            with self.assertRaises(KeyError):
                execution.preview(db, parent)
            self.assertIn(dict(saved, archived=True), execution.settings(db)['live_configurations'])
            for table in ('paper_campaign', 'paper_campaign_retirement'):
                self.assertEqual(db.execute('SELECT count(*) n FROM public.' + table).fetchone()['n'], 3)
            with self.assertRaises(psycopg.Error):
                db.execute('DELETE FROM public.paper_campaign_archive')

    async def test_active_child_or_future_cutoff_blocks_archive(self):
        with self.connect() as db:
            run = legacy_campaign_fixture.activate_novig_week(db)
            parent = run['id']
            with self.assertRaisesRegex(psycopg.Error, 'requires_retirement'):
                archive(db, parent)
            db.execute('''INSERT INTO public.paper_campaign_retirement(campaign_id,cutoff_at,recorded_at)
                          VALUES (%s,now(),now())''', (parent,))
            with self.assertRaisesRegex(psycopg.Error, 'requires_retirement'):
                archive(db, parent)
            cutoff = experiment.utc() + timedelta(hours=1)
            for child in run['variants'][1:]:
                db.execute('INSERT INTO public.paper_campaign_retirement(campaign_id,cutoff_at) VALUES (%s,%s)',
                           (child['id'], cutoff))
                with self.assertRaisesRegex(psycopg.Error, 'parent_required'):
                    archive(db, child['id'])
            with self.assertRaisesRegex(psycopg.Error, 'requires_retirement'):
                archive(db, parent)
            self.assertEqual(len(campaigns.index(db)), 3)

    async def test_archiving_latest_does_not_reactivate_previous_or_hide_unselected_history(self):
        with self.connect() as db:
            old = legacy_campaign_fixture.activate_novig_week(db)
            latest = legacy_campaign_fixture.restart_novig_week(db, old['id'])
            campaigns.retire(db, latest['id'], dict(cutoff_at=None))
            archive(db, latest['id'])
            self.assertEqual(campaigns.novig_week_status(db)['state'], 'archived')
            self.assertEqual(campaigns.novig_week_status(db, old['id'])['state'], 'stopped')
            self.assertEqual([c['id'] for c in campaigns.discovery(db)['campaigns']], [old['id']])
            archive(db, old['id'])
            self.assertEqual(campaigns.index(db), [])

    async def test_archiving_previous_removes_only_its_navigation_link(self):
        with self.connect() as db:
            previous = legacy_campaign_fixture.activate_novig_week(db)['id']
            current = legacy_campaign_fixture.restart_novig_week(db, previous)
            self.assertEqual(current['previous_experiment_id'], previous)
            archive(db, previous)
            status = campaigns.novig_week_status(db)
            self.assertIsNone(status['previous_experiment_id'])
            self.assertEqual(status['id'], current['id'])
            self.assertFalse(campaigns.novig_week_archived(db))
            self.assertEqual(len(campaigns.index(db)), 3)

    async def test_archiving_a_revision_cannot_resurrect_its_predecessor(self):
        with self.connect() as db:
            campaigns.insert_registration(db, 'a' * 64, dict(discoverable=True))
            campaigns.insert_registration(db, 'b' * 64, dict(discoverable=True, supersedes='a' * 64))
            campaigns.retire(db, 'b' * 64, dict(cutoff_at=None))
            with self.assertRaisesRegex(psycopg.Error, 'linked_history'):
                archive(db, 'b' * 64)
            self.assertEqual(campaigns.index(db, active_only=True), [])
