"""Read-only receipts for exactly the approved history-only purge files."""
import json
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
import unittest

from awqm.data_reset import Mode, ResetPlan
from awqm.data_reset_fence import RecoveryRequired
from awqm.data_reset_journal import PendingReset
from awqm.windows_history_purge import WindowsHistoryPurgeProof, decode_history_purge


class HistoryProof(unittest.TestCase):
    def setUp(self):
        self.owner="S-1-5-21-10-20-30-1001"
        self.paths=("data/association.db","data/radio_20261221.db")
        self.plan=ResetPlan(Path(r"C:\Fixture\AWQM\desktop"),"desktop",Mode.HISTORY,
            self.paths,("data/core.db",),"a"*64,
            tuple((name,(1,index,7,1,0)) for index,name in enumerate(self.paths,1)),
            14,True,0,1)
        self.intent=PendingReset("b"*32,"desktop",Mode.HISTORY,(7,10),"a"*64,3,False,True)
        stamp=datetime(2026,12,22,1,0,tzinfo=timezone.utc)
        self.rows=tuple((name,(7,20),((7,30+index),7,stamp,"c"*64))
                        for index,name in enumerate(self.paths))
        self.proof=WindowsHistoryPurgeProof(self.intent,self.owner,self.rows)
        self.raw=self.proof.bytes()

    def decode(self,raw=None,plan=None,intent=None,owner=None):
        return decode_history_purge(self.raw if raw is None else raw,
            self.plan if plan is None else plan,self.intent if intent is None else intent,
            self.owner if owner is None else owner)

    def test_only_fixed_native_evidence_names_can_expand_byte_limit(self):
        from awqm.windows_security import _reset_evidence_limit
        from awqm.uninstall_scope import RESET_MARKER
        self.assertEqual(_reset_evidence_limit(RESET_MARKER),4096)
        self.assertEqual(_reset_evidence_limit(".awqm-reset-transfer-"+"a"*32),4096)
        self.assertEqual(_reset_evidence_limit(".awqm-reset-history-purge-"+"a"*32),4*1024*1024)
        for leaf in ("data/association.db", "../"+RESET_MARKER, ".awqm-reset-history-purge-"+"a"*31,
                     ".awqm-reset-history-purge-"+("a"*32)+"/other"):
            with self.assertRaises(ValueError):
                _reset_evidence_limit(leaf)

    def test_exact_proof_and_current_intent_round_trip(self):
        self.assertEqual(self.decode(),self.proof)
        self.assertEqual(self.decode().bytes(),self.raw)
        with self.assertRaises(RecoveryRequired):
            self.decode(intent=replace(self.intent,id="d"*32))
        with self.assertRaises(RecoveryRequired):
            self.decode(owner="S-1-5-21-10-20-30-1002")

    def test_proof_rejects_unapproved_path_alias_parent_and_changed_size(self):
        for mutate in (lambda v:v["records"].reverse(),
                      lambda v:v["records"][0].__setitem__(0,"data/interests.db"),
                      lambda v:v["records"][1].__setitem__(1,[7,22]),
                      lambda v:v["records"][1][2].__setitem__(0,[7,30]),
                      lambda v:v["records"][0][2].__setitem__(1,8),
                      lambda v:v["records"][0][2].__setitem__(0,[8,30]),
                      lambda v:v["records"][0][2].__setitem__(0,[7,20])):
            value=json.loads(self.raw);mutate(value)
            with self.assertRaises(RecoveryRequired):
                self.decode((json.dumps(value,sort_keys=True,separators=(",",":"))+"\n").encode())
        with self.assertRaises(RecoveryRequired):
            self.decode(self.raw+b"\n")
        with self.assertRaises(RecoveryRequired):
            self.decode(plan=replace(self.plan,mode=Mode.FULL))
        with self.assertRaises(RecoveryRequired):
            self.decode(plan=replace(self.plan,purge_files=("data/../config/service.json",self.paths[1])))


    def test_live_capture_under_both_gates_and_second_read_must_match(self):
        from contextlib import contextmanager
        from unittest.mock import patch
        from awqm import data_reset_quiescence as gate
        active=[]
        @contextmanager
        def hold(plan,intent,*,authorized):
            self.assertEqual((plan,intent),(self.plan,self.intent))
            self.assertTrue(authorized())
            active.append(True)
            try:yield lambda:bool(active)
            finally:active.clear()
        def read(plan,intent,owner):
            self.assertEqual((plan,intent,owner),(self.plan,self.intent,self.owner))
            self.assertTrue(active)
            return self.rows
        with patch.object(gate,"read_windows_desktop_recovery_intent",side_effect=hold), \
             patch("awqm.windows_security.current_sid",return_value=self.owner), \
             patch("awqm.data_reset_journal._locked_source_versions") as versions, \
             patch("awqm.windows_security.capture_windows_history_purge_group",side_effect=read) as capture:
            self.assertEqual(gate.capture_windows_desktop_history_purge(self.plan,self.intent,authorized=lambda:True),self.proof)
            self.assertEqual(capture.call_count,2)
            self.assertEqual(versions.call_count,4)
            capture.side_effect=[self.rows,()]
            with self.assertRaises(RecoveryRequired):
                gate.capture_windows_desktop_history_purge(self.plan,self.intent,authorized=lambda:True)
        self.assertEqual(active,[])

    def test_durable_capture_reads_back_same_proof_and_rechecks_sources(self):
        from contextlib import contextmanager
        from unittest.mock import patch
        from awqm import data_reset_quiescence as gate
        active=[];written=[]
        @contextmanager
        def hold(plan,intent,*,authorized):
            active.append(True)
            try:yield lambda:bool(active) and authorized()
            finally:active.clear()
        def create(root,i,identity,owner,payload,*,authorized):
            self.assertTrue(active and authorized())
            self.assertEqual(payload,self.raw)
            written.append(payload)
        @contextmanager
        def read(root,i,identity,owner):
            self.assertTrue(active)
            yield written[-1]
        with patch.object(gate,"read_windows_desktop_recovery_intent",side_effect=hold), \
             patch("awqm.windows_security.current_sid",return_value=self.owner), \
             patch("awqm.data_reset_journal._locked_source_versions"), \
             patch("awqm.windows_security.capture_windows_history_purge_group",return_value=self.rows) as capture, \
             patch("awqm.windows_security.write_held_windows_history_purge_proof",side_effect=create), \
             patch("awqm.windows_security.hold_windows_history_purge_proof",side_effect=read):
            self.assertEqual(gate.persist_windows_desktop_history_purge(self.plan,self.intent,authorized=lambda:True),self.proof)
            self.assertEqual(capture.call_count,2)
            capture.side_effect=[self.rows,()]
            with self.assertRaises(RecoveryRequired):
                gate.persist_windows_desktop_history_purge(self.plan,self.intent,authorized=lambda:True)
        self.assertEqual(active,[])


@unittest.skipUnless(__import__("os").name=="nt","requires isolated native NTFS")
class NativeHistoryProof(unittest.TestCase):
    def test_native_two_history_files_are_read_only_and_protected_sibling_untouched(self):
        from tempfile import TemporaryDirectory
        from hashlib import sha256
        from unittest.mock import patch
        import pywintypes, win32file, win32con, win32security
        from awqm import windows_security as win, data_reset_quiescence as gate
        from awqm.data_reset import preview
        from awqm.uninstall_scope import RESET_MARKER
        root=Path(self.enterContext(TemporaryDirectory())).resolve()/"AWQM"/"desktop"
        (root/"data").mkdir(parents=True)
        owner=win.current_sid()
        attrs=pywintypes.SECURITY_ATTRIBUTES()
        attrs.bInheritHandle=False
        attrs.SECURITY_DESCRIPTOR=win32security.ConvertStringSecurityDescriptorToSecurityDescriptor(
            f"O:{owner}D:P(A;;FA;;;{owner})(A;;FA;;;SY)(A;;FA;;;BA)",win32security.SDDL_REVISION_1)
        fixture={"association.db":b"synthetic history","radio_20261221.db":b"synthetic RF"}
        for name,content in fixture.items():
            handle=win32file.CreateFile(str(root/"data"/name),win32con.GENERIC_WRITE,0,attrs,
                win32con.CREATE_NEW,win32con.FILE_ATTRIBUTE_NORMAL,None)
            try:
                self.assertEqual(win32file.WriteFile(handle,content),(0,len(content)))
                win32file.FlushFileBuffers(handle)
            finally:handle.Close()
        unrelated=root/"data"/"interests.db"
        unrelated.write_bytes(b"retained interest")
        plan=preview(root,"desktop",Mode.HISTORY)
        with patch.object(gate,"_native_scope_root",return_value=root), \
             patch.object(gate,"_desktop_scm_state",return_value="stopped"):
            intent=gate.prepare_windows_desktop_reset_intent(plan,backup=False,authorized=lambda:True)
            proof=gate.capture_windows_desktop_history_purge(plan,intent,authorized=lambda:True)
            self.assertEqual({Path(path).name:receipt[-1] for path,_,receipt in proof.records},
                             {name:sha256(data).hexdigest() for name,data in fixture.items()})
            self.assertEqual((root/RESET_MARKER).read_bytes(),intent.bytes())
            for name,data in fixture.items():self.assertEqual((root/"data"/name).read_bytes(),data)
            self.assertEqual(unrelated.read_bytes(),b"retained interest")
            durable=gate.persist_windows_desktop_history_purge(plan,intent,authorized=lambda:True)
            self.assertEqual(durable,proof)
            with win.hold_windows_history_purge_proof(root,intent.id,intent.root_identity,owner) as raw:
                self.assertEqual(raw,proof.bytes())
            with self.assertRaises(RecoveryRequired):
                gate.persist_windows_desktop_history_purge(plan,intent,authorized=lambda:True)
            self.assertEqual((root/RESET_MARKER).read_bytes(),intent.bytes())
            seal=gate.prepare_windows_desktop_history_custody(plan,intent,authorized=lambda:True)
            self.assertEqual(win.observe_windows_history_custody(plan,intent,owner,seal),("untouched","untouched"))
            holding=root/(".awqm-reset-history-originals-"+intent.id)
            self.assertEqual(list(holding.iterdir()),[])
            with win.hold_windows_history_custody(root,intent.id,intent.root_identity,owner) as raw:
                self.assertEqual(raw,seal.bytes())
            with self.assertRaises(RecoveryRequired):
                gate.prepare_windows_desktop_history_custody(plan,intent,authorized=lambda:True)
            for name,data in fixture.items():self.assertEqual((root/"data"/name).read_bytes(),data)
            self.assertEqual(unrelated.read_bytes(),b"retained interest")
            self.assertEqual((root/RESET_MARKER).read_bytes(),intent.bytes())
            first=gate.advance_windows_desktop_history_custody(plan,intent,rollback=False,authorized=lambda:True)
            self.assertEqual(first,("held","untouched"))
            self.assertFalse((root/"data"/"association.db").exists())
            self.assertEqual((holding/"00001.history-original").read_bytes(),fixture["association.db"])
            self.assertEqual(gate.advance_windows_desktop_history_custody(plan,intent,rollback=False,
                                      authorized=lambda:True),("held","held"))
            self.assertEqual((holding/"00002.history-original").read_bytes(),fixture["radio_20261221.db"])
            terminal=gate.inspect_windows_desktop_terminal(plan,intent,disposition="commit",authorized=lambda:True)
            self.assertEqual(terminal.disposition,"commit")
            self.assertEqual((root/RESET_MARKER).read_bytes(),intent.bytes())
            self.assertEqual(unrelated.read_bytes(),b"retained interest")
            self.assertEqual(len(list(holding.iterdir())),2)
            self.assertEqual(gate.advance_windows_desktop_history_custody(plan,intent,rollback=True,
                                      authorized=lambda:True),("held","untouched"))
            self.assertEqual(gate.advance_windows_desktop_history_custody(plan,intent,rollback=True,
                                      authorized=lambda:True),("untouched","untouched"))
            self.assertEqual(list(holding.iterdir()),[])
            terminal=gate.inspect_windows_desktop_terminal(plan,intent,disposition="rollback",authorized=lambda:True)
            self.assertEqual(terminal.disposition,"rollback")
            durable_terminal=gate.persist_windows_desktop_terminal(plan,intent,disposition="rollback",authorized=lambda:True)
            self.assertEqual(durable_terminal,terminal)
            with win.hold_windows_reset_terminal(root,intent.id,intent.root_identity,owner) as raw:
                self.assertEqual(raw,terminal.bytes())
            for rollback in (False,True):
                with self.assertRaises(RecoveryRequired):
                    gate.advance_windows_desktop_history_custody(plan,intent,rollback=rollback,authorized=lambda:True)
            with self.assertRaises(RecoveryRequired):
                gate.persist_windows_desktop_terminal(plan,intent,disposition="rollback",authorized=lambda:True)
            for name,data in fixture.items():self.assertEqual((root/"data"/name).read_bytes(),data)
            self.assertEqual(unrelated.read_bytes(),b"retained interest")
            self.assertEqual((root/RESET_MARKER).read_bytes(),intent.bytes())
            (root/"data"/"association.db").write_bytes(b"changed after review")
            with self.assertRaises(RecoveryRequired):
                win.observe_windows_history_custody(plan,intent,owner,seal)
            with self.assertRaises(RecoveryRequired):
                gate.capture_windows_desktop_history_purge(plan,intent,authorized=lambda:True)


if __name__=="__main__":unittest.main()

class HistoryCustody(unittest.TestCase):
    setUp=HistoryProof.setUp
    def test_custody_seal_binds_proof_and_non_aliasing_holding(self):
        from awqm.windows_history_purge import HistoryCustodySeal,decode_history_custody
        seal=HistoryCustodySeal(self.proof,(7,99))
        self.assertEqual(decode_history_custody(seal.bytes(),self.proof),seal)
        for identity in (self.intent.root_identity,(7,20),(7,30),(8,99)):
            with self.assertRaises(RecoveryRequired):
                decode_history_custody(HistoryCustodySeal(self.proof,identity).bytes(),self.proof)
        with self.assertRaises(RecoveryRequired):
            decode_history_custody(seal.bytes(),replace(self.proof,owner="S-1-5-21-10-20-30-1002"))
    def test_custody_only_exact_single_slot_and_order(self):
        from awqm.windows_history_purge import classify_history_custody,history_custody_phases
        one,two=(rec for _,_,rec in self.rows)
        self.assertEqual(classify_history_custody(one,one,None),"untouched")
        self.assertEqual(classify_history_custody(one,None,one),"held")
        for pair in ((None,None),(one,one),(two,None),(None,two)):
            with self.assertRaises(RecoveryRequired):
                classify_history_custody(one,*pair)
        self.assertEqual(history_custody_phases(("held","untouched"),2),1)
        for phases in (("untouched","held"),("held",),("held","unknown")):
            with self.assertRaises(RecoveryRequired):
                history_custody_phases(phases,2)

    def test_planner_moves_only_next_or_last_proven_slot(self):
        from awqm.windows_history_purge import plan_history_custody_move
        before=("untouched","untouched");middle=("held","untouched");after=("held","held")
        first=plan_history_custody_move(before,2,rollback=False)
        self.assertEqual((first.index,first.after),(1,middle))
        second=plan_history_custody_move(middle,2,rollback=False)
        self.assertEqual((second.index,second.after),(2,after))
        undo=plan_history_custody_move(after,2,rollback=True)
        self.assertEqual((undo.index,undo.after),(2,middle))
        self.assertIsNone(plan_history_custody_move(after,2,rollback=False))
        self.assertIsNone(plan_history_custody_move(before,2,rollback=True))
        with self.assertRaises(RecoveryRequired):
            plan_history_custody_move(("untouched","held"),2,rollback=False)
