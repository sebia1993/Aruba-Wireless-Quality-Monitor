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

    def test_coordinator_keeps_durable_evidence_and_gates_for_exactly_one_action(self):
        from contextlib import contextmanager
        from unittest.mock import patch
        from awqm import data_reset_quiescence as guard
        active=[]; before=("untouched","untouched"); after=("original_held","untouched")
        @contextmanager
        def lease(plan,intent,*,authorized):
            self.assertEqual((plan,intent),(self.plan,self.intent));self.assertTrue(authorized())
            active.append("owner")
            try: yield lambda:active==["owner","proof"]
            finally: active.pop()
        @contextmanager
        def journal(root,identifier,identity,owner,*,inserting_child=False):
            self.assertEqual((root,identifier,identity,owner),(self.plan.root,self.intent.id,self.intent.root_identity,self.owner))
            self.assertTrue(inserting_child); active.append("proof")
            try: yield self.payload
            finally: active.pop()
        def move(plan,intent,owner,payload,phases,*,rollback,authorized):
            self.assertEqual(active,["owner","proof"]);self.assertTrue(authorized())
            self.assertEqual((plan,intent,owner,payload,phases,rollback),(self.plan,self.intent,self.owner,self.payload,before,False))
            return after
        with patch.object(guard,"read_windows_desktop_recovery_intent",side_effect=lease), \
             patch("awqm.windows_security.current_sid",return_value=self.owner), \
             patch("awqm.windows_security.require_windows_reset_terminal_absent",return_value=True), \
             patch("awqm.windows_security.hold_windows_reset_transfer_manifest",side_effect=journal), \
             patch("awqm.windows_security.observe_windows_mixed_reset_group",return_value=before), \
             patch("awqm.windows_security.move_windows_mixed_reset_step",side_effect=move,create=True) as move_call:
            self.assertEqual(guard.advance_windows_desktop_mixed_recovery(self.plan,self.intent,rollback=False,authorized=lambda:True),after)
            move_call.assert_called_once()
        self.assertEqual(active,[])

    def test_native_step_refuses_drift_collision_and_never_retries(self):
        from contextlib import contextmanager
        from unittest.mock import patch
        from awqm import windows_security as win
        before=("untouched","untouched");after=("original_held","untouched")
        for mode in ("success","changed_content","collision","revoked","post_drift"):
            with self.subTest(mode=mode):
                @contextmanager
                def dirs(*args,**kwargs):
                    self.assertTrue(kwargs["inserting_child"])
                    yield ()
                @contextmanager
                def endpoint(path,*,expected_identity,directory,owner_sid):
                    self.assertEqual(owner_sid,self.owner)
                    yield path
                @contextmanager
                def slot(*args,**kwargs):
                    yield self.manifest.records[0][2] if mode=="collision" else None
                calls=[]
                def authorized():
                    calls.append(1)
                    return mode!="revoked" or len(calls)<3
                observed=[before,before if mode=="post_drift" else after]
                with patch.object(win,"observe_windows_mixed_reset_group",side_effect=observed), \
                     patch.object(win,"hold_windows_mixed_recovery_dirs",side_effect=dirs), \
                     patch.object(win,"_hold_reset_move_endpoint",side_effect=endpoint), \
                     patch.object(win,"_read_reset_content_receipt",return_value=self.manifest.records[0][3 if mode=="changed_content" else 2]), \
                     patch.object(win,"_hold_reset_file_slot",side_effect=slot), \
                     patch.object(win,"_require_no_windows_reset_companions"), \
                     patch.object(win,"rename_held_reset_object") as rename:
                    args=(self.plan,self.intent,self.owner,self.payload,before)
                    if mode=="success":
                        self.assertEqual(win.move_windows_mixed_reset_step(*args,rollback=False,authorized=authorized),after)
                    else:
                        with self.assertRaises(RecoveryRequired):
                            win.move_windows_mixed_reset_step(*args,rollback=False,authorized=authorized)
                    self.assertEqual(rename.call_count,1 if mode in ("success","post_drift") else 0)


@unittest.skipUnless(__import__("sys").platform=="win32","native isolated NTFS")
class NativeMixedMove(unittest.TestCase):
    def test_two_mixed_files_forward_and_rollback_under_durable_private_proof(self):
        from pathlib import PureWindowsPath
        from tempfile import TemporaryDirectory
        from hashlib import sha256
        import pywintypes,win32security,win32con,win32file
        from awqm import windows_security as win
        from awqm.data_reset import _identity
        from awqm.uninstall_scope import RESET_MARKER

        root=Path(self.enterContext(TemporaryDirectory())).resolve()/"AWQM"/"desktop"
        root.mkdir(parents=True)
        (root/"data").mkdir()
        owner=win.current_sid()
        ident="f"*32
        stage=root/(".awqm-reset-stage-"+ident)
        hold=root/(".awqm-reset-originals-"+ident)
        attrs=pywintypes.SECURITY_ATTRIBUTES()
        attrs.bInheritHandle=False
        attrs.SECURITY_DESCRIPTOR=win32security.ConvertStringSecurityDescriptorToSecurityDescriptor(
            f"O:{owner}D:P(A;;FA;;;{owner})(A;;FA;;;SY)(A;;FA;;;BA)",win32security.SDDL_REVISION_1)
        win32file.CreateDirectory(str(stage),attrs)
        win32file.CreateDirectory(str(hold),attrs)
        def create(path,data):
            handle=win32file.CreateFile(str(path),win32con.GENERIC_WRITE,0,attrs,
                win32con.CREATE_NEW,win32con.FILE_ATTRIBUTE_NORMAL,None)
            try:
                self.assertEqual(win32file.WriteFile(handle,data),(0,len(data)))
                win32file.FlushFileBuffers(handle)
            finally: handle.Close()
        originals={"data/core.db":b"synthetic original one","devices.sqlite3":b"synthetic original two"}
        replacements=(b"synthetic clean one",b"synthetic clean two")
        for i,(relative,old) in enumerate(originals.items(),1):
            create(root/relative,old)
            create(stage/f"{i:04d}.sqlite",replacements[i-1])
        with win._hold_approved_reset_root(root) as (_,held): root_id=held.identity
        def dir_id(path,private):
            with win._hold_reset_handle(path,directory=True,volume=root_id[0],
                                        acl_owner=owner if private else None) as obj:
                return obj.identity
        stage_id,hold_id,data_id=dir_id(stage,True),dir_id(hold,True),dir_id(root/"data",False)
        plan=ResetPlan(root,"desktop",Mode.HISTORY,(),tuple(originals),"a"*64,
             tuple((relative,_identity(root/relative)) for relative in originals),0,True,0,0)
        intent=PendingReset(ident,"desktop",Mode.HISTORY,root_id,plan.signature,2,False,True)
        win._write_held_desktop_reset_marker(root,root_id,owner,intent.bytes(),authorized=lambda:True)
        rows=win.capture_windows_mixed_reset_group(root,ident,owner,tuple(originals),
              tuple((len(x),sha256(x).hexdigest()) for x in replacements),
              root_identity=root_id,stage_identity=stage_id,holding_identity=hold_id,data_identity=data_id)
        payload=WindowsTransferManifest(intent,owner,stage_id,hold_id,rows).bytes()
        win.write_held_windows_reset_transfer_manifest(root,ident,root_id,owner,payload,authorized=lambda:True)
        def consent():
            return win.read_held_windows_reset_marker(root,root_id,owner)==intent.bytes()
        phases=("untouched","untouched")
        for rollback,expected in ((False,(("original_held","untouched"),("replacement_present","untouched"),
                   ("replacement_present","original_held"),("replacement_present","replacement_present"))),
                 (True,(("replacement_present","original_held"),("replacement_present","untouched"),
                   ("original_held","untouched"),("untouched","untouched")))):
            for after in expected:
                with win.hold_windows_reset_transfer_manifest(root,ident,root_id,owner,inserting_child=True) as raw:
                    self.assertEqual(raw,payload)
                    phases=win.move_windows_mixed_reset_step(plan,intent,owner,raw,phases,rollback=rollback,authorized=consent)
                self.assertEqual(phases,after)
                self.assertEqual((root/RESET_MARKER).read_bytes(),intent.bytes())
            if not rollback:
                for i,relative in enumerate(originals,1):
                    self.assertEqual((root/relative).read_bytes(),replacements[i-1])
                    self.assertEqual((hold/f"{i:04d}.original").read_bytes(),originals[relative])
        self.assertEqual(tuple(hold.iterdir()),())
        for i,relative in enumerate(originals,1):
            self.assertEqual((root/relative).read_bytes(),originals[relative])
            self.assertEqual((stage/f"{i:04d}.sqlite").read_bytes(),replacements[i-1])

        # Terminal rollback must recognize both data/core.db and the sealed
        # root-level devices.sqlite3, and discard only their staged copies.
        from unittest.mock import patch
        from awqm import data_reset_quiescence as gate
        with patch.object(gate,"_native_scope_root",return_value=root), \
             patch.object(gate,"_desktop_scm_state",return_value="stopped"):
            gate.persist_windows_desktop_terminal(plan,intent,disposition="rollback",authorized=consent)
            for i in (1,2):
                target=gate.advance_windows_desktop_terminal_cleanup(
                    plan,intent,disposition="rollback",authorized=consent)
                self.assertEqual(target.leaf,f"{i:04d}.sqlite")
                self.assertEqual(sorted(p.name for p in stage.iterdir()),
                                 ["0002.sqlite"] if i==1 else [])
                for relative,data in originals.items():
                    self.assertEqual((root/relative).read_bytes(),data)
                self.assertEqual((root/RESET_MARKER).read_bytes(),intent.bytes())
            self.assertIsNone(gate.advance_windows_desktop_terminal_cleanup(
                plan,intent,disposition="rollback",authorized=consent))
            extra=hold/"unknown"
            extra.write_bytes(b"must not delete")
            with self.assertRaises(RecoveryRequired):
                gate.advance_windows_desktop_terminal_directory_cleanup(
                    plan,intent,disposition="rollback",authorized=consent)
            self.assertTrue(stage.exists())
            self.assertTrue(hold.exists())
            extra.unlink()
            for removed,survivor in ((stage,hold),(hold,None)):
                folder,_=gate.advance_windows_desktop_terminal_directory_cleanup(
                    plan,intent,disposition="rollback",authorized=consent)
                self.assertEqual(folder,removed.name)
                self.assertFalse(removed.exists())
                if survivor is not None:
                    self.assertTrue(survivor.exists())
                self.assertEqual((root/RESET_MARKER).read_bytes(),intent.bytes())
                for relative,data in originals.items():
                    self.assertEqual((root/relative).read_bytes(),data)
            self.assertIsNone(gate.advance_windows_desktop_terminal_directory_cleanup(
                plan,intent,disposition="rollback",authorized=consent))
            with win.hold_windows_reset_transfer_manifest(root,ident,root_id,owner) as raw:
                self.assertEqual(raw,payload)
            from awqm.windows_reset_terminal import decode_terminal_closeout
            result=gate.persist_windows_desktop_terminal_closeout(
                plan,intent,disposition="rollback",authorized=consent)
            with win._hold_windows_reset_evidence(
                    root,".awqm-reset-closeout-"+ident,root_id,owner,include_identity=True) as (file_id,closed):
                self.assertEqual(result,file_id)
                controls,inventory=decode_terminal_closeout(closed,plan,intent,owner,"rollback")
                self.assertEqual(controls[0][2],payload)
                self.assertEqual(controls[-1][2],intent.bytes())
                self.assertEqual(len(inventory.directories),2)
            self.assertEqual((root/RESET_MARKER).read_bytes(),intent.bytes())
            from awqm.windows_security import require_windows_reset_terminal_absent
            with self.assertRaises(RecoveryRequired):
                gate.finish_windows_desktop_terminal_closeout(
                    plan,intent,disposition="rollback",authorized=lambda:True)
            self.assertEqual((root/RESET_MARKER).read_bytes(),intent.bytes())
            for expected in (controls[0][0],controls[1][0],None):
                self.assertEqual(gate.advance_windows_desktop_terminal_control_cleanup(
                    plan,intent,disposition="rollback",authorized=consent),expected)
                if expected:
                    self.assertFalse((root/expected).exists())
                self.assertEqual((root/RESET_MARKER).read_bytes(),intent.bytes())
                self.assertTrue((root/(".awqm-reset-closeout-"+ident)).exists())
            # Closing evidence alone permanently fences moves, even if its
            # contents do not parse. The synthetic fixture mutates only its own temp file.
            with self.assertRaises(RecoveryRequired):
                require_windows_reset_terminal_absent(root,ident,root_id,owner)
            (root/(".awqm-reset-closeout-"+ident)).write_bytes(b"partial closeout")
            with self.assertRaises(RecoveryRequired):
                require_windows_reset_terminal_absent(root,ident,root_id,owner)
            with self.assertRaises(RecoveryRequired):
                gate.advance_windows_desktop_terminal_control_cleanup(
                    plan,intent,disposition="rollback",authorized=consent)
            self.assertEqual((root/RESET_MARKER).read_bytes(),intent.bytes())
            from awqm.data_reset_fence import require_startup_clear
            with self.assertRaises(RecoveryRequired):
                require_startup_clear(root)
            with self.assertRaises(RecoveryRequired):
                gate.finish_windows_desktop_terminal_closeout(
                    plan,intent,disposition="rollback",authorized=lambda:True)
            (root/(".awqm-reset-closeout-"+ident)).write_bytes(closed)
            self.assertEqual(gate.finish_windows_desktop_terminal_closeout(
                plan,intent,disposition="rollback",authorized=lambda:True),"completed")
            require_startup_clear(root)
            self.assertEqual(gate.finish_windows_desktop_terminal_closeout(
                plan,intent,disposition="rollback",authorized=lambda:True),"already_completed")
            self.assertFalse((root/RESET_MARKER).exists())
            self.assertEqual((root/(".awqm-reset-closeout-"+ident)).read_bytes(),closed)
            for relative,data in originals.items():
                self.assertEqual((root/relative).read_bytes(),data)
