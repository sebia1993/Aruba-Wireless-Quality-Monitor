"""Local codec tests; no production profile, file mutation or native APIs."""
import json
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
import unittest

from awqm.data_reset import Mode, ResetPlan
from awqm.data_reset_fence import RecoveryRequired
from awqm.data_reset_journal import PendingReset
from awqm.windows_reset_manifest import WindowsTransferManifest, decode_windows_transfer


class WindowsManifest(unittest.TestCase):
    def setUp(self):
        self.owner = "S-1-5-21-10-20-30-1001"
        self.plan = ResetPlan(Path(r"C:\Fixture\AWQM\desktop"), "desktop", Mode.HISTORY,
            ("data/hourly-rf-v2.db",), ("devices.sqlite3","data/core.db"), "a"*64,
            (("devices.sqlite3",(1,41,5,0,0)),("data/core.db",(1,42,5,0,0))),
            5, True, 0, 0)
        self.intent = PendingReset("b"*32,"desktop",Mode.HISTORY,(7,10),"a"*64,3,False,True)
        now = datetime(2026,12,22,1,23,45,123456,tzinfo=timezone.utc)
        def receipt(index, size=5):
            return ((7,index),size,now,"c"*64)
        self.manifest = WindowsTransferManifest(self.intent,self.owner,(7,11),(7,12),
            (("data/core.db",(7,13),receipt(21),receipt(22,9)),
             ("devices.sqlite3",(7,10),receipt(23),receipt(24,11))))
        self.payload = self.manifest.bytes()

    def decode(self, payload=None, **kw):
        return decode_windows_transfer(self.payload if payload is None else payload,
            kw.get("plan",self.plan),kw.get("intent",self.intent),kw.get("owner",self.owner))

    def payload_with(self, transform):
        value = json.loads(self.payload)
        transform(value)
        return (json.dumps(value,sort_keys=True,separators=(",",":"))+"\n").encode("ascii")

    def test_exact_native_plan_round_trips(self):
        self.assertEqual(self.decode(),self.manifest)
        self.assertEqual(self.decode().bytes(),self.payload)

    def test_wrong_plan_operation_owner_mode_and_portable_intent_stop(self):
        for options in ({"plan":replace(self.plan,signature="e"*64)},
                        {"plan":replace(self.plan,mode=Mode.FULL)},
                        {"intent":replace(self.intent,id="e"*32)},
                        {"intent":replace(self.intent,root_identity=(7,50))},
                        {"intent":replace(self.intent,native=False)},
                        {"owner":"S-1-5-21-10-20-30-1002"}):
            with self.subTest(options=options), self.assertRaises(RecoveryRequired):
                self.decode(**options)

    def test_alias_unknown_order_size_and_noncanonical_receipts_stop(self):
        for transform in (
            lambda x:x["records"].reverse(),
            lambda x:x["records"][0].__setitem__(0,"data/other.db"),
            lambda x:x["records"][1].__setitem__(1,[7,13]),
            lambda x:x.__setitem__("stage",[7,10]),
            lambda x:x["records"][0][2].__setitem__(0,[8,21]),
            lambda x:x["records"][1][3].__setitem__(0,[7,21]),
            lambda x:x["records"][1][2].__setitem__(1,True),
            lambda x:x["records"][1][2].__setitem__(1,6),
            lambda x:x["records"][1][2].__setitem__(2,"2026-00-00"),
            lambda x:x["records"][1][2].__setitem__(3,"x"*64),
        ):
            with self.assertRaises(RecoveryRequired):
                self.decode(self.payload_with(transform))
        for bad in (self.payload[:-1], self.payload+b"\n", b" "*4096, b"",
                    b'{"format":1,'+self.payload[1:]):
            with self.assertRaises(RecoveryRequired):
                self.decode(bad)

    def test_capture_requires_bound_intent_and_source_versions_before_and_after(self):
        from contextlib import contextmanager
        from unittest.mock import patch
        from awqm import data_reset_quiescence as guard
        active=[]
        @contextmanager
        def lease(plan,intent,*,authorized):
            self.assertIs(plan,self.plan);self.assertIs(intent,self.intent)
            self.assertTrue(authorized());active.append(True)
            try:yield lambda:bool(active)
            finally:active.clear()
        def sources(root,plan):
            self.assertTrue(active);self.assertEqual((root,plan),(self.plan.root,self.plan))
        with patch.object(guard,'read_windows_desktop_recovery_intent',side_effect=lease), \
             patch('awqm.windows_security.current_sid',return_value=self.owner), \
             patch('awqm.data_reset_journal._locked_source_versions',side_effect=sources) as checked, \
             patch('awqm.windows_security.capture_windows_mixed_reset_group',return_value=self.manifest.records) as captured:
            args=dict(stage_identity=self.manifest.stage,holding_identity=self.manifest.holding,
                      data_identity=(7,13), expected_stage=((9,'c'*64),(11,'c'*64)),authorized=lambda:True)
            result=guard.capture_windows_desktop_mixed_manifest(self.plan,self.intent,**args)
            self.assertEqual(result,self.manifest)
            self.assertEqual(checked.call_count,2)
            self.assertEqual(captured.call_args.args[3],('data/core.db','devices.sqlite3'))
            checked.side_effect=[None,RecoveryRequired()]
            with self.assertRaises(RecoveryRequired):guard.capture_windows_desktop_mixed_manifest(self.plan,self.intent,**args)
        self.assertEqual(active,[])

    def test_durable_manifest_requires_exact_readback_and_remains_under_owner_gates(self):
        from contextlib import contextmanager
        from unittest.mock import patch
        from awqm import data_reset_quiescence as guard
        active=[]; journal=[]; writes=[]
        @contextmanager
        def lease(plan,intent,*,authorized):
            self.assertEqual((plan,intent),(self.plan,self.intent))
            self.assertTrue(authorized());active.append(True)
            try:yield lambda:bool(active)
            finally:active.clear()
        def write(root,identifier,identity,owner,payload,*,authorized):
            self.assertTrue(active);self.assertTrue(authorized())
            self.assertEqual((root,identifier,identity,owner),(self.plan.root,self.intent.id,self.intent.root_identity,self.owner))
            self.assertEqual(payload,self.payload);writes.append(payload);return (7,51)
        @contextmanager
        def read(root,identifier,identity,owner):
            self.assertTrue(active);self.assertEqual((root,identifier,identity,owner),(self.plan.root,self.intent.id,self.intent.root_identity,self.owner))
            yield journal[-1]
        with patch.object(guard,'read_windows_desktop_recovery_intent',side_effect=lease), \
             patch('awqm.windows_security.current_sid',return_value=self.owner), \
             patch('awqm.data_reset_journal._locked_source_versions') as checked, \
             patch('awqm.windows_security.capture_windows_mixed_reset_group',return_value=self.manifest.records) as captured, \
             patch('awqm.windows_security.write_held_windows_reset_transfer_manifest',side_effect=write), \
             patch('awqm.windows_security.hold_windows_reset_transfer_manifest',side_effect=read):
            args=dict(stage_identity=self.manifest.stage,holding_identity=self.manifest.holding,
                      data_identity=(7,13),expected_stage=((9,'c'*64),(11,'c'*64)),authorized=lambda:True)
            journal.append(self.payload)
            self.assertEqual(guard.persist_windows_desktop_mixed_manifest(self.plan,self.intent,**args),self.manifest)
            self.assertEqual(writes,[self.payload]);self.assertGreaterEqual(checked.call_count,3)
            self.assertGreaterEqual(captured.call_count,2)
            journal.append(b'corrupt')
            with self.assertRaises(RecoveryRequired):guard.persist_windows_desktop_mixed_manifest(self.plan,self.intent,**args)
        self.assertEqual(active,[])

    def test_exact_next_move_for_forward_and_rollback_keeps_all_originals(self):
        from awqm.windows_reset_manifest import plan_windows_mixed_move
        from pathlib import PureWindowsPath
        root=PureWindowsPath(self.plan.root)
        stage=root/(".awqm-reset-stage-"+self.intent.id)
        hold=root/(".awqm-reset-originals-"+self.intent.id)
        cases=[
          (("untouched","untouched"),False,root/"data/core.db",hold/"0001.original",self.manifest.records[0][2],("original_held","untouched")),
          (("original_held","untouched"),False,stage/"0001.sqlite",root/"data/core.db",self.manifest.records[0][3],("replacement_present","untouched")),
          (("replacement_present","untouched"),False,root/"devices.sqlite3",hold/"0002.original",self.manifest.records[1][2],("replacement_present","original_held")),
          (("replacement_present","replacement_present"),True,root/"devices.sqlite3",stage/"0002.sqlite",self.manifest.records[1][3],("replacement_present","original_held")),
          (("replacement_present","original_held"),True,hold/"0002.original",root/"devices.sqlite3",self.manifest.records[1][2],("replacement_present","untouched")),
        ]
        for phases,rollback,source,target,receipt,after in cases:
            with self.subTest(phases=phases,rollback=rollback):
                step=plan_windows_mixed_move(self.plan,self.intent,self.owner,self.payload,phases,rollback=rollback)
                self.assertEqual((step.source,step.target,step.receipt,step.after),(source,target,receipt,after))
                self.assertEqual(step.original_index,0 if source.name in ("core.db","0001.sqlite") else 1)
                self.assertEqual(step.destination_parent,self.manifest.holding if target.parent==hold else self.manifest.stage if target.parent==stage else self.manifest.records[step.original_index][1])
                self.assertEqual(step.source_owner,self.owner)
                self.assertEqual(step.destination_owner,self.owner if target.parent in (stage,hold) else None)
        self.assertIsNone(plan_windows_mixed_move(self.plan,self.intent,self.owner,self.payload,("replacement_present",)*2,rollback=False))
        self.assertIsNone(plan_windows_mixed_move(self.plan,self.intent,self.owner,self.payload,("untouched",)*2,rollback=True))

    def test_mixed_move_never_accepts_unordered_unknown_or_unbound_evidence(self):
        from awqm.windows_reset_manifest import plan_windows_mixed_move
        for phases in (("untouched","original_held"),("original_held","original_held"),("unknown","untouched"),("untouched",),["untouched","untouched"]):
            with self.subTest(phases=phases),self.assertRaises(RecoveryRequired):
                plan_windows_mixed_move(self.plan,self.intent,self.owner,self.payload,phases,rollback=False)
        for payload,rollback in ((self.payload+b" ",False),(self.payload,1)):
            with self.assertRaises(RecoveryRequired):
                plan_windows_mixed_move(self.plan,self.intent,self.owner,payload,("untouched","untouched"),rollback=rollback)
