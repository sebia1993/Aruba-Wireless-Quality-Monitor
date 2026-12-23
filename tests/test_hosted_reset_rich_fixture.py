from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase,skipUnless
import json,os
from tools.hosted_reset_rich_fixture import build
from tools.hosted_reset_rich_observation import import_fixture,observe,FILES
from awqm.data_reset import Mode,preview


class RichFixtureTransfer(TestCase):
    def setUp(self):
        self.tmp=self.enterContext(TemporaryDirectory())
        self.source=Path(self.tmp)/"sealed"
        self.root=Path(self.tmp)/"AWQM"/"desktop"
        self.root.mkdir(parents=True)
        self.manifest=build(self.source)

    def test_exact_generated_members_are_credential_free_and_actual_events_present(self):
        self.assertEqual(set(self.manifest),set(FILES))
        self.assertFalse((self.source/"devices.sqlite3").exists())
        self.assertEqual(import_fixture(self.source,self.root),self.manifest)
        self.assertTrue(all(observe(self.root,"A",self.manifest).values()))
        with self.assertRaises(RuntimeError):
            import_fixture(self.source,self.root)  # nonempty protected fixture not overwritten

    def test_tampered_source_or_link_rejected_before_destination_mutation(self):
        with (self.source/FILES[0]).open("ab") as f:f.write(b"bad")
        with self.assertRaises(RuntimeError):
            import_fixture(self.source,self.root)
        self.assertEqual(list(self.root.iterdir()),[])

    @skipUnless(os.name=="posix","descriptor-rooted local stage proof")
    def test_native_scope_stage_observations_for_history_and_full(self):
        from awqm import data_reset_journal as journal
        import_fixture(self.source,self.root)
        plan=preview(self.root,"desktop",Mode.HISTORY)
        intent=journal.prepare_intent(plan,backup=False)
        journal.prepare_history_copies(plan,intent)
        stage=self.root/(".awqm-reset-stage-"+intent.id)
        for i,name in enumerate(plan.mixed_databases,1):
            (self.root/name).write_bytes((stage/f"{i:04d}.sqlite").read_bytes())
        for name in plan.purge_files:(self.root/name).unlink()
        self.assertTrue(all(observe(self.root,"HISTORY",self.manifest).values()))
        # Independent fresh tree: full expected scope removes all six members.
        fresh=Path(self.tmp)/"full"/"AWQM"/"desktop";fresh.mkdir(parents=True)
        import_fixture(self.source,fresh)
        full=preview(fresh,"desktop",Mode.FULL)
        self.assertTrue(set(FILES)<=set(full.purge_files))
        for name in full.purge_files:(fresh/name).unlink()
        self.assertTrue(all(observe(fresh,"FULL",self.manifest).values()))
