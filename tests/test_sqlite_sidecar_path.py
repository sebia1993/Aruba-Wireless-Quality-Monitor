"""A concurrent SQLite close can put a Windows sidecar into delete-pending."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from awqm.service_config import safe_path


DELETED = Path(r"\\?\C:\$Extend\$Deleted\001D0000001D7F38250292E4")


class SidecarPathTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        (self.root / "data").mkdir()

    def resolve(self, name, first, *, second=None, changed_link=False):
        path = self.root / "data" / name
        original = Path.resolve
        original_link = Path.is_symlink
        self.calls = 0

        def resolve(current, *args, **kw):
            if current == path:
                self.calls += 1
                if self.calls == 1:
                    return first
                if second is not None:
                    return second
            return original(current, *args, **kw)

        def link(current):
            return (changed_link and self.calls and current == path.parent) or original_link(current)

        with patch("awqm.service_config.sys") as platform, patch.object(
                Path, "resolve", resolve), patch.object(Path, "is_symlink", link):
            platform.platform = "win32"
            return safe_path(self.root, "data/" + name)

    def test_ntfs_deletion_and_extended_path_recheck_the_original_name(self):
        for suffix in ("-wal", "-shm", "-journal"):
            name = "interests.db" + suffix
            expected = self.root / "data" / name
            for transient in (DELETED, Path("\\\\?\\" + str(expected))):
                with self.subTest(suffix=suffix, transient=transient):
                    self.assertEqual(self.resolve(name, transient), expected)
                    self.assertEqual(self.calls, 2)

    def test_cannot_accept_changed_link_or_escape_on_recheck(self):
        with self.assertRaisesRegex(ValueError, "reparse"):
            self.resolve("core.db-wal", DELETED, changed_link=True)
        for second in (DELETED, self.root.parent / "outside"):
            with self.assertRaisesRegex(ValueError, "escapes"):
                self.resolve("core.db-shm", DELETED, second=second)
            self.assertEqual(self.calls, 2)

    def test_other_paths_and_real_escapes_fail_immediately(self):
        for name, other in (("core.db", DELETED), ("core.db-wal", self.root.parent / "outside")):
            with self.assertRaisesRegex(ValueError, "escapes"):
                self.resolve(name, other)
            self.assertEqual(self.calls, 1)
