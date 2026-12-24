import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from awqm.data_reset import Mode, _identity, preview
from awqm.data_reset_fence import RecoveryRequired
from awqm.data_reset_journal import PendingReset
from awqm.windows_reset_plan import (
    MAX_PLAN_BYTES, _canonical, decode_windows_reset_plan, encode_windows_reset_plan,
)

OWNER = "S-1-5-21-1"
NATIVE_ROOT = (23, 123)
OPERATION = "a" * 32


class WindowsResetPlan(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve() / "AWQM" / "desktop"
        (self.root / "data").mkdir(parents=True)
        for name in ("association.db", "core.db", "interests.db"):
            (self.root / "data" / name).write_bytes(name.encode())
        (self.root / "unmanaged.txt").write_bytes(b"outside the plan")

    def evidence(self, mode, backup=False):
        plan = preview(self.root, "desktop", mode)
        intent = PendingReset(OPERATION, "desktop", mode, NATIVE_ROOT, plan.signature,
                              len(plan.purge_files) + len(plan.mixed_databases), backup, native=True)
        raw = encode_windows_reset_plan(plan, intent, OWNER, stat_root=_identity(self.root)[:2])
        return plan, intent, raw

    def test_history_and_full_are_exact(self):
        for mode in Mode:
            for backup in (False, True):
                with self.subTest(mode=mode, backup=backup):
                    plan, intent, raw = self.evidence(mode, backup)
                    self.assertEqual(decode_windows_reset_plan(raw, self.root, intent, OWNER), plan)

    def test_fresh_interpreter_after_synthetic_partial_change(self):
        original, _, raw = self.evidence(Mode.HISTORY)
        (self.root / "data" / "association.db").unlink()
        (self.root / "data" / "core.db").write_bytes(b"synthetic replacement")
        script = """
import json, sys
from pathlib import Path
from awqm.data_reset_journal import _decode_bound
from awqm.windows_reset_plan import decode_windows_reset_plan
raw = sys.stdin.buffer.read()
root = Path(sys.argv[1])
intent = _decode_bound(json.loads(raw)["intent"].encode(), "desktop", (23, 123), native=True)
plan = decode_windows_reset_plan(raw, root, intent, sys.argv[2])
print(json.dumps([plan.signature, plan.identities, plan.purge_files, plan.mixed_databases]))
"""
        proc = subprocess.run([sys.executable, "-c", script, str(self.root), OWNER],
                              input=raw, capture_output=True, check=True, timeout=10)
        self.assertEqual(json.loads(proc.stdout), json.loads(json.dumps(
            [original.signature, original.identities, original.purge_files, original.mixed_databases])))

    def test_forged_foreign_and_partial_checkpoints_fail_closed(self):
        from dataclasses import replace

        _, intent, raw = self.evidence(Mode.HISTORY)
        value = json.loads(raw)
        row = value["rows"][0]
        for i, label in enumerate(("volume", "inode", "size", "mtime", "mode")):
            with self.subTest(identity=label):
                forged = list(row[1])
                forged[i] += 1
                rows = [[row[0], forged], *value["rows"][1:]]
                with self.assertRaises(RecoveryRequired):
                    decode_windows_reset_plan(_canonical({**value, "rows": rows}), self.root, intent, OWNER)
        for candidate_root, candidate_intent, owner in (
            (self.root, intent, "S-1-5-21-2"),
            (self.root.parent, intent, OWNER),
            (self.root, replace(intent, scope="service"), OWNER),
            (self.root, replace(intent, root_identity=(23, 124)), OWNER),
            (self.root, replace(intent, mode=Mode.FULL), OWNER),
            (self.root, replace(intent, backup=True), OWNER),
            (self.root, replace(intent, target_count=0), OWNER),
            (self.root, replace(intent, id="b" * 32), OWNER),
        ):
            with self.assertRaises(RecoveryRequired):
                decode_windows_reset_plan(raw, candidate_root, candidate_intent, owner)
        for partial in (b"", raw[:-1], raw[:len(raw)//2], raw + b"\n", b" " * (MAX_PLAN_BYTES + 1),
                        raw.replace(b'"format":1', b'"format":1,"format":1'),
                        _canonical({**value, "rows": [["data/../core.db", row[1]], *value["rows"][1:]]})):
            with self.assertRaises(RecoveryRequired):
                decode_windows_reset_plan(partial, self.root, intent, OWNER)

    def test_native_checkpoint_boundary_requires_exact_write_and_fresh_authority(self):
        from contextlib import nullcontext
        from unittest.mock import Mock, patch
        from awqm.windows_reset_plan import load_original_windows_reset_plan, persist_original_windows_reset_plan

        plan, intent, raw = self.evidence(Mode.HISTORY)
        receipt_id = (23, 456)
        raw_holder = self.enterContext(patch("awqm.windows_security._hold_windows_reset_evidence",
                                             return_value=nullcontext((receipt_id, raw))))
        writer = self.enterContext(patch("awqm.windows_security._write_held_desktop_reset_evidence",
                                         return_value=receipt_id))
        self.enterContext(patch("awqm.windows_security.current_sid", return_value=OWNER))
        persist_original_windows_reset_plan(plan, intent, OWNER, stat_root=_identity(self.root)[:2],
                                            authorized=lambda: True)
        writer.assert_called_once()
        self.assertEqual(writer.call_args.args[:5],
                         (self.root, ".awqm-reset-original-plan-" + OPERATION, NATIVE_ROOT, OWNER, raw))
        raw_holder.return_value = nullcontext((receipt_id, raw[:-1]))
        with self.assertRaises(RecoveryRequired):
            persist_original_windows_reset_plan(plan, intent, OWNER, stat_root=_identity(self.root)[:2],
                                                authorized=lambda: True)
        raw_holder.return_value = nullcontext(raw)
        self.enterContext(patch("awqm.windows_security._hold_approved_reset_root",
            return_value=nullcontext((self.root, Mock(identity=NATIVE_ROOT)))))
        native_marker = self.enterContext(patch("awqm.windows_security.read_held_windows_reset_marker",
                                                return_value=intent.bytes()))
        for name, kwargs in {
            "_is_windows": {"return_value": True},
            "_native_scope_root": {"return_value": self.root},
            "_desktop_scm_state": {"return_value": "stopped"},
            "settings_restore_guard": {"side_effect": lambda *a, **k: nullcontext()},
            "collection_lease": {"side_effect": lambda: nullcontext()},
        }.items():
            self.enterContext(patch("awqm.data_reset_quiescence." + name, **kwargs))

        (self.root / "data" / "association.db").unlink()
        auth = lambda id, choice: (id, choice) == (OPERATION, "rollback")
        self.assertEqual(load_original_windows_reset_plan(authorize=auth, operation_id=OPERATION,
                                                          disposition="rollback"), (plan, intent))
        with self.assertRaises(RecoveryRequired):
            load_original_windows_reset_plan(authorize=auth, operation_id=OPERATION, disposition="commit")
        native_marker.side_effect = [intent.bytes(), b"partial"]
        with self.assertRaises(RecoveryRequired):
            load_original_windows_reset_plan(authorize=auth, operation_id=OPERATION, disposition="rollback")

    def test_resume_uses_exact_loaded_plan_and_current_phase_authority(self):
        from unittest.mock import patch
        from awqm.windows_reset_plan import resume_original_windows_reset
        for mode in Mode:
            with self.subTest(mode=mode):
                original, intent, _ = self.evidence(mode)
                module = "awqm.windows_" + mode.value + "_reset"
                auth = lambda operation, phase, disposition: (
                    operation, phase, disposition) == (OPERATION, "sealed", "rollback")
                with patch("awqm.windows_reset_plan.load_original_windows_reset_plan",
                           return_value=(original, intent)) as load, \
                        patch(module + ".resume_windows_desktop_" + mode.value + "_reset") as resume:
                    self.assertIs(resume_original_windows_reset(authorize=auth, operation_id=OPERATION,
                                                                phase="sealed", disposition="rollback"),
                                  resume.return_value)
                    self.assertEqual(resume.call_args.args, (original, intent))
                    self.assertEqual(resume.call_args.kwargs["phase"], "sealed")
                    self.assertTrue(resume.call_args.kwargs["authorized"]())
                    self.assertTrue(load.call_args.kwargs["authorize"](OPERATION, "rollback"))
                    self.assertFalse(load.call_args.kwargs["authorize"](OPERATION, "commit"))
                    with self.assertRaises(RecoveryRequired):
                        resume_original_windows_reset(authorize=auth, operation_id=OPERATION,
                                                      phase="unsealed", disposition="rollback")
                    load.assert_called_once()

    @unittest.skipUnless(sys.platform == "win32", "native NTFS required")
    def test_native_protected_checkpoint_reopens_without_live_inventory(self):
        from unittest.mock import patch
        from awqm import data_reset_quiescence as native
        from awqm.data_reset_fence import require_startup_clear
        from awqm.windows_reset_plan import load_original_windows_reset_plan

        # Only the temporary root and fabricated SCM observation are used.
        reviewed = preview(self.root, "desktop", Mode.HISTORY)
        with patch.object(native, "_native_scope_root", return_value=self.root), \
                patch.object(native, "_desktop_scm_state", return_value="stopped"):
            intent = native.prepare_windows_desktop_reset_intent(reviewed, backup=False,
                                                               authorized=lambda: True)
            with self.assertRaises(RecoveryRequired):
                require_startup_clear(self.root)
            (self.root / "data" / "association.db").rename(self.root / "synthetic-moved.bin")
            self.assertEqual(load_original_windows_reset_plan(
                authorize=lambda id_, choice: (id_, choice) == (intent.id, "rollback"),
                operation_id=intent.id, disposition="rollback"), (reviewed, intent))
            with self.assertRaises(RecoveryRequired):
                require_startup_clear(self.root)
