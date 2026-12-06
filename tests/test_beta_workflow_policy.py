"""Prevent routine accounting from restoring withdrawn gates or overwriting seals."""
from itertools import product
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from scripts.write_v1_beta_coverage_status import ROOT, write_status

from tests.synthetic_market_fixture import session_rows


class WorkflowPolicy(unittest.TestCase):
    def test_generation_keeps_acceptance_and_historical_status_unchanged(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            inputs = {
                'docs/configuration.md': 'Synthetic acceptance policy\n',
                'evidence/v1-counterpart-completion-20261001-v1/beta-coverage-status.json': '{}\n',
                'evidence/v1-admission-delivery-repair-20261001-v1/coverage-63.json': json.dumps({
                    'cells': [
                        {'cell_id': '/'.join(cell)} for cell in product(
                            ('NFL', 'NBA', 'MLB', 'NHL', 'NCAAF', 'NCAAB', 'WNBA'),
                            ('full_game', 'first_half', 'first_5'),
                            ('moneyline', 'spread', 'total'),
                        )
                    ],
                    'summary': {'by_source': {'synthetic': 15}},
                }),
            }
            for path, content in inputs.items():
                fixture = root / path
                fixture.parent.mkdir(parents=True, exist_ok=True)
                fixture.write_text(content, encoding='utf-8')
            output = root / 'evidence/private-beta-workflow-20261001-v1/coverage-accounting'
            with patch('scripts.write_v1_beta_coverage_status.ROOT', root):
                status = write_status(output)
            self.assertEqual(status['current_valid_retained_pairs'], 15)
            self.assertEqual(status['remaining_requirements'], 48)
            self.assertEqual(sum(x['requirements'] for x in status['sports'].values()), 63)
            self.assertNotIn('minimum_valid_retained_pairs', status)
            self.assertNotIn('met', status)
            self.assertFalse(status['authorization_changed'])
            self.assertEqual(status['authority'], 'docs/configuration.md#saved-review-and-live-collection')
            self.assertEqual(json.loads((output / 'coverage-status.json').read_text()), status)
            for path, content in inputs.items():
                self.assertEqual((root / path).read_bytes(), content.encode('utf-8'))

    def test_historical_and_document_destinations_are_rejected(self):
        for path in ['evidence/v1-counterpart-completion-20261001-v1',
                     'scripts/v1_counterpart_package', 'docs',
                     'evidence/private-beta-workflow-20261001-v1']:
            with self.subTest(path=path), self.assertRaises(ValueError):
                write_status(ROOT / path)


class SelectedCatalog(unittest.IsolatedAsyncioTestCase):
    async def test_details_does_not_project_unselected_archives(self):
        from aiohttp.test_utils import TestClient, TestServer
        from app.collection.transport_session import ObservationJournal
        from app.dashboard.coverage_owner import CoverageOwner
        from app.dashboard.multi_game_server import create_app
        from app.dashboard import session_history
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            rows = session_rows()
            sid = rows[0]['session_id']
            folder = root / sid
            folder.mkdir()
            journal = ObservationJournal(folder / f'{sid}.jsonl')
            try:
                for row in rows:
                    journal.save(row)
            finally:
                journal.close()
            owner = CoverageOwner(root / 'legacy', pilot_output=root / 'sessions', product_mode=True)
            paths = {sid: folder, 'unselected': root / 'unreadable'}
            app = create_app(owner=owner, sessions={}, watch_path=root / 'watches.json')
            with (
                patch.object(owner, 'history_paths', return_value=paths),
                patch.object(session_history, 'load', wraps=session_history.load) as reader,
            ):
                async with TestClient(TestServer(app)) as client:
                    response = await client.get('/api/sessions', params={'session': f'{sid}~unused'})
                    self.assertEqual(response.status, 200, await response.text())
                    catalog = await response.json()
                    self.assertTrue(catalog)
                    self.assertTrue(all(row['hash'] == sid for row in catalog))
                    reader.assert_called_once_with(folder)


class FeeEnvelope(unittest.TestCase):
    def test_fee_changes_route_is_not_an_event_detail(self):
        from app.collection.native_payload import envelope, validate_envelope
        path = '/trade-api/v2/events/fee_changes'
        self.assertEqual(envelope(path), 'event_fee_changes')
        validate_envelope({'event_fee_changes': [], 'cursor': ''}, path)
        self.assertEqual(envelope('/trade-api/v2/events/KXNFLGAME-EXACT'), 'event')
