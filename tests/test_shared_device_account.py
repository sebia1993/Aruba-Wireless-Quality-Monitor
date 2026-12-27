"""Common WLC login, migration and sequential admission without network access."""
from contextlib import closing
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic, sleep
import unittest
from unittest.mock import patch

import paramiko

from awqm.device_monitor import DeviceMonitor
from awqm.device_profiles import DeviceProfile, DeviceShellUnavailable, HostKeyMismatch, Profiles
from awqm.device_web import DeviceWeb
from tools.fixtures.fixture_session import FixtureSession


READ = {"action":"read", "id":"WLC-1", "table":"AP", "page":0}
HOSTS = [f"192.0.2.{i}" for i in range(1, 5)]


def until(check, *, timeout=5):
    deadline = monotonic() + timeout
    while not check():
        if monotonic() >= deadline:
            raise AssertionError("Local monitor did not finish")
        sleep(.01)


class SharedAccountTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())) / "desktop"
        self.store = Profiles(self.root)

    def test_legacy_credentials_stay_unused_and_trust_follows_the_same_host(self):
        self.assertEqual(self.store.shared_credentials(), ("", "", False))
        self.assertFalse(self.root.exists())
        pin = "SHA256:" + "A" * 43
        known = str(self.root / "known_hosts")
        self.store.save(DeviceProfile("WLC-2", HOSTS[1], "legacy", pin, known), "old-test", False)
        self.store.save(DeviceProfile("WLC-1", HOSTS[0], "other"), "another-test", False)
        with self.store._database() as db:
            db.execute("UPDATE profiles SET credential=x'CAFE'")
            db.execute("INSERT INTO ssh_host_keys VALUES(?,22,?)", (HOSTS[1],pin))
        self.assertEqual(self.store.shared_credentials(), ("legacy", "", False))
        with self.assertRaises(ValueError):
            self.store.configure_shared("legacy", "", False, HOSTS[:2])
        self.store.configure_shared("common", "new-test", False, [HOSTS[2], HOSTS[1], HOSTS[0]])
        self.assertEqual([p.id for p in self.store.list()], ["WLC-1","WLC-2","WLC-3"])
        self.assertEqual(self.store.list()[1], DeviceProfile("WLC-2", HOSTS[1], "common", pin, known))
        web = DeviceWeb(Profiles(self.root))
        try:
            public = web.dispatch(READ)["slots"][1]["profile"]
            self.assertEqual(public, {"id":"WLC-2", "host":HOSTS[1], "username":"common"})
        finally:
            web.close()
        self.assertEqual(self.store.shared_credentials(), ("common","new-test",False))
        self.assertEqual(Profiles(self.root).shared_credentials(), ("common","",False))
        with self.store._database() as db:
            self.assertEqual(db.execute("SELECT count(credential) FROM profiles").fetchone(), (0,))
            self.assertEqual(db.execute("SELECT fingerprint FROM ssh_host_keys WHERE host=?", (HOSTS[1],)).fetchone(), (pin,))
        self.store.forget_session()
        self.assertEqual(self.store.shared_credentials(), ("common","",False))

    def test_stale_configuration_cannot_replace_an_added_device_or_new_account(self):
        web = DeviceWeb(self.store)
        self.addCleanup(web.close)
        config = {"action":"configure", "hosts":HOSTS[:1], "username":"common",
                  "password":"original-fixture", "remember":False}
        web.dispatch(config)
        stale = {**config,"revision":web.dispatch(READ)["observation_scope_revision"]}
        web.dispatch({"action":"append_devices","hosts":HOSTS[1:2],"revision":stale["revision"]})
        with self.assertRaises(ValueError):
            web.dispatch(stale)
        self.assertEqual([p.host for p in self.store.list()],HOSTS[:2])
        newer = {**config,"hosts":HOSTS[:2],"revision":web.observation_scope_revision}
        web.dispatch({**newer,"username":"new-user","password":"updated-fixture"})
        with patch.object(self.store,"configure_shared",wraps=self.store.configure_shared) as save:
            for request in (newer,{**newer,"action":"configure_start"},
                            {**newer,"revision":True},{**newer,"revision":None}):
                with self.assertRaises(ValueError):
                    web.dispatch(request)
            save.assert_not_called()
        self.assertEqual([p.host for p in self.store.list()],HOSTS[:2])
        self.assertEqual(self.store.shared_credentials(),("new-user","updated-fixture",False))
        self.assertIsNone(web.batch)

    def test_refresh_only_never_restarts_or_clears_login_protection(self):
        web = DeviceWeb(self.store, DeviceMonitor(lambda *a,**kw: FixtureSession(1)))
        self.addCleanup(web.close)
        web.dispatch({"action":"configure","hosts":HOSTS[:1],"username":"common",
                      "password":"fixture-only","remember":False})
        retry = {"action":"retry_collection","id":"WLC-1"}
        refresh = {**retry,"running_only":True,"header_revision":web.observation_scope_revision}
        monitor = web.monitor
        monitor._login_blocked = True
        with (patch.object(web,"_begin_sequence") as start,
              patch.object(monitor,"request_poll",return_value="requested") as poll):
            with self.assertRaises(ValueError):
                web.dispatch(refresh)
            with patch.object(monitor,"state",return_value={"running":True}):
                for invalid in ({**retry,"running_only":True}, {**retry,"header_revision":1},
                                {**refresh,"header_revision":False}, {**refresh,"running_only":1},
                                {**refresh,"running_only":False},{**refresh,"header_revision":-1}):
                    with self.assertRaises(ValueError):
                        web.dispatch(invalid)
                self.store.set_collection_paused(self.store.list()[0],True)
                with self.assertRaises(ValueError):
                    web.dispatch(refresh)
                self.store.set_collection_paused(self.store.list()[0],False)
                poll.assert_not_called()
                self.assertEqual(web.dispatch(refresh),{"ok":True,"status":"requested"})
                poll.assert_called_once_with("WLC-1")
                poll.return_value = None  # The worker stopped after the state read.
                with self.assertRaises(ValueError):
                    web.dispatch(refresh)
            start.assert_not_called()
            self.assertTrue(monitor.login_blocked)
            self.assertEqual(web.dispatch(retry)["status"],"requested")
            start.assert_called_once_with("start_one","WLC-1")

    def test_confirmed_remove_is_bound_to_roster_and_host(self):
        config = {"action":"configure", "hosts":HOSTS[:3], "username":"common",
                  "password":"fixture", "remember":False}
        web = DeviceWeb(self.store)
        self.addCleanup(web.close)
        web.dispatch(config)
        first = web.dispatch(READ)["observation_scope_revision"]
        saved = self.store.list()
        target = saved[1]
        request = {"action":"remove", "id":target.id, "host":target.host, "revision":first}
        web.dispatch({**config, "hosts":[saved[0].host, "192.0.2.18", saved[2].host]})
        before = self.store.list()
        current = web.dispatch(READ)["observation_scope_revision"]
        with patch.object(web.monitor,"forget",wraps=web.monitor.forget) as forget:
            for invalid in (request, {**request,"revision":current}):
                with self.assertRaises(ValueError):
                    web.dispatch(invalid)
                self.assertEqual(self.store.list(),before)
            forget.assert_not_called()
            live = next(row for row in before if row.id==target.id)
            self.assertTrue(web.dispatch({**request,"host":live.host,"revision":current})["ok"])
            forget.assert_called_once_with(target.id)
        self.assertEqual(self.store.list(),[row for row in before if row.id!=target.id])

    def test_invalid_full_list_never_partially_changes_account_or_hosts(self):
        self.store.configure_shared("common", "first-test", False, HOSTS[:2])
        for hosts in ([HOSTS[3]] * 2, ["2001:db8:0::1","2001:db8::1"], [HOSTS[3], "not-an-ip"], HOSTS * 2,
                      [HOSTS[0], {"host":HOSTS[2], "fingerprint":"SHA256:" + "A" * 43}],
                      [HOSTS[0], {"host":HOSTS[2], "known_hosts":str(self.root / "other-hosts")}],
                      [{"host":HOSTS[0]}]):
            with self.subTest(hosts=hosts), self.assertRaises(ValueError):
                self.store.configure_shared("other","second-test",False,hosts)
            self.assertEqual([p.host for p in self.store.list()], HOSTS[:2])
            self.assertEqual(self.store.shared_credentials(), ("common","first-test",False))
        with self.assertRaises(ValueError):
            self.store.configure_shared("different","",False,HOSTS)
        self.assertFalse(self.store.configure_shared("common","",False,HOSTS))
        Profiles(self.root).configure_shared("another", "third-test", False, HOSTS)
        self.assertEqual(self.store.shared_credentials(), ("another", "", False))

    @unittest.skipUnless(sys.platform == "win32", "native current-user DPAPI")
    def test_single_encrypted_credential_and_opt_out(self):
        self.store.configure_shared("common", "synthetic-common-password", True, HOSTS)
        reopened = Profiles(self.root)
        self.assertEqual(reopened.shared_credentials(), ("common","synthetic-common-password",True))
        with closing(sqlite3.connect(self.root / "devices.sqlite3")) as db:
            self.assertEqual(db.execute("SELECT count(credential) FROM profiles").fetchone(), (0,))
            self.assertEqual(db.execute("SELECT count(credential) FROM shared_account").fetchone(), (1,))
        self.assertNotIn(b"synthetic-common-password", (self.root / "devices.sqlite3").read_bytes())
        reopened.configure_shared("common","",False,HOSTS)
        self.assertEqual(self.store.shared_credentials(), ("common","",False))
        self.assertEqual(reopened.shared_credentials(), ("common","synthetic-common-password",False))

    def test_legacy_configure_start_saves_only_then_explicit_start_is_idempotent(self):
        hosts = [f"192.0.2.{n}" for n in range(1, 7)]
        calls = []
        def connect(profile, password, *, stopped):
            calls.append(profile.host)
            return FixtureSession(int(profile.id[4:]))

        monitor = DeviceMonitor(connect)
        web = DeviceWeb(self.store, monitor)
        try:
            web.dispatch({"action":"configure_start", "hosts":hosts, "username":"common",
                          "password":"example-test", "remember":False})
            self.assertIsNone(web.batch)
            self.assertFalse(calls)
            web.dispatch({"action":"start_all"})
            until(lambda: not web.dispatch(READ)["testing"] and
                  all(monitor.state(p.id)["observed_at"] for p in self.store.list()))
            self.assertEqual(calls[0], hosts[0])
            self.assertCountEqual(calls, hosts)
            web.dispatch({"action":"start_all"})
            self.assertCountEqual(calls, hosts)
            web.dispatch({"action":"stop", "id":"WLC-6"})
            until(lambda: web.dispatch(READ)["slots"][-1]["can_start"])
            web.dispatch({"action":"start_all"})
            until(lambda: len(calls) == len(hosts) + 1 and calls[-1] == hosts[-1])
        finally:
            web.close()
            until(lambda: monitor.ownership_state() == "idle")

    def test_wlc_exception_probe_isolated_preserves_scope_and_reverts(self):
        self.store.configure_shared("common","shared-password",False,HOSTS[:2])
        attempts=[]
        def connect(profile,password,*,stopped):
            attempts.append((profile.id,profile.host,profile.username,password))
            if profile.id=="WLC-1" and profile.username=="common" or password=="bad-new":
                raise paramiko.AuthenticationException("denied")
            return FixtureSession(int(profile.id[4:]))
        mon=DeviceMonitor(connect)
        web=DeviceWeb(self.store,mon)
        reader=lambda:web.dispatch(READ)
        def probe(password):
            return web.dispatch({"action":"test_wlc_exception","id":"WLC-1","username":"exception",
                                 "password":password,"remember":False})
        try:
            web.dispatch({"action":"start_all"})
            until(lambda:not reader()["testing"])
            self.assertEqual(len(attempts),1)
            self.assertTrue(reader()["slots"][0]["can_set_exception"])
            probe("bad-new")
            until(lambda:reader()["slots"][0]["exception_status"]=="auth_failed")
            self.assertIsNone(reader()["slots"][0]["account_exception"])
            probe("valid-new")
            until(lambda:reader()["slots"][0]["exception_status"]=="collect_waiting")
            self.assertEqual(reader()["slots"][0]["account_exception"]["username"],"exception")
            self.assertIsNone(reader()["slots"][0]["observed_at"])
            self.assertIsNone(reader()["slots"][1]["account_exception"])
            web.dispatch({"action":"retry_collection","id":"WLC-1"})
            until(lambda: not reader()["testing"] and mon.state("WLC-1")["observed_at"] is not None)
            first=mon.state("WLC-1")["observed_at"]
            web.dispatch({"action":"stop","id":"WLC-1"})
            probe("valid-new")
            until(lambda:reader()["slots"][0]["exception_status"]=="collect_waiting")
            self.assertEqual(reader()["slots"][0]["observed_at"],first)
            self.assertTrue(reader()["slots"][0]["stale"])
            self.assertTrue(all(x[0]=="WLC-1" and x[1]==HOSTS[0] for x in attempts))
            web.dispatch({"action":"test_one","id":"WLC-2", "selection_token":web._selection_guard()})
            until(lambda:not reader()["testing"])
            self.assertEqual(attempts[-1],("WLC-2",HOSTS[1],"common","shared-password"))
            web.dispatch({"action":"revert_wlc_exception","id":"WLC-1"})
            self.assertIsNone(reader()["slots"][0]["account_exception"])
        finally:
            web.close()

    def test_verified_exception_requires_exact_registration_generation(self):
        self.store.configure_shared("common","shared-password",False,HOSTS[:2])
        wlc=self.store.list()[0]
        candidate,rev=self.store.exception_candidate(wlc,"new-user","test-secret")
        self.store.configure_shared("changed","another-password",False,HOSTS[:2])
        with self.assertRaises(ValueError):
            self.store.save_verified_exception(wlc,candidate,"test-secret",False,rev)
        self.assertEqual(self.store.exception_metadata(),{})

    def test_first_start_attempts_each_host_until_shared_account_rejection(self):
        calls = []
        failures = {HOSTS[0]:TimeoutError(), HOSTS[1]:paramiko.AuthenticationException()}
        def connect(profile, password, *, stopped):
            self.assertEqual((profile.username, password), ("common", "example-test"))
            calls.append(profile.host)
            if exc := failures.get(profile.host):
                raise exc
            return FixtureSession(int(profile.id[-1]))

        monitor = DeviceMonitor(connect)
        web = DeviceWeb(self.store, monitor)
        try:
            web.dispatch({"action":"configure", "hosts":HOSTS, "username":"common",
                          "password":"example-test", "remember":False})
            self.assertTrue(all(slot["can_start"] for slot in web.dispatch(READ)["slots"]))
            web.dispatch({"action":"start_all"})
            until(lambda: not web.dispatch(READ)["testing"])
            snapshot = web.dispatch(READ)
            self.assertNotIn("example-test", str(snapshot))
            self.assertIn(snapshot["slots"][0]["test_status"], ("unreachable", "auth_blocked"))
            self.assertEqual([r["test_status"] for r in snapshot["slots"][1:]],
                             ["auth_failed", "skipped", "skipped"])
            self.assertEqual(calls, HOSTS[:2])
            self.assertFalse(snapshot["slots"][1]["running"])
        finally:
            web.close()
            until(lambda: monitor.ownership_state() == "idle")

    def test_new_auth_failure_during_start_stops_subsequent_previously_tested_devices(self):
        calls = []
        def factory(profile, password, *, stopped):
            calls.append(profile.id)
            if len(calls) > 2:
                raise paramiko.AuthenticationException()
            return FixtureSession(int(profile.id[-1]))
        web = DeviceWeb(self.store, DeviceMonitor(factory))
        try:
            web.dispatch({"action":"configure", "hosts":HOSTS[:2], "username":"common",
                          "password":"example", "remember":False})
            web.dispatch({"action":"test_all"})
            until(lambda: not web.dispatch(READ)["testing"])
            web.dispatch({"action":"start_all"})
            until(lambda: not web.dispatch(READ)["testing"])
            self.assertEqual(calls, ["WLC-1","WLC-2","WLC-1"])
            self.assertEqual([s["test_status"] for s in web.dispatch(READ)["slots"][:2]], ["auth_failed","skipped"])
        finally:
            web.close()

    def test_reconfiguration_cancels_pending_logins_and_ignores_the_old_result(self):
        entered, release = Event(), Event()
        calls = []
        def connect(profile, password, *, stopped):
            calls.append(profile.id)
            entered.set()
            release.wait(5)
            raise HostKeyMismatch()
        monitor = DeviceMonitor(connect)
        web = DeviceWeb(self.store, monitor)
        try:
            data = {"action":"configure", "hosts":HOSTS,"username":"common","password":"one","remember":False}
            web.dispatch(data)
            web.dispatch({"action":"test_all"})
            self.assertTrue(entered.wait(2))
            web.dispatch(dict(data,password="two"))
            release.set()
            until(lambda: monitor.ownership_state() == "idle")
            self.assertEqual(calls, ["WLC-1"])
            self.assertTrue(all(s["test_status"] == "untested" for s in web.dispatch(READ)["slots"]))
        finally:
            release.set()
            web.close()

    def test_dynamic_registration_remembers_verified_names_and_updates_after_reconnect(self):
        hosts = [f"192.0.2.{i}" for i in range(1, 13)]
        names = {host: f"floor-{i}" for i, host in enumerate(hosts, 1)}
        pin = "SHA256:" + "A" * 43
        failures = {}

        def connect(profile, password, *, stopped):
            failure = failures.get(profile.host)
            if isinstance(failure, Exception):
                raise failure
            session = FixtureSession(int(profile.id[4:]))
            session.host_key_fingerprint = pin
            session.responses["show hostname"] = failure or f"hostname is {names[profile.host]}"
            return session

        def run(web, action, **fields):
            web.dispatch({"action":action, **fields})
            # A full READ rebuilds all 12 slots under the login worker's lock.
            # Wait on the batch itself, then verify the public snapshot once.
            def finished():
                with web.lock:
                    return web.batch is None
            # This Windows fixture serializes actual SQLite/profile work
            # across 12 slots. Do not confuse runner I/O time with a batch failure.
            until(finished, timeout=25)
            snapshot = web.dispatch(READ)
            self.assertFalse(snapshot["testing"])
            return snapshot["slots"]

        config = {"action":"configure", "hosts":hosts, "username":"common", "password":"test", "remember":False}
        web = DeviceWeb(self.store, DeviceMonitor(connect))
        try:
            web.dispatch(config)
            with self.store._database() as db:
                db.executemany("INSERT INTO ssh_host_keys VALUES(?,22,?)", [(host, pin) for host in hosts])
            rows = run(web, "test_all")
            self.assertEqual([row["profile"]["host"] for row in rows], hosts)
            self.assertEqual([row["hostname"] for row in rows], list(names.values()))
            self.assertTrue(all(row["hostname_status"] == "confirmed" for row in rows))
            stamps = [row["hostname_checked_at"] for row in rows]
            self.assertTrue(all(at > 0 for at in stamps))
            run(web, "start_all")
            until(lambda: all(web.monitor.state(row["id"])["observed_at"] for row in rows))
            self.assertTrue(all(web.monitor.state(row["id"])["running"] for row in rows))
            table = web.dispatch({"action":"search", "table":"AP", "page":0, "query":"floor-12"})["table"]
            self.assertEqual(table["rows"][0][:2], ("floor-12", hosts[-1]))
            stamps = [row["hostname_checked_at"] for row in web.dispatch(READ)["slots"]]
        finally:
            web.close()
            until(lambda: web.monitor.ownership_state() == "idle")

        web = DeviceWeb(Profiles(self.root), DeviceMonitor(connect))
        try:
            rows = web.dispatch(dict(READ, id=None))["slots"]
            self.assertEqual([r["hostname_checked_at"] for r in rows], stamps)
            self.assertTrue(all(r["hostname_status"] == "cached" for r in rows))
            web.dispatch(dict(config, hosts=list(reversed(hosts))))
            names[hosts[4]] = "new floor 5"
            failures[hosts[0]] = DeviceShellUnavailable()
            failures[hosts[1]] = "% Permission denied"
            failures[hosts[2]] = TimeoutError()
            failures[hosts[3]] = HostKeyMismatch()
            rows = run(web, "test_all")
            self.assertEqual((rows[0]["status"], rows[0]["hostname_status"]), ("CLI 열기 실패", "cached"))
            self.assertEqual((rows[1]["test_status"], rows[1]["hostname"], rows[1]["hostname_status"]),
                             ("success", "floor-2", "permission_denied"))
            self.assertEqual((rows[2]["hostname"], rows[2]["hostname_checked_at"]), ("floor-3", stamps[2]))
            self.assertEqual((rows[3]["hostname"], rows[3]["hostname_status"]), (None, "key_changed"))
            self.assertEqual((rows[4]["id"], rows[4]["hostname"], rows[4]["hostname_status"]),
                             ("WLC-5", "new floor 5", "confirmed"))
            web.dispatch({"action":"remove", "id":"WLC-5"})
            web.dispatch(dict(config, hosts=[*hosts[:4], "192.0.2.100", *hosts[5:]]))
            self.assertIsNone(web.dispatch(READ)["slots"][4]["hostname"])
            self.assertNotIn("WLC-4", Profiles(self.root).hostnames())
        finally:
            web.close()

    def test_hostname_transport_loss_stops_probe_and_monitor_without_polling_closed_channel(self):
        class FailingSession(FixtureSession):
            def run(self, command, **kwargs):
                calls.append(command)
                if fail_lookup:
                    raise OSError("fixture disconnected")
                return super().run(command, **kwargs)

        calls = []
        fail_lookup = True
        web = DeviceWeb(self.store, DeviceMonitor(lambda *args, **kwargs: FailingSession(1)))
        self.addCleanup(web.close)
        web.dispatch({"action":"configure", "hosts":HOSTS[:1], "username":"common", "password":"fixture", "remember":False})
        for action in ("test_all", "start_all"):
            if action == "start_all":
                fail_lookup = False
                web.dispatch({"action":"test_all"})
                until(lambda: not web.dispatch(READ)["testing"])
                self.assertTrue(web.dispatch(READ)["slots"][0]["can_start"])
            calls.clear()
            fail_lookup = True
            web.dispatch({"action":action})
            until(lambda: not web.dispatch(READ)["testing"])
            row = web.dispatch(READ)["slots"][0]
            self.assertEqual(calls, ["show hostname"])
            self.assertEqual((row["test_status"], row["hostname_status"]), ("failed", "transport_error"))
            self.assertIn("CLI 열림", row["cli"])
            self.assertEqual(row["running"], action == "start_all")
            self.assertEqual(row["can_start"], action == "test_all")
            if action == "start_all":
                self.assertIsNotNone(row["retry_at"])

    def test_key_mismatch_keeps_name_hidden_on_subsequent_retry_when_cache_is_locked(self):
        host = HOSTS[0]
        self.store.configure_shared("common", "fixture", False, [host])
        profile = self.store.list()[0]
        pin = "SHA256:" + "A" * 43
        with self.store._database() as db:
            db.execute("INSERT INTO ssh_host_keys VALUES(?,22,?)", (host, pin))
        self.assertTrue(self.store.record_hostname(profile, pin, "previous", 100))
        error = HostKeyMismatch()
        def connect(*args, **kwargs):
            raise error

        web = DeviceWeb(self.store, DeviceMonitor(connect))
        self.addCleanup(web.close)
        def retry():
            web.dispatch({"action":"test_all"})
            until(lambda: not web.dispatch(READ)["testing"])
            return web.dispatch(READ)["slots"][0]

        with patch.object(self.store, "discard_hostname", side_effect=RuntimeError("locked")):
            self.assertEqual(retry()["hostname_status"], "key_changed")
            error = TimeoutError()
            row = retry()
            self.assertEqual((row["hostname"], row["hostname_status"]), (None, "key_changed"))
        self.assertIsNone(retry()["hostname"])
        self.assertEqual(Profiles(self.root).hostnames(), {})
