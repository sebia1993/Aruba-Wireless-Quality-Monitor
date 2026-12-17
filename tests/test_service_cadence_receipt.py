from dataclasses import replace
from unittest import TestCase

from awqm.collection_policy import CollectionPolicy, service_cadence_receipt
from awqm.worker import ControllerWorker


class ServiceCadenceReceiptTests(TestCase):
    def test_saved_loaded_and_completed_are_independent_and_bounded(self):
        now=1800000000
        saved=CollectionPolicy(updated_at=now-60)
        prior=replace(saved,business_interval=120,offhours_interval=180)
        a=ControllerWorker("a",None,collection_policy=saved,ap_surge_host="192.0.2.1")
        b=ControllerWorker("b",None,collection_policy=prior,ap_surge_host="192.0.2.2")
        a.session=object()
        workers={"a":a,"b":b}
        targets={"a":"192.0.2.1","b":"192.0.2.2","c":"192.0.2.3"}
        def read(t=now):
            return service_cadence_receipt(workers,targets,saved,t)
        def record(*, start, generation=0, status="success", cmd="show ap radio-summary", kind="routine", version=saved.policy_version):
            a._scheduled_collection.record_outcome(f"a:{cmd}:{start}:{generation}",command=cmd,kind=kind,
                scheduled_at=start,started_at=start,finished_at=start+1,status=status,policy_version=version)
        for spec in (
            {"start":now-60},  # same second: can't place it after save
            {"start":now-40,"generation":1},
            {"start":now-35,"status":"timeout"},
            {"start":now-30,"cmd":"show cpuload"},
            {"start":now-20,"kind":"approved_investigation"},
            {"start":now-10,"version":prior.policy_version},
            {"start":now+3},
        ):
            record(**spec)
        self.assertEqual(read(),{"registered":3,"checked":2,"matching_loaded":1,"other_loaded":1,
                                 "execution_checked":1,"matching_executed":0,"last_execution_at":None})
        record(start=now-5)
        self.assertEqual(read()["last_execution_at"],now-4)
        self.assertEqual(read()["matching_executed"],1)
        self.assertEqual(read(now+3605)["matching_executed"],0)
        with a.lock:
            self.assertEqual(read()["checked"],1)
            self.assertIsNone(read()["matching_executed"])
        a.generation+=4
        self.assertEqual(read()["matching_executed"],0)
        self.assertIsNone(read()["last_execution_at"])
        wrong_host=service_cadence_receipt(workers,{**targets,"b":"192.0.2.55"},saved,now)
        self.assertEqual((wrong_host["checked"],wrong_host["other_loaded"]),(1,0))
        self.assertIsNone(service_cadence_receipt(workers,targets,None,now))
        self.assertIsNone(service_cadence_receipt(None,targets,saved,now))
