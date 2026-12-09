import unittest
from awqm.selection import COMMAND, Selector
from awqm.jobs import Jobs
from awqm.ap_detail_target import binding_from_physical_id

class LiveWorker:
    def __init__(self):self.jobs=Jobs();self.now=120
    def submit_detail(self, req, name, target, ttl, **identity):
        return self.jobs.submit(req, name, target, self.now, ttl, **identity)
def row(i,**kw):
    r=dict(source="attested-radio",status="PERSISTENT",open_incident=True,complete=True,
        observed_at=120,controller="w",score=40,clients=i,ap_id=f"site:02:00:00:00:00:{i:02x}",ap_name=f"AP{i}")
    r.update(kw);return r
class SelectionTests(unittest.TestCase):
    def test_observed_service_radio_requires_fresh_complete_open_incident(self):
        w = LiveWorker()
        current = row(1, source="aos8-observed-radio")
        for change in (dict(open_incident=False), dict(complete=False), dict(observed_at=29),
                       dict(status="DETECTED"), dict(source="aos8-cli-unvalidated")):
            self.assertEqual(Selector().plan([dict(current, **change)], 120, {"w": w}), [])
        self.assertEqual(len(Selector().plan([current], 120, {"w": w})), 1)

    def test_replaced_or_reanchored_job_does_not_represent_current_group(self):
        rows = [row(i, source="attested-radio", ap_id=f"site:02:00:00:00:00:{i:02x}",
                    context=f"{i:064x}", common_group=("incident1", "incident2"), score=30+i)
                for i in (1, 2)]
        for physical, context, expected in (
                (rows[0]["ap_id"], rows[0]["context"], []),
                ("site:02:00:00:00:00:ff", rows[0]["context"], ["AP2"]),
                (rows[0]["ap_id"], "a" * 64, ["AP2"])):
            with self.subTest(physical=physical, context=context):
                w = LiveWorker()
                w.jobs.submit("manual-member", COMMAND, "AP1", 110, binding=binding_from_physical_id(physical),
                              context=context)
                result = Selector().plan(rows, 120, {"w": w})
                self.assertEqual([w.jobs.get(j).target for _, j in result], expected)

    def test_manual_member_admitted_during_automatic_check_wins_group(self):
        rows = [row(i, source="attested-radio", ap_id=f"site:02:00:00:00:00:{i:02x}",
                    context=f"{i:064x}", common_group=("incident1", "incident2"), score=30+i)
                for i in (1, 2)]

        class ManualArrival(LiveWorker):
            def admits_automatic_detail(self, target, binding):
                if not self.jobs.by_request("manual-other"):
                    self.jobs.submit("manual-other", COMMAND, "AP2", self.now,
                                     binding=binding_from_physical_id(rows[1]["ap_id"]), context=rows[1]["context"])
                return True

        w = ManualArrival()
        self.assertEqual(Selector().plan(rows, 120, {"w": w}), [])
        self.assertEqual([j.target for j in w.jobs.pending(120)], ["AP2"])

    def test_manual_group_member_on_second_radio_still_represents_its_group(self):
        group = ("incident1", "incident2")
        ap = row(1, source="attested-radio", ap_id="site:02:00:00:00:00:01", context="a"*64,
                 common_group=group, score=45)
        peer = row(2, source="attested-radio", ap_id="site:02:00:00:00:00:02", context="b"*64,
                   common_group=group, score=40)
        independent = dict(ap, context="c"*64, common_group=None, score=20)
        w = LiveWorker()
        w.jobs.submit("manual-radio", COMMAND, "AP1", 110, binding=binding_from_physical_id(ap["ap_id"]),
                      context=ap["context"])
        self.assertEqual(Selector().plan([independent, ap, peer], 120, {"w": w}), [])

    def test_attested_fairness_across_wlcs_and_common_group_representative(self):
        workers={k:LiveWorker() for k in ("w1","w2")}
        selector=Selector(cooldown=180)
        rows=[row(i,controller=w,source="attested-radio",ap_id=f"site:02:00:00:00:00:{i:02x}",
                  common_group="group" if i in (0,1) else None,score=30+i)
              for w in workers for i in range(8)]
        seen={w:set() for w in workers}
        for now in range(120,601,60):
            for w in workers.values():w.now=now
            planned=selector.plan([dict(r,observed_at=now) for r in rows],now,workers)
            for controller in workers:
                jobs=[workers[controller].jobs.get(j) for name,j in planned if name==controller]
                self.assertLessEqual(len(jobs),2)
                self.assertLessEqual(len([j for j in jobs if j.target in ("AP0","AP1")]),1)
                for job in jobs:
                    seen[controller].add(job.target)
                    workers[controller].jobs.finish(job.job_id,"completed","ok",now)
        for group in seen.values():self.assertEqual(group,{f"AP{i}" for i in range(8)})

    def test_cap_fresh_and_dedupe(self):
        w=LiveWorker();s=Selector()
        rows=[row(i) for i in range(10)]+[row(9,score=20),row(11,source="aos8-cli-unvalidated"),
            row(12,status="UNKNOWN"),row(13,observed_at=10),row(14,source="synthetic",score=0)]
        self.assertEqual(len(s.plan(rows,120,{"w":w})),2)
        self.assertEqual({j.target for j in w.jobs.pending(120)},{"AP9","AP8"})
        self.assertEqual(len(s.plan(rows,120,{"w":w})),2)
        self.assertEqual(len(s.plan(rows,120,{"w":w})),1)
        self.assertEqual(len(s.plan(rows,120,{"w":w})),0)
        self.assertEqual(len(w.jobs.pending(120)),5)
