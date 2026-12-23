"""Internal selector has one bounded outcome, never an argument-supplied choice."""
from unittest import TestCase
from unittest.mock import patch
from awqm.windows_uninstall_prompt import Outcome
from awqm.windows_uninstall_reset import Choice


class NativeSelectorTests(TestCase):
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
                            (Outcome.CANCELLED,11),(Outcome.BLOCKED,12),(Outcome.NOT_AVAILABLE,13)):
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
