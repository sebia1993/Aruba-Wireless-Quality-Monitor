from contextlib import closing
from hashlib import sha256
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from awqm.data_reset_fence import RecoveryRequired
from awqm.hang_investigation import HangInvestigationManager
from awqm.reset_core_hang_capsule import (
    decode_core_hang_capsule, render_core_hang_capsule, CORE_HISTORY, HANG_HISTORY,
)
from awqm.storage import Store


class CoreHangCapsuleTest(unittest.TestCase):
    def test_closed_production_core_redaction_and_independent_readback(self):
        with TemporaryDirectory() as td:
            root = Path(td)
            store = Store(root, recover=False)
            store.close()
            path = root / "core.db"
            with closing(sqlite3.connect(path)) as db, db:
                db.execute("INSERT INTO latest VALUES(?,?,?,?)", ("REDACT-AP", 1000, '{"secret":"REDACT-RAW"}', "ok"))
            before = sha256(path.read_bytes()).digest()
            result = render_core_hang_capsule(path, CORE_HISTORY)
            value = decode_core_hang_capsule(result, CORE_HISTORY)
            self.assertEqual(value["tables"]["latest"], [[1, 1000]])
            self.assertNotIn(b"REDACT", result)
            self.assertEqual(sha256(path.read_bytes()).digest(), before)
            self.assertEqual(render_core_hang_capsule(path, CORE_HISTORY), result)
            with self.assertRaises(RecoveryRequired):
                decode_core_hang_capsule(result.replace(b"1000", b"1001"), CORE_HISTORY)
            with closing(sqlite3.connect(path)) as db, db:
                db.execute("ALTER TABLE latest ADD COLUMN unreviewed TEXT")
            with self.assertRaises(RecoveryRequired):
                render_core_hang_capsule(path, CORE_HISTORY)

    def test_closed_production_hang_operator_relation_only(self):
        with TemporaryDirectory() as td:
            manager = HangInvestigationManager(Path(td), clock=lambda: 1000)
            incident = manager.record_auto_candidate(physical_ap_id="REDACT-AP", ap_name="REDACT-AP",
                owner_wlc_id="REDACT-WLC", evidence={"raw":"REDACT-RAW"})[0]
            manager.register_manual_report(physical_ap_id="REDACT-AP", ap_name="REDACT-AP",
                owner_wlc_id="REDACT-WLC", actor="REDACT-ACTOR", note="REDACT-NOTE")
            job = manager.approve_and_queue(incident["incident_id"], physical_ap_id="REDACT-AP",
                ap_name="REDACT-AP", owner_wlc_id="REDACT-WLC", idempotency_key="REDACT-APPROVAL", actor="REDACT-ACTOR")
            manager.complete_investigation(job["job_id"], result={"raw":"REDACT-RESULT"})
            path = manager.db_path
            before = sha256(path.read_bytes()).digest()
            raw = render_core_hang_capsule(path, HANG_HISTORY)
            tables = decode_core_hang_capsule(raw, HANG_HISTORY)["tables"]
            self.assertEqual(tables["hang_incidents_v15"][0][:2], [1, 1])
            self.assertEqual(tables["hang_investigations"][0][0], 1)
            self.assertNotIn(b"REDACT", raw)
            self.assertEqual(sha256(path.read_bytes()).digest(), before)
            self.assertEqual(render_core_hang_capsule(path, HANG_HISTORY), raw)
            with self.assertRaises(RecoveryRequired):
                decode_core_hang_capsule(raw, CORE_HISTORY)

    def test_review_projections_never_count_as_backed_native_reset(self):
        from awqm.data_reset import Mode, preview
        from awqm.reset_backup_logical import review_reset_backup_coverage
        from awqm.windows_reset_backup import _approved_sources
        with TemporaryDirectory() as td:
            root = Path(td)/"AWQM"/"desktop"
            data = root/"data"
            store = Store(data, recover=False)
            store.close()
            HangInvestigationManager(root, clock=lambda: 1000)
            plan = preview(root, "desktop", Mode.HISTORY)
            coverage = review_reset_backup_coverage(plan)
            self.assertEqual(coverage.public()["included_core_radio_timing_review_only"], 1)
            self.assertEqual(coverage.public()["included_hang_timing_relations_review_only"], 1)
            self.assertEqual({name for name, _ in _approved_sources(plan, allow_registry_projection=True)},
                {CORE_HISTORY, HANG_HISTORY})
            with self.assertRaises(RecoveryRequired):
                _approved_sources(plan)
