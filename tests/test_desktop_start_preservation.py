"""Desktop header starts must preserve a returning user's settings and diagnostic history."""
from contextlib import closing, contextmanager
from functools import partialmethod
from pathlib import Path
import os
import socket
import sqlite3
from tempfile import TemporaryDirectory
from threading import Thread
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import paramiko

from awqm.collector import HostKeyUnapproved
from awqm.desktop_web import desktop_server
from awqm.device_monitor import DeviceMonitor
from awqm.device_profiles import DeviceProfile, HostKeyMismatch, Profiles, open_session
from awqm.device_web import DeviceWeb
from awqm.local_diagnostics import LocalDiagnostics, _LocalStore
from awqm.model import Radio
from awqm.storage import Store, day_start
from tests.test_desktop_start_503_hardening import _post_devices
from tests.test_device_monitor import Session, until
from tools.ssh_validation import CPU, PASSWORD, USER, server as ssh_server


class DesktopStartPreservationTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())) / "desktop"
        self.data = self.root / "data"
        self.core = self.data / "core.db"
        self.raw = self.data / "radio_20261101.db"
        self.profile = DeviceProfile("WLC-1", "192.0.2.1", "reader", "SHA256:" + "A" * 43)
        previous = Profiles(self.root)
        previous.save(self.profile, "", remember=False)
        previous.set_poll_interval(173)
        previous.set_display_preferences({"theme": "light"})

        space = SimpleNamespace(total=100 * 10**9, used=20 * 10**9, free=80 * 10**9)
        self.enterContext(patch("shutil.disk_usage", return_value=space))
        with Store(self.data) as store:
            self.assertTrue(store.save(Radio(
                "old:0", "old", "PREVIOUS-AP", self.profile.id, "5GHz", 44,
                day_start("20261101") + 3600, 67, 5, -94, 2, source="aos8-cli-unvalidated",
            )))
        self.previous_latest = self._old_row(self.core, "latest")
        self.previous_raw = self._old_row(self.raw, "radio_raw")

        profiles = Profiles(self.root)
        profiles.configure_shared("reader", "fixture-password", False, [self.profile.host])
        self.profiles = profiles
        self.logins = []
        self.passwords = []

        def connect(device, password, *, stopped):
            self.logins.append(device)
            self.passwords.append(password)
            session = Session()
            session.host_key_fingerprint = self.profile.fingerprint
            return session

        diagnostics = LocalDiagnostics(self.data, profiles=profiles.list, usage=lambda _: space)
        self.monitor = DeviceMonitor(connect, diagnostics=diagnostics)
        web = DeviceWeb(profiles, self.monitor)
        self.addCleanup(web.close)
        self.token = "fixture-header"
        server = self.enterContext(desktop_server(0, settings_token=self.token, devices=web))
        self.port = server.server_port
        thread = Thread(target=server.serve_forever, args=(0.03,), daemon=True)
        thread.start()
        self.addCleanup(thread.join, 3)
        self.addCleanup(server.shutdown)

    def _old_row(self, path, table):
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            rows = db.execute(f"SELECT * FROM {table} WHERE radio_id='old:0'").fetchall()
        self.assertEqual(len(rows), 1)
        return rows[0]

    def _read(self):
        status, snapshot = _post_devices(self.port, self.token, {
            "action": "read", "id": None, "table": "장비", "page": 0,
        })
        self.assertEqual(status, 200)
        return snapshot

    def _start(self):
        revision = self._read()["observation_scope_revision"]
        return _post_devices(self.port, self.token, {"action": "header_start", "header_revision": revision})

    def _assert_preserved(self):
        saved = Profiles(self.root)
        self.assertEqual(saved.list(), [self.profile])
        self.assertEqual(saved.host_key_fingerprints(), {self.profile.host: self.profile.fingerprint})
        self.assertEqual(saved.poll_interval(), 173)
        self.assertEqual(saved.display_preferences()["theme"], "light")
        self.assertEqual(self._old_row(self.raw, "radio_raw"), self.previous_raw)

    def _assert_blocked(self, reason):
        status, response = self._start()
        self.assertEqual(status, 503)
        self.assertEqual(response["reason"], reason)
        self.assertRegex(response["error"], "[가-힣]")
        for private in (str(self.root), self.profile.host, self.profile.fingerprint, "fixture-password"):
            self.assertNotIn(private, response["error"])
        snapshot = self._read()
        self.assertEqual(snapshot["local_ownership"], "idle")
        self.assertEqual(snapshot["header_control"]["state"], "stopped")
        self.assertFalse(self.logins)
        self._assert_preserved()
        storage = snapshot["history_storage"]
        self.assertTrue(storage["suspended"])
        with self.subTest(reason=reason):
            self.assertEqual(storage.get("failure"), {"reason": reason, "error": response["error"]})

    def test_locked_existing_core_blocks_ssh_until_explicit_retry_then_clears_failure(self):
        # Keep a real competing writer. Shorten only the fixture's SQLite busy wait.
        fast_open = partialmethod(Store._open_conn, write_timeout_ms=50)
        with closing(sqlite3.connect(self.core)) as writer, patch.object(_LocalStore, "_open_conn", fast_open):
            writer.execute("BEGIN IMMEDIATE")
            self._assert_blocked("storage_locked")
            self.assertEqual(self._old_row(self.core, "latest"), self.previous_latest)
            writer.rollback()

        status, result = self._start()
        self.assertEqual(status, 200)
        self.assertEqual(result["start_state"], "starting")
        until(lambda: self.monitor.state(self.profile.id).get("observed_at") is not None)
        self.assertEqual(self.logins, [self.profile])
        storage = self._read()["history_storage"]
        self.assertFalse(storage["suspended"])
        self.assertIsNone(storage.get("failure"))
        self._assert_preserved()
        self.assertEqual(self._old_row(self.core, "latest"), self.previous_latest)
        with closing(sqlite3.connect(self.core.as_uri() + "?mode=ro", uri=True)) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM latest WHERE radio_id <> 'old:0'").fetchone(), (2,))

    def test_invalid_existing_core_stays_untouched_and_blocks_ssh(self):
        original = b"unreadable synthetic core" * 100
        self.core.write_bytes(original)
        self._assert_blocked("database_integrity_failed")
        self.assertEqual(self.core.read_bytes(), original)

    def _password_start(self, password, remember=False):
        return _post_devices(self.port, self.token, {
            "action": "start_with_session_password", "password": password, "remember": remember,
            "header_revision": self._read()["observation_scope_revision"],
        })

    def test_session_only_start_uses_new_password_without_a_profile_write_lock(self):
        self.profiles.forget_session()
        path = self.root / "devices.sqlite3"
        connect = sqlite3.connect

        def short_wait(database, *args, **kwargs):
            if database == path:
                kwargs["timeout"] = 0.05
            return connect(database, *args, **kwargs)

        def account_rows(db):
            return (db.execute("SELECT * FROM shared_account").fetchall(),
                    db.execute("SELECT * FROM profiles").fetchall())

        with closing(connect(path)) as writer, patch("sqlite3.connect", short_wait):
            before = account_rows(writer)
            writer.execute("BEGIN IMMEDIATE")
            status, result = self._password_start("new-session-only")
            self.assertEqual(status, 200, result)
            self.assertEqual(result["start_state"], "starting")
            writer.rollback()
            self.assertEqual(account_rows(writer), before)
        until(lambda: self.monitor.state(self.profile.id).get("observed_at") is not None)
        self.assertEqual(self.passwords, ["new-session-only"])
        self.assertNotIn("new-session-only", str(self._read()))
        self.assertNotIn(b"new-session-only", path.read_bytes())
        self.assertEqual(Profiles(self.root).shared_credentials(), ("reader", "", False))
        self._assert_preserved()
        Profiles(self.root).configure_shared("reader", "another-session", False, [self.profile.host])
        self.assertEqual(self.profiles.shared_credentials(), ("reader", "", False))

    def test_session_start_remember_opt_in_and_opt_out_replace_saved_credentials(self):
        sealed = {}

        def protect(payload):
            sealed[b"fixture-sealed"] = payload
            return b"fixture-sealed"

        with patch("awqm.device_profiles.dpapi.protect", protect), \
                patch("awqm.device_profiles.dpapi.unprotect", sealed.__getitem__):
            self.assertEqual(self._password_start("saved-fixture", True)[0], 200)
            until(lambda: self.monitor.state(self.profile.id).get("observed_at") is not None)
            self.assertEqual(Profiles(self.root).shared_credentials(), ("reader", "saved-fixture", True))
            self.assertEqual(_post_devices(self.port, self.token, {"action": "stop_all"})[0], 200)
            until(lambda: self.monitor.ownership_state() == "idle")
            self.assertEqual(self._password_start("fresh-only")[0], 200)
            until(lambda: len(self.logins) == 2)
            self.assertEqual(self.passwords, ["saved-fixture", "fresh-only"])
            self.assertEqual(Profiles(self.root).shared_credentials(), ("reader", "", False))
            self._assert_preserved()

    def test_session_binding_rejects_changed_roster_and_preserves_exception_scope(self):
        saved = {self.profile.id: self.profile}
        candidate, revision = self.profiles.exception_candidate(self.profile, "alternate", "only-this-wlc")
        self.profiles.save_verified_exception(self.profile, candidate, "only-this-wlc", False, revision)
        self.assertTrue(self.profiles.bind_session_password("reader", "common-session", saved))
        self.assertEqual(self.profiles.account_override(self.profile), (candidate, "only-this-wlc", False))
        self.assertEqual(self.profiles.shared_credentials(), ("reader", "common-session", False))
        self.profiles.append_shared_devices(["192.0.2.2"])
        with self.assertRaises(ValueError):
            self.profiles.bind_session_password("reader", "stale", saved)
        self.assertEqual(self.profiles.shared_credentials(), ("reader", "common-session", False))
        # Even if the database reuses a revision, a different name cannot inherit the session.
        with closing(sqlite3.connect(self.root / "devices.sqlite3")) as db, db:
            db.execute("UPDATE shared_account SET username='other'")
        self.assertEqual(self.profiles.shared_credentials(), ("other", "", False))

    def test_mixed_legacy_account_with_device_password_still_needs_migration(self):
        with closing(sqlite3.connect(self.root / "devices.sqlite3")) as db, db:
            db.execute("UPDATE profiles SET credential=x'CAFE'")
        self.assertFalse(self.profiles.bind_session_password("reader", "new", {self.profile.id: self.profile}))

    def test_legacy_profile_uses_only_explicit_new_password_and_retains_pin(self):
        self.profiles.forget_session()
        with closing(sqlite3.connect(self.root / "devices.sqlite3")) as db, db:
            db.execute("DELETE FROM shared_account")
            db.execute("UPDATE profiles SET credential=x'CAFE'")
        self.assertEqual(self._password_start("operator-entry")[0], 200)
        until(lambda: self.monitor.state(self.profile.id).get("observed_at") is not None)
        self.assertEqual(self.passwords, ["operator-entry"])
        self._assert_preserved()
        with closing(sqlite3.connect(self.root / "devices.sqlite3")) as db:
            self.assertEqual(db.execute("SELECT COUNT(credential) FROM profiles").fetchone(), (0,))
            self.assertEqual(db.execute("SELECT username,credential FROM shared_account").fetchall(),
                             [("reader", None)])


class DesktopPinnedSessionTests(unittest.TestCase):
    """Exercise Paramiko's password callback while a different writer holds the profile DB."""

    @classmethod
    def setUpClass(cls):
        cls.trusted = paramiko.RSAKey.generate(2048)
        cls.changed = paramiko.RSAKey.generate(2048)

    def setUp(self):
        home = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, {"LOCALAPPDATA": str(home)}))
        self.enterContext(patch.object(Path, "home", return_value=home))
        self.store = Profiles()
        self.store.configure_shared(USER, PASSWORD, False, ["127.0.0.1"])
        self.store.forget_session()
        self.profile, = self.store.list()
        self.path = self.store.root / "devices.sqlite3"

    @contextmanager
    def peer(self, key):
        # Keep the logical endpoint at port 22 across ephemeral loopback listeners.
        with ssh_server(key) as (port, peer, _), patch.object(
            paramiko.SSHClient, "_families_and_addresses",
            return_value=[(socket.AF_INET, ("127.0.0.1", port))],
        ):
            yield peer

    @contextmanager
    def locked(self):
        connect = sqlite3.connect

        def short_wait(path, *args, **kwargs):
            if path == self.path:
                kwargs["timeout"] = 0.05
            return connect(path, *args, **kwargs)

        with closing(connect(self.path)) as writer, patch("sqlite3.connect", short_wait):
            writer.execute("BEGIN IMMEDIATE")
            yield
            writer.rollback()

    def test_matching_saved_key_allows_session_login_while_writes_are_busy(self):
        with self.peer(self.trusted), closing(open_session(self.profile, PASSWORD)):
            pass
        with self.locked(), self.peer(self.trusted) as peer:
            self.assertTrue(self.store.bind_session_password(USER, PASSWORD, {self.profile.id: self.profile}))
            _, password, _ = self.store.shared_credentials()
            with closing(open_session(self.profile, password)) as session:
                self.assertEqual(session.run("show cpuload"), CPU)
            self.assertEqual(peer.attempts, [USER])
        self.assertEqual(self.store.host_key_fingerprints(), {self.profile.host: self.trusted.fingerprint})

    def test_changed_pin_and_unpersisted_first_key_never_send_password(self):
        with self.locked(), self.peer(self.trusted) as peer:
            with self.assertRaises(HostKeyUnapproved):
                open_session(self.profile, PASSWORD)
            self.assertEqual(peer.attempts, [])
        self.assertEqual(self.store.host_key_fingerprints(), {})
        with self.peer(self.trusted), closing(open_session(self.profile, PASSWORD)):
            pass
        with self.locked(), self.peer(self.changed) as peer:
            with self.assertRaises(HostKeyMismatch):
                open_session(self.profile, PASSWORD)
            self.assertEqual(peer.attempts, [])
        self.assertEqual(self.store.host_key_fingerprints(), {self.profile.host: self.trusted.fingerprint})

    def test_matching_pin_cannot_override_a_newer_explicit_profile_key(self):
        with self.peer(self.trusted), closing(open_session(self.profile, PASSWORD)):
            pass
        updated = DeviceProfile(self.profile.id, self.profile.host, USER, self.changed.fingerprint)
        self.store.save(updated, "", False)
        with self.locked(), self.peer(self.trusted) as peer:
            with self.assertRaises(HostKeyMismatch):
                open_session(self.profile, PASSWORD)
            self.assertEqual(peer.attempts, [])
