import unittest
from awqm.selection import Selector
from awqm.jobs import Jobs

class Worker:
    def __init__(self):self.jobs=Jobs();self.now=120
    def submit_detail(self,req,name,target,ttl):return self.jobs.submit(req,name,target,self.now,ttl)
def row(i,**kw):
    r=dict(source="synthetic",status="PERSISTENT",open_incident=True,complete=True,
        observed_at=120,controller="w",score=40,clients=i,ap_id=f"a{i}",ap_name=f"AP{i}")
    r.update(kw);return r
class SelectionTests(unittest.TestCase):
    def test_attested_fairness_across_wlcs_and_common_group_representative(self):
        class LiveWorker(Worker):
            def submit_detail(self,req,name,target,ttl,binding=None):
                return self.jobs.submit(req,name,target,self.now,ttl,binding=binding)
        workers={k:LiveWorker() for k in ("w1","w2")}
        selector=Selector(allow_attested=True,cooldown=180)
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
        w=Worker();s=Selector()
        rows=[row(i) for i in range(10)]+[row(9,score=20),row(11,source="aos8-cli-unvalidated"),
            row(12,status="UNKNOWN"),row(13,observed_at=10)]
        self.assertEqual(len(s.plan(rows,120,{"w":w})),2)
        self.assertEqual({j.target for j in w.jobs.pending(120)},{"AP9","AP8"})
        self.assertEqual(len(s.plan(rows,120,{"w":w})),2)
        self.assertEqual(len(s.plan(rows,120,{"w":w})),1)
        self.assertEqual(len(s.plan(rows,120,{"w":w})),0)
        self.assertEqual(len(w.jobs.pending(120)),5)
