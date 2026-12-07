"""Synthetic examples from RF requirements; no live targets."""
from contextlib import closing
from dataclasses import replace
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest

from awqm.cluster import MEMBERSHIP, group_membership
from awqm.rf_membership import Evidence, Ledger, discover
from awqm.rf_metrics import Sample, rankings


TARGETS={x:f"192.0.2.{i}" for i,x in enumerate(("A1","A2","A3","A4","B1","B2"),1)}


def frame(source,members,at=100, *, alias=None):
    rows=["Cluster Info Table","------------------",
          "Type IPv4 Address Priority Connection-Type STATUS","---- --------------- -------- --------------- ------",
          f"self {alias or TARGETS[source]} 128 N/A CONNECTED (Member)"]
    rows.extend(f"peer {TARGETS[p]} 128 L2-Connected CONNECTED (Member)" for p in members if p != source)
    return {"readings":{MEMBERSHIP:SimpleNamespace(observed_at=at,status="success",data=group_membership("\n".join(rows)))}}


A=("A1","A2","A3","A4")
B=("B1","B2")


class MembershipTests(unittest.TestCase):
    def test_g01_independent_4_plus_2(self):
        frames={x:frame(x,m) for m in (A,B) for x in m}
        result=discover(dict(reversed(list(TARGETS.items()))), frames,100)
        self.assertEqual([g.members for g in result.groups],[A,B])
        self.assertFalse(result.unconfirmed)

    def test_g02_single_real_group(self):
        frames={x:frame(x,B) for x in B}
        self.assertEqual([g.members for g in discover(TARGETS,frames,100).groups],[B])

    def test_g03_read_only_during_outage_and_reopen_keeps_uuid(self):
        with tempfile.TemporaryDirectory() as root:
            path=Path(root)/"state.db"
            with closing(sqlite3.connect(path)) as db, db:
                ledger=Ledger(db)
                gid=ledger.reconcile([Evidence(A,100,0)])[0][A]
                frames={x:frame(x,A,130) for x in A[:-1]}
                self.assertEqual(discover(TARGETS,frames,130).groups,())
                ledger.reconcile([])
                self.assertEqual(ledger.at("A4",141),gid)
            with closing(sqlite3.connect(path)) as db2, db2:
                again=Ledger(db2)
                self.assertEqual(again.reconcile([Evidence(A,150,0)],{frozenset(A):"Main"})[0][A],gid)
                self.assertEqual(again.at("A4",150),gid)

    def test_g04_one_way_and_alias(self):
        frames={x:frame(x,m) for m in (A,B) for x in m}
        frames["A1"]=frame("A1",A+("B1",))
        got=discover(TARGETS, frames,100)
        self.assertEqual([g.members for g in got.groups],[B])
        self.assertIn("A1",got.conflicting)
        frames["A1"]=frame("A1",A,alias="198.51.100.1")
        got=discover(TARGETS,frames,100,{"A1":"198.51.100.1"})
        self.assertEqual([g.members for g in got.groups],[A,B])

    def test_g04_slot_generation_requires_new_instance(self):
        with closing(sqlite3.connect(":memory:")) as db, db:
            ledger=Ledger(db)
            gid=ledger.reconcile([Evidence(A,100,0)])[0][A]
            updated=("A1","A2","A3","A4-gen2")
            self.assertIsNone(ledger.at("A4-gen2",119))
            self.assertFalse(ledger.reconcile([Evidence(updated,120,0)])[0])
            self.assertEqual(ledger.reconcile([Evidence(updated,120,0)],departed={"A4"})[0][updated],gid)
            self.assertEqual(ledger.at("A4",119),gid)
            self.assertIsNone(ledger.at("A4",120))
            self.assertEqual(ledger.at("A4-gen2",120),gid)

    def test_g05_ambiguous_split_does_not_relabel_history(self):
        with closing(sqlite3.connect(":memory:")) as db, db:
            ledger=Ledger(db)
            gid=ledger.reconcile([Evidence(A,100,0)])[0][A]
            self.assertEqual(ledger.reconcile([Evidence(A[:2],120,0),Evidence(A[2:],120,0)]),
                             ({},(A[:2],A[2:])))
            self.assertEqual(ledger.at("A2",119),gid)
            self.assertIsNone(ledger.at("A2",99))

    def test_unaligned_or_stale_no_group(self):
        frames={"B1":frame("B1",B,100),"B2":frame("B2",B,131)}
        self.assertEqual(discover(TARGETS,frames,131).groups,())
        self.assertEqual(discover(TARGETS,frames,252).groups,())


def row(metric, value, at, **opts):
    return Sample(metric=metric,value=value,at=at,**dict(
        {"group":"A","radio":"a:1","controller":"A3","band":"5GHz","channel":44,
         "epoch":"e1","key":str(at)},**opts))


class MetricsTests(unittest.TestCase):
    def test_g01_group_filter_and_rank(self):
        data=[row("utilization",86,100),row("clients",54,100,radio="a:2",controller="A4"),
              row("utilization",99,100,group="B",radio="b:1",controller="B2"),
              row("clients",90,100,group="B",radio="b:2",controller="B1")]
        a=rankings(data,group="A",start=0,end=101)
        b=rankings(data,group="B",start=0,end=101)
        self.assertEqual((a["utilization"][0]["utilization"]["max"],a["clients"][0]["clients"]["max"]),(86,54))
        self.assertEqual((b["utilization"][0]["utilization"]["max"],b["clients"][0]["clients"]["max"]),(99,90))
        a4=rankings(data,group="A",start=0,end=101,controller="A4")
        self.assertFalse(a4["utilization"])
        self.assertEqual(a4["clients"][0]["radio"],"a:2")

    def test_m01_peak_pairing(self):
        data=[row(m,v,t) for m,v,t in (("utilization",86,0),("clients",10,0),("utilization",50,300),("clients",48,300))]
        result=rankings(data,group="A",start=0,end=301)
        u=result["utilization"][0]["utilization"]
        c=result["clients"][0]["clients"]
        self.assertEqual((u["max"],u["mean"],u["p95"],u["peak"]["peer"]["value"]),(86,68,86,10))
        self.assertEqual((c["max"],c["mean"],c["peak"]["peer"]["value"]),(48,29,50))

    def test_m02_zero_missing_and_duplicate_anchor(self):
        anchor=row("clients",3,160,key="anchor")
        data=[row("clients",0,100),row("clients",None,130),anchor,anchor,row("utilization",50,100)]
        result=rankings(data,group="A",start=0,end=180)
        self.assertEqual(result["clients"][0]["clients"]["count"],2)
        self.assertEqual(result["clients"][0]["clients"]["mean"],1.5)
        self.assertEqual(result["utilization"][0]["utilization"]["peak"]["peer"]["value"],0)

    def test_m03_congestion_and_gap(self):
        data=[row("utilization",v,t) for v,t in [(80,0),(85,60),(90,600),(70,660)]]
        out=rankings(data,group="A",start=0,end=661)["utilization"][0]
        self.assertEqual((out["congested_seconds"],out["observed_seconds"]),(60,120))

    def test_m04_conflict_and_tied_earliest_peak(self):
        original=row("utilization",99,100)
        conflict=replace(original,group="B",controller="B2")
        data=[original,conflict,row("utilization",87,160),row("utilization",87,220,channel=48)]
        result=rankings(data,group="A",start=0,end=301)
        peak=result["utilization"][0]["utilization"]["peak"]
        self.assertEqual((peak["at"],peak["channel"]),(160,44))

    def test_exact_end_excluded_and_expired_not_current(self):
        data=[row("utilization",85,100),row("utilization",99,300)]
        self.assertEqual(rankings(data,group="A",start=0,end=300)["utilization"][0]["utilization"]["max"],85)
        self.assertEqual(rankings(data,group="A",start=0,end=300,order="current")["utilization"],[])


class ObservationTests(unittest.TestCase):
    def _snap(self, ctrl, ap_ip, mac, at, anchor_at):
        from test_aos8 import sample
        from awqm.aos8 import ControllerSnapshot, active_details, inventory, radio_summary
        inv,active,rf,_=sample()
        inv=inv.replace("02:00:00:00:00:10",mac)
        inv,active,rf=[x.replace("192.0.2.10",ap_ip) for x in (inv,active,rf)]
        return ControllerSnapshot(ctrl,at,inventory(inv),active_details(active),
                                  radio_summary(rf),anchor_at=anchor_at)

    def test_same_name_in_independent_groups_and_anchor(self):
        from awqm.rf_observations import observations
        a=self._snap("A3","192.0.2.10","02:00:00:00:00:10",120,100)
        b=self._snap("B2","192.0.2.11","02:00:00:00:00:11",124,104)
        instances={"A3":"a-gen","B2":"b-gen"}
        groups={"a":{"a-gen"},"b":{"b-gen"}}
        membership=lambda x,t: x[0] if t>=100 else None
        samples,withheld=observations(groups,[a,b],instances,membership)
        self.assertFalse(withheld)
        self.assertEqual(len(samples),8)
        a5=[r for r in samples if r.group=="a" and r.band=="5GHz"]
        self.assertEqual([(r.metric,r.at,r.source) for r in a5],
                         [("utilization",120,"radio_summary"),("clients",100,"active_details")])
        later,_=observations(groups,[replace(a,observed_at=180)],instances,membership)
        out=rankings(samples+later,group="a",start=100,end=181)
        self.assertEqual(out["clients"][0]["clients"]["count"],1)
        self.assertEqual(out["utilization"][0]["utilization"]["count"],2)
        self.assertIsNone(out["utilization"][0]["utilization"]["peak"]["peer"])

    def test_service_radio_ranking_excludes_ap505_and_am_without_removing_raw_rows(self):
        from awqm.rf_observations import observations_with_catalog
        from test_service_ap_scope import snapshot

        service = snapshot("A1", 100, bands=("AP", "AM:6"))
        # The inventory, not the name/mode label of the Radio, identifies WIPS.
        wips = snapshot("A2", 100, suffix="11", model="AP-505", name="WIPS")
        am = snapshot("A3", 100, suffix="12", bands=("Monitor", "AM"), name="MONITOR")
        frames = (service, wips, am)
        instances = {frame.controller: frame.controller for frame in frames}
        samples, withheld, catalog = observations_with_catalog(
            {"a": set(instances)}, frames, instances, lambda slot, at: "a",
        )
        self.assertFalse(withheld)
        self.assertEqual(len({s.radio for s in samples}), 1)
        self.assertEqual({s.band for s in samples}, {"5GHz"})
        self.assertEqual([row[3] for row in catalog], ["SYNTHETIC"])
        self.assertEqual([len(frame.radios) for frame in frames], [2, 2, 2])
        self.assertEqual(wips.inventory[0]["model"], "AP-505")

    def test_cross_group_wire_identity_is_held(self):
        from awqm.rf_observations import observations
        a=self._snap("A3","192.0.2.10","02:00:00:00:00:10",120,100)
        b=self._snap("B2","192.0.2.11","02:00:00:00:00:10",124,104)
        data,withheld=observations({"a":{"A3"},"b":{"B2"}},[a,b],{"A3":"A3","B2":"B2"},
                                  lambda x,t: x[0].lower())
        self.assertEqual(data,[])
        self.assertEqual({x["reason"] for x in withheld},{"cross_group_radio_conflict"})


class RawHistoryTests(unittest.TestCase):
    def test_replay_and_cross_scope(self):
        from awqm.rf_history import RawHistory
        with closing(sqlite3.connect(":memory:")) as db, db:
            st=RawHistory(db)
            a=row("clients",0,100)
            b=row("utilization",99,100,group="B",controller="B2",radio="b",key="b")
            f=lambda ctrl,_: "B" if ctrl.startswith("B") else "A"
            self.assertEqual(st.save([a,b,a,replace(b,controller="A3")],membership_at=f),
                             {"inserted":2,"duplicates":1,"withheld":1})
            ares=st.rank(group="A",band="5GHz",start=0,end=101)
            self.assertEqual(ares["clients"][0]["clients"]["max"],0)
            self.assertFalse(ares["utilization"])
            self.assertEqual(st.rank(group="B",band="5GHz",start=0,end=101)["utilization"][0]["utilization"]["max"],99)

    def test_conflict_quarantined_and_atomic_abort(self):
        from awqm.rf_history import RawHistory
        with closing(sqlite3.connect(":memory:")) as db, db:
            st=RawHistory(db)
            f=lambda ctrl,_: "A"
            a=row("clients",1,100)
            with self.assertRaises(ValueError):
                st.save([a,replace(a,metric="other")],membership_at=f)
            self.assertEqual(list(st.read(group="A",band="5GHz",start=0,end=101)),[])
            st.save([a,replace(a,value=2)],membership_at=f)
            self.assertEqual(list(st.read(group="A",band="5GHz",start=0,end=101)),[])
