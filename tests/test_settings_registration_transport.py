"""Exercise the existing trusted SSH stack on loopback only."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch

import paramiko

from awqm.device_profiles import Profiles
from awqm.hang_role_scope import literal_hash
from awqm.hang_roles import MD, MM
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
        with server(self.key, commands=(("no paging",""),("show version","AOS unknown"))) as (port, peer, _):
            state, pin = preview.inspect_unregistered_connection(
                self.store, "127.0.0.1", USER, PASSWORD, stop=Event(), timeout=6, _port=port,
                retain=lambda *_: self.fail("unverified role cannot retain a live handle"))
            self.assertEqual((state,pin), ("role_unknown",self.key.fingerprint))
            self.assertEqual(peer.attempts, [USER])
            self.assertEqual(peer.commands, ["no paging", "show version"])
        self.assertEqual(self.store.list(), [])
        self.assertEqual(self.store.shared_credentials(), ("","",False))
        with self.store._database() as db:
            self.assertEqual(db.execute("SELECT fingerprint FROM ssh_host_keys WHERE host=? AND port=?",
                                        ("127.0.0.1",port)).fetchone(), (self.key.fingerprint,))

    def test_unmapped_verified_transport_classifies_only_a_unique_exact_platform(self):
        for identity, expected in (("ArubaMM-VA", "identified_mm"),
                                   ("ArubaMC-VA", "identified_wlc"),
                                   ("ArubaMM-HW-10K", "identified_mm"),
                                   ("Aruba7240XM", "identified_wlc"),
                                   ("MM-COMPANY-NAME", "role_unknown")):
            body = f"ArubaOS (MODEL: {identity}), Version 8.10.0.24"
            with self.subTest(identity=identity), server(self.key, commands=(
                    ("no paging", ""),("show version",body))) as (port, peer, _):
                self.assertEqual(preview.inspect_unregistered_connection(
                    self.store,"127.0.0.1",USER,PASSWORD,stop=Event(),timeout=6,_port=port),
                    (expected,self.key.fingerprint))
                self.assertEqual(peer.commands,["no paging","show version"])
        self.assertEqual(self.store.list(), [])

    def test_existing_mapping_only_sends_approved_role_query(self):
        banner = "SSH-2.0-AWQM_fixture 8.10.0.24"
        config = self.store.root / "config"
        config.mkdir(parents=True)
        path = config / "hang-role-scope.json"
        for raw, role, expected in (("fixture-role:mm",MM,"verified_mm"),
                                    ("fixture-role:md",MD,"verified_wlc"),
                                    ("% Permission denied",MM,"role_blocked")):
            path.write_text(json.dumps({"version":1,"nodes":[{
                "ip":"127.0.0.1","fingerprint":self.key.fingerprint,"approved_build":"8.10.0.24",
                "account":USER,"ssh_banner":banner,"prompt_mode":"#",
                "roleinfo":{literal_hash(raw):role}}]}))
            with self.subTest(expected=expected), server(self.key, banner=banner, commands=(
                    ("no paging",""),("show roleinfo",raw))) as (port, peer, _):
                self.assertEqual(preview.inspect_unregistered_connection(
                    self.store,"127.0.0.1",USER,PASSWORD,stop=Event(),timeout=6,_port=port),
                    (expected, None if expected=="role_blocked" else self.key.fingerprint))
                self.assertEqual(peer.commands,["no paging","show roleinfo"])
        with server(self.key, commands=(("no paging",""),)) as (port, peer, _):
            self.assertEqual(preview.inspect_unregistered_connection(
                self.store,"127.0.0.1",USER,PASSWORD,stop=Event(),timeout=6,_port=port),
                ("role_blocked",None))
            self.assertEqual(peer.commands,["no paging"])

    def test_authorized_fallback_identifies_only_its_one_exact_self_row(self):
        banner = "SSH-2.0-AWQM_fixture 8.10.0.24"
        config = self.store.root / "config"
        config.mkdir(parents=True)
        head, own, peer = "IP Address Type Status", "127.0.0.1 MD up", "192.0.2.99 conductor up"
        (config / "hang-role-scope.json").write_text(json.dumps({"version":1,"nodes":[{
            "ip":"127.0.0.1","fingerprint":self.key.fingerprint,"approved_build":"8.10.0.24",
            "account":USER,"ssh_banner":banner,"prompt_mode":"#",
            "roleinfo":{literal_hash("fixture-role:md"):MD},
            "switches":{"header":head,"ip_column":0,
                        "self_rows":{literal_hash(own):MD,literal_hash(peer):MM}}
        }]}))
        allowed = config / "hang-policy.json"
        for enable, lines, expected in ((False,(peer,own),"role_blocked"),
                                         (True,(peer,own),"verified_wlc"),
                                         (True,(peer,),"role_blocked"),
                                         (True,(own,peer,own),"role_blocked")):
            allowed.write_text(json.dumps({"role_probe_allow_switches_fallback":enable}))
            commands = [("no paging",""),("show roleinfo","% Permission denied")]
            if enable:
                commands.append(("show switches","\r\n".join((head,*lines))))
            with self.subTest(enable=enable,lines=lines), server(self.key, banner=banner,
                                                               commands=commands) as (port, fixture, _):
                self.assertEqual(preview.inspect_unregistered_connection(
                    self.store,"127.0.0.1",USER,PASSWORD,stop=Event(),timeout=6,_port=port),
                    (expected,self.key.fingerprint if expected=="verified_wlc" else None))
                self.assertEqual(fixture.commands,[name for name,_ in commands])

    def test_incomplete_reply_with_no_echo_cannot_be_used(self):
        from awqm.cli_response import CliReply, ReceiveEvidence
        shell = preview._BoundedReviewShell(None, preview._AttemptStop(Event(), float("inf")))
        with patch.object(shell,"session") as session:
            session.run_response.return_value = CliReply(
                "ArubaOS (MODEL: ArubaMM-VA), Version 8.10.0.24",
                ReceiveEvidence("show version",source="ssh",sequence=1,received_bytes=75,
                                prompt_status="matched",echo_status="absent"))
            from awqm.ssh_shell import ShellError
            with self.assertRaises(ShellError):
                shell.run_response("show version")

    def test_contradicting_or_unsupported_platform_reply_is_not_an_identity(self):
        parts = ("ArubaOS (MODEL: ArubaMM-VA), Version 8.10.0.24",
                 "ArubaOS (MODEL: ArubaMC-VA), Version 8.10.0.24")
        for body, expected in ((parts[0]+"\r\n"+parts[1],"role_unknown"),
                               ("% Permission denied","role_blocked"),
                               ("ArubaOS (MODEL: ArubaMM-VA), Version 10.1.2.3","role_unknown")):
            with self.subTest(body=body), server(self.key, commands=(
                    ("no paging",""),("show version",body))) as (port, peer, _):
                self.assertEqual(preview.inspect_unregistered_connection(
                    self.store,"127.0.0.1",USER,PASSWORD,stop=Event(),timeout=6,_port=port),
                    (expected, self.key.fingerprint if expected=="role_unknown" else None))
                self.assertEqual(peer.commands,["no paging","show version"])

    def test_inconsistent_preexisting_pin_blocks_before_password(self):
        def seed_inconsistent_pin(port):
            known_pin = "SHA256:"+"B"*43
            with self.store._database() as db:
                db.execute("INSERT INTO ssh_host_keys VALUES (?, ?, ?)", ("127.0.0.1",port,known_pin))
        with server(self.key, setup=seed_inconsistent_pin) as (port, peer, _):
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

    def test_aaa_timeout_is_not_a_shared_account_rejection(self):
        with patch.object(preview, "open_session", side_effect=paramiko.AuthenticationException(
                          "Authentication timeout.")):
            result=preview.inspect_unregistered_connection(
                self.store,"127.0.0.1",USER,PASSWORD,stop=Event(),timeout=6)
        self.assertEqual(result,("unreachable",None))

    def test_approved_review_transport_survives_attempt_deadline_and_adopts_stop_once(self):
        from time import monotonic
        request, reservation, collector = Event(), Event(), Event()
        retained = []
        def retain(host, pin, state, session, signal):
            self.assertEqual((host, pin, state), ("127.0.0.1", self.key.fingerprint, "verified_wlc"))
            self.assertTrue(signal.park(reservation))
            retained.append((session, signal))
            return True
        with server(self.key, commands=(("no paging",""),("show version","read only fixture"))) as (port, peer, _):
            with patch.object(preview, "_registration_role", return_value="verified_wlc"):
                result = preview.inspect_unregistered_connection(
                    self.store, "127.0.0.1", USER, PASSWORD, stop=request,
                    timeout=6, _port=port, retain=retain)
            self.assertEqual(result, ("verified_wlc", self.key.fingerprint))
            session, signal = retained[0]
            self.addCleanup(session.close)
            request.set()
            signal.deadline = monotonic() - 1
            self.assertFalse(signal.is_set())
            self.assertTrue(signal.adopt(collector))
            self.assertFalse(signal.adopt(Event()))
            reservation.set()
            self.assertFalse(signal.is_set())
            self.assertEqual(session.run_response("show version").text.strip(), "read only fixture")
            self.assertEqual(peer.attempts, [USER])
            collector.set()
            self.assertTrue(signal.is_set())

    def test_attempt_cancel_blocks_parking_and_held_cancel_blocks_adoption(self):
        from time import monotonic
        request, reservation = Event(), Event()
        signal = preview._AttemptStop(request, monotonic()+6)
        self.assertFalse(signal.adopt(Event()))
        request.set()
        self.assertFalse(signal.park(reservation))
        request.clear()
        self.assertTrue(signal.park(reservation))
        reservation.set()
        self.assertTrue(signal.is_set())
        self.assertFalse(signal.adopt(Event()))
