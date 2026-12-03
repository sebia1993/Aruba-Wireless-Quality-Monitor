"""Common WLC login, migration and sequential admission without network access."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic, sleep
import unittest
from unittest.mock import patch

import paramiko

from awqm.device_monitor import ASSOCIATION, CPU, DeviceMonitor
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

    def test_dashboard_read_preserves_zero_and_missing_without_starting_collection(self):
        session = FixtureSession(1)
        session.responses[CPU] = "user 0%, system 0%, idle 100%"
        session.responses[ASSOCIATION] = table("Association Table",
            ["Name", "bssid", "mac", "auth", "assoc", "essid", "Flags"], [], "Num Clients:0")
        connections = []
        def connect(profile, password, *, stopped):
            connections.append(profile.id)
            return session

        monitor = DeviceMonitor(connect, interval=600)
        web = DeviceWeb(self.store, monitor)
        self.addCleanup(web.close)
        self.store.configure_shared("common", "session-only", False, HOSTS[:2])
        with patch.object(session, "run", wraps=session.run) as commands:
            monitor.start(self.store.list()[0], "session-only")
            until(lambda: monitor.state("WLC-1").get("observed_at") is not None)
            command_count = commands.call_count
            for request in (READ, {"action":"search", "query":"DEMO", "table":"Radio", "page":0}):
                snapshot = web.dispatch(request)
                first, second = snapshot["slots"]
                self.assertIn("summary", first)
                stamps = {s["command"]: s["last_success_at"] for s in first["sources"]}
                for name, command in (("cpu", CPU), ("active_connections", ASSOCIATION)):
                    self.assertGreater(stamps[command], 0)
                    self.assertEqual(first["summary"][name], {"value":0, "observed_at":stamps[command], "status":"current"})
                    self.assertEqual(second["summary"][name], {"value":None, "observed_at":None, "status":"unmeasured"})
                self.assertFalse(snapshot["handoff_pending"])
            self.assertEqual(connections, ["WLC-1"])
            self.assertEqual(commands.call_count, command_count)
            self.assertTrue(monitor.state("WLC-1")["running"])
            self.assertFalse(session.closed)
            monitor.stop("WLC-1")
            stopped = web.dispatch(READ)["slots"][0]["summary"]
            self.assertEqual(stopped["cpu"], {"value":0, "observed_at":stamps[CPU], "status":"previous"})
            self.assertEqual(stopped["active_connections"], {"value":0, "observed_at":stamps[ASSOCIATION], "status":"previous"})

    def test_dashboard_summary_survives_safe_source_projection(self):
        self.store.configure_shared("common", "session-only", False, HOSTS[:1])
        web = DeviceWeb(self.store, DeviceMonitor())
        self.addCleanup(web.close)
        state = dict(running=True, stale=False, observed_at=300, sources=[
            dict(command=CPU, status="parsed", value=17.5, last_success_at=100, run_id="a"*32,
                 diagnostics={"command_key":CPU, "unexpected":"raw-marker"}, extra="raw-marker"),
            dict(command=ASSOCIATION, status="partial", value=4, last_success_at=90, rows=2,
                 run_id="bad-run-marker"),
            dict(command="show ap radio-summary", status="parsed", value="raw-marker", last_success_at=300)])
        with patch.object(web.monitor, "state", return_value=state):
            slot = web.dispatch(READ)["slots"][0]
            self.assertEqual(slot.get("summary"), {
                "cpu":{"value":17.5, "observed_at":100, "status":"current"},
                "active_connections":{"value":4, "observed_at":90, "status":"previous"}})
            self.assertEqual(slot["sources"][0]["run_id"], "a"*32)
            self.assertNotIn("raw-marker", str(slot))
            self.assertNotIn("bad-run-marker", str(slot))
            state["sources"][0]["stale"] = True
            self.assertEqual(web.dispatch(READ)["slots"][0]["summary"]["cpu"]["status"], "previous")
            state.update(stale=True)
            state["sources"][0]["stale"] = False
            self.assertEqual(web.dispatch(READ)["slots"][0]["summary"]["cpu"]["status"], "previous")

    def test_dashboard_metrics_reject_invalid_values_and_times(self):
        self.store.configure_shared("common", "session-only", False, HOSTS[:1])
        web = DeviceWeb(self.store, DeviceMonitor())
        self.addCleanup(web.close)
        invalid = (None, True, "4", float("nan"), float("inf"), -1)
        commands = ((CPU, "cpu", (*invalid, 101)), (ASSOCIATION, "active_connections", (*invalid, 1.5)))
        for command, name, bad_values in commands:
            cases = [(value, 100) for value in bad_values] + [(1, stamp) for stamp in (*invalid, 10**16)]
            for value, stamp in cases:
                source = dict(command=command, value=value, last_success_at=stamp, status="parsed")
                with self.subTest(command=command, value=value, stamp=stamp), patch.object(
                        web.monitor, "state", return_value=dict(running=True, sources=[source])):
                    slot = web.dispatch(READ)["slots"][0]
                    self.assertIn("summary", slot)
                    self.assertEqual(slot["summary"][name], {"value":None, "observed_at":None, "status":"unmeasured"})
                    json.dumps(slot, allow_nan=False)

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
