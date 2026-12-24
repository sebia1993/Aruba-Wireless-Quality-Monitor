"""Candidate phase evidence, real NTFS only in a disposable private root."""
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless

from awqm.manual_history_plan import PlanRejected, _canonical_root, _stamp
from awqm.manual_history_raw_candidate import RawIntent, RawTarget, encode_raw_phase, require_raw_candidate_startup_clear, decode_raw_phase, _FENCE, _CLOSEOUT
from awqm.windows_raw_phase_store import WindowsRawPhaseCandidateStore, _checked_chain, _checked_terminal_outcome, _raw_archive_packet


def _intent(root=(1,10),core=(1,11),shard=(1,12),backup=(1,13)):
    return RawIntent("a"*32,sha256(b"fixture").hexdigest(),root,core,
                     (RawTarget("20261130",shard,(1,1,1,0),"b"*64),),
                     ("wal","wal"),backup,"c"*64)


class NativePhaseCodec(TestCase):
    def test_chain_rejects_skipped_phase_changed_intent_and_duplicate(self):
        intent=_intent()
        payload=lambda phase:encode_raw_phase(intent,phase)
        self.assertEqual(_checked_chain([payload("prepared"),payload("delete_mode_verified"),
                                         payload("committed"),payload("modes_restored")]),
                         (intent,"modes_restored"))
        for chain in ([],[payload("delete_mode_verified")],
                      [payload("prepared"),payload("committed")],
                      [payload("prepared"),encode_raw_phase(replace(intent,operation="d"*32),"rolled_back")],
                      [payload("prepared"),payload("prepared")]):
            with self.subTest(chain=len(chain)), self.assertRaises(PlanRejected):
                _checked_chain(chain)

    def test_terminal_chain_preserves_durable_outcome_after_mode_restore(self):
        intent=_intent()
        phase=lambda name:encode_raw_phase(intent,name)
        for outcome in ("committed","rolled_back"):
            chain=[phase("prepared"),phase("delete_mode_verified"),phase(outcome),phase("modes_restored")]
            self.assertEqual(_checked_terminal_outcome(chain,intent),outcome)
        self.assertEqual(_checked_terminal_outcome(
            [phase("prepared"),phase("rolled_back"),phase("modes_restored")],intent),"rolled_back")
        for chain in ([phase("prepared")],[phase("prepared"),phase("rolled_back")],
                      [phase("prepared"),phase("modes_restored")]):
            with self.assertRaises(PlanRejected):
                _checked_terminal_outcome(chain,intent)

    def test_archived_receipt_must_bind_exact_intent_and_terminal_direction(self):
        from awqm.windows_raw_phase_store import _checked_archived_receipt
        intent=_intent()
        chain=[encode_raw_phase(intent,p) for p in ("prepared","delete_mode_verified","committed","modes_restored")]
        self.assertEqual(_checked_archived_receipt(chain,encode_raw_phase(intent,"committed"),intent),"committed")
        for receipt in (encode_raw_phase(intent,"rolled_back"),encode_raw_phase(intent,"modes_restored"),
                        encode_raw_phase(replace(intent,operation="d"*32),"committed"),b"garbage"):
            with self.assertRaises(PlanRejected):
                _checked_archived_receipt(chain,receipt,intent)

    def test_archive_packet_only_exact_intent_leaf_and_never_replaces(self):
        import struct
        intent=_intent()
        leaf,packet=_raw_archive_packet(123,intent)
        self.assertEqual(leaf,".awqm-raw-retirement-receipt-"+intent.operation)
        self.assertEqual(struct.unpack_from("<I4xQI",packet),(0,123,len(leaf.encode("utf-16-le"))))
        self.assertEqual(packet[20:-4].decode("utf-16-le"),leaf)
        for parent in (0,-1,True,2**64-1):
            with self.assertRaises(PlanRejected):
                _raw_archive_packet(parent,intent)
        with self.assertRaises(PlanRejected):
            _raw_archive_packet(123,replace(intent,operation="../"+intent.operation))

    def test_closeout_packet_fixed_private_leaf_never_overwrites(self):
        from awqm.windows_raw_phase_store import _raw_closed_guard_packet
        import struct
        intent=_intent()
        leaf,packet=_raw_closed_guard_packet(123,intent)
        self.assertEqual(leaf,".awqm-raw-retirement-closed-"+intent.operation)
        self.assertEqual(struct.unpack_from("<I4xQI",packet),(0,123,len(leaf.encode("utf-16-le"))))
        self.assertEqual(packet[20:-4].decode("utf-16-le"),leaf)
        with self.assertRaises(PlanRejected):
            _raw_closed_guard_packet(123,replace(intent,operation="../foreign"))

    def test_native_closeout_error_category_omits_private_paths(self):
        from awqm.windows_raw_phase_store import _bounded_closeout_stage
        class NativeError(OSError):
            winerror=32
        with self.assertRaisesRegex(PlanRejected,r"^native raw closeout guard_rename rejected \(Win32 32\)$"):
            with _bounded_closeout_stage(["guard_rename"]):
                raise NativeError("sensitive path must not be reported")
        with self.assertRaisesRegex(PlanRejected,"^native raw closeout receipt_handle rejected$"):
            with _bounded_closeout_stage(["receipt_handle"]):
                raise OSError("private file")
        with self.assertRaisesRegex(PlanRejected,"^native raw closeout consent changed$"):
            with _bounded_closeout_stage(["guard_readback"]):
                raise PlanRejected("native raw closeout consent changed")

    def test_closeout_guard_blocks_startup_even_after_phase_folder_moves(self):
        with TemporaryDirectory() as tmp:
            root=Path(tmp).resolve()
            (root/_FENCE).mkdir()
            guard=root/_CLOSEOUT
            guard.mkdir()
            (root/_FENCE).rename(root/".awqm-raw-retirement-receipt-fixture")
            with self.assertRaises(PlanRejected):
                require_raw_candidate_startup_clear(root)

    def test_closeout_is_one_protected_file_and_legacy_directory_still_blocks(self):
        from awqm.windows_raw_phase_store import _closeout_stamp
        with TemporaryDirectory() as tmp:
            root=Path(tmp).resolve()
            marker=root/_CLOSEOUT
            marker.mkdir()
            with self.assertRaises(PlanRejected):
                _closeout_stamp(marker)
            with self.assertRaises(PlanRejected):
                require_raw_candidate_startup_clear(root)
            marker.rmdir()
            marker.write_bytes(encode_raw_phase(_intent(),"rolled_back"))
            self.assertEqual(_closeout_stamp(marker),_stamp(marker))
            with self.assertRaises(PlanRejected):
                require_raw_candidate_startup_clear(root)
            marker.write_bytes(b"")
            with self.assertRaises(PlanRejected):
                _closeout_stamp(marker)
            with self.assertRaises(PlanRejected):
                require_raw_candidate_startup_clear(root)

    @skipUnless(sys.platform!="win32","portable denial")
    def test_non_windows_never_creates_native_fence(self):
        with TemporaryDirectory() as tmp:
            root=Path(tmp).resolve()
            (root/"data").mkdir()
            with self.assertRaises(PlanRejected):
                WindowsRawPhaseCandidateStore(root,expected_sid="fixture",owner_tag="x",active=lambda:True)
            require_raw_candidate_startup_clear(root)

    @skipUnless(sys.platform=="win32","requires fixed native NTFS")
    def test_real_private_native_phase_sequence_revoke_and_no_terminal_clear(self):
        from awqm.storage_locations import _mkdir_storage_stage
        from awqm.windows_security import current_sid
        with TemporaryDirectory() as tmp:
            root=Path(tmp).resolve()/"private-fixture"
            _mkdir_storage_stage(root,desktop_private=True)
            data=root/"data";_mkdir_storage_stage(data,desktop_private=True)
            for p in (data/"core.db",data/"radio_20261130.db",root/"backup"):
                p.write_bytes(b"disposable")
            _,rid=_canonical_root(data)
            intent=_intent(rid,_stamp(data/"core.db")[:2],_stamp(data/"radio_20261130.db")[:2],
                           _stamp(root/"backup")[:2])
            allow=[True]
            p=WindowsRawPhaseCandidateStore(root,expected_sid=current_sid(),owner_tag=intent.owner_tag,active=lambda:allow[0])
            p.begin(intent)
            self.assertEqual(p.read(),(intent,"prepared"))
            with self.assertRaises(PlanRejected):
                p.prepare_closeout(intent)
            self.assertFalse(p.closeout.exists())
            with self.assertRaises(PlanRejected):
                p.advance(intent,"committed")
            p.advance(intent,"delete_mode_verified")
            allow[0]=False
            with self.assertRaises(PlanRejected):
                p.advance(intent,"committed")
            allow[0]=True
            p.advance(intent,"rolled_back")
            p.advance(intent,"modes_restored")
            self.assertEqual(p.read(),(intent,"modes_restored"))
            self.assertEqual(p.terminal_outcome(intent),"rolled_back")
            allow[0]=False
            with self.assertRaises(PlanRejected):
                p.prepare_closeout(intent)
            self.assertFalse(p.closeout.exists())
            allow[0]=True
            archive=root/(".awqm-raw-retirement-receipt-"+intent.operation)
            archive.mkdir()
            with self.assertRaises(PlanRejected):
                p.prepare_closeout(intent)
            self.assertFalse(p.closeout.exists())
            archive.rmdir()
            self.assertEqual(p.prepare_closeout(intent),"rolled_back")
            self.assertEqual(decode_raw_phase(p.closeout.read_bytes()),(intent,"rolled_back"))
            with self.assertRaises(PlanRejected):
                p.prepare_closeout(intent)
            with self.assertRaises(PlanRejected):
                p.finish(intent)
            with self.assertRaises(PlanRejected):
                require_raw_candidate_startup_clear(root)
            self.assertEqual(tuple(sorted(x.name for x in p.folder.iterdir())),
                             ("00.json","01.json","02.json","03.json"))
            self.assertEqual((data/"core.db").read_bytes(),b"disposable")
            self.assertEqual((data/"radio_20261130.db").read_bytes(),b"disposable")
            (p.folder/"unexpected.json").write_bytes(b"synthetic tamper")
            with self.assertRaises(PlanRejected):
                p.read()
            with self.assertRaises(PlanRejected):
                require_raw_candidate_startup_clear(root)
            with self.assertRaises(PlanRejected):
                p.archive_terminal(intent)
            (p.folder/"unexpected.json").unlink()
            allow[0]=False
            with self.assertRaises(PlanRejected):
                p.archive_terminal(intent)
            allow[0]=True
            archive.mkdir()
            with self.assertRaises(PlanRejected):
                p.archive_terminal(intent)
            archive.rmdir()
            expected={f.name:f.read_bytes() for f in p.folder.iterdir()}
            self.assertEqual(p.archive_terminal(intent),"rolled_back")
            self.assertFalse(p.folder.exists())
            self.assertEqual({f.name:f.read_bytes() for f in archive.iterdir()},expected)
            # Native archive is only a candidate intermediate state. Even
            # absence of the old name cannot release the closeout guard.
            with self.assertRaises(PlanRejected):
                require_raw_candidate_startup_clear(root)
            with self.assertRaises(PlanRejected):
                p.begin(intent)
            self.assertEqual(decode_raw_phase(p.closeout.read_bytes()),(intent,"rolled_back"))
