"""Verify real filesystem observations around isolated relocation interruption."""
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from awqm import data_reset_journal as journal
from awqm.data_reset import Mode, preview
from awqm.data_reset_fence import RecoveryRequired, require_startup_clear


@unittest.skipUnless(os.name == "posix", "POSIX recovery model, not Windows")
class TransferInspection(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve() / "AWQM" / "desktop"
        self.root.mkdir(mode=0o700, parents=True)
        self.original = self.root / "devices.sqlite3"
        self.original.write_bytes(b"old synthetic bytes")
        self.original.chmod(0o600)
        plan = preview(self.root, "desktop", Mode.HISTORY)
        self.intent = journal.prepare_intent(plan, backup=False)
        self.stage = self.root / (".awqm-reset-stage-" + self.intent.id)
        self.stage.mkdir(mode=0o700)
        self.next = self.stage / "0001.sqlite"
        self.next.write_bytes(b"new synthetic bytes")
        self.next.chmod(0o600)
        journal.seal_stage(plan, self.intent, journal.capture_stage_receipts(plan,self.intent))
        self.holding = self.root / (".awqm-reset-originals-" + self.intent.id)
        self.holding.mkdir(mode=0o700)
        self.old = self.holding / "0001.original"
        self.plan = plan

    def inspect(self):
        return journal.inspect_transfer(self.plan, self.intent, self.proof)

    def test_before_and_after_interruption_are_observable_without_mutation(self):
        self.proof = journal.capture_transfer_proof(self.plan, self.intent)
        self.assertEqual(self.inspect(), ("untouched",))
        self.original.rename(self.old)
        self.assertEqual(self.inspect(), ("original_held",))
        self.next.rename(self.original)
        self.assertEqual(self.inspect(), ("replacement_present",))
        self.assertEqual(self.original.read_bytes(), b"new synthetic bytes")
        self.assertEqual(self.old.read_bytes(), b"old synthetic bytes")
        with self.assertRaises(RecoveryRequired):
            require_startup_clear(self.root)

    def test_conflicting_replacement_or_holding_directory_never_counts_as_proof(self):
        self.proof = journal.capture_transfer_proof(self.plan, self.intent)
        self.original.rename(self.old)
        self.original.write_bytes(b"new synthetic bytes")  # same bytes, wrong identity
        with self.assertRaises(RecoveryRequired):
            self.inspect()
        self.original.unlink()
        self.assertEqual(self.inspect(), ("original_held",))
        self.old.unlink()
        self.old.symlink_to(self.next)
        with self.assertRaises(RecoveryRequired):
            self.inspect()

    def test_restart_style_read_rechecks_durable_proof_after_original_moved(self):
        proof = journal.capture_transfer_proof(self.plan, self.intent)
        journal.persist_transfer_proof(self.plan, self.intent, proof)
        self.original.rename(self.old)
        self.assertEqual(journal.read_transfer_proof(self.plan,self.intent), ("original_held",))
        self.next.rename(self.original)
        self.assertEqual(journal.read_transfer_proof(self.plan,self.intent), ("replacement_present",))
        with self.assertRaises(RecoveryRequired):
            journal.persist_transfer_proof(self.plan, self.intent, proof)
        self.assertEqual(self.old.read_bytes(), b"old synthetic bytes")

    def test_torn_or_swapped_proof_fails_closed_after_interruption(self):
        proof = journal.capture_transfer_proof(self.plan, self.intent)
        journal.persist_transfer_proof(self.plan, self.intent, proof)
        path = self.root / (".awqm-reset-transfer-" + self.intent.id)
        old_bytes = path.read_bytes()
        self.original.rename(self.old)
        for invalid in (old_bytes[:-2], old_bytes.replace(b'"format":1', b'"format":true')):
            path.write_bytes(invalid)
            with self.assertRaises(RecoveryRequired):
                journal.read_transfer_proof(self.plan,self.intent)
        path.write_bytes(old_bytes)
        path.chmod(0o644)
        with self.assertRaises(RecoveryRequired):
            journal.read_transfer_proof(self.plan,self.intent)
        with self.assertRaises(RecoveryRequired):
            require_startup_clear(self.root)

    @unittest.skipUnless(sys.platform == "linux", "Linux no-overwrite rename")
    def test_recovery_next_step_orders_two_databases_and_does_not_clear_startup_fence(self):
        root = self.root.parent / "other" / "AWQM" / "desktop"
        root.mkdir(parents=True, mode=0o700)
        (root/"data").mkdir(mode=0o700)
        absolute = (root/"data/core.db", root/"devices.sqlite3")
        for i, path in enumerate(absolute, 1):
            path.write_bytes(f"original {i}".encode())
            path.chmod(0o600)
        plan = preview(root, "desktop", Mode.HISTORY)
        intent = journal.prepare_intent(plan, backup=False)
        stage = root/(".awqm-reset-stage-"+intent.id)
        stage.mkdir(mode=0o700)
        for i in (1, 2):
            copy = stage/f"{i:04d}.sqlite"
            copy.write_bytes(f"replacement {i}".encode())
            copy.chmod(0o600)
        (root/(".awqm-reset-originals-"+intent.id)).mkdir(mode=0o700)
        journal.seal_stage(plan,intent,journal.capture_stage_receipts(plan,intent))
        proof = journal.capture_transfer_proof(plan,intent)
        journal.persist_transfer_proof(plan,intent,proof)

        def step(rollback, target, op):
            nxt = journal.next_transfer_step(plan,intent,rollback=rollback)
            self.assertEqual(nxt,(target,op))
            move = (journal.move_approved_original if op=="original"
                    else journal.move_staged_replacement)
            move(plan,intent,target,authorized=lambda:True,rollback=rollback)
            with self.assertRaises(RecoveryRequired):
                require_startup_clear(root)

        step(False,"data/core.db","original")
        step(False,"data/core.db","replacement")
        step(False,"devices.sqlite3","original")
        # Reopening from a partial state selects the exact reverse order.
        step(True,"devices.sqlite3","original")
        step(True,"data/core.db","replacement")
        step(True,"data/core.db","original")
        self.assertIsNone(journal.next_transfer_step(plan,intent,rollback=True))
        self.assertEqual(tuple(p.read_bytes() for p in absolute),(b"original 1",b"original 2"))
        # The mover itself enforces ordering, even if the caller skipped
        # the screen or independently asked for a valid later database.
        with self.assertRaises(RecoveryRequired):
            journal.move_approved_original(plan,intent,"devices.sqlite3",authorized=lambda:True)
        self.assertTrue(absolute[1].exists())
        self.assertEqual(journal.next_transfer_step(plan,intent,rollback=False),("data/core.db","original"))
        # A manually constructed impossible crash state may be recognized
        # per-file, but neither direction can attempt an automatic repair.
        out_of_order=root/(".awqm-reset-originals-"+intent.id)/"0002.original"
        absolute[1].rename(out_of_order)
        for direction in (True,False):
            with self.assertRaises(RecoveryRequired):
                journal.next_transfer_step(plan,intent,rollback=direction)
            with self.assertRaises(RecoveryRequired):
                journal.move_approved_original(plan,intent,"devices.sqlite3",
                                               authorized=lambda:True,rollback=direction)
        self.assertEqual(out_of_order.read_bytes(),b"original 2")
        out_of_order.rename(absolute[1])
        for path in ("data/core.db","devices.sqlite3"):
            for op in ("original","replacement"):
                step(False,path,op)
        self.assertIsNone(journal.next_transfer_step(plan,intent,rollback=False))
        self.assertEqual(tuple(p.read_bytes() for p in absolute),(b"replacement 1",b"replacement 2"))

    @unittest.skipUnless(sys.platform == "linux", "Linux no-overwrite rename")
    def test_bounded_quarantine_and_rollback_move_only_the_proven_original(self):
        proof = journal.capture_transfer_proof(self.plan,self.intent)
        journal.persist_transfer_proof(self.plan,self.intent,proof)
        shift = lambda **kw: journal.move_approved_original(
            self.plan,self.intent,"devices.sqlite3", **kw)
        self.assertEqual(shift(authorized=lambda: True), "original_held")
        self.assertEqual(self.old.read_bytes(),b"old synthetic bytes")
        self.assertFalse(self.original.exists())
        self.assertEqual(shift(authorized=lambda: True), "already_in_place")
        self.assertEqual(shift(authorized=lambda: True, rollback=True), "untouched")
        self.assertEqual(self.original.read_bytes(),b"old synthetic bytes")
        self.assertEqual(self.next.read_bytes(),b"new synthetic bytes")
        with self.assertRaises(RecoveryRequired):
            require_startup_clear(self.root)

    @unittest.skipUnless(sys.platform == "linux", "Linux no-overwrite rename")
    def test_expired_approval_and_destination_conflict_never_overwrite(self):
        proof = journal.capture_transfer_proof(self.plan,self.intent)
        journal.persist_transfer_proof(self.plan,self.intent,proof)
        with self.assertRaises(RecoveryRequired):
            journal.move_approved_original(self.plan,self.intent,"devices.sqlite3",
                                           authorized=lambda:False)
        self.assertTrue(self.original.exists())
        self.old.write_bytes(b"another synthetic item")
        with self.assertRaises(RecoveryRequired):
            journal.move_approved_original(self.plan,self.intent,"devices.sqlite3",
                                           authorized=lambda:True)
        self.assertEqual(self.old.read_bytes(),b"another synthetic item")
        self.assertEqual(self.original.read_bytes(),b"old synthetic bytes")

    @unittest.skipUnless(sys.platform == "linux", "Linux no-overwrite rename")
    def test_destination_created_after_last_check_is_preserved_by_kernel(self):
        from unittest.mock import patch
        proof = journal.capture_transfer_proof(self.plan,self.intent)
        journal.persist_transfer_proof(self.plan,self.intent,proof)
        original_rename = journal._rename_no_replacement
        def race(*args):
            self.old.write_bytes(b"late synthetic arrival")
            return original_rename(*args)
        with patch.object(journal,"_rename_no_replacement",side_effect=race):
            with self.assertRaises(RecoveryRequired):
                journal.move_approved_original(self.plan,self.intent,"devices.sqlite3",
                                               authorized=lambda:True)
        self.assertEqual(self.original.read_bytes(),b"old synthetic bytes")
        self.assertEqual(self.old.read_bytes(),b"late synthetic arrival")

    @unittest.skipUnless(sys.platform == "linux", "Linux no-overwrite rename")
    def test_only_sealed_replacement_moves_and_reverse_returns_both_exact_files(self):
        plan, intent, name = self.plan, self.intent, "devices.sqlite3"
        approved = lambda: True
        proof = journal.capture_transfer_proof(plan, intent)
        journal.persist_transfer_proof(plan, intent, proof)
        with self.assertRaises(RecoveryRequired):
            journal.move_staged_replacement(plan, intent, name, authorized=approved)
        journal.move_approved_original(plan, intent, name, authorized=approved)
        self.assertEqual(journal.move_staged_replacement(plan,intent,name,authorized=approved),
                         "replacement_present")
        self.assertEqual(journal.read_transfer_proof(plan,intent), ("replacement_present",))
        self.assertEqual(journal.move_staged_replacement(plan,intent,name,authorized=approved),
                         "already_in_place")
        self.assertEqual(self.original.read_bytes(), b"new synthetic bytes")
        self.assertEqual(self.old.read_bytes(), b"old synthetic bytes")
        self.assertFalse(self.next.exists())
        with self.assertRaises(RecoveryRequired):
            journal.move_approved_original(plan,intent,name,authorized=approved,rollback=True)
        self.assertEqual(journal.move_staged_replacement(plan,intent,name,authorized=approved,
                                                          rollback=True), "original_held")
        self.assertEqual(journal.move_approved_original(plan,intent,name,authorized=approved,
                                                        rollback=True), "untouched")
        self.assertEqual(self.next.read_bytes(), b"new synthetic bytes")
        self.assertEqual(self.original.read_bytes(), b"old synthetic bytes")
        with self.assertRaises(RecoveryRequired):
            require_startup_clear(self.root)

    @unittest.skipUnless(sys.platform == "linux", "Linux no-overwrite rename")
    def test_replacement_refuses_late_collision_at_either_destination(self):
        from unittest.mock import patch
        plan,intent,name = self.plan,self.intent,"devices.sqlite3"
        approved = lambda: True
        proof = journal.capture_transfer_proof(plan,intent)
        journal.persist_transfer_proof(plan,intent,proof)
        journal.move_approved_original(plan,intent,name,authorized=approved)
        atomic = journal._rename_no_replacement
        def collision(destination):
            def run(*args):
                destination.write_bytes(b"outside the approved transition")
                return atomic(*args)
            return run
        for rollback, collision_path, source in ((False,self.original,self.next),(True,self.next,self.original)):
            with patch.object(journal,"_rename_no_replacement",side_effect=collision(collision_path)):
                with self.assertRaises(RecoveryRequired):
                    journal.move_staged_replacement(plan,intent,name,authorized=approved,rollback=rollback)
            self.assertEqual(collision_path.read_bytes(),b"outside the approved transition")
            self.assertEqual(source.read_bytes(), b"new synthetic bytes")
            self.assertEqual(self.old.read_bytes(),b"old synthetic bytes")
            collision_path.unlink()
            if not rollback:
                journal.move_staged_replacement(plan,intent,name,authorized=approved)

    @unittest.skipUnless(sys.platform == "linux", "Linux no-overwrite rename")
    def test_sqlite_companions_hold_replacement_even_if_created_during_confirmation(self):
        plan,intent,name = self.plan,self.intent,"devices.sqlite3"
        proof = journal.capture_transfer_proof(plan,intent)
        journal.persist_transfer_proof(plan,intent,proof)
        journal.move_approved_original(plan,intent,name,authorized=lambda:True)
        companion = self.root / (name + "-wal")
        calls = []
        def approve():
            calls.append(True)
            if len(calls) == 2:
                companion.write_bytes(b"synthetic active database state")
            return True
        with self.assertRaises(RecoveryRequired):
            journal.move_staged_replacement(plan,intent,name,authorized=approve)
        self.assertFalse(self.original.exists())
        self.assertTrue(self.next.exists())
        self.assertTrue(self.old.exists())
        with self.assertRaises(RecoveryRequired):
            journal.read_transfer_proof(plan,intent)
        self.assertEqual(companion.read_bytes(), b"synthetic active database state")

    @unittest.skipUnless(sys.platform == "linux", "Linux no-overwrite rename")
    def test_fence_must_remain_valid_at_the_final_transition_boundary(self):
        plan,intent,name = self.plan,self.intent,"devices.sqlite3"
        proof = journal.capture_transfer_proof(plan,intent)
        journal.persist_transfer_proof(plan,intent,proof)
        journal.move_approved_original(plan,intent,name,authorized=lambda:True)
        fence, checks = self.root / journal.RESET_MARKER, []
        def confirm():
            checks.append(True)
            if len(checks) == 2:
                fence.write_bytes(b"synthetically broken marker")
            return True
        with self.assertRaises(RecoveryRequired):
            journal.move_staged_replacement(plan,intent,name,authorized=confirm)
        self.assertTrue(self.old.exists())
        self.assertTrue(self.next.exists())
        self.assertFalse(self.original.exists())
        with self.assertRaises(RecoveryRequired):
            require_startup_clear(self.root)

    def test_interrupted_transfer_reacquires_owner_locks_without_opening_fence(self):
        from awqm.collection_owner import CollectionBusy, local_collection_lease
        from awqm.data_reset_quiescence import resume_desktop_transfer

        plan, intent = self.plan, self.intent
        journal.persist_transfer_proof(plan, intent, journal.capture_transfer_proof(plan, intent))
        self.original.rename(self.old)   # Simulate interruption after the original was held.
        allowed = [True]
        with local_collection_lease(), self.assertRaises(CollectionBusy):
            with resume_desktop_transfer(plan, intent, authorized=lambda: allowed[0]):
                self.fail("recovery bypassed the collection lease")
        with resume_desktop_transfer(plan, intent, authorized=lambda: allowed[0]) as revalidate:
            self.assertIs(revalidate(), True)
            with self.assertRaises(CollectionBusy), local_collection_lease():
                self.fail("recovery released the collection lease too early")
            allowed[0] = False
            self.assertIs(revalidate(), False)
            allowed[0] = True
            self.assertIs(revalidate(), True)
        self.assertIs(revalidate(), False)
        self.assertEqual(journal.read_transfer_proof(plan, intent), ("original_held",))
        self.assertEqual(self.old.read_bytes(), b"old synthetic bytes")
        with self.assertRaises(RecoveryRequired):
            require_startup_clear(self.root)
        self.next.write_bytes(b"tampered synthetic stage")
        with self.assertRaises(RecoveryRequired):
            with resume_desktop_transfer(plan, intent, authorized=lambda: True):
                self.fail("unverified stage granted recovery")

    @unittest.skipUnless(sys.platform == "linux", "Linux no-overwrite rename")
    def test_recovery_can_return_exact_original_but_cannot_retire_startup_fence(self):
        from awqm.data_reset_quiescence import resume_desktop_transfer

        plan, intent = self.plan, self.intent
        journal.persist_transfer_proof(plan, intent, journal.capture_transfer_proof(plan, intent))
        self.original.rename(self.old)
        with resume_desktop_transfer(plan, intent, authorized=lambda: True) as revalidate:
            result = journal.move_approved_original(plan, intent, "devices.sqlite3",
                                                    rollback=True, authorized=revalidate)
            self.assertEqual(result, "untouched")
        self.assertEqual(self.original.read_bytes(), b"old synthetic bytes")
        self.assertEqual(self.next.read_bytes(), b"new synthetic bytes")
        self.assertFalse(self.old.exists())
        self.assertEqual(journal.read_pending(self.root, "desktop"), intent)
        with self.assertRaises(RecoveryRequired):
            require_startup_clear(self.root)
        with self.assertRaises(RecoveryRequired):
            journal.move_approved_original(plan, intent, "devices.sqlite3",
                                           authorized=revalidate)
