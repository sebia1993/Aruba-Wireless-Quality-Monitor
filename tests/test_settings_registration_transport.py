"""Exercise the existing trusted SSH stack on loopback only."""
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch

import paramiko

from awqm.device_profiles import Profiles
from awqm import registration_preview as preview
from tools.ssh_validation import PASSWORD, USER, server


class RegistrationTransport(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.key = paramiko.RSAKey.generate(2048)

    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = Profiles(Path(temp.name) / "desktop")

    def test_authentication_leaves_no_profile_or_account_and_reuses_only_trusted_transport(self):
        with server(self.key) as (port, peer, _):
            state, pin = preview.inspect_unregistered_connection(
                self.store, "127.0.0.1", USER, PASSWORD, stop=Event(), timeout=6, _port=port)
            self.assertEqual((state,pin), ("role_unknown",self.key.fingerprint))
            self.assertEqual(peer.attempts, [USER])
            self.assertTrue(set(peer.commands) <= {"no paging"})
        self.assertEqual(self.store.list(), [])
        self.assertEqual(self.store.shared_credentials(), ("","",False))
        with self.store._database() as db:
            self.assertEqual(db.execute("SELECT fingerprint FROM ssh_host_keys WHERE host=? AND port=?",
                                        ("127.0.0.1",port)).fetchone(), (self.key.fingerprint,))

    def test_inconsistent_preexisting_pin_blocks_before_password(self):
        with server(self.key) as (port, peer, _):
            known_pin = "SHA256:"+"B"*43
            with self.store._database() as db:
                db.execute("INSERT INTO ssh_host_keys VALUES (?, ?, ?)", ("127.0.0.1",port,known_pin))
            result = preview.inspect_unregistered_connection(
                self.store, "127.0.0.1", USER, PASSWORD, stop=Event(), timeout=6, _port=port)
            self.assertEqual(result, ("trust_required",None))
            self.assertEqual(peer.attempts, [])

    def test_bad_password_and_cancel_have_distinct_outcomes(self):
        with server(self.key) as (port, peer, _):
            state, pin = preview.inspect_unregistered_connection(
                self.store, "127.0.0.1", USER, "fixture-wrong", stop=Event(), timeout=6, _port=port)
            self.assertEqual((state,pin), ("auth_failed",None))
            self.assertEqual(peer.attempts, [USER])
        stop = Event()
        stop.set()
        with patch.object(preview, "open_session") as opener:
            self.assertEqual(preview.inspect_unregistered_connection(
                self.store, "127.0.0.1", USER, PASSWORD, stop=stop, timeout=6),
                ("not_attempted",None))
            opener.assert_not_called()

    def test_local_close_error_never_yields_a_pin(self):
        with patch.object(preview, "open_session") as opener:
            opener.return_value.host_key_fingerprint = self.key.fingerprint
            opener.return_value.close.side_effect = OSError("synthetic close")
            self.assertEqual(preview.inspect_unregistered_connection(
                self.store, "127.0.0.1", USER, PASSWORD, stop=Event(), timeout=6),
                ("close_failed",None))
