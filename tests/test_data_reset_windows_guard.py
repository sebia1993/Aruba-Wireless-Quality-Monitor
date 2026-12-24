"""Isolated Windows reset admission contracts; never query or alter real SCM."""
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from awqm import data_reset_quiescence as gate
from awqm.collection_owner import CollectionBusy
from awqm.data_reset import Mode, StalePlan, preview
from awqm.uninstall_scope import RESET_MARKER


class WindowsGuard(unittest.TestCase):
    def setUp(self):
        base = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.desktop = base / "Local" / "AWQM" / "desktop"
        self.service = base / "ProgramData" / "AWQM"
        self.desktop.mkdir(parents=True)
        self.service.mkdir(parents=True)
        self.events = []
        self.state = "stopped"
        self.permitted = True
        self.enterContext(patch.object(gate, "_is_windows", return_value=True, create=True))
        self.enterContext(patch.object(gate, "_native_scope_root",
                                       side_effect=lambda scope: getattr(self, scope), create=True))
        self.enterContext(patch.object(gate, "collection_lease",
                                       side_effect=self.lease, create=True))
        self.enterContext(patch.object(gate, "settings_restore_guard", side_effect=self.control))
        self.enterContext(patch.object(gate, "_desktop_scm_state",
                                       side_effect=lambda: self.state, create=True))
        self.enterContext(patch.object(gate, "_native_registered_service",
                                       side_effect=self.scm, create=True))

    @contextmanager
    def lease(self):
        self.events.append("machine acquired")
        try:
            yield
        finally:
            self.events.append("machine released")

    @contextmanager
    def control(self, root, *, strict_global):
        self.assertTrue(strict_global)
        self.events.append("control acquired")
        try:
            yield
        finally:
            self.events.append("control released")

    @contextmanager
    def scm(self, root):
        self.assertEqual(root, self.service)
        self.events.append("scm opened")
        def revalidate():
            self.events.append("scm checked")
            if self.state != "stopped":
                raise CollectionBusy(reason="service_active")
        revalidate()
        try:
            yield revalidate
        finally:
            self.events.append("scm closed")

    def test_native_marker_uses_exact_owned_plan_and_roundtrips_without_data_changes(self):
        from types import SimpleNamespace
        from awqm import windows_security as native
        from awqm.data_reset_fence import RecoveryRequired
        from awqm.data_reset_journal import _decode
        from awqm.windows_reset_plan import decode_windows_reset_plan
        journal=[]
        checkpoint=[]
        owner="S-1-5-21-1"
        resource=self.desktop/"data"/"association.db"
        resource.parent.mkdir()
        resource.write_bytes(b"synthetic original")
        plan=preview(self.desktop,"desktop",Mode.HISTORY)

        @contextmanager
        def root(path):
            self.assertEqual(path,self.desktop)
            self.assertEqual(self.events[-1],"control acquired")
            yield path,SimpleNamespace(identity=(19,23))

        def write(path,identity,sid,data,*,authorized):
            self.assertEqual((path,identity,sid),(self.desktop,(19,23),owner))
            self.assertIs(authorized(),True)
            journal.append(data)
            (path/RESET_MARKER).write_bytes(data)

        def write_checkpoint(path,leaf,identity,sid,data,*,authorized):
            self.assertEqual(self.events[-1],"control acquired")
            self.assertEqual((path,identity,sid),(self.desktop,(19,23),owner))
            self.assertTrue(leaf.startswith(".awqm-reset-original-plan-"))
            self.assertTrue((path/RESET_MARKER).is_file())
            self.assertEqual(resource.read_bytes(),b"synthetic original")
            self.assertIs(authorized(),True)
            checkpoint.append(data)
            return (19,31)

        @contextmanager
        def held_checkpoint(path,leaf,identity,sid,*,include_identity):
            self.assertTrue(include_identity)
            yield ((19,31),checkpoint[0])

        with patch.object(native,"_hold_approved_reset_root",side_effect=root), \
             patch.object(native,"current_sid",return_value=owner), \
             patch.object(native,"_write_held_desktop_reset_marker",side_effect=write) as writer, \
             patch.object(native,"read_held_windows_reset_marker",side_effect=lambda *a:journal[-1]), \
             patch.object(native,"_write_held_desktop_reset_evidence",side_effect=write_checkpoint), \
             patch.object(native,"_hold_windows_reset_evidence",side_effect=held_checkpoint):
            intent=gate.prepare_windows_desktop_reset_intent(plan,backup=True,authorized=lambda:self.permitted)
            with self.assertRaises(RecoveryRequired):
                gate.prepare_windows_desktop_reset_intent(plan,backup=True,authorized=lambda:self.permitted)
            writer.assert_called_once()
        self.assertEqual(decode_windows_reset_plan(checkpoint[0],self.desktop,intent,owner),plan)
        self.assertEqual(intent.root_identity,(19,23))
        self.assertEqual(intent.plan_signature,plan.signature)
        self.assertTrue(intent.backup)
        self.assertEqual(resource.read_bytes(),b"synthetic original")
        self.assertIn(b'"format":2',journal[0])
        self.assertNotIn(b"association.db",journal[0])
        with self.assertRaises(RecoveryRequired):
            _decode(journal[0],"desktop",SimpleNamespace(st_dev=19,st_ino=23))

    def test_failed_original_checkpoint_keeps_fence_and_never_returns_prepared(self):
        from contextlib import nullcontext
        from types import SimpleNamespace
        from awqm import windows_security as native
        from awqm.data_reset_fence import RecoveryRequired, require_startup_clear

        source=self.desktop/"devices.sqlite3"
        source.write_bytes(b"synthetic original")
        plan=preview(self.desktop,"desktop",Mode.FULL)
        marker=self.desktop/RESET_MARKER

        def write(path,identity,owner,raw,*,authorized):
            self.assertTrue(authorized())
            marker.write_bytes(raw)

        with patch.object(native,"_hold_approved_reset_root",
                          return_value=nullcontext((self.desktop,SimpleNamespace(identity=(19,23))))), \
             patch.object(native,"current_sid",return_value="S-1-5-21-1"), \
             patch.object(native,"_write_held_desktop_reset_marker",side_effect=write), \
             patch.object(native,"read_held_windows_reset_marker",side_effect=lambda *a:marker.read_bytes()), \
             patch.object(native,"_write_held_desktop_reset_evidence",side_effect=OSError("synthetic failed write")):
            with self.assertRaises(RecoveryRequired):
                gate.prepare_windows_desktop_reset_intent(plan,backup=False,authorized=lambda:True)
        with self.assertRaises(RecoveryRequired):
            require_startup_clear(self.desktop)
        self.assertEqual(source.read_bytes(),b"synthetic original")

    def test_native_marker_for_other_scope_never_takes_ownership(self):
        plan=preview(self.service,"service",Mode.FULL)
        with self.assertRaises(StalePlan):
            gate.prepare_windows_desktop_reset_intent(plan,backup=False,authorized=lambda:True)
        self.assertEqual(self.events,[])

    def test_desktop_refuses_unknown_or_active_service_before_control(self):
        plan = preview(self.desktop, "desktop", Mode.HISTORY)
        for state in ("unknown", "running", "start_pending"):
            self.state = state
            self.events.clear()
            with self.assertRaises(CollectionBusy), gate.windows_reset_guard(plan, authorized=lambda: True):
                self.fail("Desktop allowed while SCM state was uncertain")
            self.assertEqual(self.events, ["machine acquired", "machine released"])
        self.assertFalse((self.desktop / RESET_MARKER).exists())

    def test_wrong_root_never_reaches_native_locks(self):
        another = self.desktop.parents[2] / "Other" / "AWQM" / "desktop"
        another.mkdir(parents=True)
        with self.assertRaises(StalePlan), gate.windows_reset_guard(
                preview(another, "desktop", Mode.HISTORY), authorized=lambda: True):
            self.fail("other user's path accepted")
        self.assertEqual(self.events, [])

    def test_service_rechecks_scm_and_authorization_while_holding_both_locks(self):
        plan = preview(self.service, "service", Mode.HISTORY)
        with gate.windows_reset_guard(plan, authorized=lambda: self.permitted) as revalidate:
            self.assertEqual(self.events, ["machine acquired", "scm opened", "scm checked",
                                          "control acquired", "scm checked"])
            self.state = "running"
            with self.assertRaises(CollectionBusy):
                revalidate()
            self.state = "stopped"
            self.permitted = False
            with self.assertRaises(StalePlan):
                revalidate()
        self.assertEqual(self.events[-3:], ["control released", "scm closed", "machine released"])
        self.assertFalse((self.service / RESET_MARKER).exists())

    def test_desktop_revalidates_guarded_inventory_and_leaves_original(self):
        data = self.desktop / "devices.sqlite3"
        data.write_bytes(b"fixture")
        plan = preview(self.desktop, "desktop", Mode.HISTORY)
        with gate.windows_reset_guard(plan, authorized=lambda: True) as revalidate:
            data.write_bytes(b"synthetic changed identity")
            with self.assertRaises(StalePlan):
                revalidate()
        self.assertEqual(data.read_bytes(), b"synthetic changed identity")
        self.assertFalse((self.desktop / RESET_MARKER).exists())

    def test_native_recovery_reads_only_same_intent_under_both_owner_locks(self):
        from dataclasses import replace
        from awqm import windows_security as native
        from awqm.data_reset_fence import RecoveryRequired
        from awqm.data_reset_journal import PendingReset

        plan = preview(self.desktop, "desktop", Mode.HISTORY)
        original = PendingReset("8"*32, "desktop", Mode.HISTORY, (19,23), plan.signature,
                                len(plan.purge_files)+len(plan.mixed_databases), False, native=True)
        owner = ["fixture-owner"]
        expected = [original]
        def read(path, identity, sid):
            self.assertEqual((path,identity,sid),(self.desktop,(19,23),"fixture-owner"))
            self.assertIn("control acquired", self.events)
            return expected[0].bytes()
        with patch.object(native,"current_sid",side_effect=lambda:owner[0]), \
             patch.object(native,"read_held_windows_reset_marker",side_effect=read) as reader, \
             patch.object(native,"_write_held_desktop_reset_marker") as writer:
            with gate.read_windows_desktop_recovery_intent(plan, original, authorized=lambda:self.permitted) as check:
                self.assertIs(check(), True)
                self.state = "running"
                self.assertIs(check(), False)
                self.state = "stopped"
                owner[0] = "different-local-owner"
                self.assertIs(check(), False)
                owner[0] = "fixture-owner"
                expected[0] = replace(original, id="9"*32)
                self.assertIs(check(), False)
                expected[0] = original
                self.assertIs(check(), True)
            self.assertIs(check(), False)
            self.assertEqual(reader.call_count, 4)
            writer.assert_not_called()
            with self.assertRaises(RecoveryRequired):
                with gate.read_windows_desktop_recovery_intent(plan, replace(original, native=False),
                                                               authorized=lambda:True):
                    self.fail("POSIX journal admitted as a Windows receipt")


    def test_private_native_manifest_is_bound_and_held_under_current_recovery_intent(self):
        from dataclasses import replace
        from datetime import datetime, timezone
        from awqm import windows_security as native
        from awqm.data_reset_fence import RecoveryRequired
        from awqm.data_reset_journal import PendingReset
        from awqm.windows_reset_manifest import WindowsTransferManifest

        live = self.desktop/"devices.sqlite3"
        live.write_bytes(b"fixture")
        plan = preview(self.desktop,"desktop",Mode.HISTORY)
        owner = "S-1-5-21-1-2-3-1001"
        intent = PendingReset("a"*32,"desktop",Mode.HISTORY,(19,23),plan.signature,1,False,True)
        when = datetime(2026,12,22,tzinfo=timezone.utc)
        proof = WindowsTransferManifest(intent,owner,(19,25),(19,26),
            (("devices.sqlite3",(19,23),((19,28),7,when,"b"*64),((19,29),7,when,"c"*64)),))
        marker = [intent]
        payload = [proof.bytes()]
        held = [False]
        changed = ["none"]

        @contextmanager
        def manifest(path, intent_id, identity, sid):
            self.assertEqual((path,intent_id,identity,sid),(self.desktop,intent.id,intent.root_identity,owner))
            self.assertEqual(self.events[-2:],["machine acquired","control acquired"])
            held[0] = True
            try:
                yield payload[0]
            finally:
                held[0] = False

        def observe(root,intent_id,sid,records,**ids):
            self.assertTrue(held[0])
            self.assertEqual((root,intent_id,sid,records),(self.desktop,intent.id,owner,proof.records))
            self.assertEqual(ids,dict(root_identity=(19,23),stage_identity=(19,25),holding_identity=(19,26)))
            if changed[0]=="marker":
                marker[0] = replace(intent,id="e"*32)
            if changed[0]=="permission":
                self.permitted = False
            return ("untouched",)

        with patch.object(native,"current_sid",return_value=owner), \
             patch.object(native,"read_held_windows_reset_marker",side_effect=lambda *_:marker[0].bytes()), \
             patch.object(native,"hold_windows_reset_transfer_manifest",side_effect=manifest), \
             patch.object(native,"observe_windows_mixed_reset_group",side_effect=observe) as observer, \
             patch.object(native,"_write_held_desktop_reset_marker") as writer:
            run = lambda:gate.inspect_windows_desktop_mixed_recovery(plan,intent,authorized=lambda:self.permitted)
            self.assertEqual(run(),("untouched",))
            self.assertFalse(held[0])
            payload[0] = b"torn"
            with self.assertRaises(RecoveryRequired):
                run()
            observer.assert_called_once()
            payload[0] = proof.bytes()
            for change in ("marker","permission"):
                changed[0] = change
                with self.assertRaises(RecoveryRequired):
                    run()
                marker[0] = intent
                self.permitted = True
            self.assertFalse(held[0])
            writer.assert_not_called()
            self.assertEqual(live.read_bytes(),b"fixture")


class StrictGlobalControlMutex(unittest.TestCase):
    def native(self, status, *, open_handle):
        import ctypes
        from types import SimpleNamespace
        from unittest.mock import Mock

        kernel = SimpleNamespace(
            CreateMutexW=Mock(return_value=None), OpenMutexW=Mock(return_value=open_handle),
            WaitForSingleObject=Mock(return_value=status), CloseHandle=Mock(return_value=True),
            ReleaseMutex=Mock(return_value=True), LocalFree=Mock())
        advapi = SimpleNamespace(ConvertStringSecurityDescriptorToSecurityDescriptorW=Mock(return_value=True))
        self.enterContext(patch.object(ctypes, "WinDLL", side_effect=lambda dll, **_: (
            kernel if dll == "kernel32" else advapi), create=True))
        self.enterContext(patch.object(ctypes, "get_last_error", return_value=5, create=True))
        return kernel

    def test_access_denied_only_attempts_same_namespace_with_minimal_rights(self):
        from awqm.control_ledger import _acquire_win32_global_mutex
        k = self.native(0, open_handle=83)
        name = r"Global\AWQM-synthetic-reset"
        self.assertEqual(_acquire_win32_global_mutex(name, timeout=0.1, strict_global=True), 83)
        self.assertEqual(k.CreateMutexW.call_count, 1)
        k.OpenMutexW.assert_called_once_with(0x00100001, False, name)

    def test_unopened_or_abandoned_global_mutex_does_not_grant_scope(self):
        from awqm.control_ledger import ControlLedgerError, _acquire_win32_global_mutex
        name = r"Global\AWQM-synthetic-reset"
        k = self.native(0x80, open_handle=None)
        with self.assertRaises(ControlLedgerError):
            _acquire_win32_global_mutex(name, timeout=0.1, strict_global=True)
        self.assertEqual(k.CreateMutexW.call_count, 1)
        k.WaitForSingleObject.assert_not_called()
        k.OpenMutexW.return_value = 83
        with self.assertRaises(ControlLedgerError):
            _acquire_win32_global_mutex(name, timeout=0.1, strict_global=True)
        k.ReleaseMutex.assert_called_once_with(83)
        k.CloseHandle.assert_called_once_with(83)
