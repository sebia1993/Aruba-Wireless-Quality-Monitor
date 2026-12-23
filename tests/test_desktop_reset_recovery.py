import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from awqm.data_reset import Mode
from awqm import data_reset_quiescence, windows_reset_plan, windows_reset_terminal, windows_security
from awqm.data_reset_fence import RecoveryRequired
from awqm.desktop_reset_recovery import FinalizingReset, offer_native_reset_recovery


class DesktopResetRecovery(unittest.TestCase):
    def setUp(self):
        self.box = Mock()
        self.constants = SimpleNamespace(MB_OK=0, MB_ICONWARNING=16, MB_YESNO=4,
                                         MB_DEFBUTTON2=256, MB_ICONINFORMATION=64, IDYES=6, IDNO=7)
        self.enterContext(patch.dict(sys.modules, {"win32con": self.constants,
                                                  "win32gui": SimpleNamespace(MessageBox=self.box)}))
        self.candidate = FinalizingReset("a"*32, Mode.HISTORY, "rollback")
        self.inspect = self.enterContext(patch("awqm.desktop_reset_recovery.inspect_finalizing_reset",
                                               return_value=self.candidate))
        self.resume = self.enterContext(patch("awqm.windows_reset_plan.resume_original_windows_reset",
                                              return_value=SimpleNamespace(status="completed")))

    def test_background_start_does_not_inspect_prompt_or_resume(self):
        self.assertFalse(offer_native_reset_recovery(background=True))
        self.inspect.assert_not_called()
        self.box.assert_not_called()
        self.resume.assert_not_called()

    def test_decline_displays_exact_operation_and_does_not_resume(self):
        self.box.return_value = self.constants.IDNO
        self.assertFalse(offer_native_reset_recovery())
        _, message, _, flags = self.box.call_args.args
        self.assertIn(self.candidate.operation_id, message)
        self.assertIn("수집 이력 초기화", message)
        self.assertIn("최종 정리", message)
        self.assertIn("원복", message)
        self.assertTrue(flags & self.constants.MB_DEFBUTTON2)
        self.resume.assert_not_called()

    def test_confirm_is_bound_to_exact_operation_phase_disposition(self):
        self.box.return_value = self.constants.IDYES
        self.assertTrue(offer_native_reset_recovery())
        arguments = self.resume.call_args.kwargs
        self.assertEqual((arguments["operation_id"], arguments["phase"], arguments["disposition"]),
                         (self.candidate.operation_id, "closeout", "rollback"))
        approve = arguments["authorize"]
        self.assertTrue(approve(self.candidate.operation_id, "closeout", "rollback"))
        self.assertFalse(approve(self.candidate.operation_id, "sealed", "rollback"))
        self.assertFalse(approve(self.candidate.operation_id, "closeout", "commit"))
        self.assertFalse(approve("b"*32, "closeout", "rollback"))

    def test_unverified_or_incomplete_evidence_refuses_to_offer_destructive_action(self):
        self.inspect.side_effect = RecoveryRequired()
        self.assertFalse(offer_native_reset_recovery())
        self.assertEqual(self.box.call_args.args[3], self.constants.MB_ICONWARNING)
        self.resume.assert_not_called()

    def test_resume_failure_never_admits_normal_startup(self):
        self.box.return_value = self.constants.IDYES
        self.resume.side_effect = RecoveryRequired()
        self.assertFalse(offer_native_reset_recovery())
        self.assertIn("확인하지 못했습니다", self.box.call_args.args[1])

    def test_partial_gate_decline_and_bound_native_dispositions(self):
        from awqm.desktop_reset_handoff import PARTIAL_RESET_RECOVERY_NATIVE_QUALIFIED
        self.assertTrue(PARTIAL_RESET_RECOVERY_NATIVE_QUALIFIED)
        from awqm.desktop_reset_handoff import PARTIAL_RESET_NATIVE_QUALIFIED, BACKED_RESET_NATIVE_QUALIFIED
        self.assertTrue(PARTIAL_RESET_NATIVE_QUALIFIED)
        self.assertFalse(BACKED_RESET_NATIVE_QUALIFIED)
        self.inspect.return_value=FinalizingReset("a"*32,Mode.FULL,"rollback",phase="sealed",partial=True)
        with patch("awqm.windows_partial_reset_coordinator.resume_partial_reset_candidate") as resume:
            with patch("awqm.desktop_reset_handoff.PARTIAL_RESET_RECOVERY_NATIVE_QUALIFIED",False):
                self.assertFalse(offer_native_reset_recovery());resume.assert_not_called()
            with patch("awqm.desktop_reset_handoff.PARTIAL_RESET_RECOVERY_NATIVE_QUALIFIED",True):
                self.box.return_value=self.constants.IDNO
                self.assertFalse(offer_native_reset_recovery());resume.assert_not_called()
                self.box.return_value=self.constants.IDYES
                resume.return_value=SimpleNamespace(status="completed")
                self.assertTrue(offer_native_reset_recovery())
                args=resume.call_args.kwargs
                self.assertEqual((args["phase"],args["disposition"]),("sealed","rollback"))
                self.assertTrue(args["authorize"]("a"*32,"sealed","rollback"))
                self.assertFalse(args["authorize"]("a"*32,"sealed","commit"))
                self.assertFalse(args["authorize"]("b"*32,"sealed","rollback"))
                self.inspect.return_value=FinalizingReset("a"*32,Mode.FULL,"commit",phase="terminal",partial=True)
                self.assertTrue(offer_native_reset_recovery())
                args=resume.call_args.kwargs
                self.assertTrue(args["authorize"]("a"*32,"terminal","commit"))
                self.assertFalse(args["authorize"]("a"*32,"terminal","rollback"))
        self.resume.assert_not_called()

    def test_partial_startup_discovery_offers_only_authenticated_terminal_disposition(self):
        from pathlib import Path
        from awqm.desktop_reset_recovery import _inspect_partial_finalizing_reset
        from awqm.data_reset_journal import PendingReset
        intent=PendingReset("a"*32,"desktop",Mode.FULL,(1,2),"b"*64,1,True,native=True,partial_backup=True)
        plan=SimpleNamespace(mode=Mode.FULL)
        with (patch("awqm.uninstall_scope.owned_file",side_effect=lambda root,name:object() if "terminal" in name else None),
              patch("awqm.windows_partial_reset_coordinator.load_partial_reset_candidate",return_value=(plan,intent)),
              patch("awqm.data_reset_quiescence.classify_windows_desktop_terminal_cleanup",side_effect=lambda p,i,disposition,authorized:True if disposition=="commit" else (_ for _ in ()).throw(RecoveryRequired())),
              patch("awqm.windows_security.current_sid",return_value="sid"),
              patch("awqm.windows_partial_reset_coordinator.resume_partial_reset_candidate") as resume):
            self.assertEqual(_inspect_partial_finalizing_reset(Path("ignored"),intent,"sid"),
                FinalizingReset(intent.id,Mode.FULL,"commit",phase="terminal",partial=True))
            resume.assert_not_called()
        with (patch("awqm.uninstall_scope.owned_file",return_value=None),
              patch("awqm.windows_partial_reset_disarm.disarm_partial_reset_candidate",side_effect=RecoveryRequired()),
              patch("awqm.windows_partial_reset_coordinator.load_partial_reset_candidate",return_value=(plan,intent)) as load,
              patch("awqm.windows_full_reset.inspect_windows_desktop_full_custody",return_value=("held",))):
            self.assertEqual(_inspect_partial_finalizing_reset(Path("ignored"),intent,"sid"),
                FinalizingReset(intent.id,Mode.FULL,"rollback",phase="sealed",partial=True))
            self.assertEqual(load.call_args.kwargs["disposition"],"rollback")
            self.assertEqual(load.call_args.kwargs["phase"],"sealed")
        with (patch("awqm.uninstall_scope.owned_file",return_value=None),
              patch("awqm.windows_partial_reset_disarm.disarm_partial_reset_candidate",return_value="available") as disarm,
              patch("awqm.windows_partial_reset_coordinator.load_partial_reset_candidate") as load):
            self.assertEqual(_inspect_partial_finalizing_reset(Path("ignored"),intent,"sid"),
                FinalizingReset(intent.id,Mode.FULL,"disarm",phase="pre_custody",partial=True))
            self.assertFalse(disarm.call_args.kwargs["finish"]);load.assert_not_called()


class FinalizingEvidence(unittest.TestCase):
    def test_disposition_from_exact_closeout_and_scope_rechecked(self):
        from contextlib import ExitStack, nullcontext
        from pathlib import Path
        from unittest.mock import sentinel
        from awqm import data_reset_quiescence as native, windows_security as win
        from awqm.data_reset_journal import PendingReset
        from awqm.desktop_reset_recovery import inspect_finalizing_reset
        from awqm import windows_reset_plan, windows_reset_terminal

        from tempfile import TemporaryDirectory
        root = Path(self.enterContext(TemporaryDirectory())).resolve() / "AWQM" / "desktop"
        root.mkdir(parents=True)
        intent = PendingReset("a"*32, "desktop", Mode.FULL, (19,23), "b"*64, 1, False, True)
        plan = SimpleNamespace(mode=Mode.FULL)
        with ExitStack() as stack:
            def mock(obj, name, **kwargs):
                return stack.enter_context(patch.object(obj,name,**kwargs))
            mock(native, "_is_windows", return_value=True)
            mock(native, "_native_scope_root", return_value=root)
            mock(native, "_desktop_scm_state", return_value="stopped")
            mock(native, "collection_lease", side_effect=nullcontext)
            mock(native, "settings_restore_guard", side_effect=lambda *a,**k: nullcontext())
            admitted = Mock(return_value=True)
            mock(native, "read_windows_desktop_recovery_intent",
                 side_effect=lambda *a,**k: nullcontext(admitted))
            mock(win, "current_sid", return_value="S-1-5-21-1")
            mock(win, "_hold_approved_reset_root",
                 side_effect=lambda *a: nullcontext((root, SimpleNamespace(identity=intent.root_identity))))
            mock(win, "read_held_windows_reset_marker", return_value=intent.bytes())
            evidence = mock(win, "_hold_windows_reset_evidence",
                            side_effect=lambda *a,**k: nullcontext(((19,34),b"fixture")))
            mock(windows_reset_plan, "load_original_windows_reset_plan", return_value=(plan,intent))
            mock(windows_reset_terminal, "decode_terminal_closeout",
                 side_effect=[RecoveryRequired(), ((("proof",(19,30),b"proof"),),sentinel.inventory)])
            cleanup = mock(win, "observe_windows_terminal_cleanup", return_value=None)
            controls = mock(win, "observe_windows_terminal_control_cleanup")
            self.assertEqual(inspect_finalizing_reset(), FinalizingReset(intent.id, Mode.FULL, "rollback"))
            self.assertEqual(evidence.call_args.args[1], ".awqm-reset-closeout-" + intent.id)
            cleanup.assert_called_once_with(plan,intent,"S-1-5-21-1",sentinel.inventory,directories=True)
            controls.assert_called_once()
            self.assertNotIn("delete", controls.call_args.kwargs)
            mock(windows_reset_terminal, "decode_terminal_closeout",
                 return_value=((("proof",(19,30),b"proof"),),sentinel.inventory))
            admitted.return_value = False
            with self.assertRaises(RecoveryRequired):
                inspect_finalizing_reset()

    def test_unqualified_backed_marker_never_opens_plan_or_external_backup(self):
        from contextlib import nullcontext
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from awqm.data_reset_journal import PendingReset
        from awqm.desktop_reset_recovery import inspect_finalizing_reset
        root=Path(self.enterContext(TemporaryDirectory())).resolve()/"AWQM"/"desktop"
        root.mkdir(parents=True)
        for mode in Mode:
            intent=PendingReset("a"*32,"desktop",mode,(19,23),"b"*64,1,True,True)
            with self.subTest(mode=mode), \
                 patch.object(data_reset_quiescence,"_is_windows",return_value=True), \
                 patch.object(data_reset_quiescence,"_native_scope_root",return_value=root), \
                 patch.object(data_reset_quiescence,"_desktop_scm_state",return_value="stopped"), \
                 patch.object(data_reset_quiescence,"collection_lease",side_effect=nullcontext), \
                 patch.object(data_reset_quiescence,"settings_restore_guard",side_effect=lambda *a,**k:nullcontext()), \
                 patch.object(windows_security,"current_sid",return_value="S-1-5-21-1"), \
                 patch.object(windows_security,"_hold_approved_reset_root",
                              side_effect=lambda *a:nullcontext((root,SimpleNamespace(identity=intent.root_identity)))), \
                 patch.object(windows_security,"read_held_windows_reset_marker",return_value=intent.bytes()), \
                 patch.object(windows_reset_plan,"load_original_windows_reset_plan") as load:
                with self.assertRaises(RecoveryRequired):
                    inspect_finalizing_reset()
                load.assert_not_called()
