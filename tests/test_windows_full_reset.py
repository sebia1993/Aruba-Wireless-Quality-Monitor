"""Portable review tests for the FULL reset read-only boundary."""
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from awqm.data_reset import Mode, ResetPlan, _identity
from awqm.data_reset_fence import RecoveryRequired
from awqm import windows_full_reset as full


class FullResetBeforeState(unittest.TestCase):
    def plan(self, root, *paths):
        records = tuple((name, _identity(root / name)) for name in paths)
        return ResetPlan(root, "desktop", Mode.FULL, paths, (), "a" * 64, records,
                         sum(v[2] for _, v in records), False, 0, 0)

    def test_rejects_whole_plan_on_backup_or_unsupported_target_before_native_guard(self):
        with TemporaryDirectory() as temp, patch.object(full, "windows_reset_guard") as guard:
            root = Path(temp)
            (root / "devices.sqlite3").write_bytes(b"fixture")
            plan = self.plan(root, "devices.sqlite3")
            self.assertEqual(full._full_reset_sources(plan, backup=False), (("devices.sqlite3", 7),))
            attempts = [(plan, True), (plan, 0), (replace(plan, scope="service"), False),
                        (replace(plan, mode=Mode.HISTORY), False),
                        (replace(plan, mixed_databases=("devices.sqlite3",)), False)]
            for forbidden in ("backup/archive/manifest.json", "exports/result.csv",
                              "C:/other/devices.sqlite3", "../devices.sqlite3",
                              ".awqm-reset-pending.json", "config/service.json",
                              "secrets/control-cred-service.json"):
                attempts.append((replace(plan, purge_files=("devices.sqlite3", forbidden),
                    identities=(*plan.identities, (forbidden, plan.identities[0][1]))), False))
            for rejected, backup in attempts:
                with self.subTest(scope=rejected.scope, paths=rejected.purge_files, backup=backup):
                    with self.assertRaises(RecoveryRequired):
                        full.capture_windows_desktop_full_before_state(rejected, backup=backup,
                                                                       authorized=lambda: True)
            guard.assert_not_called()

    def test_native_receipts_require_exact_parent_and_disallow_aliased_identity(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "data").mkdir()
            (root / "devices.sqlite3").write_bytes(b"root")
            (root / "data/core.db").write_bytes(b"separate")
            plan = self.plan(root, "devices.sqlite3", "data/core.db")
            objects = {
                root: SimpleNamespace(identity=(7, 1), size=0, handle="base"),
                root / "data": SimpleNamespace(identity=(7, 2), size=0, handle="data"),
                root / "devices.sqlite3": SimpleNamespace(identity=(7, 3), size=4, handle="devices"),
                root / "data/core.db": SimpleNamespace(identity=(7, 4), size=8, handle="core"),
            }
            authorized = lambda: True
            live = set()
            checks = []
            seen_paths = []
            @contextmanager
            def guard(actual, *, authorized):
                self.assertEqual(actual, plan)
                self.assertTrue(authorized())
                live.add("guard")
                yield lambda: checks.append("before-state checked")
                live.remove("guard")
            @contextmanager
            def hold_root(actual):
                self.assertEqual(actual, root)
                self.assertIn("guard", live)
                live.add("base")
                yield root, objects[root]
                live.remove("base")
            @contextmanager
            def hold(path, *, directory, volume, acl_owner, read_content=False):
                self.assertIn("base", live)
                if directory:
                    self.assertEqual(path, root / "data")
                    self.assertIsNone(acl_owner)
                else:
                    if path.parent != root:
                        self.assertIn("data", live)
                    self.assertEqual(acl_owner, "S-1-5-21-11")
                    self.assertTrue(read_content)
                    seen_paths.append(path)
                self.assertEqual(volume, 7)
                obj = objects[path]
                live.add(obj.handle)
                yield obj
                live.remove(obj.handle)
            def read(obj, *, volume):
                self.assertIn(obj.handle, live)
                return (obj.identity, obj.size, "fixture modified", "b" * 64)
            with patch.multiple(full, windows_reset_guard=guard, _hold_approved_reset_root=hold_root,
                                _hold_reset_handle=hold, current_sid=lambda: "S-1-5-21-11",
                                _read_reset_content_receipt=read, _reset_handle_metadata=lambda handle, **kw:
                                next(o for o in objects.values() if o.handle == handle)):
                found = full.capture_windows_desktop_full_before_state(plan, backup=False, authorized=authorized)
                self.assertEqual(found.root_identity, (7, 1))
                self.assertEqual(tuple((name, parent) for name, parent, _ in found.records),
                                 (("data/core.db", (7, 2)), ("devices.sqlite3", (7, 1))))
                self.assertEqual(seen_paths, [root / "data/core.db", root / "devices.sqlite3"])
                self.assertEqual(checks, ["before-state checked"])
                self.assertEqual(live, set())
                objects[root / "devices.sqlite3"].identity = (7, 4)
                with self.assertRaises(RecoveryRequired):
                    full.capture_windows_desktop_full_before_state(plan, backup=False, authorized=authorized)
            self.assertEqual((root / "devices.sqlite3").read_bytes(), b"root")
            self.assertEqual((root / "data/core.db").read_bytes(), b"separate")
