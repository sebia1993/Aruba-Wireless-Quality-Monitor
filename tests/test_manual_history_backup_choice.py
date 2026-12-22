"""Exact opaque managed backup selection for guarded manual history review."""
from dataclasses import dataclass
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock

from awqm.manual_history_backup_choice import ManualHistoryBackupChoice
from awqm.manual_history_plan import HistoryPreview,PlanRejected


class ManagedBackupChoiceTest(TestCase):
    def setUp(self):
        self.state=Path(self.enterContext(TemporaryDirectory())).resolve()
        self.backup=self.state/"backup"
        self.backup.mkdir()
        self.name="manual-"+"a"*32
        self.point=self.backup/self.name
        self.point.mkdir()
        self.manifest=self.point/"manifest.json"
        self.manifest.write_text(json.dumps({"format":1,"scope":"radio-core-only",
            "created_at":"2026-12-22T00:00:00+00:00","include_aggregates":True}))
        ghost=self.backup/"other"
        ghost.mkdir()
        (ghost/"manifest.json").write_bytes(self.manifest.read_bytes())
        self.plan=HistoryPreview("x"*43,("20261111",),("hourly",),(("hourly",1),))
        self.proof=Mock(return_value=SimpleNamespace(public=lambda:{"verified_backup":True}))
        self.review=ManualHistoryBackupChoice(self.state,prove=self.proof)

    def request(self,owner="one"):
        return self.review.list(self.plan,owner,authorized=lambda:True)

    def test_list_opaque_selection_then_separate_acknowledgement(self):
        points=self.request()
        self.assertEqual(len(points),1)
        choice=points[0]["id"]
        self.assertNotIn(self.name,str(points))
        self.assertNotIn(str(self.state),str(points))
        self.proof.assert_not_called()
        with self.assertRaises(PlanRejected):
            self.review.select(self.plan,choice,"two",authorized=lambda:True)
        checkpoint=self.review.select(self.plan,choice,"one",authorized=lambda:True)
        self.assertTrue(checkpoint["verified_backup"])
        approval=checkpoint["backup_receipt"]
        self.assertFalse(checkpoint["execution_available"])
        self.assertEqual(self.review.acknowledge(self.plan,approval,"one",authorized=lambda:True),
                         {"state":"backup_acknowledged_not_queued","execution_available":False})
        with self.assertRaises(PlanRejected):
            self.review.acknowledge(self.plan,approval,"one",authorized=lambda:True)
        self.proof.assert_called_once()

    def test_changing_a_chosen_backup_invalidates_before_proof(self):
        choice=self.request()[0]["id"]
        self.manifest.write_text("{}")
        with self.assertRaises(PlanRejected):
            self.review.select(self.plan,choice,"one",authorized=lambda:True)
        self.proof.assert_not_called()
