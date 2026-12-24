from dataclasses import replace
from unittest import TestCase
from awqm.data_reset import Mode
from awqm.data_reset_journal import PendingReset,_decode_bound
from awqm.data_reset_fence import RecoveryRequired

class PartialMarker(TestCase):
    def test_v3_only_explicit_partial_decoder_and_no_v1_downgrade(self):
        original=PendingReset('a'*32,'desktop',Mode.FULL,(1,2),'b'*64,10,True,native=True)
        partial=replace(original,partial_backup=True)
        self.assertIn(b'"format":3',partial.bytes())
        self.assertEqual(_decode_bound(partial.bytes(),'desktop',(1,2),native=True,allow_partial=True),partial)
        self.assertEqual(_decode_bound(original.bytes(),'desktop',(1,2),native=True),original)
        with self.assertRaises(RecoveryRequired):_decode_bound(partial.bytes(),'desktop',(1,2),native=True)
        with self.assertRaises(RecoveryRequired):_decode_bound(partial.bytes(),'desktop',(1,2),native=False,allow_partial=True)
        for changed in (replace(partial,backup=False),replace(partial,scope='service')):
            with self.assertRaises(RecoveryRequired):_decode_bound(changed.bytes(),changed.scope,(1,2),native=True,allow_partial=True)
