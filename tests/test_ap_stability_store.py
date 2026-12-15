import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from awqm.storage import Store
from awqm.maintenance import verified_backup, restore_new

DAY = 86400
NOW = 200 * DAY


class StabilityStorage(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.store = Store(self.root / "data")
        self.addCleanup(self.store.close)
        self.s = self.store.stability

    def seed(self, age=100, key="a", **fields):
        at = NOW - age * DAY
        basic = dict(uid=key, at=at, incident=key)
        with self.s.write() as tx:
            tx.put("incidents", key, {**basic, "recovered_at": at, **fields})
            tx.add("events", key, dict(basic, kind="STATE_DOWN"))
            tx.put("evidence", key, dict(basic, count=4))

    def enable(self, now=NOW, **options):
        changes = dict(enabled=True, retention=True, **options)
        p = self.s.preview(now, changes)
        return self.s.configure(
            changes, version=0, now=now, actor="admin", reason="test", preview_token=p["token"]
        )

    def test_b06_migration_rollback_replay_restore(self):
        with self.store._db(self.store.root / "core.db") as db:
            before = db.execute("PRAGMA user_version").fetchone()
            db.execute("INSERT INTO latest VALUES ('rf',123,'{}','ok')")
        self.seed()
        with self.assertRaises(OSError):
            with self.s.write() as tx:
                tx.put("watermarks", "a", dict(at=NOW))
                raise OSError("interrupted")
        with self.s.write() as tx:
            self.assertFalse(tx.add("events", "a", dict(at=NOW)))
            self.assertIsNone(tx.get("watermarks", "a"))
        snap = verified_backup(self.store, self.root / "backup")
        restore_new(snap, self.root / "copy")
        with Store(self.root / "copy") as restored:
            with restored.stability.read() as tx:
                self.assertEqual(len(tx.rows("events")), 1)
            with restored._read_db(restored.root / "core.db") as db:
                self.assertEqual(db.execute("PRAGMA user_version").fetchone(), before)
                self.assertEqual(db.execute("SELECT * FROM latest").fetchone(), ("rf", 123, "{}", "ok"))

    def test_c06_default_off_and_explicit_preview(self):
        self.seed()
        p = self.s.preview(NOW)
        self.assertEqual(p["candidates"], 3)
        self.assertEqual(self.s.cleanup(NOW)["deleted"], 0)
        with self.s.read() as tx:
            self.assertEqual((tx.settings()["history_days"], tx.settings()["evidence_days"]), (90, 30))
            self.assertEqual(len(tx.rows("events")), 1)
        with self.assertRaises(ValueError):
            self.s.configure(
                dict(enabled=True, retention=True), version=0, now=NOW, actor="x", reason="y"
            )

    def test_c07_expiry_boundaries_and_idempotence(self):
        self.seed(age=30)
        self.enable()
        for now, expected in [
            (NOW - 1, 0),
            (NOW, 1),
            (NOW + 60 * DAY - 1, 0),
            (NOW + 60 * DAY, 2),
            (NOW + 60 * DAY, 0),
        ]:
            self.assertEqual(self.s.cleanup(now)["deleted"], expected)
            with self.s.read() as tx:
                self.assertEqual(len(tx.rows("events")), int(now < NOW + 60 * DAY))

    def test_c08_open_linked_held_and_backup_mismatch(self):
        self.seed(key="active", recovered_at=None)
        self.seed(key="audit", hold=True)
        self.seed(key="member", common="parent")
        self.seed(key="a")
        self.seed(key="b")
        with self.s.write() as tx:
            tx.put("inspections", "inspect", dict(at=NOW, incident="a", state="working"))
        self.assertEqual(self.s.preview(NOW)["candidates"], 3)
        self.enable()
        with self.s.write() as tx:
            tx.put("incidents", "b", dict(at=NOW, incident="b", uid="b", recovered_at=None))
        self.assertEqual(self.s.cleanup(NOW)["deleted"], 0)
        self.seed(key="b")
        for f in self.root.glob("**/manifest.json"):
            f.write_bytes(b"{}")
        self.assertEqual(self.s.cleanup(NOW)["deleted"], 0)

    def test_c09_validation_and_c10_stop_before_next_batch(self):
        for invalid in [None, "", 0, -1, 1.5, True]:
            with self.assertRaises(ValueError):
                self.s.preview(NOW, {"history_days": invalid})
        self.seed()
        self.seed(key="b")
        self.enable(history_days=60)

        def stop():
            self.s.configure({"retention": False}, version=1, now=NOW, actor="x", reason="stop")

        result = self.s.cleanup(NOW, batch_size=1, after_batch=stop)
        self.assertEqual(result["deleted"], 1)
        self.assertEqual(self.s.cleanup(NOW)["deleted"], 0)
        with Store(self.store.root) as reopened, reopened.stability.read() as tx:
            self.assertEqual(tx.settings()["history_days"], 60)
            self.assertEqual(len(tx.rows("incidents")), 2)

    def test_b06_full_disk_blocks_activation_and_c10_resume(self):
        self.seed()
        with patch.object(self.store, "backup", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.enable()
        self.enable()
        with self.assertRaises(KeyboardInterrupt):
            self.s.cleanup(
                NOW, batch_size=1, after_batch=lambda: (_ for _ in ()).throw(KeyboardInterrupt())
            )
        self.assertEqual(self.s.cleanup(NOW)["deleted"], 2)
        with self.s.read() as tx:
            self.assertEqual([r["deleted"] for r in tx.rows("retention_runs", state="interrupted")], [1])

    def test_future_feature_version_only_blocks_feature(self):
        with self.store._db(self.store.root / "core.db") as db:
            db.execute("INSERT INTO metadata VALUES('ap_stability_schema_version','999')")
        with self.assertRaises(RuntimeError):
            with self.s.write():
                pass
        self.assertEqual(self.store.pending_count(), 0)

    def test_c08_references_from_held_rows_families_and_watermark_coverage(self):
        for key in ("held", "recent", "root", "child", "sibling"):
            self.seed(key=key, family="root" if key in ("child", "sibling") else key)
        with self.s.write() as tx:
            tx.add("events", "review", dict(incident="held", at=NOW - 100 * DAY, audit_hold=True))
            tx.add("observations", "later", dict(incident="recent", at=NOW - 1, coverage_id="c1"))
            tx.put(
                "watermarks",
                "w",
                dict(
                    incident="child",
                    uid="w",
                    at=NOW,
                    coverage_id="c2",
                    last_sample={"coverage_id": "c3"},
                ),
            )
            for key in ("c1", "c2", "c3", "free"):
                tx.add("coverage", key, dict(at=NOW - 100 * DAY))
        self.enable()
        self.s.cleanup(NOW)
        with self.s.read() as tx:
            self.assertEqual(
                {r["key"] for r in tx.rows("incidents")}, {"held", "recent", "root", "child", "sibling"}
            )
            self.assertEqual({r["key"] for r in tx.rows("coverage")}, {"c1", "c2", "c3"})
            self.assertIsNotNone(tx.get("evidence", "held"))

    def test_c10_evidence_expiration_between_batches_validates_only_own_changes(self):
        self.seed()
        with self.s.write() as tx:
            tx.put("jobs", "a", dict(incident="a", at=NOW - 100 * DAY, state="complete"))
        self.enable()
        with self.assertRaises(KeyboardInterrupt):
            self.s.cleanup(
                NOW, batch_size=1, after_batch=lambda: (_ for _ in ()).throw(KeyboardInterrupt())
            )
        with self.s.read() as tx:
            self.assertTrue(tx.get("jobs", "a")["evidence_expired"])
        self.assertEqual(self.s.cleanup(NOW, batch_size=1)["deleted"], 3)

    def test_c08_job_mutation_after_backup_blocks_cleanup(self):
        self.seed()
        with self.s.write() as tx:
            tx.put("jobs", "a", dict(incident="a", at=NOW - 100 * DAY, state="complete"))
        self.enable()

        def mutate():
            with self.s.write() as tx:
                job = tx.get("jobs", "a")
                if job:
                    tx.put("jobs", "a", dict(job, state="failed"))

        self.assertEqual(
            self.s.cleanup(NOW, batch_size=1, after_batch=mutate)["state"], "backup_or_storage_hold"
        )
        with self.s.read() as tx:
            self.assertEqual(tx.get("jobs", "a")["state"], "failed")
            self.assertIsNotNone(tx.get("incidents", "a"))

    def test_c08_new_reference_between_batches_protects_parent(self):
        self.seed()
        self.enable()

        def protect():
            with self.s.write() as tx:
                tx.add("events", "recent", dict(at=NOW, incident="a", kind="audit"))

        result = self.s.cleanup(NOW, batch_size=1, after_batch=protect)
        self.assertEqual(result["deleted"], 1)
        with self.s.read() as tx:
            self.assertIsNotNone(tx.get("incidents", "a"))
            self.assertIsNotNone(tx.get("events", "a"))

    def test_c08_late_replay_outside_approved_batch_cannot_leave_orphans(self):
        self.seed()
        with self.s.write() as tx:
            tx.add("coverage", "trace", dict(at=NOW - 100 * DAY))
        self.enable()

        def replay():
            with self.s.write() as tx:
                tx.add(
                    "observations", "late", dict(at=NOW - 100 * DAY, incident="a", coverage_id="trace")
                )

        self.s.cleanup(NOW, batch_size=1, after_batch=replay)
        with self.s.read() as tx:
            self.assertIsNotNone(tx.get("observations", "late"))
            self.assertIsNotNone(tx.get("coverage", "trace"))
            self.assertIsNotNone(tx.get("incidents", "a"))

    def test_c08_pending_common_candidate_preserves_participant_evidence(self):
        self.seed(common_candidate="unverified")
        self.seed(key="unverified", recovered_at=None)
        self.enable()
        self.assertEqual(self.s.cleanup(NOW)["deleted"], 0)
