"""Common WLC login, migration and sequential admission without network access."""
from contextlib import closing
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic, sleep
import unittest

import paramiko

from awqm.device_monitor import DeviceMonitor
from awqm.device_profiles import DeviceProfile, HostKeyMismatch, Profiles
from awqm.device_web import DeviceWeb
from awqm.fixture_session import FixtureSession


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
                      [HOSTS[0], {"host":HOSTS[2],"fingerprint":"invalid"}]):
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

    def test_network_errors_continue_auth_failure_pauses_and_start_requires_success(self):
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
            settings = {"action":"configure", "hosts":HOSTS, "username":"common",
                        "password":"example-test", "remember":False}
            web.dispatch(settings)
            with self.assertRaises(ValueError):
                web.dispatch({"action":"start_all"})
            self.assertFalse(calls)
            web.dispatch({"action":"test_all"})
            until(lambda: not web.dispatch(READ)["testing"])
            snapshot = web.dispatch(READ)
            self.assertNotIn("example-test", str(snapshot))
            self.assertEqual([r["test_status"] for r in snapshot["slots"]],
                             ["unreachable","success","auth_failed","skipped"])
            self.assertEqual(calls, HOSTS[:3])
            self.assertEqual(snapshot["table"]["rows"], ())
            self.assertEqual(snapshot["slots"][1]["observed_at"], None)
            web.dispatch({"action":"start_all"})
            until(lambda: monitor.state("WLC-2")["observed_at"] is not None)
            self.assertEqual(calls, [*HOSTS[:3], HOSTS[1]])
            web.dispatch({"action":"configure","hosts":HOSTS,"username":"common","password":"rotated","remember":False})
            self.assertFalse(any(s["can_start"] for s in web.dispatch(READ)["slots"]))
            until(lambda: monitor.ownership_state() == "idle")
        finally:
            web.close()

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
