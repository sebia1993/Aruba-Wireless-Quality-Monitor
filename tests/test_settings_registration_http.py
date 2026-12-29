"""Desktop-only review endpoint exercised through authenticated loopback HTTP."""
from concurrent.futures import ThreadPoolExecutor
import http.client
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier, Event, Thread
from time import monotonic, sleep
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from awqm.device_monitor import DeviceMonitor
from awqm.device_profiles import Profiles
from awqm.device_web import DeviceWeb
from awqm.desktop_web import desktop_server

TOKEN = "fixture-private-grant"
PIN = "SHA256:" + "A"*43


class DesktopRegistrationReview(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory())) / "desktop"
        self.profiles = Profiles(root)
        self.monitor = DeviceMonitor()
        self.web = DeviceWeb(self.profiles, self.monitor)
        self.addCleanup(self.web.close)
        self.server = self.enterContext(desktop_server(0, settings_token=TOKEN, devices=self.web))
        self.thread = Thread(target=self.server.serve_forever,daemon=True)
        self.thread.start()
        self.addCleanup(self.thread.join,3)
        self.addCleanup(self.server.shutdown)
        self.ports = self.enterContext(ThreadPoolExecutor(3))
        self.body = {"action":"precheck_device_registration","raw":"192.0.2.1\n192.0.2.2",
                     "username":"fixture","password":"fixture-password","remember":False,
                     "revision":self.web.observation_scope_revision}

    def post(self, data, *, token=TOKEN, origin=None):
        port = self.server.server_port
        c = http.client.HTTPConnection("127.0.0.1",port,timeout=10)
        try:
            c.request("POST","/api/desktop/devices",json.dumps(data),{
                "Content-Type":"application/json","Origin":origin or f"http://127.0.0.1:{port}",
                "X-AWQM-Settings":token,
            })
            res=c.getresponse()
            return res.status,json.loads(res.read())
        finally:
            c.close()

    def test_review_is_not_registration_and_only_owner_gets_redacted_results(self):
        with patch("awqm.device_web.inspect_unregistered_connection",side_effect=[
                ("identified_mm",PIN),("auth_failed",None)]) as probe:
            self.assertEqual(self.post(self.body,token="wrong")[0],403)
            self.assertEqual(self.post(self.body,origin="https://not-local.example")[0],403)
            self.assertEqual(probe.call_count,0)
            status,body = self.post(self.body)
            self.assertEqual(status,200,body)
            self.assertEqual(body["statuses"],["identified_mm","auth_failed"])
            self.assertEqual(probe.call_count,2)
            self.assertNotIn(PIN,repr(body))
            self.assertNotIn(self.body["password"],repr(body))
            self.assertEqual(self.profiles.list(),[])
            self.assertEqual(self.profiles.default_username(),"")
            self.assertEqual(self.monitor.ownership_state(),"idle")
            self.assertTrue(self.monitor._login_blocked)
            self.assertEqual(self.post(self.body)[0],409)
            self.assertEqual(probe.call_count,2)

    def confirm(self, data, receipt, **kwargs):
        return self.post({**data,"action":"commit_device_registration","receipt":receipt},**kwargs)

    def pin(self, host, fingerprint=PIN):
        with self.profiles._database() as db:
            db.execute("INSERT OR REPLACE INTO ssh_host_keys(host,port,fingerprint) VALUES (?,22,?)",
                       (host,fingerprint))

    def test_confirm_persists_exact_roster_with_statuses_and_no_collection_yet(self):
        request={**self.body,"raw":"\n".join(f"192.0.2.{i}" for i in range(1,11))}
        def inspect(_profiles,host,*args,**kwargs):
            i=int(host.split(".")[-1])
            if i==9:
                return "auth_failed",None
            self.pin(host)
            return ("verified_mm" if i<=2 else "verified_wlc"),PIN
        with patch("awqm.device_web.inspect_unregistered_connection",side_effect=inspect) as probe:
            status,result=self.post(request)
            self.assertEqual(status,200,result)
            self.assertEqual(probe.call_count,9)
            self.assertEqual(self.profiles.list(),[])
            self.assertEqual(self.confirm(request,result["receipt"],token="wrong")[0],403)
            status,stored=self.confirm(request,result["receipt"])
            self.assertEqual(status,200,stored)
            self.assertEqual(stored["registered"],10)
            actual={p.host:self.profiles.device_batch_reviews()[p.id]["state"] for p in self.profiles.list()}
            self.assertEqual(list(actual.values()),["verified_mm"]*2+["verified_wlc"]*6+
                             ["auth_failed","not_attempted"])
            self.assertTrue(self.monitor._login_blocked)
            self.assertEqual(self.monitor.ownership_state(),"idle")
            self.assertEqual(probe.call_count,9)
            self.assertNotIn(PIN,repr(stored))
            self.assertNotIn(request["password"],repr(stored))
            self.assertNotEqual(self.confirm(request,result["receipt"])[0],200)
            self.assertEqual(len(self.profiles.list()),10)

    def selected_request(self):
        def inspect(_profiles, host, *args, **kwargs):
            self.pin(host)
            return "verified_wlc",PIN
        with patch("awqm.device_web.inspect_unregistered_connection",side_effect=inspect):
            status,review = self.post(self.body)
            self.assertEqual(status,200,review)
            status,saved = self.confirm(self.body,review["receipt"])
            self.assertEqual(status,200,saved)
        self.monitor.registration_gate = SimpleNamespace(
            prepare=lambda *args,**kw: SimpleNamespace(keys=(PIN,)),
            admit=lambda shell,ticket:shell,
            status=lambda *args:{"role":"MD_CONFIRMED","reason":"verified"})
        return {"action":"start_selected","ids":[r["id"] for r in saved["added"]],"revision":saved["revision"]}

    def wait_selected(self):
        deadline = monotonic()+6
        while (self.web.startup.pending() or self.web.batch is not None) and monotonic()<deadline:
            sleep(.01)
        status,body = self.post({"action":"startup_status"})
        self.assertEqual(status,200)
        self.assertNotIn(PIN,repr(body))
        self.assertNotIn(self.body["password"],repr(body))
        return body["startup"]

    def test_selected_fresh_login_waits_for_first_observation_and_leaves_peer_unstarted(self):
        from tools.fixtures.fixture_session import FixtureSession
        request = self.selected_request()
        first,second = request["ids"]
        request["ids"] = [second]
        self.profiles.forget_session()
        entered,release = Event(),Event()
        poll = self.monitor._poll
        def held_poll(*args,**kw):
            entered.set()
            release.wait(5)
            return poll(*args,**kw)
        shell = FixtureSession(2)
        shell.host_key_fingerprint = PIN
        with (patch.object(self.monitor,"_factory",return_value=shell) as connect,
              patch.object(self.monitor,"_poll",side_effect=held_poll)):
            self.assertEqual(self.post(request,token="wrong")[0],403)
            self.assertEqual(self.post(request)[0],400)
            connect.assert_not_called()
            status,reply = self.post({**request,"password":self.body["password"]})
            self.assertEqual(status,200,reply)
            self.assertEqual(reply["start_state"],"starting")
            self.assertNotIn(self.body["password"],repr(reply))
            try:
                self.assertTrue(entered.wait(4),self.web.startup.status())
                self.assertNotEqual(self.post(request)[0],200)
                progress = self.post({"action":"startup_status"})[1]["startup"]
                self.assertEqual(progress["first_results"],0)
                self.assertNotEqual(progress["phase"],"complete")
                self.assertEqual([r["id"] for r in progress["targets"]],[second])
            finally:
                release.set()
            progress = self.wait_selected()
            self.assertEqual(progress["phase"],"complete",progress)
            self.assertEqual(progress["first_results"],1)
            self.assertEqual(connect.call_count,1)
            self.assertEqual(connect.call_args.args[0].id,second)
            self.assertEqual(connect.call_args.args[0].fingerprint,PIN)
            self.assertEqual(Profiles(self.profiles.root).shared_credentials()[1],"")
            self.assertEqual(self.profiles.device_batch_reviews(),{first:{"state":"verified_wlc"}})
            self.assertNotEqual(self.post(request)[0],200)
            self.assertEqual(self.post({"action":"stop","id":second})[0],200)

    def test_selected_new_aaa_refusal_stops_before_second_login(self):
        from paramiko import AuthenticationException
        request = self.selected_request()
        first,second = request["ids"]
        with patch.object(self.monitor,"_factory",side_effect=AuthenticationException("denied")) as connect:
            self.assertEqual(self.post(request)[0],200)
            progress = self.wait_selected()
            self.assertEqual(progress["phase"],"blocked",progress)
            self.assertEqual(progress["first_results"],0)
            self.assertEqual(connect.call_count,1)
            self.assertTrue(self.monitor.login_blocked)
            self.assertEqual(self.profiles.device_batch_reviews(),
                             {first:{"state":"auth_failed"},second:{"state":"verified_wlc"}})
            self.assertEqual(self.post({**request,"revision":self.web.observation_scope_revision,
                                        "ids":[second]})[0],400)
            self.assertTrue(self.monitor.login_blocked)

    def test_only_explicit_recheck_of_a_pending_device_can_retry_a_common_account_hold(self):
        from concurrent.futures import Future
        from awqm.device_monitor import _initial
        def denied(_profiles,host,*args,**kwargs):
            self.pin(host)
            if host.endswith(".2"):
                return "auth_failed",None
            return "verified_wlc",PIN
        with patch("awqm.device_web.inspect_unregistered_connection",side_effect=denied):
            _,review = self.post(self.body)
            status,saved = self.confirm(self.body,review["receipt"])
            self.assertEqual(status,200,saved)
        first,second = self.profiles.list()
        self.assertTrue(self.monitor.login_blocked)
        request = {"action":"verify_device_batch","ids":[second.id],"revision":saved["revision"]}
        self.profiles.forget_session()
        with (patch.object(self.monitor,"inspect_registration") as inspect,
              patch.object(self.monitor,"start") as start):
            self.assertNotEqual(self.post(request)[0],200)
            request["password"] = self.body["password"]
            self.assertNotEqual(self.post({**request,"ids":[first.id]})[0],200)
            self.assertTrue(self.monitor.login_blocked)
            self.assertNotEqual(self.post({**request,"action":"verify_start_device_batch"})[0],200)
            self.assertTrue(self.monitor.login_blocked)
            inspect.assert_not_called()
            self.assertEqual(self.profiles.shared_credentials()[1],"")
            with self.monitor._lock:
                self.monitor._states[second.id] = {**_initial(second),"profile":second,
                    "registration_authenticated":True,"registration_fingerprint":PIN,
                    "role_check":{"reason":"verified","observed":"wlc"}}
            done = Future()
            done.set_result("success")
            inspect.return_value = done
            self.assertEqual(self.post(request)[0],200)
            deadline=monotonic()+3
            while self.web.batch is not None and monotonic()<deadline:
                sleep(.01)
            self.assertIsNone(self.web.batch)
            inspect.assert_called_once_with(second,self.body["password"])
            start.assert_not_called()
            self.assertFalse(self.monitor.login_blocked)
            self.assertEqual(self.profiles.device_batch_reviews(),
                             {first.id:{"state":"verified_wlc"},second.id:{"state":"verified_wlc"}})

    def test_selected_rechecks_current_trust_role_and_owner_before_collection(self):
        from tools.fixtures.fixture_session import FixtureSession
        request = self.selected_request()
        first,second = request["ids"]
        self.pin("192.0.2.1","SHA256:"+"B"*43)
        shell = FixtureSession(2)
        shell.host_key_fingerprint = PIN
        self.monitor.registration_gate.status = lambda *args:{"role":"MM_EXCLUDED","reason":"verified"}
        with (patch.object(self.monitor,"_factory",return_value=shell) as connect,
              patch.object(self.monitor,"_poll") as poll):
            self.assertEqual(self.post(request)[0],400)
            self.assertEqual(self.profiles.device_batch_reviews()[first]["state"],"trust_required")
            connect.assert_not_called()
            request["ids"] = [second]
            self.assertEqual(self.post(request)[0],200)
            progress = self.wait_selected()
            self.assertEqual(progress["phase"],"blocked",progress)
            self.assertEqual(progress["first_results"],0)
            self.assertEqual(connect.call_count,1)
            poll.assert_not_called()
            self.assertEqual(self.profiles.device_batch_reviews()[second]["state"],"role_blocked")

    def test_stop_during_selected_preflight_wins_before_any_new_login(self):
        request = self.selected_request()
        entered,release = Event(),Event()
        def held():
            entered.set()
            release.wait(4)
            return {}
        with (patch.object(self.monitor,"_factory") as connect,
              patch.object(self.web.startup,"_probe",side_effect=held)):
            try:
                self.assertEqual(self.post(request)[0],200)
                self.assertTrue(entered.wait(2))
                self.assertEqual(self.post({"action":"stop","id":request["ids"][0]})[0],200)
            finally:
                release.set()
            self.assertEqual(self.wait_selected()["phase"],"cancelled")
            connect.assert_not_called()

    def test_unpause_and_unchanged_account_leave_verified_device_ready_for_selection(self):
        request = self.selected_request()
        slot = request["ids"][0]
        with patch.object(self.monitor,"_factory") as connect:
            self.assertEqual(self.post({"action":"pause_wlc","id":slot})[0],200)
            self.assertEqual(self.post(request)[0],400)
            self.assertEqual(self.post({"action":"resume_wlc","id":slot})[0],200)
            configure = {"action":"configure","username":"fixture","password":"","remember":False,
                         "hosts":self.body["raw"].splitlines()}
            self.assertEqual(self.post(configure)[0],200)
            snapshot = self.web.dispatch({"action":"read","id":None,"table":"Radio","page":0})
            self.assertTrue(all(row["can_start_selected"] for row in snapshot["slots"]))
            self.assertEqual(self.post({**configure,"password":"updated-fixture"})[0],200)
            self.assertEqual(self.post(request)[0],400)
            self.assertEqual({r["state"] for r in self.profiles.device_batch_reviews().values()},{"not_attempted"})
            connect.assert_not_called()

    def test_selected_owner_rotation_during_login_keeps_review_and_prevents_first_poll(self):
        from tools.fixtures.fixture_session import FixtureSession
        request = self.selected_request()
        entered,release = Event(),Event()
        shell = FixtureSession(1)
        shell.host_key_fingerprint = PIN
        def authenticate(*args,**kwargs):
            entered.set()
            release.wait(4)
            return shell
        with (patch.object(self.monitor,"_factory",side_effect=authenticate) as connect,
              patch.object(self.monitor,"_poll") as poll):
            try:
                self.assertEqual(self.post(request)[0],200)
                self.assertTrue(entered.wait(3))
                self.server.client_owner = "rotated-during-authentication"
            finally:
                release.set()
            progress = self.wait_selected()
            self.assertEqual(progress["phase"],"blocked",progress)
            self.assertEqual(progress["first_results"],0)
            self.assertEqual(connect.call_count,1)
            poll.assert_not_called()
            self.assertEqual(self.profiles.device_batch_reviews(),
                             {slot:{"state":"verified_wlc"} for slot in request["ids"]})
            self.assertFalse(self.web.monitored)

    def test_selected_owner_rotation_during_preparation_denies_login(self):
        request = self.selected_request()
        def rotate():
            self.server.client_owner = "new-owner"
            return {}
        with (patch.object(self.monitor,"_factory") as connect,
              patch.object(self.web.startup,"_probe",side_effect=rotate)):
            self.assertIn(self.post(request)[0],(200,403))
            deadline = monotonic()+3
            while self.web.startup.pending() and monotonic()<deadline:
                sleep(.01)
            self.assertEqual(self.web.startup.status()["startup"]["phase"],"blocked")
            connect.assert_not_called()

    def test_s07_new_refused_device_supports_only_its_verified_exception(self):
        from concurrent.futures import Future
        from awqm.device_monitor import _initial
        from dataclasses import replace
        from time import monotonic,sleep

        def wait_state(slot,status):
            until=monotonic()+3
            while self.web._exception_status.get(slot)!=status and monotonic()<until:
                sleep(.01)
            self.assertEqual(self.web._exception_status.get(slot),status)

        def precheck(_profiles,host,*args,**kwargs):
            self.assertEqual(host,"192.0.2.1")
            self.pin(host)
            return "auth_failed",None

        with patch("awqm.device_web.inspect_unregistered_connection",side_effect=precheck):
            _,result=self.post(self.body)
            self.assertEqual(self.confirm(self.body,result["receipt"])[0],200)
        rejected,untouched=self.profiles.list()
        read={"action":"read","id":None,"table":"Radio","page":0}
        by_id={row["id"]:row for row in self.web.dispatch(read)["slots"]}
        self.assertTrue(by_id[rejected.id]["can_set_exception"])
        self.assertFalse(by_id[untouched.id]["can_set_exception"])
        data={"action":"test_wlc_exception","id":rejected.id,"username":"fixture-alternate",
              "password":"fixture-only","remember":False}

        def outcome(candidate,password,*,isolated_account):
            self.assertTrue(isolated_account)
            self.assertEqual(candidate,replace(rejected,username=data["username"]))
            future=Future()
            if password=="invalid-fixture":
                future.set_result("auth_failed")
            else:
                with self.monitor._lock:
                    self.monitor._states[candidate.id]={**_initial(candidate),"profile":candidate,
                       "status":"장비 연결 확인","registration_authenticated":True,
                       "registration_fingerprint":PIN,
                       "role_check":{"reason":"verified","observed":"unknown" if password=="unknown-role" else "mm"}}
                future.set_result("success")
            return future

        def bound(profile, **options):
            return {**data,"id":profile.id,"host":profile.host,
                    "revision":self.web.observation_scope_revision,**options}

        with (patch.object(self.monitor,"inspect_registration",side_effect=outcome) as probe,
              patch.object(self.monitor,"start") as collect):
            self.assertNotEqual(self.post(data)[0],200)
            self.assertNotEqual(self.post(bound(rejected,revision=-1))[0],200)
            self.assertNotEqual(self.post(bound(untouched))[0],200)
            self.profiles.set_collection_paused(rejected,True)
            self.assertNotEqual(self.post(bound(rejected))[0],200)
            self.profiles.set_collection_paused(rejected,False)
            self.assertEqual(self.post(bound(rejected,password="invalid-fixture"))[0],200)
            wait_state(rejected.id,"auth_failed")
            self.assertEqual(self.profiles.exception_metadata(),{})
            self.assertEqual(self.profiles.device_batch_reviews()[rejected.id]["state"],"auth_failed")
            self.assertEqual(self.post(bound(rejected,password="unknown-role"))[0],200)
            wait_state(rejected.id,"role_held")
            self.assertEqual(self.profiles.exception_metadata(),{})
            self.assertEqual(self.post(bound(rejected))[0],200)
            wait_state(rejected.id,"collect_waiting")
            self.assertEqual(probe.call_count,3)
            collect.assert_not_called()
            self.assertNotIn(rejected.id,self.web.monitored)
            self.assertNotIn(untouched.id,self.web.monitored)
            slots = self.web.dispatch(read)["slots"]
            self.assertTrue(slots[0]["can_start_selected"])
            self.assertFalse(slots[1]["can_start_selected"])
        self.assertEqual(self.profiles.account_override(rejected)[0].username,data["username"])
        self.assertIsNone(self.profiles.account_override(untouched))
        self.assertEqual(self.profiles.device_role(rejected),"mm")
        self.assertEqual(self.profiles.device_batch_reviews(),{untouched.id:{"state":"not_attempted"}})
        self.assertTrue(self.monitor._login_blocked)
        self.profiles.set_collection_paused(untouched,True)
        revert={"action":"revert_wlc_exception","id":rejected.id,"host":rejected.host,
                "revision":self.web.observation_scope_revision}
        self.assertNotEqual(self.post(dict(revert,host=untouched.host))[0],200)
        self.assertIsNotNone(self.profiles.account_override(rejected))
        self.assertEqual(self.post(revert)[0],200)
        self.assertNotEqual(self.post(revert)[0],200)
        self.assertIsNone(self.profiles.account_override(rejected))
        self.assertEqual(self.profiles.paused_hosts(),{untouched.host})
        self.assertTrue(self.monitor._login_blocked)



    def test_verified_exception_cannot_start_during_pause_or_handoff(self):
        self.profiles.configure_shared("fixture","fixture-password",False,["192.0.2.1"])
        profile = self.profiles.list()[0]
        candidate, revision = self.profiles.exception_candidate(profile,"fixture-alt","fixture-only")
        self.profiles.save_verified_exception(profile,candidate,"fixture-only",False,revision)
        request = {"action":"start_selected","ids":[profile.id],"revision":self.web.observation_scope_revision}
        with patch.object(self.monitor,"start") as start:
            self.profiles.set_collection_paused(profile,True)
            self.assertNotEqual(self.post(request)[0],200)
            self.profiles.set_collection_paused(profile,False)
            self.web.handoff_pending=True
            self.assertNotEqual(self.post(request)[0],200)
            self.web.handoff_pending=False
            self.assertNotEqual(self.post({**request,"password":"other-fixture"})[0],200)
            start.assert_not_called()

    def test_without_held_transport_start_registers_only_and_never_reauthenticates(self):
        def inspect(_profiles, host, *args, **kwargs):
            self.pin(host)
            return ("verified_mm" if host.endswith(".1") else "role_unknown"), PIN
        with patch("awqm.device_web.inspect_unregistered_connection", side_effect=inspect):
            status, result = self.post(self.body)
        self.assertEqual(status, 200)
        with patch.object(self.web, "_begin_registration") as legacy:
            status, out = self.confirm({**self.body, "start_confirmed":True}, result["receipt"])
        self.assertEqual(status, 200, out)
        self.assertEqual(out["registered"], 2)
        self.assertEqual(out["scheduled"], 0)
        legacy.assert_not_called()

    def test_s04_ten_added_eight_owned_shells_close_and_aaa_hold_blocks_selected_start(self):
        from time import monotonic
        from unittest.mock import Mock
        from awqm.registration_preview import _AttemptStop

        request = {**self.body, "raw":"\n".join(f"192.0.2.{i}" for i in range(1,11))}
        sessions = {}

        def inspect(_profiles, host, *args, stop, retain, **kwargs):
            i = int(host.split(".")[-1])
            if i == 9:
                return "auth_failed", None
            self.assertLess(i,9)
            self.pin(host)
            shell = sessions[host] = Mock(host_key_fingerprint=PIN,_passive_only=False)
            seen = "verified_mm" if i <= 2 else "verified_wlc"
            self.assertTrue(retain(host,PIN,seen,shell,_AttemptStop(stop,monotonic()+6)))
            return seen,PIN

        with (patch("awqm.device_web.inspect_unregistered_connection",side_effect=inspect) as first,
              patch.object(self.monitor,"_factory") as factory,
              patch.object(self.monitor,"start") as start):
            status, reply = self.post(request)
            self.assertEqual(status,200,reply)
            self.assertEqual(reply["statuses"][-2:],["auth_failed","not_attempted"])
            status, saved = self.confirm({**request,"start_confirmed":True},reply["receipt"])
            self.assertEqual(status,200,saved)
            self.assertEqual((saved["registered"],saved["scheduled"]),(10,0))
            self.assertEqual(len(sessions),8)
            for shell in sessions.values():
                shell.close.assert_called_once_with()
            state = self.web.dispatch({"action":"read","table":"Radio","id":None,"page":0})
            self.assertTrue(state["login_blocked"])
            self.assertFalse(any(row["can_start_selected"] for row in state["slots"]))
            self.assertEqual(self.post({"action":"start_selected","ids":[saved["added"][0]["id"]],
                                       "revision":saved["revision"]})[0],400)
            self.assertTrue(self.monitor.login_blocked)
            self.assertEqual(first.call_count,9)
            factory.assert_not_called()
            start.assert_not_called()
            self.assertEqual(sorted(v["state"] for v in self.profiles.device_batch_reviews().values()),
                             ["auth_failed","not_attempted"]+["verified_mm"]*2+["verified_wlc"]*6)
            self.assertNotEqual(self.confirm({**request,"start_confirmed":True},reply["receipt"])[0],200)
            self.assertNotIn(PIN,repr(saved))

    def test_legacy_request_closes_held_transport_and_never_logs_in(self):
        from time import monotonic
        from unittest.mock import Mock
        from awqm.registration_preview import _AttemptStop

        shell = Mock(host_key_fingerprint=PIN)
        def inspect(_profiles,host,*args,stop,retain,**kwargs):
            if host.endswith(".2"):
                return "auth_failed",None
            self.pin(host)
            self.assertTrue(retain(host,PIN,"verified_wlc",shell,_AttemptStop(stop,monotonic()+5)))
            return "verified_wlc",PIN

        with patch("awqm.device_web.inspect_unregistered_connection",side_effect=inspect), \
                patch.object(self.monitor,"start_reviewed") as adopted, \
                patch.object(self.web,"_begin_registration") as repeated:
            status, review = self.post(self.body)
            self.assertEqual((status,review["retained"]),(200,1))
            status, result = self.confirm(dict(self.body,start_confirmed=True),review["receipt"])
            self.assertEqual((status,result["registered"],result["scheduled"]),(200,2,0))
            self.assertEqual(sorted(row["state"] for row in self.profiles.device_batch_reviews().values()),
                             ["auth_failed","verified_wlc"])
            adopted.assert_not_called()
            repeated.assert_not_called()
            shell.close.assert_called_once_with()
            self.assertTrue(self.monitor._login_blocked)
            self.assertEqual(self.monitor.ownership_state(),"idle")

    def test_optional_start_registers_but_does_not_open_a_session_after_aaa_refusal(self):
        def inspect(_profiles, host, *args, **kwargs):
            if host.endswith(".2"):
                return "auth_failed", None
            self.pin(host)
            return "verified_wlc", PIN
        with patch("awqm.device_web.inspect_unregistered_connection", side_effect=inspect):
            _, result = self.post(self.body)
        with patch.object(self.web, "_begin_registration") as api:
            status, out = self.confirm({**self.body, "start_confirmed":True}, result["receipt"])
        self.assertEqual(status, 200, out)
        self.assertEqual(out["registered"], 2)
        self.assertEqual(out["scheduled"], 0)
        self.assertTrue(self.monitor._login_blocked)
        api.assert_not_called()

    def test_nonreset_login_verification_refuses_hold_without_advancing_generation(self):
        self.monitor._login_blocked = True
        generation = self.monitor._login_generation
        self.assertFalse(self.monitor.begin_reviewed_login_verification())
        self.assertTrue(self.monitor._login_blocked)
        self.assertEqual(self.monitor._login_generation, generation)
        self.monitor._login_blocked = False
        self.monitor._login_busy = True
        self.assertFalse(self.monitor.begin_reviewed_login_verification())
        self.monitor._login_busy = False
        self.assertTrue(self.monitor.begin_reviewed_login_verification())
        self.assertEqual(self.monitor._login_generation, generation)

    def test_s06_manual_type_is_only_an_intent_for_exact_trusted_unknown(self):
        def review(_profiles,host,*args,**kwargs):
            self.pin(host)
            return ("role_unknown" if host.endswith(".1") else "verified_wlc"),PIN
        with patch("awqm.device_web.inspect_unregistered_connection",side_effect=review):
            _, result=self.post(self.body)
            self.assertEqual(self.confirm(self.body,result["receipt"])[0],200)
        unknown, verified=self.profiles.list()
        def choose(profile,**changes):
            return self.post(dict(action="choose_device_batch_role",id=profile.id,host=profile.host,
                role="mm",revision=self.web.observation_scope_revision,**changes))
        initial=self.web.observation_scope_revision
        with patch.object(self.monitor,"start") as start, patch.object(self.monitor,"inspect_registration") as probe:
            self.assertNotEqual(choose(verified)[0],200)
            self.assertEqual(choose(unknown),(200,{"ok":True,"state":"role_unknown"}))
            self.assertEqual(self.web.observation_scope_revision,initial+1)
            reopened=Profiles(self.profiles.root)
            self.assertEqual(reopened.device_batch_reviews()[unknown.id],
                             {"state":"role_unknown","can_choose_role":True,"requested_role":"mm"})
            self.assertEqual(reopened.device_role(unknown),"wlc") # no authoritative promotion
            public=self.web.dispatch({"action":"read","id":None,"table":"Radio","page":0})
            selected=next(row for row in public["slots"] if row["id"]==unknown.id)
            self.assertIsNone(selected["device_role"])
            self.assertFalse(selected["can_start"])
            self.assertNotIn(PIN,repr(selected))
            other=dict(action="choose_device_batch_role",id=unknown.id,host=verified.host,role="wlc",revision=initial+1)
            self.assertNotEqual(self.post(other)[0],200)
            self.pin(unknown.host,"SHA256:"+"B"*43)
            self.assertEqual(reopened.device_batch_reviews()[unknown.id],{"state":"role_unknown"})
            self.assertNotEqual(choose(unknown)[0],200)
            start.assert_not_called()
            probe.assert_not_called()

    def test_s06_matching_role_confirms_without_starting_a_manually_selected_device(self):
        from awqm.device_monitor import _initial
        from concurrent.futures import Future
        from time import monotonic,sleep

        def review(_profiles,host,*args,**kwargs):
            self.pin(host)
            return "role_unknown", PIN
        with patch("awqm.device_web.inspect_unregistered_connection",side_effect=review):
            _, result=self.post(self.body)
            self.assertEqual(self.confirm(self.body,result["receipt"])[0],200)
        first,second=self.profiles.list()
        def request(action,profile,**extra):
            return self.post(dict(action=action,id=profile.id,host=profile.host,
                                  revision=self.web.observation_scope_revision,**extra))
        for target in (first,second):
            self.assertEqual(request("choose_device_batch_role",target,role="mm")[0],200)
        def inspect(profile,password):
            self.assertEqual(password,self.body["password"])
            observed="wlc" if profile==first else "mm"
            self.monitor._states[profile.id]={**_initial(profile),"profile":profile,"registration_authenticated":True,
                "registration_fingerprint":PIN,"role_check":{"reason":"verified","observed":observed}}
            done=Future();done.set_result("success")
            return done
        def wait():
            until=monotonic()+3
            while self.web.batch is not None and monotonic()<until:sleep(.01)
            self.assertIsNone(self.web.batch)
        future=Future()
        future.set_result("success")
        with (patch.object(self.monitor,"inspect_registration",side_effect=inspect) as probe,
              patch.object(self.monitor,"start",return_value=future) as start):
            self.assertEqual(request("recheck_device_batch_role",first)[0],200)
            wait()
            start.assert_not_called()
            self.assertEqual(self.profiles.device_batch_reviews()[first.id],{"state":"role_conflict"})
            self.assertEqual(request("recheck_device_batch_role",second)[0],200)
            wait()
            self.assertEqual(probe.call_count,2)
            start.assert_not_called()
        self.assertEqual(self.profiles.device_batch_reviews()[second.id],{"state":"verified_mm"})

    def test_confirm_changed_pin_rolls_back_everything_and_spends_receipt(self):
        def inspect(_profiles,host,*args,**kwargs):
            self.pin(host)
            return "role_unknown",PIN
        with patch("awqm.device_web.inspect_unregistered_connection",side_effect=inspect):
            _,result=self.post(self.body)
        self.pin("192.0.2.2","SHA256:"+"B"*43)
        self.assertNotEqual(self.confirm(self.body,result["receipt"])[0],200)
        self.assertEqual(self.profiles.list(),[])
        self.assertEqual(self.profiles.default_username(),"")
        self.pin("192.0.2.2")
        self.assertNotEqual(self.confirm(self.body,result["receipt"])[0],200)
        self.assertEqual(self.profiles.list(),[])

    def test_changed_order_and_owner_cannot_use_approval(self):
        def inspect(_profiles,host,*args,**kwargs):
            self.pin(host)
            return "identified_wlc",PIN
        with patch("awqm.device_web.inspect_unregistered_connection",side_effect=inspect):
            _,first=self.post(self.body)
            changed={**self.body,"raw":"192.0.2.2\n192.0.2.1"}
            self.assertEqual(self.confirm(changed,first["receipt"])[0],400)
            self.assertEqual(self.confirm(self.body,first["receipt"])[0],400)
            _,second=self.post(self.body)
        self.server.client_owner="replacement"
        self.assertEqual(self.confirm(self.body,second["receipt"])[0],400)
        self.assertEqual(self.profiles.list(),[])
        self.assertEqual(self.profiles.default_username(),"")

    def test_confirm_existing_roster_adds_only_new_and_preserves_account_revision(self):
        existing="192.0.2.50"
        self.profiles.configure_shared("fixture","fixture-password",False,[existing])
        [original]=self.profiles.list()
        username,password,remember=self.profiles.shared_credentials()
        snapshot=self.profiles.registration_preview_input("192.0.2.1")
        request={k:v for k,v in self.body.items() if k not in ("username","password","remember")}
        request["raw"]=f"{existing}\n192.0.2.1"
        def inspect(_profiles,host,*args,**kwargs):
            self.assertEqual(host,"192.0.2.1")
            self.pin(host)
            return "identified_wlc",PIN
        with patch("awqm.device_web.inspect_unregistered_connection",side_effect=inspect):
            _,result=self.post(request)
        status,stored=self.confirm(request,result["receipt"])
        self.assertEqual(status,200,stored)
        updated,new=self.profiles.list()
        self.assertEqual(updated,original)
        self.assertEqual(self.profiles.device_batch_reviews(),{new.id:{"state":"identified_wlc"}})
        self.assertEqual(self.profiles.shared_credentials(),(username,password,remember))
        self.assertEqual(self.profiles.registration_preview_input("192.0.2.2").account_revision,
                         snapshot.account_revision)

    def test_s08_other_writer_changing_roster_rejects_stale_review(self):
        existing = [f"192.0.2.{n}" for n in range(50,54)]
        self.profiles.configure_shared("fixture","fixture-password",False,existing)
        request = {k:v for k,v in self.body.items() if k not in ("username","password","remember")}
        request["raw"] = "192.0.2.60"

        def inspect(_profiles,host,*args,**kwargs):
            self.pin(host)
            return "identified_wlc",PIN

        with patch("awqm.device_web.inspect_unregistered_connection",side_effect=inspect) as probe, \
             patch.object(self.monitor,"stop",wraps=self.monitor.stop) as stop:
            code, review = self.post(request)
            self.assertEqual(code,200,review)
            # Separate settings writer does not share the in-memory Web revision.
            self.assertEqual(Profiles(self.profiles.root).append_shared_devices(["192.0.2.61"]),1)
            self.assertEqual(request["revision"],self.web.observation_scope_revision)
            self.assertEqual(self.confirm(request,review["receipt"])[0],400)
            self.assertEqual([p.host for p in self.profiles.list()],existing+["192.0.2.61"])
            self.assertEqual(probe.call_count,1)
            stop.assert_not_called()

    def test_s08_committed_response_lost_does_not_duplicate_or_start_again(self):
        with patch("awqm.device_web.inspect_unregistered_connection",return_value=("auth_failed",None)):
            code, review = self.post(self.body)
        self.assertEqual(code,200,review)
        with patch.object(self.monitor,"start") as start:
            code, _ = self.confirm(self.body,review["receipt"])
            self.assertEqual(code,200)
            saved = self.profiles.list()
            self.assertNotEqual(self.confirm(self.body,review["receipt"])[0],200)
            self.assertEqual(self.profiles.list(),saved)
            self.assertEqual(len(saved),2)
            start.assert_not_called()

    def test_s08_simultaneous_tab_confirm_consumes_receipt_once(self):
        existing = [f"192.0.2.{n}" for n in range(50,54)]
        self.profiles.configure_shared("fixture","fixture-password",False,existing)
        request = {k:v for k,v in self.body.items() if k not in ("username","password","remember")}
        request["raw"] = "192.0.2.60"
        self._assert_single_registration(request, existing)

    def test_simultaneous_first_registration_consumes_receipt_once(self):
        self._assert_single_registration(self.body, [])

    def _assert_single_registration(self, request, existing):
        added = request["raw"].splitlines()
        with patch("awqm.device_web.inspect_unregistered_connection",return_value=("unreachable",None)) as inspect, \
             patch.object(self.monitor,"stop",wraps=self.monitor.stop) as stop, \
             patch.object(self.monitor,"start") as start:
            code, review = self.post(request)
            self.assertEqual(code,200,review)
            tabs = Barrier(2,timeout=3)

            def save():
                tabs.wait()
                return self.confirm(request,review["receipt"])[0]

            saves = [self.ports.submit(save) for _ in range(2)]
            statuses = [save.result(8) for save in saves]
            self.assertEqual(statuses.count(200),1,statuses)
            self.assertTrue(all(status in (200,400,409) for status in statuses),statuses)
            self.assertEqual([p.host for p in self.profiles.list()],existing+added)
            self.assertEqual(inspect.call_count,len(added))
            stop.assert_not_called()
            start.assert_not_called()

    def test_s08_staging_failure_rolls_back_roster_and_spends_receipt(self):
        existing = ["192.0.2.50", "192.0.2.51", "192.0.2.52", "192.0.2.53"]
        self.profiles.configure_shared("fixture","fixture-password",False,existing)
        request = {k:v for k,v in self.body.items() if k not in ("username","password","remember")}
        with patch("awqm.device_web.inspect_unregistered_connection",return_value=("unreachable",None)):
            code, review = self.post(request)
        self.assertEqual(code,200,review)
        saved = self.profiles.list()
        before_revision = self.web.observation_scope_revision
        stage = self.profiles._stage_batch_rows

        def fail(db, additions):
            stage(db, additions)
            raise ValueError("synthetic save failure")

        with patch.object(self.profiles,"_stage_batch_rows",side_effect=fail):
            self.assertEqual(self.confirm(request,review["receipt"])[0],400)
        self.assertEqual(self.web.observation_scope_revision,before_revision)
        self.assertEqual(self.profiles.list(),saved)
        self.assertEqual(self.profiles.device_batch_reviews(),{})
        self.assertEqual(self.confirm(request,review["receipt"])[0],400)

    def test_exit_during_registration_does_not_connect_to_next_address(self):
        from awqm.desktop_app import Dashboard
        dashboard = Dashboard()
        dashboard.devices = self.web
        self.server.lifecycle = dashboard.lifecycle
        entered, release = Event(), Event()

        def inspect(*args, stop, **kwargs):
            entered.set()
            self.assertTrue(release.wait(5))
            self.assertTrue(stop.is_set())
            return "not_attempted", None

        with patch("awqm.device_web.inspect_unregistered_connection", side_effect=inspect) as probe:
            pending = self.ports.submit(self.post, self.body)
            try:
                self.assertTrue(entered.wait(3))
                dashboard.request_shutdown()
                self.web.cancel_for_shutdown()
                self.assertEqual(self.post(self.body)[0], 503)
                self.assertNotEqual(self.monitor.ownership_state(), "idle")
            finally:
                release.set()
            status, reply = pending.result(5)
            self.assertIn(status, (403, 409, 503))
            self.assertNotIn("receipt", reply)
            self.assertEqual(probe.call_count, 1)
            self.assertEqual(self.profiles.list(), [])
            self.assertEqual(self.monitor.ownership_state(), "idle")

    def test_only_one_review_and_cancellation_holds_owner_until_close(self):
        entered, release = Event(), Event()
        def inspect(*args,stop,**kwargs):
            entered.set()
            if not release.wait(5):
                raise AssertionError("fixture transport did not release")
            self.assertTrue(stop.is_set())
            return "not_attempted",None
        try:
            with patch("awqm.device_web.inspect_unregistered_connection",side_effect=inspect) as probe:
                pending = self.ports.submit(self.post,self.body)
                self.assertTrue(entered.wait(3))
                self.assertEqual(self.post(self.body)[0],409)
                self.assertEqual(self.post({"action":"cancel_device_registration_review"}),(200,{"ok":True}))
                self.assertEqual(self.post(self.body)[0],409)
                self.assertNotEqual(self.monitor.ownership_state(),"idle")
                self.assertEqual(probe.call_count,1)
                release.set()
                status,reply=pending.result(5)
                self.assertEqual(status,409)
                self.assertNotIn("receipt",reply)
                self.assertEqual(self.monitor.ownership_state(),"idle")
        finally:
            release.set()

    def test_owner_rotation_during_review_invalidates_results(self):
        with patch("awqm.device_web.inspect_unregistered_connection",side_effect=lambda *a,**k: (
                setattr(self.server,"client_owner","changed") or ("identified_mm",PIN))):
            status,data=self.post(self.body)
            self.assertEqual(status,403)
            self.assertNotIn("receipt",data)
            self.assertEqual(self.profiles.list(),[])

    def test_ten_address_preview_distinguishes_classified_unknown_and_login_failure(self):
        preview = {**self.body,"raw":"\n".join(f"192.0.2.{i}" for i in range(1,11))}
        responses = [(state,PIN) for state in (
            "identified_mm","verified_mm","identified_wlc","identified_wlc","identified_wlc",
            "identified_wlc","identified_wlc","verified_wlc","role_unknown")]
        responses.append(("auth_failed",None))
        with patch("awqm.device_web.inspect_unregistered_connection",side_effect=responses) as probe:
            status,data=self.post(preview)
            self.assertEqual(status,200,data)
            self.assertEqual(data["statuses"].count("role_unknown"),1)
            self.assertEqual(data["statuses"][-1],"auth_failed")
            self.assertEqual(probe.call_count,10)
            self.assertEqual(self.profiles.list(),[])  # This is not S04 registration or collection.

    def test_retired_service_action_cannot_take_over_inflight_connection(self):
        entered,release = Event(),Event()
        def inspect(*args,stop,**kwargs):
            entered.set()
            if not release.wait(5):
                raise AssertionError("fixture transport did not release")
            self.assertTrue(stop.is_set())
            return "not_attempted",None
        try:
            with patch("awqm.device_web.inspect_unregistered_connection",side_effect=inspect):
                pending=self.ports.submit(self.post,self.body)
                self.assertTrue(entered.wait(3))
                status,result=self.post({"action":"prepare_handoff"})
                self.assertEqual(status,400,result)
                self.assertNotEqual(self.monitor.ownership_state(),"idle")
                self.assertEqual(self.post({"action":"cancel_device_registration_review"}),(200,{"ok":True}))
                release.set()
                status,result=pending.result(5)
                self.assertEqual(status,409,result)
                self.assertNotIn("receipt",result)
                self.assertEqual(self.monitor.ownership_state(),"idle")
        finally:
            release.set()

    def test_http_to_actual_pinned_ssh_keeps_profile_and_account_uncommitted(self):
        from functools import partial
        import paramiko
        from awqm.registration_preview import inspect_unregistered_connection
        from tools.ssh_validation import PASSWORD, USER, server

        key = paramiko.RSAKey.generate(2048)
        with server(key, commands=(("no paging",""),("show version",
                "ArubaOS (MODEL: ArubaMM-VA), Version 8.10.0.24"))) as (port, peer, _):
            with patch("awqm.device_web.inspect_unregistered_connection",
                       side_effect=partial(inspect_unregistered_connection,_port=port)):
                status,result = self.post({**self.body, "raw":"127.0.0.1",
                                           "username":USER,"password":PASSWORD})
        self.assertEqual(status,200,result)
        self.assertEqual(result["statuses"],["identified_mm"])
        self.assertNotIn(key.fingerprint,repr(result))
        self.assertEqual(peer.commands,["no paging","show version"])
        self.assertEqual(self.profiles.list(),[])
        self.assertEqual(self.profiles.default_username(),"")

    def test_http_retains_only_owned_verified_transport_until_store_only_confirm(self):
        from time import monotonic
        from unittest.mock import Mock
        from awqm.registration_preview import _AttemptStop

        session = Mock(host_key_fingerprint=PIN)
        def inspect(_profiles,host,*args,stop,retain,**kwargs):
            if host.endswith(".2"):
                return "auth_failed",None
            self.pin(host)
            signal = _AttemptStop(stop, monotonic()+6)
            self.assertTrue(retain(host,PIN,"verified_wlc",session,signal))
            return "verified_wlc",PIN

        with patch("awqm.device_web.inspect_unregistered_connection",side_effect=inspect) as probe:
            status, result = self.post(self.body)
            self.assertEqual(status,200,result)
            self.assertEqual(result["statuses"],["verified_wlc","auth_failed"])
            self.assertNotIn(PIN,repr(result))
            self.assertEqual(self.profiles.list(),[])
            self.assertNotEqual(self.monitor.ownership_state(),"idle")
            session.close.assert_not_called()
            self.assertEqual(self.confirm(self.body,result["receipt"],token="wrong")[0],403)
            session.close.assert_not_called()
            status, saved = self.confirm(self.body,result["receipt"])
            self.assertEqual(status,200,saved)
            self.assertEqual(saved["registered"],2)
            self.assertEqual(self.monitor.ownership_state(),"idle")
            self.assertTrue(self.monitor._login_blocked)
            self.assertEqual(probe.call_count,2)
            session.close.assert_called_once_with()
