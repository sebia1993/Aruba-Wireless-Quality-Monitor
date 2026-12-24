"""Actual owned monitor workers and SQLite release; synthetic SSH only."""
from collections import Counter
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event,Thread
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch
import sqlite3
import http.client
import json
import time

from awqm.device_monitor import DeviceMonitor
from awqm.device_profiles import Profiles
from awqm.device_web import DeviceWeb
from awqm.desktop_web import desktop_server
from awqm.local_diagnostics import LocalDiagnostics
from tests.test_device_monitor import Session,profile,until


class StorageResumeDispatchTests(TestCase):
    def test_restore_capture_records_only_four_existing_collectors_without_start_or_stop(self):
        self._scenario("restore_capture")

    def test_exact_previously_active_cohort_rejoins_after_real_writer_recovery(self):
        self._scenario("recover")

    def test_changed_registered_member_rejects_whole_cohort_before_auth(self):
        self._scenario("preflight")

    def test_post_barrier_pin_change_never_delivers_password(self):
        self._scenario("callback")

    def test_operator_pause_cancels_staged_cohort_and_releases_lease(self):
        self._scenario("pause")

    def test_new_memory_credential_in_same_saved_revision_cannot_rejoin(self):
        self._scenario("account")

    def test_disk_falls_again_after_staging_before_password(self):
        self._scenario("disk_drop")

    def test_startup_cancel_after_rejoin_barrier_never_delivers_password(self):
        self._scenario("startup_cancel")

    def test_recovers_after_more_than_five_minutes_in_same_session(self):
        self._scenario("long")

    def test_profile_revision_only_changes_revoke_before_auth(self):
        self._scenario("revision")

    def test_old_role_changes_revoke_before_auth(self):
        self._scenario("role")

    def test_worker_password_not_matching_current_shared_account_cannot_rejoin(self):
        self._scenario("worker_password")

    def test_app_session_exit_revokes_long_held_resume_and_drains(self):
        self._scenario("exit")

    def test_explicit_cancel_revokes_long_held_resume_and_drains(self):
        self._scenario("cancel")

    def _scenario(self, case):
        with TemporaryDirectory() as tmp:
            root=Path(tmp)/"desktop"/"data"
            devices=[profile(i) for i in range(1,6)]
            pin="SHA256:"+"A"*43
            profiles=Profiles(root.parent)
            profiles.configure_shared("readonly","fixture-password",False,[device.host for device in devices])
            with profiles._database() as db:
                db.executemany("INSERT INTO ssh_host_keys(host,port,fingerprint) VALUES(?,22,?)",
                               [(device.host,pin) for device in devices])

            def change_pin(device):
                with profiles._database() as db:
                    db.execute("UPDATE ssh_host_keys SET fingerprint=? WHERE host=? AND port=22",
                               ("SHA256:"+"B"*42+"A",device.host))

            active=set()
            hold,release,recovery=Event(),Event(),Event()
            old,authenticated,rejoin_attempts,leases=[],[],[],[]
            from awqm.startup_recovery import Attempt
            startup=Attempt() if case=="startup_cancel" else None
            available=[50_000_000_000]
            diagnostics=LocalDiagnostics(root,profiles=lambda:devices,
                usage=lambda _:SimpleNamespace(free=available[0],total=100_000_000_000))

            @contextmanager
            def lease():
                leases.append("entered")
                yield
                leases.append("closed")

            def factory(device,password,*,stopped,role_keys=None,rejoin_authority=None):
                if rejoin_authority is not None:
                    rejoin_attempts.append(device.id)
                    self.assertTrue(all(session.closed for session in old))
                    self.assertEqual(leases,["entered"])
                    self.assertTrue(diagnostics.status()["writer_active"])
                    self.assertEqual(diagnostics._runtime.engine.store.pending_count(),0)
                    self.assertEqual((device.fingerprint,role_keys),(pin,(pin,)))
                    if case=="callback":
                        change_pin(device)
                    if case=="disk_drop":
                        available[0]=4_000_000_000
                    if case=="startup_cancel":
                        startup.request_cancel()
                    if not rejoin_authority():
                        raise ConnectionAbortedError("synthetic guard revoked")
                    self.assertEqual(password,"fixture-password")
                    authenticated.append(device.id)
                session=Session()
                session.host_key_fingerprint=pin
                if rejoin_authority is None:
                    old.append(session)
                return session

            role_gate=SimpleNamespace(prepare=lambda *a,**k:SimpleNamespace(keys=(pin,)),
                admit=lambda session,ticket:session,status=lambda *a:{})
            monitor=DeviceMonitor(factory,interval=300,owner_factory=lease,diagnostics=diagnostics,
                                  role_gate=role_gate)
            web=DeviceWeb(profiles,monitor)
            real_recover=diagnostics._recover_after_disk
            def recover():
                recovery.set()
                return real_recover()

            def request(server,fields,*,token="fixture-token",origin=None,source="/api/operations/storage-resume"):
                port=server.server_port
                conn=http.client.HTTPConnection("127.0.0.1",port,timeout=3)
                try:
                    conn.request("POST","/api/desktop/analysis",body=json.dumps({"source":source,
                        "fields":{"payload":json.dumps(fields)}}),headers={"Content-Type":"application/json",
                        "X-AWQM-Settings":token,"Origin":origin or f"http://127.0.0.1:{port}"})
                    reply=conn.getresponse()
                    return reply.status,json.loads(reply.read())
                finally:
                    conn.close()

            def poll(device,session,stopped,*_,**__):
                if session in old:
                    monitor._publish(device.id,stopped,observed_at=1000,stale=False,collection_role="wlc")
                    active.add(device.id)
                    if device.id=="WLC-1":
                        if hold.wait(3):
                            diagnostics.check_ready()
                    else:
                        stopped.wait(3)
                else:
                    release.wait(3)
                return {}

            expected={device.id for device in devices[:4]}
            lock=None
            offset=[0]
            class Clock:
                def __getattr__(self,name):
                    return getattr(time,name)
                def monotonic(self):
                    return time.monotonic()+offset[0]
            with (patch.object(monitor,"_poll",side_effect=poll),
                  patch.object(diagnostics,"_recover_after_disk",side_effect=recover),
                  patch("awqm.device_profiles.dpapi.unprotect",side_effect=AssertionError("unexpected DPAPI read")),
                  patch("awqm.device_monitor.STORAGE_REJOIN_RECHECK",.02),
                  patch("awqm.device_monitor.time",Clock()),
                  desktop_server(0,settings_token="fixture-token",devices=web) as server):
                thread=Thread(target=server.serve_forever,kwargs={"poll_interval":.02},daemon=True)
                thread.start()
                try:
                    for device in devices[:4]:
                        monitor.start(device,"wrong-fixture" if case=="worker_password" and device==devices[3]
                                      else "fixture-password",**({"startup":startup} if startup is not None else {})).result(3)
                    until(lambda:active==expected)
                    owner=monitor._owner
                    if case=="restore_capture":
                        route="/api/operations/observation-restore"
                        self.assertEqual(request(server,{"action":"capture_resume"},token="wrong",source=route)[0],403)
                        status,data=request(server,{"action":"capture_resume"},source=route)
                        self.assertEqual((status,data),(200,{"state":"captured","count":4}))
                        self.assertEqual(request(server,{"action":"resume_offer"},source=route),(200,{"offer":None}))
                        self.assertEqual(active,expected)
                        self.assertIs(monitor._owner,owner)
                        self.assertFalse(any(s.closed for s in old))
                        self.assertEqual(authenticated,[])
                        return
                    optin={"action":"configure","enabled":True,"confirmed":True}
                    self.assertFalse(request(server,{"action":"status"})[1]["requested"])
                    self.assertEqual(request(server,optin,token="wrong")[0],403)
                    self.assertEqual(request(server,optin,origin="http://example.invalid")[0],403)
                    self.assertEqual(request(server,optin|{"confirmed":False})[0],400)
                    self.assertTrue(request(server,optin)[1]["requested"])
                    lock=sqlite3.connect(root/"core.db")
                    lock.execute("BEGIN IMMEDIATE")
                    available[0]=4_000_000_000
                    hold.set()
                    until(lambda:all(s.closed for s in old))
                    if case in ("long","exit","cancel"):
                        offset[0]=601
                    if case=="exit":
                        lock.close()
                        lock=None
                        web.close()
                    if case=="cancel":
                        self.assertFalse(request(server,optin|{"enabled":False})[1]["requested"])
                    if case=="revision":
                        with profiles._database() as db:
                            db.execute("UPDATE profiles SET revision=? WHERE id=?", (b"new-fixture-rev",devices[3].id))
                    if case=="role":
                        profiles.set_device_role(devices[3],"mm")

                    available[0]=12_000_000_000
                    if case not in ("exit","cancel","worker_password","revision","role"):
                        self.assertTrue(recovery.wait(2),"old writer never attempted recovery")
                    self.assertEqual(authenticated,[])
                    if case=="preflight":
                        change_pin(devices[3])
                    if case=="pause":
                        monitor.stop("WLC-4")
                    if case=="account":
                        self.assertTrue(profiles.bind_session_password("readonly","different-fixture-password",
                            {device.id:device for device in devices}))
                    if lock is not None:
                        lock.close()
                        lock=None
                    if case in ("recover","long"):
                        until(lambda:len(authenticated)==4)
                        self.assertEqual(Counter(authenticated),Counter(expected))
                        self.assertIs(monitor._owner,owner)
                        self.assertFalse(request(server,{"action":"status"})[1]["requested"])
                    else:
                        until(lambda:monitor.ownership_state()=="idle")
                        self.assertEqual(authenticated,[])
                        self.assertEqual(leases,["entered","closed"])
                        if case in ("preflight","pause","account","revision","role","worker_password","exit","cancel"):
                            self.assertEqual(rejoin_attempts,[])
                        else:
                            self.assertTrue(rejoin_attempts)
                            self.assertLessEqual(len(rejoin_attempts),4)
                finally:
                    if lock is not None:
                        lock.close()
                    hold.set()
                    release.set()
                    monitor.close()
                    server.shutdown()
                    thread.join(3)
            self.assertEqual(leases,["entered","closed"])
