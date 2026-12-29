"""Synthetic admission at the existing owner/worker boundary; no network or writes."""
from dataclasses import replace
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock,patch
from threading import Event

from awqm.collection_owner import CollectionBusy
from awqm.device_monitor import DeviceMonitor
from awqm.storage_resume import StorageResumeReadiness


class StorageResumeTests(TestCase):
    def test_barrier_opens_only_complete_cohort_then_checks_every_member_again(self):
        from awqm.storage_resume import ActiveCollector,StorageRejoinBarrier
        cohort=frozenset(ActiveCollector(f"WLC-{i}",f"192.0.2.{i}",f"request-{i}",1,"policy",f"pin-{i}")
                         for i in range(1,5))
        outside=ActiveCollector("WLC-5","192.0.2.5","not-collecting",1,"policy","pin-5")
        ordered=sorted(cohort,key=lambda row:row.slot)
        valid=set(cohort)
        gate=StorageRejoinBarrier(cohort)
        authorize=lambda row: row in valid
        self.assertFalse(gate.open(cohort|{outside},authorize))
        self.assertFalse(gate.claim(ordered[0],authorize))
        gate=StorageRejoinBarrier(cohort)
        self.assertFalse(gate.open(frozenset(ordered[:-1]),authorize))
        gate=StorageRejoinBarrier(cohort)
        self.assertTrue(gate.open(cohort,authorize))
        self.assertTrue(gate.claim(ordered[0],authorize))
        self.assertFalse(gate.claim(ordered[0],authorize))
        valid.remove(ordered[2])
        self.assertFalse(gate.claim(ordered[1],authorize))
        valid.add(ordered[2])
        self.assertFalse(gate.claim(ordered[1],authorize))

    def test_rejoin_password_rechecks_exact_pin_and_live_authority_without_saving_trust(self):
        from awqm.device_profiles import DeviceProfile, _DeviceSSH, HostKeyMismatch
        pin="SHA256:"+"A"*43
        profile=DeviceProfile("WLC-1","192.0.2.1","fixture",fingerprint=pin)
        stopped=Event()
        authorized=Mock(return_value=False)
        client=Mock()
        client.get_transport.return_value.get_remote_server_key.return_value.fingerprint=pin
        with patch("awqm.device_profiles._DeviceSocket") as socket, patch("awqm.device_profiles._remember_host_key") as remember:
            transport=_DeviceSSH(profile,22,stopped,role_keys=(pin,),rejoin_authority=authorized)
            def authenticate(*_,auth_strategy,**__):
                return auth_strategy.password_getter()
            client.connect.side_effect=authenticate
            with self.assertRaises(ConnectionAbortedError):
                transport._connect_client(client,"fixture","fixture-secret")
            authorized.assert_called_once_with()
            authorized.return_value=True
            transport._connect_client(client,"fixture","fixture-secret")
            client.get_transport.return_value.get_remote_server_key.return_value.fingerprint="SHA256:"+"B"*42+"A"
            with self.assertRaises(HostKeyMismatch):
                transport._connect_client(client,"fixture","fixture-secret")
            self.assertEqual(authorized.call_count,2)
            remember.assert_not_called()

    def test_explicit_owner_opt_in_and_exact_live_cohort(self):
        monitor=DeviceMonitor()
        owner=object()
        monitor._owner=owner
        for key in range(1,8):
            id,host=f"WLC-{key}",f"192.0.2.{key}"
            pin=f"SHA256:synthetic-pin-{key}"
            monitor._slots[id]=SimpleNamespace(routine=True,active_token=f"request-{key}",stopped=Event(),
                pending=None,session=SimpleNamespace(host_key_fingerprint=pin),active_host=host)
            monitor._states[id]={"running":True,"connection":"SSH 인증 성공","observed_at":1000,
                                 "host_key_fingerprint":pin}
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
            receipt=object()
            policy.protect(owner,active,storage_receipt=receipt)
            self.assertFalse(policy.admit(owner,active,ready,storage_receipt=object()))
            self.assertFalse(policy.admit(owner,active,ready,storage_receipt=receipt))
            with self.assertRaises(ValueError):
                policy.configure(owner,True,approved=False)
            policy.configure(owner,True,approved=True)
            receipt=object()
            policy.protect(owner,active,storage_receipt=receipt)
            self.assertTrue(replace(ready,free=10_000_000_001,total=1_000_000_000_000).ready())
            for invalid in (replace(ready,free=10_000_000_000),replace(ready,total=ready.free-1),
                            replace(ready,writable=False),replace(ready,replay_complete=False),
                            replace(ready,pending_writes=1),replace(ready,pending_writes=False)):
                self.assertFalse(policy.admit(owner,active,invalid,storage_receipt=receipt))
            self.assertFalse(policy.admit(object(),active,ready,storage_receipt=receipt))
            self.assertEqual(policy.admit(owner,active,ready,storage_receipt=receipt),active)
            policy.protect(owner,active,storage_receipt=receipt)
            self.assertFalse(policy.admit(owner,active,ready,storage_receipt=receipt))

            receipt=object()
            policy.protect(owner,active,storage_receipt=receipt)
            policy.revoke("WLC-1")
            monitor._slots["WLC-2"].active_token="replacement"
            monitor._states["WLC-3"]["collection_paused"]=True
            monitor._slots["WLC-4"].session.host_key_fingerprint="SHA256:changed"
            self.assertFalse(policy.admit(owner,monitor._storage_resume_cohort_locked(),ready,storage_receipt=receipt))
            # A new explicitly captured stop is needed after the previous receipt.
            monitor._slots["WLC-4"].session.host_key_fingerprint="SHA256:synthetic-pin-4"
            receipt=object()
            policy.protect(owner,active,storage_receipt=receipt)
            policy.revoke("WLC-1")
            current=monitor._storage_resume_cohort_locked()
            counts=policy.counts(owner,current)
            self.assertEqual(counts,{"requested":True,"held":3,"currently_eligible":1,"rejoin_available":False})
            self.assertEqual(policy.counts(object(),current)["held"],0)
            self.assertEqual({c.slot for c in policy.admit(owner,current,ready,storage_receipt=receipt)},{"WLC-4"})

            receipt=object()
            policy.protect(owner,active,storage_receipt=receipt)
            policy.configure(owner,False,approved=True)
            self.assertFalse(policy.admit(owner,active,ready,storage_receipt=receipt))
            policy.configure(owner,True,approved=True)
            receipt=object()
            policy.protect(owner,active,storage_receipt=receipt)
            policy.release()
            self.assertFalse(policy.admit(owner,active,ready,storage_receipt=receipt))
