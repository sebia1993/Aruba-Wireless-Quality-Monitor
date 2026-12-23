from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
import sqlite3

from awqm.maintenance import verified_backup
from awqm.observation_restore_pointer import _require_same_core_operator_records,RestoreOperatorRecordsChanged
from awqm.storage import Store
from awqm.storage_locations import desktop_backup_binding
from awqm.durable_jobs import ProtectedJobs
from awqm.selected_history import SelectedHistory


class ObservationCoreAuthorityTests(TestCase):
    def test_older_point_cannot_displace_terminal_idempotency_receipt_or_owner_key(self):
        with TemporaryDirectory() as td:
            state=Path(td).resolve();data=state/"data";backup=state/"backup";backup.mkdir()
            from types import SimpleNamespace
            usage=lambda _:SimpleNamespace(total=10**12,free=10**11)
            allow=lambda:True
            with Store(data,recover=False) as store:
                ProtectedJobs(store,"fixture",now=100)
                SelectedHistory(store)
                point=verified_backup(store,backup/"point",include_raw=True,
                    desktop_binding=desktop_backup_binding(state),authorized=allow,usage=usage)
            core=data/"core.db";saved=point/"core.db"
            _require_same_core_operator_records(core,saved,allow)
            # Completed sanitized detail observations are history, not
            # execution authority: a newer receipt must not block restore.
            with closing(sqlite3.connect(core)) as db,db:
                db.execute("INSERT INTO selected_detail_receipts VALUES(?,?,?,?,?,?)",
                           ("completed-receipt","fixture","synthetic",100,"{}",2))
            _require_same_core_operator_records(core,saved,allow)
            with closing(sqlite3.connect(core)) as db,db:
                db.execute("INSERT INTO selected_detail_pending VALUES(?,?,?,?,?,?)",
                           ("fixture","pending-receipt","synthetic",100,"{}",2))
            with self.assertRaises(ValueError):_require_same_core_operator_records(core,saved,allow)
            with closing(sqlite3.connect(core)) as db,db:
                db.execute("DELETE FROM selected_detail_pending")
                key=db.execute("SELECT value FROM metadata WHERE key='protected_job_key'").fetchone()[0]
                db.execute("UPDATE metadata SET value=? WHERE key='protected_job_key'",("0"*64 if key!="0"*64 else "1"*64,))
            with self.assertRaises(RestoreOperatorRecordsChanged):
                _require_same_core_operator_records(core,saved,allow)
            with closing(sqlite3.connect(core)) as db,db:
                db.execute("UPDATE metadata SET value=? WHERE key='protected_job_key'",(key,))
                db.execute("INSERT INTO protected_jobs VALUES(?,?,?)",("fixture","opaque-x",'{"status":"completed"}'))
                db.execute("INSERT INTO protected_job_requests VALUES(?,?,?,NULL)",("fixture","request-x","opaque-x"))
            with self.assertRaises(RestoreOperatorRecordsChanged):
                _require_same_core_operator_records(core,saved,allow)

    def test_pending_selected_receipt_or_active_protected_job_never_is_verified_point(self):
        with TemporaryDirectory() as td:
            state=Path(td).resolve();backup=state/"backup";backup.mkdir()
            from types import SimpleNamespace
            usage=lambda _:SimpleNamespace(total=10**12,free=10**11)
            with Store(state/"data",recover=False) as store:
                ProtectedJobs(store,"fixture",now=100)
                SelectedHistory(store)
                core=store.root/"core.db"
                with closing(sqlite3.connect(core)) as db,db:
                    db.execute("INSERT INTO selected_detail_pending VALUES(?,?,?,?,?,?)",
                               ("fixture","receipt","synthetic",100,"{}",2))
                with self.assertRaises(ValueError):
                    verified_backup(store,backup/"pending",include_raw=True,
                        desktop_binding=desktop_backup_binding(state),authorized=lambda:True,usage=usage)
                self.assertFalse((backup/"pending").exists())
                with closing(sqlite3.connect(core)) as db,db:
                    db.execute("DELETE FROM selected_detail_pending")
                    db.execute("INSERT INTO protected_jobs VALUES(?,?,?)",("fixture","opaque-x",'{"status":"running"}'))
                with self.assertRaises(ValueError):
                    verified_backup(store,backup/"active",include_raw=True,
                        desktop_binding=desktop_backup_binding(state),authorized=lambda:True,usage=usage)
                self.assertFalse((backup/"active").exists())

    def test_protected_request_receipt_only_change_blocks_exact_point(self):
        from types import SimpleNamespace
        with TemporaryDirectory() as td:
            state=Path(td).resolve();backup=state/"backup";backup.mkdir()
            usage=lambda _:SimpleNamespace(total=10**12,free=10**11)
            with Store(state/"data",recover=False) as store:
                queue=ProtectedJobs(store,"fixture",now=100)
                # This constructs a synthetic reservation only; neither a
                # worker nor SSH connection is created or invoked.
                job=queue.submit("manual-fixture","show ap debug client-table","synthetic-ap",100,
                                 receipt={"synthetic":True})
                queue.cancel(job.job_id,101)
                point=verified_backup(store,backup/"receipt-point",include_raw=True,
                    desktop_binding=desktop_backup_binding(state),authorized=lambda:True,usage=usage)
            core=state/"data/core.db";saved=point/"core.db"
            _require_same_core_operator_records(core,saved,lambda:True)
            with closing(sqlite3.connect(core)) as db,db:
                jobs_before=db.execute("SELECT * FROM protected_jobs").fetchall()
                db.execute("UPDATE protected_job_requests SET receipt=NULL")
                self.assertEqual(db.execute("SELECT * FROM protected_jobs").fetchall(),jobs_before)
            with self.assertRaises(RestoreOperatorRecordsChanged):
                _require_same_core_operator_records(core,saved,lambda:True)
