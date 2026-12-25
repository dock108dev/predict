"""Recovery control tests, without private artifacts or a Docker daemon."""

from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from app.storage.odds_archive import digest
from app.storage.odds_archive_shards import compress_zstd
from scripts import rehearse_db_image as images
from scripts import rehearse_restore as restore


class RestoreTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.day = "2026-12-24"
        feed = "kalshi"
        body = [1, "top", [], "game", "", self.day + "T04:10:00Z", [], []]
        identity = digest(body)
        path = (
            self.folder
            / feed
            / self.day
            / (digest([feed, self.day, [identity]]) + ".jsonl.zst")
        )
        path.parent.mkdir(parents=True)
        path.write_bytes(compress_zstd(json.dumps([identity, *body]).encode()))
        self.shard = path
        self.hash = sha256(path.read_bytes()).hexdigest()

    def test_missing_corrupt_and_redirected_dump_rejected_before_docker(self):
        item = self.folder / "database.dump"
        args = SimpleNamespace(
            incident=datetime.now(timezone.utc),
            dump=item,
            sha256="0" * 64,
            shard=[(str(self.shard), self.hash)],
        )
        with patch.object(restore, "local_docker") as docker:
            with self.assertRaises(FileNotFoundError):
                restore.rehearse(args)
            item.write_bytes(b"incorrect bytes")
            with self.assertRaisesRegex(ValueError, "Digest mismatch"):
                restore.rehearse(args)
            args.dump = self.folder / "redirect"
            args.dump.symlink_to(item)
            with self.assertRaises(OSError):
                restore.rehearse(args)
            docker.assert_not_called()
        self.assertEqual(item.read_bytes(), b"incorrect bytes")

    def test_shard_requires_receipt_and_correct_decoded_row_identity(self):
        self.assertEqual(restore.check_shard(self.shard, self.hash)["rows"], 1)
        with self.assertRaisesRegex(ValueError, "Digest mismatch"):
            restore.check_shard(self.shard, "1" * 64)
        self.shard.write_bytes(compress_zstd(b'["wrong",1,1,1,1,1,1,1,1]'))
        with self.assertRaisesRegex(ValueError, "identity"):
            restore.check_shard(self.shard, sha256(self.shard.read_bytes()).hexdigest())

    def test_nonlocal_docker_context_rejected(self):
        with patch.dict("os.environ", {"DOCKER_HOST": "ssh://example.invalid"}):
            with self.assertRaisesRegex(ValueError, "local Docker"):
                restore.local_docker()

    def test_interruption_cleans_only_newly_created_ids(self):
        socket, db = "a" * 64, "b" * 64
        run = Mock(side_effect=[socket, db, "", ""])
        with self.assertRaises(KeyboardInterrupt):
            with restore.sandbox(run, restore.postgres_pin()) as ids:
                self.assertEqual(ids, (db, socket))
                raise KeyboardInterrupt
        create, start, remove_db, remove_socket = [c.args for c in run.call_args_list]
        self.assertEqual(create, ("volume", "create"))
        self.assertEqual(start[start.index("--network") + 1], "none")
        self.assertIn("listen_addresses=", start)
        self.assertIn(socket + ":/var/run/postgresql", start)
        self.assertIn("/var/lib/postgresql/data", start)
        self.assertIn("predict.restore_sandbox=" + socket, start)
        self.assertEqual(remove_db, ("rm", "-fv", db))
        self.assertEqual(remove_socket, ("volume", "rm", socket))

    def test_image_reopen_cannot_impersonate_a_fresh_restore(self):
        socket, data, db = "a" * 64, "b" * 64, "c" * 64
        pin = restore.postgres_pin()
        with patch.object(restore, "local_docker") as docker:
            for previous in (pin, "postgres:latest"):
                with self.assertRaises(ValueError):
                    images.rehearse(previous)
            docker.assert_not_called()
        run = Mock(side_effect=[db, "", "170001", ""])
        with self.assertRaisesRegex(ValueError, "Unexpected server"):
            with images.server(run, pin, socket, data):
                self.fail("Wrong server reached application verification")
        start = run.call_args_list[0].args
        self.assertIn(data + ":/var/lib/postgresql/data", start)
        self.assertNotIn("predict.restore_sandbox=" + socket, start)
        self.assertEqual(run.call_args_list[-1].args, ("rm", "-fv", db))
        self.assertFalse(any(c.args[:2] == ("volume", "rm") for c in run.call_args_list))
