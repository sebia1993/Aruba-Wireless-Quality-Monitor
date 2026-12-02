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
from tools.fixtures.fixture_session import FixtureSession, table


READ = {"action":"read", "id":"WLC-1", "table":"AP", "page":0}
HOSTS = [f"192.0.2.{i}" for i in range(1, 5)]


def until(check):
    deadline = monotonic() + 5
    while not check():
        if monotonic() >= deadline:
            raise AssertionError("Local monitor did not finish")
        sleep(.01)


class SharedAccountTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())) / "desktop"
        self.store = Profiles(self.root)

    def test_dashboard_reads_four_cached_devices_without_touching_collection(self):
        sessions = []
        commands = []

        class CountedSession(FixtureSession):
            def run(self, name, **kwargs):
                commands.append((self.index, name))
                return super().run(name, **kwargs)

        def factory(profile, password, *, stopped):
            index = int(profile.id[-1])
            session = CountedSession(index)
            sessions.append(session)
            if index == 1:
                session.responses["show cpuload"] = "user 0%, system 0%, idle 100%"
                session.responses["show ap association"] = table("Association Table",
                    ["Name", "bssid", "mac", "auth", "assoc", "essid", "Flags"], [], "Num Clients:0")
            elif index == 2:
                session.responses["show ap association"] = "% Invalid command"
            elif index == 3:
                session.responses["show cpuload"] = "unknown CPU output"
            return session

        monitor = DeviceMonitor(factory, interval=600)
        web = DeviceWeb(self.store, monitor)
        self.addCleanup(web.close)
        web.dispatch({"action":"configure", "hosts":HOSTS, "username":"common",
                      "password":"fixture", "remember":False})
        missing = {"value":None, "observed_at":None, "status":"unmeasured"}
        for slot in web.dispatch(READ)["slots"]:
            self.assertEqual(slot["summary"], {"cpu":missing, "active_connections":missing})
        web.dispatch({"action":"start_all"})
        until(lambda: web.batch is None and all(slot["sources"] for slot in web.dispatch(READ)["slots"]))
        slots = web.dispatch(READ)["slots"]
        expected = [(0, 0), (20, None), (None, None), (20, 8)]
        for slot, pair in zip(slots, expected, strict=True):
            sources = {source["command"]:source for source in slot["sources"]}
            for key, cmd, value in (("cpu", "show cpuload", pair[0]),
                                    ("active_connections", "show ap association", pair[1])):
                if value is None:
                    self.assertEqual(slot["summary"][key], missing)
                else:
                    stamp = sources[cmd]["last_success_at"]
                    self.assertGreater(stamp, 0)
                    self.assertEqual(slot["summary"][key], {"value":value, "observed_at":stamp, "status":"current"})
        self.assertEqual(len(sessions), 4)
        issued = list(commands)
        with patch.object(monitor, "start", wraps=monitor.start) as start, patch.object(monitor, "stop", wraps=monitor.stop) as stop:
            for slot in slots:
                snapshot = web.dispatch(dict(READ, id=slot["id"], table="장비"))
                self.assertEqual(snapshot["slots"], slots)
            start.assert_not_called()
            stop.assert_not_called()
        self.assertEqual(commands, issued)
        self.assertEqual(len(sessions), 4)
        self.assertTrue(all(not session.closed for session in sessions))
        with patch("awqm.device_monitor.time.time", return_value=slots[0]["observed_at"] + 3600):
            aged = web.dispatch(READ)["slots"][0]
        self.assertTrue(aged["running"] and aged["stale"])
        for key, metric in slots[0]["summary"].items():
            self.assertEqual(aged["summary"][key], dict(metric, status="previous"))

        web.dispatch({"action":"stop", "id":"WLC-1"})
        stopped, *others = web.dispatch(READ)["slots"]
        for key, metric in slots[0]["summary"].items():
            self.assertEqual(stopped["summary"][key], dict(metric, status="previous"))
        self.assertEqual([other["summary"] for other in others], [slot["summary"] for slot in slots[1:]])

    def test_stopped_collector_keeps_recent_successful_samples_as_previous(self):
        monitor = DeviceMonitor(lambda profile, password, *, stopped: FixtureSession(1), interval=.1)
        web = DeviceWeb(self.store, monitor)
        self.addCleanup(web.close)
        web.dispatch({"action": "configure", "hosts": HOSTS[:1], "username": "common",
                      "password": "fixture", "remember": False})
        web.dispatch({"action": "start_all"})
        until(lambda: bool(monitor.state("WLC-1")["sources"]))
        initial = web.dispatch(READ)["slots"][0]["summary"]
        self.assertTrue(all(metric["status"] == "current" for metric in initial.values()))
        with patch("awqm.device_monitor._tables", side_effect=RuntimeError("fixture processing error")):
            until(lambda: not monitor.state("WLC-1")["running"])
        stopped = web.dispatch(READ)["slots"][0]
        self.assertEqual(stopped["status"], "조회 실패")
        sources = {source["command"]: source for source in stopped["sources"]}
        for key, command in (("cpu", "show cpuload"), ("active_connections", "show ap association")):
            self.assertEqual(stopped["summary"][key], {"value": initial[key]["value"], "status": "previous",
                                                       "observed_at": sources[command]["last_success_at"]})

    def test_failed_association_keeps_its_own_value_and_time_while_cpu_updates(self):
        fail = Event()
        disconnect = Event()

        class ChangedResponse(FixtureSession):
            def run(self, name, **kwargs):
                if disconnect.is_set():
                    raise OSError("fixture disconnected")
                if name == "show ap association" and fail.is_set():
                    return "% Invalid command"
                return super().run(name, **kwargs)

        monitor = DeviceMonitor(lambda profile, password, *, stopped: ChangedResponse(1), interval=.03)
        web = DeviceWeb(self.store, monitor)
        self.addCleanup(web.close)
        web.dispatch({"action":"configure", "hosts":HOSTS[:1], "username":"common",
                      "password":"fixture", "remember":False})
        web.dispatch({"action":"start_all"})
        until(lambda: bool(web.dispatch(READ)["slots"][0]["sources"]))
        initial = web.dispatch(READ)["slots"][0]["summary"]["active_connections"]
        self.assertEqual((initial["status"], initial["value"]), ("current", 8))
        fail.set()
        until(lambda: any(s["command"] == "show ap association" and s["status"] == "unsupported"
                          for s in monitor.state("WLC-1")["sources"]))
        updated = web.dispatch(READ)["slots"][0]["summary"]
        self.assertEqual(updated["active_connections"], dict(initial, status="previous"))
        self.assertEqual(updated["cpu"]["status"], "current")
        disconnect.set()
        until(lambda: monitor.state("WLC-1")["stale"])
        lost = web.dispatch(READ)["slots"][0]["summary"]
        self.assertEqual((lost["cpu"]["value"], lost["cpu"]["status"]), (20, "previous"))
        self.assertEqual(lost["active_connections"], updated["active_connections"])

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

    def test_save_and_start_connects_six_devices_once_and_start_is_idempotent(self):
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
            until(lambda: not web.dispatch(READ)["testing"] and
                  all(monitor.state(p.id)["observed_at"] for p in self.store.list()))
            self.assertEqual(calls, hosts)
            web.dispatch({"action":"start_all"})
            self.assertEqual(calls, hosts)
            web.dispatch({"action":"stop", "id":"WLC-6"})
            until(lambda: web.dispatch(READ)["slots"][-1]["can_start"])
            web.dispatch({"action":"start_all"})
            until(lambda: calls == [*hosts, hosts[-1]])
        finally:
            web.close()
            until(lambda: monitor.ownership_state() == "idle")

    def test_first_start_attempts_each_host_until_shared_account_rejection(self):
        calls = []
        failures = {HOSTS[0]:TimeoutError(), HOSTS[2]:paramiko.AuthenticationException()}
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
                             ["success","auth_failed","skipped"])
            self.assertEqual(calls, HOSTS[:3])
            self.assertTrue(snapshot["slots"][1]["running"])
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
            until(lambda: not web.dispatch(READ)["testing"])
            return web.dispatch(READ)["slots"]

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
