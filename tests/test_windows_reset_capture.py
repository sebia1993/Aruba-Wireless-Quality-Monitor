"""Read-only capture of exact held original/staged files for a native reset."""
from contextlib import contextmanager
from datetime import datetime,timezone
from pathlib import PureWindowsPath
import unittest
from unittest.mock import patch
from awqm import windows_security as win
from awqm.data_reset_fence import RecoveryRequired


class CaptureNativeTransfer(unittest.TestCase):
    def setUp(self):
        self.root=PureWindowsPath(r'C:\Fixture\AWQM\desktop')
        self.intent='a'*32;self.owner='S-1-5-21-10-20-30-1001'
        self.stage=self.root/('.awqm-reset-stage-'+self.intent)
        self.holding=self.root/('.awqm-reset-originals-'+self.intent)
        self.now=datetime(2026,12,22,tzinfo=timezone.utc)
        def receipt(i,size,digest):return ((7,i),size,self.now,digest*64)
        self.slots={self.root/'data'/'core.db':receipt(21,5,'b'),self.root/'devices.sqlite3':receipt(23,7,'c'),
                    self.stage/'0001.sqlite':receipt(22,10,'d'),self.stage/'0002.sqlite':receipt(24,11,'e')}
        self.held=[]
        @contextmanager
        def dirs(root,intent,owner,**kwargs):
            self.assertEqual((root,intent,owner),(self.root,self.intent,self.owner))
            self.assertEqual(kwargs,dict(root_identity=(7,10),stage_identity=(7,11),holding_identity=(7,12),data_identity=(7,13)))
            self.held.append('dirs')
            try:yield ()
            finally:self.held.pop()
        @contextmanager
        def slot(folder,name,*,volume,owner_sid=None):
            self.assertEqual(self.held[0],'dirs');self.assertEqual(volume,7)
            self.assertEqual(owner_sid,self.owner if folder in (self.stage,self.holding) else None)
            self.held.append(folder/name)
            try:yield self.slots.get(folder/name)
            finally:self.held.pop()
        self.enterContext(patch.object(win,'hold_windows_mixed_recovery_dirs',side_effect=dirs))
        self.enterContext(patch.object(win,'_hold_reset_file_slot',side_effect=slot))
        self.enterContext(patch.object(win,'_require_no_windows_reset_companions'))
        self.enterContext(patch.object(win,'_reset_stage_names',side_effect=lambda path,limit:tuple(sorted(p.name for p in self.slots if p.parent==path))[:limit]))

    def capture(self):
        return win.capture_windows_mixed_reset_group(self.root,self.intent,self.owner,
            ('data/core.db','devices.sqlite3'),((10,'d'*64),(11,'e'*64)),
            root_identity=(7,10),stage_identity=(7,11),holding_identity=(7,12),data_identity=(7,13))

    def test_exact_before_state_is_admitted_without_mutation(self):
        before=dict(self.slots)
        rows=self.capture()
        self.assertEqual(rows,(("data/core.db",(7,13),self.slots[self.root/'data'/'core.db'],self.slots[self.stage/'0001.sqlite']),
                               ("devices.sqlite3",(7,10),self.slots[self.root/'devices.sqlite3'],self.slots[self.stage/'0002.sqlite'])))
        self.assertEqual(self.slots,before);self.assertEqual(self.held,[])

    def test_absent_original_existing_hold_conflict_or_changed_stage_are_rejected(self):
        original=dict(self.slots)
        for mutation in (lambda:self.slots.pop(self.root/'devices.sqlite3'),
                         lambda:self.slots.__setitem__(self.holding/'0001.original',original[self.root/'data'/'core.db']),
                         lambda:self.slots.__setitem__(self.stage/'0001.sqlite',original[self.stage/'0002.sqlite']),
                         lambda:self.slots.__setitem__(self.stage/'extra.sqlite',original[self.stage/'0002.sqlite'])):
            self.slots=dict(original);mutation()
            with self.assertRaises(RecoveryRequired):self.capture()
            self.assertEqual(self.held,[])
