"""Exercise a disposable inventory without accessing local user data."""

from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from scripts import storage_preview as preview


class StoragePreviewTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name) / "project"
        self.local = self.root / ".local"
        self.local.mkdir(parents=True)
        self.cache = self.root / ".ruff_cache"
        self.entry = self.cache / "1.2.3" / "123"
        self.entry.parent.mkdir(parents=True)
        self.entry.write_bytes(b"x" * 8192)
        (self.cache / "CACHEDIR.TAG").write_bytes(preview.TAG)
        opened = patch.object(preview, "open_paths", return_value=set())
        self.opened = opened.start()
        self.addCleanup(opened.stop)

    def read(self):
        report = preview.inventory(self.root)
        self.assertEqual(report["reclaimed"], 0)
        self.assertEqual(report["guaranteed_reclaimable"], 0)
        return {row["path"]: row for row in report["inventory"]}

    def test_only_lint_cache_with_known_layout_can_be_proposed(self):
        for name in ("unknown", "postgres", "backups", "account", "paper", "hold", "dev-snapshot"):
            (self.local / name).write_bytes(b"valuable")
        before = self.read()
        self.assertEqual(before, self.read())
        for path, row in before.items():
            if path == ".ruff_cache":
                self.assertEqual(row["candidate_upper_bytes"], self.entry.stat().st_blocks * 512)
                self.assertIn("review", row["preview"])
            else:
                self.assertEqual(row["preview"], "retain")
        self.assertEqual(self.entry.read_bytes(), b"x" * 8192)
        (self.cache / "credentials").write_bytes(b"retain")
        self.assertEqual(self.read()[".ruff_cache"]["preview"], "retain")

    def test_links_are_never_followed_or_proposed(self):
        outside = self.root.parent / "retained"
        outside.mkdir()
        (outside / "private").write_bytes(b"private" * 5000)
        (self.local / "redirect").symlink_to(outside, target_is_directory=True)
        (self.entry.parent / "2").symlink_to(outside / "private")
        row = self.read()
        self.assertEqual(row[".local/redirect"]["entries"], 1)
        self.assertEqual(row[".ruff_cache"]["preview"], "retain")
        (self.entry.parent / "2").unlink()
        (self.local / "shared").hardlink_to(self.entry)
        row = self.read()
        self.assertIn("hard link", row[".ruff_cache"]["warnings"])
        self.assertEqual(row[".ruff_cache"]["preview"], "retain")
        self.assertEqual(row[".local/shared"]["allocated"], self.entry.stat().st_blocks * 512)
        self.assertIn("shared inode", row[".ruff_cache"]["warnings"])

    def test_stale_cache_or_missing_process_visibility_blocks_proposals(self):
        self.opened.return_value = None
        self.assertEqual(self.read()[".ruff_cache"]["preview"], "retain")
        self.opened.return_value = {".ruff_cache/1.2.3/123"}
        self.assertEqual(self.read()[".ruff_cache"]["preview"], "retain")
        self.opened.side_effect = lambda root: self.entry.write_bytes(b"changed") and set()
        self.assertIn("unstable cache", self.read()[".ruff_cache"]["warnings"])

    def test_root_redirect_and_interruption_publish_nothing(self):
        self.local.rmdir()
        self.local.symlink_to(self.root.parent, target_is_directory=True)
        with self.assertRaises(OSError):
            self.read()
        self.local.unlink()
        self.opened.side_effect = KeyboardInterrupt
        with patch.object(preview, "ROOT", self.root), patch("sys.argv", ["storage_preview"]), patch("builtins.print") as out:
            with self.assertRaises(KeyboardInterrupt):
                preview.main()
            out.assert_not_called()
        self.assertTrue(self.entry.is_file())
