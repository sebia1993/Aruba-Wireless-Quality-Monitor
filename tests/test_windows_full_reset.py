"""Portable review tests for the FULL reset read-only boundary."""
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from awqm.data_reset import Mode, ResetPlan, _identity
from awqm.data_reset_fence import RecoveryRequired
from awqm.data_reset_journal import PendingReset
from awqm import windows_security as win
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

    def test_managed_archive_has_exact_names_and_pinned_nested_ancestors(self):
        archive="backup/core-1000-deadbeef"
        with TemporaryDirectory() as temp:
            root=Path(temp)
            point=root/archive
            point.mkdir(parents=True)
            data=b"synthetic backup"
            (point/"core.db").write_bytes(data)
            (point/"manifest.json").write_bytes(b"synthetic manifest")
            plan=self.plan(root,archive+"/core.db",archive+"/manifest.json")
            self.assertEqual(full._full_reset_sources(plan,backup=False),
                ((archive+"/core.db",len(data)),(archive+"/manifest.json",18)))
            for forbidden in (archive+"/arbitrary.pdf","backup/other/manifest.json",
                              archive+"/../manifest.json",archive+"/radio_1h_202611.db"):
                self.assertFalse(full._allowed_source(forbidden))
            paths=(root,root/"backup",point,point/"core.db",point/"manifest.json")
            objects={path:SimpleNamespace(identity=(7,i+1),size=path.stat().st_size,
                         handle=str(i)) for i,path in enumerate(paths)}
            held=set()
            @contextmanager
            def hold_root(_):
                held.add(root)
                yield root,objects[root]
                held.remove(root)
            @contextmanager
            def hold(path,*,directory,volume,acl_owner,read_content=False):
                self.assertIn(path.parent,held)
                held.add(path);yield objects[path];held.remove(path)
            with patch.multiple(full,_hold_approved_reset_root=hold_root,_hold_reset_handle=hold,
                   current_sid=lambda:"S-1-5-21-11",
                   _read_reset_content_receipt=lambda obj,**_: (obj.identity,obj.size,"fixture","a"*64),
                   _reset_handle_metadata=lambda handle,**_: next(o for o in objects.values() if o.handle==handle)):
                captured=full._capture_full(plan,full._full_reset_sources(plan,backup=False),
                    "S-1-5-21-11",lambda:True)
                self.assertEqual([row[1] for row in captured.records],[objects[point].identity]*2)
                objects[point].identity=objects[root/"backup"].identity
                with self.assertRaises(RecoveryRequired):
                    full._capture_full(plan,full._full_reset_sources(plan,backup=False),
                        "S-1-5-21-11",lambda:True)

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

    def test_full_intent_to_verified_durable_custody_and_drift_refusal(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "devices.sqlite3"
            source.write_bytes(b"reviewed bytes")
            plan = self.plan(root, source.name)
            intent = PendingReset("1" * 32, "desktop", Mode.FULL, (7, 1), plan.signature,
                                  1, False, native=True)
            owner = "S-1-5-21-11"
            modified = datetime(2026, 12, 23, tzinfo=timezone.utc)
            record = (source.name, intent.root_identity, ((7, 2), 14, modified, "b" * 64))
            initial = full.WindowsFullResetBeforeState(plan, intent.root_identity, owner, (record,))
            purge_leaf, custody_leaf, holding_leaf = full._intent_leaves(intent)
            authorized = lambda: True
            holding = (7, 3)
            files = {}
            active = False
            @contextmanager
            def gate(confirmed, received, *, authorized):
                nonlocal active
                self.assertFalse(active)
                self.assertEqual((confirmed, received), (plan, intent))
                active = True
                try:
                    yield lambda: active and authorized()
                finally:
                    active = False
            def write(path, leaf, identity, sid, data, *, authorized):
                self.assertTrue(active and authorized())
                self.assertEqual((path, identity, sid), (root, intent.root_identity, owner))
                self.assertIn(leaf, (purge_leaf, custody_leaf))
                self.assertNotIn(leaf, files)
                entry = ((7, 4 + len(files)), data)
                files[leaf] = entry
                return entry[0]
            @contextmanager
            def read(path, leaf, identity, sid, **kwargs):
                self.assertTrue(active)
                self.assertEqual((path, identity, sid), (root, intent.root_identity, owner))
                self.assertTrue(kwargs["include_identity"])
                yield files[leaf]
            def create(path, identity, sid, intent_id, *, authorized, full):
                self.assertTrue(active and authorized())
                self.assertEqual((path, identity, sid, intent_id, full), (
                    root, intent.root_identity, owner, intent.id, True))
                return holding
            @contextmanager
            def hold(path, *, directory, volume, acl_owner):
                self.assertTrue(active)
                self.assertEqual((path, directory, volume, acl_owner),
                                 (root / holding_leaf, True, 7, owner))
                yield SimpleNamespace(identity=holding)
            with patch.multiple(full, read_windows_desktop_recovery_intent=gate, current_sid=lambda: owner,
                    _write_held_desktop_reset_evidence=write, _hold_windows_reset_evidence=read,
                    _hold_reset_handle=hold), patch.multiple(win, create_private_windows_reset_holding=create,
                    _reset_stage_names=lambda *_: ()), patch.object(full, "_capture_full",
                    return_value=initial) as capture:
                result = full.persist_windows_desktop_full_custody(plan, intent, authorized=authorized)
                self.assertEqual(result.proof.records, (record,))
                self.assertEqual(full.decode_windows_full_reset_proof(files[purge_leaf][1],
                    plan, intent, owner), result.proof)
                self.assertEqual(full.decode_windows_full_reset_custody(files[custody_leaf][1],
                    result.proof), result)
                for bad in (replace(intent, mode=Mode.HISTORY), replace(intent, id="a" * 32),
                            replace(intent, target_count=2), replace(intent, backup=True)):
                    with self.assertRaises(RecoveryRequired):
                        full.decode_windows_full_reset_proof(files[purge_leaf][1], plan, bad, owner)
                for bad in (files[purge_leaf][1], result.bytes().replace(b"[7,3]", b"[7,2]")):
                    with self.assertRaises(RecoveryRequired):
                        full.decode_windows_full_reset_custody(bad, result.proof)
                files.clear()
                changed = replace(initial, records=((record[0], record[1],
                    (record[2][0], record[2][1], modified, "c" * 64)),))
                capture.side_effect = (initial, changed)
                with self.assertRaises(RecoveryRequired):
                    full.persist_windows_desktop_full_custody(plan, intent, authorized=authorized)
                self.assertEqual(tuple(files), (purge_leaf,))
            self.assertEqual(source.read_bytes(), b"reviewed bytes")
            self.assertFalse(active)

    @unittest.skipUnless(sys.platform == "win32", "requires fixed native NTFS")
    def test_native_isolated_full_receipt_and_exclusive_custody_directories(self):
        import win32api
        import win32con
        import win32file

        with TemporaryDirectory() as temp:
            root = Path(temp) / "AWQM" / "desktop"
            root.mkdir(parents=True)
            if (win32file.GetDriveType(root.anchor) != win32con.DRIVE_FIXED
                    or win32api.GetVolumeInformation(root.anchor)[4] != "NTFS"):
                self.skipTest("not a fixed local NTFS test volume")
            from awqm.windows_reset_prepare import _private_security

            # An elevated hosted runner may default to Administrators as the
            # owner. Model the approved same-user, private source explicitly;
            # inherited temporary-folder ACLs are not reset admission evidence.
            owner = win.current_sid()
            source = win32file.CreateFile(str(root / "devices.sqlite3"),
                win32con.GENERIC_WRITE | win32con.READ_CONTROL, 0, _private_security(owner),
                win32con.CREATE_NEW, win32con.FILE_ATTRIBUTE_NORMAL, None)
            try:
                self.assertEqual(win32file.WriteFile(source, b"synthetic-only"), (0, 14))
                win32file.FlushFileBuffers(source)
                win.check_reset_stage_handle_acl(source, owner, require_protected=True)
            finally:
                source.Close()
            with win._hold_approved_reset_root(root) as (_, opened):
                root_identity = opened.identity
            plan = self.plan(root, "devices.sqlite3")
            intent = PendingReset("f" * 32, "desktop", Mode.FULL, root_identity,
                                  plan.signature, 1, False, native=True)
            before = full._capture_full(plan, full._full_reset_sources(plan, backup=False),
                                        owner, lambda: True, expected_root=root_identity)
            proof = full.WindowsFullResetProof(intent, owner, before.records)
            name, _, folder = full._intent_leaves(intent)
            identifier = win._write_held_desktop_reset_evidence(root, name, root_identity, owner,
                proof.bytes(), authorized=lambda: True)
            with win._hold_windows_reset_evidence(root, name, root_identity, owner,
                                                  include_identity=True) as received:
                self.assertEqual(received, (identifier, proof.bytes()))
            holding = win.create_private_windows_reset_holding(root, root_identity, owner, intent.id,
                                                               authorized=lambda: True, full=True)
            with win._hold_reset_handle(root / folder, directory=True,
                                        volume=root_identity[0], acl_owner=owner) as opened:
                self.assertEqual(opened.identity, holding)
                self.assertEqual(win._reset_stage_names(root / folder, 1), ())
            custody = full.WindowsFullResetCustody(proof, holding)
            self.assertEqual(full._observe_full_custody(plan, custody), ("untouched",))
            full._move_full_verified(plan, custody, 1, rollback=False, revalidate=lambda: True)
            self.assertEqual(full._observe_full_custody(plan, custody), ("held",))
            self.assertFalse((root / "devices.sqlite3").exists())
            full._move_full_verified(plan, custody, 1, rollback=True, revalidate=lambda: True)
            self.assertEqual(full._observe_full_custody(plan, custody), ("untouched",))
            self.assertEqual((root / "devices.sqlite3").read_bytes(), b"synthetic-only")
            from awqm import windows_reset_terminal as terminal
            full._move_full_verified(plan, custody, 1, rollback=False, revalidate=lambda: True)
            terminal_args = dict(history_raw=proof.bytes(), custody_raw=custody.bytes(), mixed_raw=None)
            evidence = terminal.terminal_reset_evidence(plan, intent, owner, **terminal_args,
                         history_phases=("held",), mixed_phases=(), disposition="commit")
            inventory = terminal.terminal_cleanup_inventory(plan, intent, owner, **terminal_args,
                        terminal_raw=evidence.bytes(), disposition="commit")
            self.assertEqual(win.observe_windows_terminal_cleanup(plan,intent,owner,inventory,
                             delete=inventory.targets[0], authorized=lambda: True),inventory.targets[0])
            self.assertIsNone(win.observe_windows_terminal_cleanup(plan,intent,owner,inventory))
            self.assertEqual(win.observe_windows_terminal_cleanup(plan,intent,owner,inventory,
                             delete=inventory.directories[0], authorized=lambda: True,
                             directories=True),inventory.directories[0])
            self.assertIsNone(win.observe_windows_terminal_cleanup(plan,intent,owner,inventory,
                              directories=True))
            self.assertTrue((root / name).is_file())  # not a cleanup target

    def test_full_move_progress_replay_parent_forgery_and_rollback(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "config").mkdir()
            (root / "logs").mkdir()
            content = {"config/web.json": b"config", "devices.sqlite3": b"database",
                       "logs/runtime-crash.jsonl": b"log"}
            for name, payload in content.items():
                (root / name).write_bytes(payload)
            (root / "exports").mkdir()
            external = root / "exports" / "report.xlsx"
            external.write_bytes(b"untouched")
            plan = self.plan(root, *content)
            intent = PendingReset("c" * 32, "desktop", Mode.FULL, (7, 1), plan.signature,
                                  3, False, native=True)
            holding = root / full._intent_leaves(intent)[2]
            holding.mkdir()
            directories = {root: (7, 1), root / "config": (7, 2), root / "logs": (7, 3), holding: (7, 4)}
            stamp = datetime(2026, 12, 23, tzinfo=timezone.utc)
            indexed = {}
            originals = []
            for index, (name, data) in enumerate(content.items(), 5):
                path = root / name
                receipt = ((7, index), len(data), stamp, sha256(data).hexdigest())
                indexed[path] = receipt
                originals.append((name, directories[path.parent], receipt))
            proof = full.WindowsFullResetProof(intent, "S-1-5-21-11", tuple(originals))
            custody = full.WindowsFullResetCustody(proof, directories[holding])
            moves = []
            class NativeFileMissing(OSError):
                winerror = 2
            @contextmanager
            def hold_root(path, *, inserting_child=False):
                self.assertEqual(path, root)
                yield root, SimpleNamespace(identity=directories[root], path=root)
            @contextmanager
            def hold(path, *, directory, volume, acl_owner, **_):
                self.assertEqual(volume, 7)
                if directory:
                    yield SimpleNamespace(identity=directories[path], path=path)
                elif path not in indexed:
                    raise NativeFileMissing()
                else:
                    entry = indexed[path]
                    yield SimpleNamespace(identity=entry[0], size=entry[1], modified=entry[2], path=path)
            @contextmanager
            def move_endpoint(path, *, expected_identity, directory, owner_sid):
                self.assertFalse(directory)
                self.assertEqual(indexed[path][0], expected_identity)
                entry = indexed[path]
                yield SimpleNamespace(path=path, identity=expected_identity,
                                      size=entry[1], modified=entry[2])
            def receipt(obj, *, volume):
                return indexed[obj.path]
            def rename(source, target, leaf, *, full_target):
                self.assertEqual(full._full_transfer_leaf(full_target), leaf)
                self.assertTrue(source.path.exists())
                dst = target.path / leaf
                self.assertFalse(dst.exists())
                source.path.rename(dst)  # test double limited to this empty temp root
                indexed[dst] = indexed.pop(source.path)
                moves.append((source.path, dst))
            @contextmanager
            def custody_context(confirmed, seen_intent, *, authorized):
                self.assertEqual((confirmed, seen_intent), (plan, intent))
                yield custody, authorized
            with patch.multiple(full, _held_full_custody=custody_context,
                    _hold_approved_reset_root=hold_root, _hold_reset_handle=hold,
                    _hold_reset_move_endpoint=move_endpoint, _read_reset_content_receipt=receipt,
                    rename_held_reset_object=rename,
                    require_windows_reset_terminal_absent=lambda *args: True):
                yes = lambda: True
                state = full.inspect_windows_desktop_full_custody(plan, intent, authorized=yes)
                self.assertEqual(state, ("untouched",) * 3)
                first = full.advance_windows_desktop_full_custody(plan, intent, state,
                    rollback=False, authorized=yes)
                self.assertEqual(first, ("held", "untouched", "untouched"))
                for invalid_state, rogue in ((state, None), (first, holding / "unexpected")):
                    if rogue:
                        rogue.touch()
                    with self.assertRaises(RecoveryRequired):
                        full.advance_windows_desktop_full_custody(plan, intent, invalid_state,
                            rollback=False, authorized=yes)
                    if rogue:
                        rogue.unlink()
                self.assertEqual(len(moves), 1)
                directories[root / "logs"] = (7, 91)
                with self.assertRaises(RecoveryRequired):
                    full.advance_windows_desktop_full_custody(plan, intent, first,
                        rollback=False, authorized=yes)
                self.assertEqual(len(moves), 1)
                directories[root / "logs"] = (7, 3)
                original = indexed[root / "devices.sqlite3"]
                indexed[root / "devices.sqlite3"] = ((7, 97), *original[1:])
                with self.assertRaises(RecoveryRequired):
                    full.advance_windows_desktop_full_custody(plan, intent, first,
                        rollback=False, authorized=yes)
                self.assertEqual(len(moves), 1)
                indexed[root / "devices.sqlite3"] = original
                second = full.advance_windows_desktop_full_custody(plan, intent, first,
                    rollback=False, authorized=yes)
                third = full.advance_windows_desktop_full_custody(plan, intent, second,
                    rollback=False, authorized=yes)
                self.assertEqual(third, ("held",) * 3)
                self.assertEqual(full.advance_windows_desktop_full_custody(plan, intent, third,
                    rollback=False, authorized=yes), third)
                self.assertEqual(len(moves), 3)
                for done in (second, first, state):
                    third = full.advance_windows_desktop_full_custody(plan, intent, third,
                        rollback=True, authorized=yes)
                    self.assertEqual(third, done)
            self.assertEqual(tuple(holding.iterdir()), ())
            for name, payload in content.items():
                self.assertEqual((root / name).read_bytes(), payload)
            self.assertEqual(external.read_bytes(), b"untouched")

    def test_full_rename_abi_fixed_basename_and_no_replace(self):
        from struct import unpack
        for leaf, target in (("00001.full-original", ("config/web.json", 1, False)),
                             ("web.json", ("config/web.json", 1, True))):
            packet = win._reset_rename_request(128, leaf, full_target=target)
            flags, handle, length = unpack("<I4xQI", packet[:20])
            self.assertEqual((flags, handle, packet[20:20+length].decode("utf-16-le")), (0, 128, leaf))
        for leaf, target in (("00001.full-original", None),
                             ("00002.full-original", ("config/web.json", 1, False)),
                             ("report.html", ("exports/report.html", 1, True)),
                             ("service.json", ("config/service.json", 1, True)),
                             ("web.json", ("config/web.json", 0, True))):
            with self.subTest(leaf=leaf), self.assertRaises(ValueError):
                win._reset_rename_request(128, leaf, full_target=target)

    def test_backed_full_terminal_observer_accepts_only_same_exact_approved_sources(self):
        from awqm import windows_reset_terminal as terminal

        class ReachedNativeRoot(Exception):
            pass

        with TemporaryDirectory() as temp:
            root = Path(temp)
            sources = ("config/collection-policy.json", "data/radio_5m_202612.db")
            for name in sources:
                path = root / name
                path.parent.mkdir(exist_ok=True)
                path.write_bytes(b"fixture")
            plan = self.plan(root, *sources)
            intent = PendingReset("d" * 32, "desktop", Mode.FULL, (7, 1), plan.signature,
                                  2, True, native=True)
            owner = "S-1-5-21-11"
            stamp = datetime(2026, 12, 23, tzinfo=timezone.utc)
            proof = full.WindowsFullResetProof(intent, owner, tuple(
                (name, (7, i), ((7, i + 2), 7, stamp, "b" * 64))
                for i, name in enumerate(sources, 2)))
            custody = full.WindowsFullResetCustody(proof, (7, 6))
            keys = dict(history_raw=proof.bytes(), custody_raw=custody.bytes(), mixed_raw=None)
            for disposition, phases in (("commit", ("held", "held")),
                                        ("rollback", ("untouched", "untouched"))):
                result = terminal.terminal_reset_evidence(
                    plan, intent, owner, **keys, history_phases=phases,
                    mixed_phases=(), disposition=disposition)
                inventory = terminal.terminal_cleanup_inventory(
                    plan, intent, owner, **keys, terminal_raw=result.bytes(), disposition=disposition)
                # Only test admission to the exact held-native root boundary;
                # real NTFS receipt, delete and restart proof lives in the native lifecycle suite.
                with patch.dict(sys.modules, {"pywintypes":SimpleNamespace(error=OSError),
                                               "winerror":SimpleNamespace(ERROR_FILE_NOT_FOUND=2)}), \
                     patch.object(win, "_hold_approved_reset_root",
                                  side_effect=ReachedNativeRoot) as held:
                    with self.assertRaises(ReachedNativeRoot):
                        win.observe_windows_terminal_cleanup(plan, intent, owner, inventory, classify=True)
                    held.assert_called_once_with(root)
                    held.reset_mock()
                    bad = replace(plan, purge_files=("devices.sqlite3", sources[1]),
                                  identities=(("devices.sqlite3", plan.identities[0][1]), plan.identities[1]))
                    with self.assertRaises(RecoveryRequired):
                        win.observe_windows_terminal_cleanup(bad, intent, owner, inventory, classify=True)
                    with self.assertRaises(RecoveryRequired):
                        win.observe_windows_terminal_cleanup(plan, intent, owner,
                            replace(inventory, live_parents=inventory.live_parents[:1]), classify=True)
                    held.assert_not_called()
            for name in sources:
                self.assertEqual((root / name).read_bytes(), b"fixture")

    def test_full_terminal_binding_and_interrupted_cleanup_replay(self):
        from awqm import windows_reset_terminal as terminal
        with TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "secrets").mkdir()
            (root / "logs").mkdir()
            sources = ("logs/runtime-crash.jsonl", "secrets/control-cred-desktop.json")
            for name in sources:
                (root / name).write_bytes(b"fixture")
            plan = self.plan(root, *sources)
            intent = PendingReset("d" * 32, "desktop", Mode.FULL, (7, 1), plan.signature,
                                  2, False, native=True)
            owner = "S-1-5-21-11"
            stamp = datetime(2026, 12, 23, tzinfo=timezone.utc)
            proof = full.WindowsFullResetProof(intent, owner, tuple(
                (path, (7, i), ((7, i + 2), 7, stamp, "b" * 64))
                for i, path in enumerate(sources, 2)))
            custody = full.WindowsFullResetCustody(proof, (7, 6))
            before, held = proof.bytes(), custody.bytes()
            keys = dict(history_raw=before, custody_raw=held, mixed_raw=None)
            with self.assertRaises(RecoveryRequired):
                terminal.terminal_reset_evidence(plan, intent, owner, **keys,
                    history_phases=("held", "untouched"), mixed_phases=(), disposition="commit")
            completed = terminal.terminal_reset_evidence(plan, intent, owner, **keys,
                history_phases=("held", "held"), mixed_phases=(), disposition="commit")
            inv = terminal.terminal_cleanup_inventory(plan, intent, owner, **keys,
                terminal_raw=completed.bytes(), disposition="commit")
            names = terminal.terminal_control_leaves(plan, intent)
            self.assertEqual(names[:2], full._intent_leaves(intent)[:2])
            live = dict(inv.live)
            self.assertEqual(live, dict.fromkeys(sources))
            folder, folder_id = inv.directories[0]
            self.assertEqual(folder, full._intent_leaves(intent)[2])
            files = {item.leaf: item.receipt for item in inv.targets}
            self.assertEqual(tuple(files), ("00001.full-original", "00002.full-original"))
            self.assertEqual(terminal.next_terminal_cleanup(inv, live, {folder:(folder_id,files)}),
                             inv.targets[0])
            tail = dict(files)
            del tail[inv.targets[0].leaf]
            self.assertEqual(terminal.next_terminal_cleanup(inv, live, {folder:(folder_id,tail)}),
                             inv.targets[1])
            for unknown in ({**tail, "other": inv.targets[0].receipt},
                            {inv.targets[0].leaf: inv.targets[0].receipt}):
                with self.assertRaises(RecoveryRequired):
                    terminal.next_terminal_cleanup(inv, live, {folder:(folder_id,unknown)})
            self.assertEqual(terminal.next_terminal_directory_cleanup(inv, live,
                {folder:(folder_id,{})}), (folder,folder_id))
            self.assertIsNone(terminal.next_terminal_directory_cleanup(inv, live, {folder:None}))
            controls = tuple((leaf, (7,i), raw) for i, (leaf,raw) in enumerate(
                zip(names, (before, held, completed.bytes(), intent.bytes()), strict=True), 7))
            closeout, again = terminal.terminal_closeout_bytes(plan,intent,owner,"commit",controls)
            self.assertEqual(again, inv)
            self.assertEqual(terminal.decode_terminal_closeout(closeout,plan,intent,owner,"commit"),
                             (controls,inv))
            retired = dict.fromkeys(names)
            retired[names[-1]] = controls[-1][1:]
            self.assertIsNone(terminal.next_terminal_control_cleanup(controls,retired))
            self.assertEqual(terminal.terminal_marker_state(controls,retired),"ready")
            retired[names[-1]] = None
            self.assertEqual(terminal.terminal_marker_state(controls,retired),"completed")
            replay = {"intent": replace(intent, id="e" * 32), "mode": replace(intent, mode=Mode.HISTORY)}
            for forged in replay.values():
                with self.assertRaises(RecoveryRequired):
                    terminal.decode_terminal_closeout(closeout,plan,forged,owner,"commit")
            rollback = terminal.terminal_reset_evidence(plan, intent, owner, **keys,
                history_phases=("untouched", "untouched"), mixed_phases=(), disposition="rollback")
            restored = terminal.terminal_cleanup_inventory(plan,intent,owner, **keys,
                terminal_raw=rollback.bytes(), disposition="rollback")
            self.assertEqual(restored.targets, ())
            self.assertEqual(dict(restored.live), {path:receipt for path,_,receipt in proof.records})
            with self.assertRaises(RecoveryRequired):
                terminal.terminal_cleanup_inventory(plan,intent,owner, **keys,
                    terminal_raw=completed.bytes(), disposition="rollback")

    def test_full_orchestration_reports_terminal_interruption_and_replays_without_new_moves(self):
        from awqm import data_reset_quiescence as native
        with TemporaryDirectory() as temp:
            root = Path(temp)
            path = root / "devices.sqlite3"
            path.write_bytes(b"fixture")
            plan = self.plan(root, path.name)
            intent = PendingReset("d" * 32, "desktop", Mode.FULL, (7, 1), plan.signature,
                                  1, False, native=True)
            yes = lambda: True
            from unittest.mock import Mock
            inspect = Mock(return_value=("untouched",))
            move = Mock(return_value=("held",))
            with patch.multiple(full, inspect_windows_desktop_full_custody=inspect,
                                advance_windows_desktop_full_custody=move):
                cleanup = Mock(side_effect=(RecoveryRequired(), None))
                finish = Mock(side_effect=("completed", "already_completed"))
                with patch.multiple(native, persist_windows_desktop_terminal=Mock(),
                    classify_windows_desktop_terminal_cleanup=lambda *args, **kwargs: "files",
                    advance_windows_desktop_terminal_cleanup=cleanup,
                    advance_windows_desktop_terminal_directory_cleanup=Mock(return_value=None),
                    persist_windows_desktop_terminal_closeout=Mock(),
                    windows_closeout_marker_present=Mock(side_effect=(True, False)),
                    advance_windows_desktop_terminal_control_cleanup=Mock(return_value=None),
                    finish_windows_desktop_terminal_closeout=finish):
                    with self.assertRaises(full.WindowsFullResetInterrupted) as exc:
                        full.resume_windows_desktop_full_reset(plan, intent, phase="sealed",
                            disposition="commit", authorized=yes)
                    self.assertEqual(exc.exception.phase, "terminal")
                    # A wrapped orchestration interruption must report the
                    # inner verified support location, not the wrapper line.
                    from awqm.data_reset_fence import reset_failure_dialog_title
                    self.assertRegex(reset_failure_dialog_title(exc.exception),
                                     r"^AWQM 초기화 \[history:[0-9]{1,4}\]$")
                    for phase,status in (("terminal", "completed"), ("closeout", "already_completed")):
                        result = full.resume_windows_desktop_full_reset(plan, intent, phase=phase,
                            disposition="commit", authorized=yes)
                        self.assertEqual(result.status, status)
                self.assertEqual(inspect.call_count, 1)
                self.assertEqual(move.call_count, 1)
            self.assertEqual(path.read_bytes(), b"fixture")

class FullResetAdmissionEvidenceTests(unittest.TestCase):
    def test_native_errors_preserve_categorical_stage_without_exposing_file_or_message(self):
        import errno
        from awqm.data_reset_fence import ResetAdmissionFailure, classify_reset_admission
        from awqm.windows_full_reset import _capture_full
        from contextlib import contextmanager
        from unittest.mock import patch

        @contextmanager
        def blocked(*args, **kwargs):
            error = PermissionError(errno.EACCES, "private fixture path")
            error.winerror = 5
            raise error
            yield

        with patch("awqm.windows_full_reset._hold_approved_reset_root", blocked):
            plan = type("Plan", (), {"identities": (), "root": "ignored"})()
            with self.assertRaises(ResetAdmissionFailure) as caught:
                _capture_full(plan, (), "S-1-5-21-1", lambda: True)
        self.assertEqual(caught.exception.diagnostic, "capture_root.access_denied")
        self.assertNotIn("private fixture path", str(caught.exception))
        with self.assertRaises(ValueError):
            with classify_reset_admission("arbitrary private path"):
                raise OSError("never reached")

    def test_native_capture_attestation_proves_category_without_data_paths(self):
        from awqm.data_reset_fence import ResetAdmissionFailure, classify_reset_admission
        for cause,code in (
            ("unexpected reset stage owner", "acl_owner"),
            ("unexpected reset stage ACL grant", "acl_grant"),
            ("null reset stage DACL", "acl_null"),
            ("unverified reset stage ACL entry", "acl_shape"),
            ("unexpected reset stage object", "object_identity"),
            ("unverified reset stage identity fields", "metadata_fields"),
            ("private literal path", "attestation"),
        ):
            with self.subTest(code=code), self.assertRaises(ResetAdmissionFailure) as caught:
                with classify_reset_admission("capture_file",target_group="control"):
                    raise ValueError(cause)
            self.assertEqual(caught.exception.diagnostic,"capture_file."+code+".control")
            self.assertNotIn(cause,str(caught.exception))
        with self.assertRaises(ValueError):
            with classify_reset_admission("capture_file",target_group="D:/private"):
                self.fail("accepted arbitrary group")

    def test_full_guard_failure_records_fixed_admission_boundary_without_mutating(self):
        from awqm.data_reset import StalePlan
        from awqm.data_reset_fence import ResetAdmissionFailure
        from contextlib import contextmanager
        with TemporaryDirectory() as temp:
            root = Path(temp)
            target = root / "devices.sqlite3"
            target.write_bytes(b"fixture")
            identity = _identity(target)
            plan = ResetPlan(root,"desktop",Mode.FULL,(target.name,),(),"a"*64,
                             ((target.name,identity),),identity[2],False,0,0)
            for error, code in (
                    (StalePlan("reset target changed"), "guard_acquire.stale_inventory"),
                    (StalePlan("reset confirmation does not match the current installation"), "guard_acquire.stale_scope"),
                    (ValueError("private fixture path"), "guard_acquire.attestation")):
                @contextmanager
                def blocked(*args, **kwargs):
                    raise error
                    yield
                with self.subTest(code=code), patch.object(full,"windows_reset_guard",blocked):
                    with self.assertRaises(ResetAdmissionFailure) as caught:
                        full.capture_windows_desktop_full_before_state(plan,backup=False,authorized=lambda:True)
                    self.assertEqual(caught.exception.diagnostic,code)
                    self.assertNotIn("private fixture path",str(caught.exception))
                    self.assertEqual(target.read_bytes(),b"fixture")
                    self.assertFalse((root/".awqm-reset-pending.json").exists())
