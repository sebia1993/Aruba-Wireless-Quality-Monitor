"""Build a sealed synthetic dataset using actual candidate schemas (CI test only)."""
from pathlib import Path
from contextlib import closing
from types import SimpleNamespace
import hashlib
import json
import sqlite3
import sys
import time

from awqm.storage import Store
from awqm.model import Radio
from awqm.hang_store import HangStore
from awqm.hang_investigation import HangInvestigationManager
from awqm.ap_focus_history import APFocusHistory
from awqm.ap_stability_detector import evaluate
from awqm.maintenance import verified_backup, verify

FILES = ("data/radio_20000102.db","data/core.db", "data/ap-focus.db", "data/hang-investigations.sqlite3",
         "data/radio_5m_200001.db","data/radio_1h_200001.db",
         "backup/core-1000-deadbeef/core.db", "backup/core-1000-deadbeef/manifest.json")


def build(root):
    root = Path(root).resolve()
    if root.exists():
        raise FileExistsError("Rich fixture destination must be fresh")
    root.mkdir()
    data = root / "data"
    now = int(time.time()) - 240
    ap = "lab:02:00:00:00:00:01"
    with Store(data, recover=False) as store:
        if not store.save(Radio("fixture-rich-radio",ap,"fixture-rich","WLC-1","5GHz",44,
                               946771200,20.,2.,-95.,2,"aos8-cli-unvalidated")):
            raise RuntimeError("Synthetic radio not stored")
        if store.aggregate_day("20000102",now)!={"5m":1,"1h":1}:
            raise RuntimeError("Actual monthly aggregate fixture missing")
        hang = HangStore(store,clock=lambda:now+1)
        hang.record_observation(dict(ap_key=ap,owner_wlc_ip="192.0.2.11",cluster_group="fixture",
            session_gen="1",run_id="rich-run",source_cmd="association",radio_id="fixture-rich-radio",
            observed_utc=now,observation_quality="OBSERVED",entry_reason="H03_CLIENT_ANOMALY",
            stage="WATCH",evidence={"before":25,"after":3}))
        hang.operator_action(dict(request_id="rich-report",action_type="REPORT",ap_key=ap,
            symptom_type="DATA_STALL",note="rich operator note",action_utc=now),actor="fixture")
        with store.stability.write() as tx:
            for delta,state in ((0,"UP"),(60,"DOWN"),(120,"DOWN"),(180,"UP")):
                at=now+delta
                evaluate(tx,[dict(uid=ap,at=at,site="lab",scope="alpha",state=state,
                    name="fixture-rich",controller="WLC-1",group="G",deadline=at+630,interval=600,
                    db_flags="",active_flags="",uptime_source="database",uptime_verified=True,uptime=None)],at)
            if not any(row["kind"]=="STATE_DOWN" for row in tx.rows("events")):
                raise RuntimeError("Synthetic confirmed DOWN not created")
        backup = root / "backup/core-1000-deadbeef"
        verified_backup(store,backup,include_aggregates=False,
                       usage=lambda _: SimpleNamespace(total=10**12,free=10**11))
        verify(backup)
    focus = APFocusHistory(data/"ap-focus.db",lambda:now+200)
    fingerprint=hashlib.sha256(ap.encode()).hexdigest()
    episode=focus.track(fingerprint,"fixture-rich","fixture location","5GHz",
                        controller="WLC-1",generation=2,epoch="fixture")
    focus.set_location(fingerprint,"fixture location")
    focus.note(episode["id"],"rich focus note","unknown")
    focus.finish(episode["id"],final={"down":29.,"up":44.,"at":now+200})
    inv=HangInvestigationManager(root,clock=lambda:now+200)
    incident=inv.record_auto_candidate(physical_ap_id="fixture-rich-ap",ap_name="fixture-rich",
                                       owner_wlc_id="WLC-1")[0]
    inv.register_manual_report(physical_ap_id="fixture-rich-ap",ap_name="fixture-rich",
                               owner_wlc_id="WLC-1",note="rich investigation note",actor="fixture")
    job=inv.approve_and_queue(incident["incident_id"],physical_ap_id="fixture-rich-ap",
        ap_name="fixture-rich",owner_wlc_id="WLC-1",idempotency_key="rich-job",actor="fixture")
    inv.complete_investigation(job["job_id"],result={"raw":"rich collected output"})
    for name in FILES:
        path=root/name
        if path.suffix in (".db",".sqlite3") and "backup" not in path.parts:
            with closing(sqlite3.connect(path)) as db:
                if db.execute("PRAGMA journal_mode=DELETE").fetchone()[0].lower()!="delete":
                    raise RuntimeError("Rich fixture did not close journal")
        if not path.is_file() or path.is_symlink():
            raise RuntimeError("Rich fixture component missing")
    # Never transfer profiles, credentials, trust, real paths, or an arbitrary directory tree.
    selected={name:hashlib.sha256((root/name).read_bytes()).hexdigest() for name in FILES}
    (root/"fixture-manifest.json").write_text(json.dumps(selected,sort_keys=True),encoding="ascii")
    return selected


if __name__=="__main__":
    build(Path(sys.argv[1]))
