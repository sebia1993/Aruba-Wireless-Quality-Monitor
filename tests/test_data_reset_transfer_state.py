"""Platform-neutral recovery proof: never treat collisions as committed handles."""
import unittest

from awqm.data_reset_fence import RecoveryRequired
from awqm.data_reset_journal import classify_mixed_transfer


class TransferStateContract(unittest.TestCase):
    original = ((7, 30), 20, "original-fixture")
    replacement = ((7, 40), 30, "replacement-fixture")

    def test_exact_initial_midpoint_and_replaced(self):
        a,b = self.original,self.replacement
        for observed, phase in (((a,None,b),"untouched"),
                                 ((None,a,b),"original_held"),
                                 ((b,a,None),"replacement_present")):
            with self.subTest(phase=phase):
                self.assertEqual(classify_mixed_transfer(a,b,observed),phase)

    def test_unknown_colliding_missing_or_swapped_never_advances(self):
        a,b = self.original,self.replacement
        for observed in ((None,None,b),(a,a,b),(a,b,None),(b,a,b),
                         (b,b,None),(None,a,None),(None,None,None),
                         (a,None,(b[0],b[1],"changed-bytes"))):
            with self.subTest(observed=observed), self.assertRaises(RecoveryRequired):
                classify_mixed_transfer(a,b,observed)
        for invalid in (None,a):
            with self.subTest(invalid=invalid), self.assertRaises(RecoveryRequired):
                classify_mixed_transfer(a,invalid,(a,None,invalid))
