"""Internal selector has one bounded outcome, never an argument-supplied choice."""
from unittest import TestCase
from unittest.mock import patch
from awqm.windows_uninstall_prompt import Outcome
from awqm.windows_uninstall_reset import Choice


class NativeSelectorTests(TestCase):
    def test_first_dialog_shows_retained_data_and_defaults_to_cancel(self):
        import ctypes
        from awqm import windows_uninstall_selector as selector
        with patch.object(selector.sys,"platform","win32"), patch.object(ctypes,"WinDLL",create=True) as dll:
            def cancel(config,button,radio,verification):
                dialog=config._obj
                self.assertIn("외부 지정 폴더와 직접 내보낸 파일은 유지됩니다.",dialog.content)
                self.assertIn("다른 Windows 계정",dialog.content)
                self.assertEqual(dialog.radios[2].text,"C. 현재 사용자의 프로그램과 앱 내부 데이터 삭제")
                self.assertEqual((dialog.default_radio,dialog.default_button),(1101,2))
                button._obj.value=2
                return 0
            dll.return_value.TaskDialogIndirect.side_effect=cancel
            self.assertIsNone(selector.select_native_uninstall_choice())
            dll.return_value.TaskDialogIndirect.assert_called_once()

    def test_only_positive_exact_radio_selection_maps_to_choice(self):
        from awqm.windows_uninstall_selector import interpret_selection
        for i,choice in enumerate((Choice.A,Choice.B,Choice.C),1101):
            self.assertIs(interpret_selection(0,1001,i),choice)
            for failure in ((0,2,i),(0,0,i),(-1,1001,i),(0,1001,0),(0,1001,999)):
                self.assertIsNone(interpret_selection(*failure))

    def test_internal_entry_is_closed_for_unknown_or_cancelled_outcome(self):
        from awqm.windows_uninstall_selector import run_native_uninstall_selection
        from awqm import windows_uninstall_prompt as prompt
        for result,code in ((Outcome.PROGRAM_ONLY,0),(Outcome.VERIFIED_COMPLETE,10),
                            (Outcome.CANCELLED,11),(Outcome.BLOCKED,12),(Outcome.NOT_AVAILABLE,13),
                            (Outcome.REVIEW_REJECTED,14)):
            with patch.object(prompt,"run_held_uninstall_review",return_value=result) as run:
                self.assertEqual(run_native_uninstall_selection(),code)
                selector=run.call_args.args[0]
                self.assertTrue(callable(selector))
        with patch.object(prompt,"run_held_uninstall_review",return_value="completed"):
            self.assertEqual(run_native_uninstall_selection(),12)

class NativeSelectorObservationTests(TestCase):
    def test_partial_or_unreadable_native_children_never_qualify(self):
        from tools.installed_app_validation import _selector_radio_evidence
        self.assertIsNone(_selector_radio_evidence([(1101,True,1),(1102,True,0)]))
        self.assertIsNone(_selector_radio_evidence([(1101,True,1),(1102,False,0),(1103,True,0)]))
        self.assertIsNone(_selector_radio_evidence([(1101,True,0),(1102,True,1),(1103,True,0)]))
        self.assertIsNone(_selector_radio_evidence([(1101,True,1),(1101,True,1),(1102,True,0),(1103,True,0)]))
        self.assertEqual(_selector_radio_evidence([(1101,True,1),(1102,True,0),(1103,True,0)]),
                         {"default":"A","checked":[1101],"radio_ids":[1101,1102,1103]})

    def test_native_task_dialog_children_map_by_exact_visible_label_and_class(self):
        from tools.installed_app_validation import _native_selector_role
        expected = (
            ("A. 프로그램만 제거 (장비·설정·수집 이력 보존)", 9, 1101),
            ("B. 프로그램과 수집 이력 제거 (장비·설정 보존)", 9, 1102),
            ("C. 현재 사용자의 프로그램과 앱 내부 데이터 삭제", 9, 1103),
            ("선택한 범위로 계속", 0, 1001),
            ("Cancel", 1, 2),
        )
        for text,style,role in expected:
            self.assertEqual(_native_selector_role(text,"button",style),role)
            self.assertIsNone(_native_selector_role(text,"custom",style))
            self.assertIsNone(_native_selector_role(text+" forged","button",style))
        self.assertIsNone(_native_selector_role(expected[0][0],"button",0))
        self.assertIsNone(_native_selector_role(expected[3][0],"button",9))
        self.assertEqual(_native_selector_role("취소","button",1),2)
