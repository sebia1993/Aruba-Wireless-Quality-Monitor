"""Stage 6 verification tests: AP Uptime parser (V141-10), Owner Decision 1, Manual AP Reboot Control (T-014C/D/E), FIX-04."""
from __future__ import annotations

import base64
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import unittest

from awqm.aos8 import active_details, inventory, parse_uptime_seconds
from awqm.ap_reboot_control import (
    APRebootController,
    RebootBlockedError,
    RebootTargetEvidence,
    assert_no_forbidden_probe,
    build_apboot_command,
    compute_observation_deadline,
)
from awqm.control_credentials import ControlCredentialStore
from awqm.control_ledger import ControlLedger, ControlRestoreBlocked


class _MockControlSession:
    def __init__(self, prompt: str = "WLC-MD1#", reply: str = "Rebooting AP...", raise_on_send=None):
        self.prompt = prompt
        self.reply = reply
        self.raise_on_send = raise_on_send
        self.sent: list[str] = []
        self.closed = False

    def initial_prompt(self) -> str:
        return self.prompt

    def send_once(self, command: str) -> str:
        self.sent.append(command)
        if self.raise_on_send is not None:
            raise self.raise_on_send
        return self.reply

    def close(self) -> None:
        self.closed = True


class AuthenticationException(Exception):
    pass


def _target(**overrides) -> RebootTargetEvidence:
    base = dict(
        physical_ap_id="default:aa:bb:cc:dd:ee:01",
        ap_name="AP-3F-01",
        wired_mac="aa:bb:cc:dd:ee:01",
        ap_ip="192.0.2.50",
        model="AP-515",
        ap_status="Up 10d:2h:3m:4s",
        is_service_ap=True,
        ap_role="ap",
        switch_ip="192.0.2.10",
        standby_ip="192.0.2.11",
        owner_wlc_id="WLC-1",
        owner_management_ip="192.0.2.10",
        owner_role="MD_CONFIRMED",
        owner_host_key_fingerprint="SHA256:trustedfp12345678",
        observed_at=1_700_100_000,
        observation_generation="gen-1",
        duplicate_mac_detected=False,
        is_vrrp_or_standby_target=False,
        clients_count=7,
        prior_uptime_seconds=10 * 86400 + 2 * 3600 + 3 * 60 + 4,
        cpu_percent=28.0,
    )
    base.update(overrides)
    return RebootTargetEvidence(**base)


class Stage6Tests(unittest.TestCase):
    def test_v141_10_ap_uptime_parser_both_commands_and_backward_compat(self):
        self.assertEqual(parse_uptime_seconds("Up 12d:3h:4m:5s"), 12 * 86400 + 3 * 3600 + 4 * 60 + 5)
        self.assertEqual(parse_uptime_seconds("5m:12s"), 312)
        self.assertEqual(parse_uptime_seconds("Up 45s"), 45)
        self.assertIsNone(parse_uptime_seconds("Down"))
        self.assertIsNone(parse_uptime_seconds("Up"))
        self.assertIsNone(parse_uptime_seconds(""))
        self.assertIsNone(parse_uptime_seconds(None))
        self.assertIsNone(parse_uptime_seconds("Up invalid"))

        db_out = """
AP Database
-----------
Name      Group  AP Type  IP Address  Status            Flags  Switch IP   Standby IP  Wired MAC Address
----      -----  -------  ----------  ------            -----  ---------   ----------  -----------------
AP-01     G1     515      192.0.2.50  Up 2d:1h:5m:10s   2      192.0.2.10  192.0.2.11  aa:bb:cc:dd:ee:01
AP-02     G1     515      192.0.2.51  Down              2      192.0.2.10  192.0.2.11  aa:bb:cc:dd:ee:02
Total APs:2
"""
        inv = inventory(db_out)
        self.assertEqual(inv[0]["uptime_seconds"], 2 * 86400 + 3600 + 300 + 10)
        self.assertIsNone(inv[1]["uptime_seconds"])

        active_with_up = """
Active AP Table
---------------
Name   Group  IP Address  Cluster Role  Uptime      Radio 0 Band Ch/EIRP/MaxEIRP/Clients
----   -----  ----------  ------------  ------      ------------------------------------
AP-01  G1     192.0.2.50  A             1h:2m:3s    AP:5GHz:36/18.0/21.0/4
Num APs:1
"""
        act1 = active_details(active_with_up)
        self.assertEqual(act1[0]["uptime_seconds"], 3600 + 120 + 3)

        active_no_up = """
Active AP Table
---------------
Name   Group  IP Address  Cluster Role  Radio 0 Band Ch/EIRP/MaxEIRP/Clients
----   -----  ----------  ------------  ------------------------------------
AP-01  G1     192.0.2.50  A             AP:5GHz:36/18.0/21.0/4
Num APs:1
"""
        act2 = active_details(active_no_up)
        self.assertIsNone(act2[0]["uptime_seconds"])

    def test_owner_decision_1_control_credentials_no_enable_and_attestation_binding(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Test protector simulating DPAPI encryption (never stores plaintext)
            creds = ControlCredentialStore(
                root,
                owner="desktop",
                protector=lambda s: ("test_dpapi", base64.b64encode(s[::-1].encode()).decode()),
                unprotector=lambda sch, b: base64.b64decode(b.encode()).decode()[::-1],
            )
            # Owner Decision 1: strictly reject enable_password
            with self.assertRaises(ValueError):
                creds.configure(username="ctrl-admin", password="pw", remember=False, enable_password="enpw")

            # Session-only storage default
            st = creds.configure(username="ctrl-admin", password="secret-ctrl-pw", remember=False)
            self.assertTrue(st["configured"])
            self.assertTrue(st["privileged_exec_direct_only"])
            self.assertFalse(st["enable_password_supported"])
            self.assertNotIn("secret-ctrl-pw", str(st))
            self.assertEqual(creds.resolve_credentials(), ("ctrl-admin", "secret-ctrl-pw"))
            creds.forget_session()
            with self.assertRaises(PermissionError):
                creds.resolve_credentials()

            # Persisted opt-in (protected blob, no plaintext on disk)
            creds.configure(username="ctrl-admin", password="secret-ctrl-pw", remember=True)
            disk_text = (root / "secrets" / "control-cred-desktop.json").read_text(encoding="utf-8")
            self.assertNotIn("secret-ctrl-pw", disk_text)
            creds.forget_session()
            self.assertEqual(creds.resolve_credentials(), ("ctrl-admin", "secret-ctrl-pw"))

            # Attestation bound to (wlc_id, management_ip, host_key_fingerprint)
            creds.record_attestation(
                wlc_id="WLC-1",
                management_ip="192.0.2.10",
                host_key_fingerprint="SHA256:trustedfp12345678",
                apboot_wired_mac_supported=True,
                privileged_exec_verified=True,
                attested_by="admin",
            )
            ok, reason, _ = creds.get_valid_attestation(
                wlc_id="WLC-1",
                management_ip="192.0.2.10",
                host_key_fingerprint="SHA256:trustedfp12345678",
            )
            self.assertTrue(ok)
            self.assertEqual(reason, "ok")
            # Host key mismatch invalidates attestation immediately (V141-09)
            ok2, reason2, _ = creds.get_valid_attestation(
                wlc_id="WLC-1",
                management_ip="192.0.2.10",
                host_key_fingerprint="SHA256:changed-key-9999",
            )
            self.assertFalse(ok2)
            self.assertEqual(reason2, "attestation_host_key_mismatch")

    def test_t014c_command_and_target_guardrails(self):
        # Command template & V141-10 no-auto-probe guard
        self.assertEqual(build_apboot_command("AA-BB-CC-DD-EE-01"), "apboot wired-mac aa:bb:cc:dd:ee:01")
        for bad in (
            "apboot ?",
            "apboot wired-mac ?",
            "apboot all",
            "apboot ap-group G1",
            "apboot wired-mac aa:bb:cc:dd:ee:01; reload",
            "apboot wired-mac aa:bb:cc:dd:ee:01\nreload",
        ):
            with self.assertRaises(RebootBlockedError):
                assert_no_forbidden_probe(bad)

        now = [1_700_100_030]
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            ledger = ControlLedger(root, clock=lambda: now[0])
            creds = ControlCredentialStore(root, clock=lambda: now[0])
            creds.configure(username="ctrl", password="pw", remember=False)
            creds.record_attestation(
                wlc_id="WLC-1", management_ip="192.0.2.10",
                host_key_fingerprint="SHA256:trustedfp12345678",
                apboot_wired_mac_supported=True, privileged_exec_verified=True, attested_by="admin",
            )
            ctrl = APRebootController(ledger, creds, clock=lambda: now[0])

            # Reject automated trigger source
            with self.assertRaises(RebootBlockedError):
                ctrl.prepare_approval(_target(), actor="scheduler", request_source="auto_hang_trigger")
            # Reject AM/WIPS non-service AP
            with self.assertRaises(RebootBlockedError):
                ctrl.validate_target(_target(is_service_ap=False, ap_role="am"))
            # Reject duplicate MAC
            with self.assertRaises(RebootBlockedError):
                ctrl.validate_target(_target(duplicate_mac_detected=True))
            # Reject Standby IP / VRRP VIP
            with self.assertRaises(RebootBlockedError):
                ctrl.validate_target(_target(switch_ip="192.0.2.11", standby_ip="192.0.2.11"))
            with self.assertRaises(RebootBlockedError):
                ctrl.validate_target(_target(is_vrrp_or_standby_target=True))
            # Reject MM (no auto-bypass!)
            with self.assertRaises(RebootBlockedError):
                ctrl.validate_target(_target(owner_role="MM"))
            # Reject stale observation
            with self.assertRaises(RebootBlockedError):
                ctrl.validate_target(_target(observed_at=now[0] - 600))
            # Reject CPU >= 70%
            with self.assertRaises(RebootBlockedError):
                ctrl.validate_target(_target(cpu_percent=75.0))

    def test_t014d_direct_privileged_exec_prompt_slot_serialization_and_auth_hold(self):
        now = [1_700_100_030]
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            ledger = ControlLedger(root, clock=lambda: now[0])
            creds = ControlCredentialStore(root, clock=lambda: now[0])
            creds.configure(username="ctrl", password="pw", remember=False)
            creds.record_attestation(
                wlc_id="WLC-1", management_ip="192.0.2.10",
                host_key_fingerprint="SHA256:trustedfp12345678",
                apboot_wired_mac_supported=True, privileged_exec_verified=True, attested_by="admin",
            )
            ctrl = APRebootController(ledger, creds, clock=lambda: now[0])

            # 1. User EXEC '>' prompt -> IMMEDIATELY closed, 0 commands sent, blocked with Owner Decision 1 message!
            appr_user = ctrl.prepare_approval(_target(), actor="admin")
            user_exec_sess = _MockControlSession(prompt="WLC-MD1>")
            res_blocked = ctrl.execute_reboot(
                approval_id=appr_user["approval_id"],
                latest_target=_target(),
                actor="admin",
                idempotency_key="idem-user-exec",
                control_session_factory=lambda *a: user_exec_sess,
            )
            self.assertEqual(res_blocked["state"], "BLOCKED")
            self.assertIn("Privileged EXEC", res_blocked["reason"])
            self.assertEqual(user_exec_sess.sent, [])
            self.assertTrue(user_exec_sess.closed)
            self.assertIsNone(ledger.active_lock())  # lock released on pre-send block

            # 2. AuthenticationException -> holds control logins immediately with 0 auto-retries!
            appr_auth = ctrl.prepare_approval(_target(), actor="admin")
            auth_calls = []

            def bad_auth(*a):
                auth_calls.append(a)
                raise AuthenticationException("bad password")

            res_auth = ctrl.execute_reboot(
                approval_id=appr_auth["approval_id"],
                latest_target=_target(),
                actor="admin",
                idempotency_key="idem-auth-fail",
                control_session_factory=bad_auth,
            )
            self.assertEqual(res_auth["state"], "BLOCKED")
            self.assertEqual(res_auth["reason"], "control_auth_held")
            self.assertEqual(len(auth_calls), 1)
            self.assertTrue(creds.status()["auth_held"])
            with self.assertRaises(PermissionError):
                ctrl.validate_target(_target())

            # Re-verify credentials -> clears auth hold
            creds.configure(username="ctrl", password="new-pw", remember=False)
            self.assertFalse(creds.status()["auth_held"])

            # 3. Direct '#' Privileged EXEC -> acquires WLC slot lock, sends command ONCE, closes session!
            appr_ok = ctrl.prepare_approval(_target(), actor="admin")
            priv_sess = _MockControlSession(prompt="WLC-MD1#")
            slot_lock = threading.RLock()
            res_ok = ctrl.execute_reboot(
                approval_id=appr_ok["approval_id"],
                latest_target=_target(),
                actor="admin",
                idempotency_key="idem-ok-1",
                control_session_factory=lambda *a: priv_sess,
                wlc_slot_lock=slot_lock,
            )
            self.assertEqual(res_ok["state"], "SENT_OBSERVING")
            self.assertEqual(priv_sess.sent, ["apboot wired-mac aa:bb:cc:dd:ee:01"])
            self.assertTrue(priv_sess.closed)
            self.assertIsNotNone(ledger.active_lock())

            # 4. Idempotent replay returns existing action with 0 extra SSH
            replay_calls = []
            res_replay = ctrl.execute_reboot(
                approval_id=appr_ok["approval_id"],
                latest_target=_target(),
                actor="admin",
                idempotency_key="idem-ok-1",
                control_session_factory=lambda *a: replay_calls.append(a),
            )
            self.assertTrue(res_replay.get("idempotent_replay"))
            self.assertEqual(replay_calls, [])

            # 5. Concurrent second reboot request is blocked by global lock!
            with self.assertRaises(RebootBlockedError) as cm:
                ctrl.prepare_approval(_target(wired_mac="aa:bb:cc:dd:ee:02", physical_ap_id="default:aa:bb:cc:dd:ee:02"), actor="admin")
            self.assertEqual(cm.exception.code, "global_reboot_lock_held")

    def test_t014e_fix04_deadline_early_unlock_and_unconfirmed_restore_fence(self):
        # 1. FIX-04 synthetic acceptance test: slowest required command interval = 20m (1200s), next = sent + 1200, grace = 30s
        sent_at = 1_700_200_000
        dl = compute_observation_deadline(
            sent_at,
            required_schedules=[
                {"command": "show ap active details", "interval_seconds": 120, "next_poll_at": sent_at + 60},
                {"command": "show ap database long", "interval_seconds": 1200, "next_poll_at": sent_at + 1200},
            ],
            response_grace=30,
        )
        # 2nd scheduled poll of 20m command is sent_at + 2400 -> +30s grace = sent_at + 2430 (40m 30s)
        self.assertTrue(dl["extended"])
        self.assertEqual(dl["observation_deadline"], sent_at + 2430)

        now = [sent_at]
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            ledger = ControlLedger(root, clock=lambda: now[0])
            creds = ControlCredentialStore(root, clock=lambda: now[0])
            creds.configure(username="ctrl", password="pw", remember=False)
            creds.record_attestation(
                wlc_id="WLC-1", management_ip="192.0.2.10",
                host_key_fingerprint="SHA256:trustedfp12345678",
                apboot_wired_mac_supported=True, privileged_exec_verified=True, attested_by="admin",
            )
            ctrl = APRebootController(ledger, creds, clock=lambda: now[0])

            # Execute reboot with 20m slow schedule
            appr = ctrl.prepare_approval(_target(observed_at=sent_at), actor="admin")
            sess = _MockControlSession(prompt="WLC-MD1#")
            act = ctrl.execute_reboot(
                approval_id=appr["approval_id"],
                latest_target=_target(observed_at=sent_at),
                actor="admin",
                idempotency_key="idem-fix04-1",
                control_session_factory=lambda *a: sess,
                required_schedules=[
                    {"command": "show ap database long", "interval_seconds": 1200, "next_poll_at": sent_at + 1200},
                ],
            )
            self.assertEqual(act["observation_deadline"], sent_at + 2430)

            # Failover uptime decrease (e.g., 864000 -> 5000s) MUST NOT unlock early because 5000 > elapsed + 60!
            now[0] = sent_at + 180
            still = ctrl.evaluate_observation(
                act["request_id"],
                post_send_obs={
                    "wired_mac": "aa:bb:cc:dd:ee:01",
                    "observed_at": sent_at + 180,
                    "ap_up": True,
                    "uptime_seconds": 5000,
                    "radio_observed": True,
                    "bssid_observed": True,
                },
            )
            self.assertEqual(still["state"], "SENT_OBSERVING")
            self.assertIsNotNone(ledger.active_lock())

            # Missing uptime (firmware without uptime) MUST NOT unlock early!
            still2 = ctrl.evaluate_observation(
                act["request_id"],
                post_send_obs={
                    "wired_mac": "aa:bb:cc:dd:ee:01",
                    "observed_at": sent_at + 200,
                    "ap_up": True,
                    "uptime_seconds": None,
                    "radio_observed": True,
                    "bssid_observed": True,
                },
            )
            self.assertEqual(still2["state"], "SENT_OBSERVING")

            # Past deadline (sent_at + 2430) without valid 3-criteria evidence -> OUTCOME_UNCONFIRMED, lock STILL HELD!
            now[0] = sent_at + 2435
            unconf = ctrl.evaluate_observation(act["request_id"], post_send_obs=None)
            self.assertEqual(unconf["state"], "OUTCOME_UNCONFIRMED")
            self.assertIsNotNone(ledger.active_lock())
            # FIX-02: DB restore MUST be blocked while OUTCOME_UNCONFIRMED!
            with self.assertRaises(ControlRestoreBlocked):
                ledger.begin_restore_fence()

            # Explicit operator confirmation releases lock and writes audit record
            resolved = ctrl.resolve_unconfirmed(
                act["request_id"], actor="admin", confirmation_note="현장 AP 전원·통신 정상 복구 직접 확인",
            )
            self.assertEqual(resolved["state"], "RESOLVED_OPERATOR_CONFIRMED")
            self.assertIsNone(ledger.active_lock())

            # 2. Early unlock when ALL 3 criteria confirmed post-send (even after owner move to WLC-2!)
            now[0] = sent_at + 3000
            appr2 = ctrl.prepare_approval(_target(observed_at=now[0]), actor="admin")
            sess2 = _MockControlSession(prompt="WLC-MD1#")
            act2 = ctrl.execute_reboot(
                approval_id=appr2["approval_id"],
                latest_target=_target(observed_at=now[0]),
                actor="admin",
                idempotency_key="idem-fix04-early",
                control_session_factory=lambda *a: sess2,
            )
            now[0] += 150
            done = ctrl.evaluate_observation(
                act2["request_id"],
                post_send_obs={
                    "wired_mac": "aa:bb:cc:dd:ee:01",
                    "observed_at": now[0],
                    "ap_up": True,
                    "uptime_seconds": 65,  # <= 150 + 60 and < prior_uptime_seconds!
                    "radio_observed": True,
                    "bssid_observed": True,
                    "owner_wlc_id": "WLC-2",  # tracked by wired MAC across owner move!
                },
            )
            self.assertEqual(done["state"], "OBSERVED_REBOOT_COMPLETE")
            self.assertIsNone(ledger.active_lock())

            # 3. Disconnect right after send -> OUTCOME_UNCONFIRMED with 0 auto-retries and lock held!
            now[0] += 200
            appr3 = ctrl.prepare_approval(_target(observed_at=now[0]), actor="admin")
            drop_sess = _MockControlSession(prompt="WLC-MD1#", raise_on_send=TimeoutError("link dropped"))
            act3 = ctrl.execute_reboot(
                approval_id=appr3["approval_id"],
                latest_target=_target(observed_at=now[0]),
                actor="admin",
                idempotency_key="idem-drop-after-send",
                control_session_factory=lambda *a: drop_sess,
            )
            self.assertEqual(act3["state"], "OUTCOME_UNCONFIRMED")
            self.assertEqual(len(drop_sess.sent), 1)  # NEVER retried!
            self.assertTrue(drop_sess.closed)
            self.assertIsNotNone(ledger.active_lock())
            self.assertTrue(ledger.verify_continuity()["ok"])

    def test_v141_12_no_mock_or_sample_db_in_awqm_package(self):
        awqm_dir = Path(__file__).resolve().parent.parent / "awqm"
        for p in awqm_dir.rglob("*"):
            if p.is_file():
                self.assertNotIn(p.suffix.lower(), (".db", ".sqlite", ".sqlite3"), f"unexpected DB file {p}")
                self.assertFalse(p.name.startswith(("mock_", "fake_", "demo_")), f"unexpected mock module {p}")


if __name__ == "__main__":
    unittest.main()
