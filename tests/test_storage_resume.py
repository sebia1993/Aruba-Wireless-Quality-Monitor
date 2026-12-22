"""Synthetic admission at the existing owner/worker boundary; no network or writes."""
from dataclasses import replace
from types import SimpleNamespace
from unittest import TestCase
from threading import Event

from awqm.collection_owner import CollectionBusy
from awqm.device_monitor import DeviceMonitor
from awqm.storage_resume import StorageResumeReadiness


class StorageResumeTests(TestCase):
    def test_explicit_owner_opt_in_and_exact_live_cohort(self):
        monitor=DeviceMonitor()
        owner=object()
        monitor._owner=owner
        for key in range(1,8):
            id,host=f"WLC-{key}",f"192.0.2.{key}"
            monitor._slots[id]=SimpleNamespace(routine=True,active_token=f"request-{key}",stopped=Event(),
                                               pending=None,session=object(),active_host=host)
            monitor._states[id]={"running":True,"connection":"SSH 인증 성공","observed_at":1000}
            monitor._continuous_requests.add((id,host))
        monitor._slots["WLC-5"].stopped.set()
        monitor._states["WLC-6"]["collection_paused"]=True
        monitor._states["WLC-7"]["connection"]="인증 보류"
        with self.assertRaises(CollectionBusy):
            monitor._configure_storage_resume(object(),True,confirmed=True)
        with self.assertRaises(ValueError):
            monitor._configure_storage_resume(owner,True,confirmed=False)
        monitor._configure_storage_resume(owner,False,confirmed=True)
        self.assertEqual(monitor.storage_resume_status(),
                         {"requested":False,"held":0,"currently_eligible":0,"rejoin_available":False})
        with monitor._lock:
            policy=monitor._storage_resume
            active=monitor._storage_resume_cohort_locked()
            self.assertEqual({c.slot for c in active},{f"WLC-{i}" for i in range(1,5)})
            ready=StorageResumeReadiness(11_000_000_000,100_000_000_000,True,True,0)
            policy.protect(owner,active)
            self.assertFalse(policy.admit(owner,active,ready))
            with self.assertRaises(ValueError):
                policy.configure(owner,True,approved=False)
            policy.configure(owner,True,approved=True)
            policy.protect(owner,active)
            for invalid in (replace(ready,free=10_000_000_000),replace(ready,total=110_000_000_000),
                            replace(ready,writable=False),replace(ready,replay_complete=False),
                            replace(ready,pending_writes=1),replace(ready,pending_writes=False)):
                self.assertFalse(policy.admit(owner,active,invalid))
            self.assertFalse(policy.admit(object(),active,ready))
            self.assertEqual(policy.admit(owner,active,ready),active)
            self.assertFalse(policy.admit(owner,active,ready))

            policy.protect(owner,active)
            policy.revoke("WLC-1")
            monitor._slots["WLC-2"].active_token="replacement"
            monitor._states["WLC-3"]["collection_paused"]=True
            current=monitor._storage_resume_cohort_locked()
            counts=policy.counts(owner,current)
            self.assertEqual(counts,{"requested":True,"held":3,"currently_eligible":1,"rejoin_available":False})
            self.assertEqual(policy.counts(object(),current)["held"],0)
            self.assertEqual({c.slot for c in policy.admit(owner,current,ready)},{"WLC-4"})

            policy.protect(owner,active)
            policy.configure(owner,False,approved=True)
            self.assertFalse(policy.admit(owner,active,ready))
            policy.configure(owner,True,approved=True)
            policy.protect(owner,active)
            policy.release()
            self.assertFalse(policy.admit(owner,active,ready))
