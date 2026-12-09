"""Phase 3 tests: SSH readiness-based receive loop, non-standard CLI output defense, and --preflight diagnostics."""
import base64
import hashlib
import json
from pathlib import Path
import select
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
import threading
import time
import unittest

from awqm.aos8 import ParseError, associations, inventory, radio_summary
from awqm.cli_response import offline_context
from awqm.client import bss_table
from awqm.controller_resources import CHECKS as RESOURCE_CHECKS, CONTRACT as RESOURCE_CONTRACT
from awqm.device_monitor import DeviceMonitor
from awqm.device_profiles import Profiles
from awqm.device_web import DeviceWeb
from awqm.field_validation import CHECKS as RADIO_CHECKS, preflight_summary
from awqm.live_clients import CHECKS as CLIENT_CHECKS
from awqm.live_neighbors import CHECKS as NEIGHBOR_CHECKS
from awqm.operations import operations_config_summary
from awqm.preflight import evaluate_preflight, format_preflight_text
from awqm.ssh_shell import ShellSession
from awqm.station_validation import CHECKS as STATION_CHECKS
from test_cli_response import InteractiveChannel
from test_scheduler import Clock, Transport
from tools.https_validation import certificate


REPO_ROOT = Path(__file__).resolve().parents[1]
FIXTURES = Path(__file__).resolve().parent / "fixtures" / "aruba_cli"
HOST_KEY = "SHA256:" + base64.b64encode(hashlib.sha256(b"preflight-fixture-key").digest()).decode("ascii").rstrip("=")


class _SocketChannel:
    """Real socketpair-backed channel implementing fileno() + recv_ready() for select() testing."""

    def __init__(self, sock):
        self._sock = sock
        self._sock.setblocking(False)
        self.closed = False

    def fileno(self):
        return self._sock.fileno()

    def recv_ready(self):
        if self.closed:
            return False
        readable, _, _ = select.select([self._sock], [], [], 0)
        return bool(readable)

    def recv(self, size):
        try:
            return self._sock.recv(size)
        except BlockingIOError:
            return b""

    def sendall(self, data):
        raw = data.encode("utf-8") if isinstance(data, str) else data
        self._sock.sendall(raw)

    def close(self):
        self.closed = True
        self._sock.close()


def _write_json(path: Path, data: dict):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def _build_valid_service_root(root: Path, now: int, *, radio_valid_until: int, cert_days_valid: bool = True):
    known = root / "secrets" / "known_hosts"
    known.parent.mkdir(parents=True, exist_ok=True)
    known.write_text("192.0.2.1 ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIFixtureKeyOnly\n", encoding="ascii")
    (root / "secrets" / "wlc1.dpapi").write_bytes(b"fixture")

    _write_json(root / "config" / "service.json", {
        "version": 1,
        "mode": "diagnostic",
        "authorized": True,
        "windows_account": "awqm-svc",
        "site": "lab-site",
        "known_hosts": "secrets/known_hosts",
        "controllers": [
            {"id": "WLC-1", "ip": "192.0.2.1", "username": "svc-readonly", "credential": "secrets/wlc1.dpapi"},
        ],
    })

    radio_record = {
        "controller": "WLC-1",
        "ip": "192.0.2.1",
        "model": "Aruba7240XM",
        "firmware": "8.10.0.24",
        "host_key": HOST_KEY,
        "approved_at": now - 86400,
        "valid_until": radio_valid_until,
        "reviewed_by": "fixture-reviewer",
        "checks": {k: True for k in RADIO_CHECKS},
    }
    _write_json(root / "config" / "radio-validation.json", {
        "version": 1,
        "enabled": True,
        "site": "lab-site",
        "contract": "aos8-radio-v1",
        "controllers": [radio_record],
    })
    radio_tag = hashlib.sha256(
        json.dumps({"site": "lab-site", "contract": "aos8-radio-v1", "record": radio_record},
                   sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()

    client_record = {
        "controller": "WLC-1",
        "radio_tag": radio_tag,
        "approved_at": now - 86400,
        "valid_until": radio_valid_until,
        "automatic": True,
        "reviewed_by": "fixture-reviewer",
        "checks": {k: True for k in CLIENT_CHECKS},
    }
    _write_json(root / "config" / "client-validation.json", {
        "version": 1,
        "enabled": True,
        "site": "lab-site",
        "contract": "aos8-client-table-v1",
        "controllers": [client_record],
    })
    client_tag = hashlib.sha256(
        json.dumps({"site": "lab-site", "contract": "aos8-client-table-v1", "record": client_record},
                   sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()

    _write_json(root / "config" / "neighbor-validation.json", {
        "version": 1,
        "enabled": True,
        "site": "lab-site",
        "contract": "aos8-bssid-neighbors-v1",
        "controllers": [{
            "controller": "WLC-1",
            "radio_tag": radio_tag,
            "approved_at": now - 86400,
            "valid_until": radio_valid_until,
            "automatic": True,
            "timezone_minutes": 540,
            "blocks": [{"band": "5GHz", "raw": "44+", "subchannels": [44, 48]}],
            "reviewed_by": "fixture-reviewer",
            "checks": {k: True for k in NEIGHBOR_CHECKS},
        }],
    })

    _write_json(root / "config" / "station-validation.json", {
        "version": 1,
        "enabled": True,
        "site": "lab-site",
        "contract": "aos8-station-success-retry-v1",
        "controllers": [{
            "controller": "WLC-1",
            "client_tag": client_tag,
            "approved_at": now - 86400,
            "valid_until": radio_valid_until,
            "reviewed_by": "fixture-reviewer",
            "checks": {k: True for k in STATION_CHECKS},
        }],
    })

    _write_json(root / "config" / "resource-validation.json", {
        "version": 1,
        "enabled": True,
        "site": "lab-site",
        "contract": RESOURCE_CONTRACT,
        "controllers": [{
            "controller": "WLC-1",
            "radio_tag": radio_tag,
            "approved_at": now - 86400,
            "valid_until": radio_valid_until,
            "cpu_ids": [0, 1],
            "reviewed_by": "fixture-reviewer",
            "checks": {k: True for k in RESOURCE_CHECKS},
        }],
    })

    _write_json(root / "config" / "manual-detail.json", {
        "version": 1,
        "enabled": True,
        "authorized": True,
    })

    if cert_days_valid:
        cert, key = certificate(root / "secrets")
        _write_json(root / "config" / "web.json", {
            "version": 1,
            "enabled": True,
            "authorized": True,
            "bind": "127.0.0.1",
            "hostname": "127.0.0.1",
            "port": 8443,
            "allowed_cidrs": ["127.0.0.1/32"],
            "auth_controller": "WLC-1",
            "cert": f"secrets/{cert.name}",
            "key": f"secrets/{key.name}",
            "roles": {"ops-user": "operator"},
        })


class Phase3CompatAndPreflightTests(unittest.TestCase):
    def test_ssh_receive_uses_select_readiness_on_real_fd_channel(self):
        client_sock, peer_sock = socket.socketpair()
        channel = _SocketChannel(client_sock)
        session = ShellSession(Transport(channel))
        self.addCleanup(session.close)
        self.addCleanup(peer_sock.close)

        def responder():
            peer_sock.sendall(b"(LAB-WLC) > ")
            req = peer_sock.recv(1024)
            if req == b"show cpuload\n":
                # Small delay shorter than old 40ms polling; select() wakes immediately.
                time.sleep(0.005)
                peer_sock.sendall(b"show cpuload\r\nuser 12%, system 8%, idle 80%\r\n(LAB-WLC) > ")

        t = threading.Thread(target=responder, daemon=True)
        t.start()
        session.open()
        started = time.monotonic()
        reply = session.run_response("show cpuload", timeout=2.0, idle_timeout=1.0)
        elapsed = time.monotonic() - started
        t.join(timeout=2)
        self.assertEqual(reply.text, "user 12%, system 8%, idle 80%")
        self.assertLess(elapsed, 0.5)

    def test_ssh_receive_adaptive_backoff_fallback_and_async_syslog_before_command(self):
        sleeps = []
        clock = Clock()

        def recording_sleep(delay):
            sleeps.append(delay)
            clock.sleep(delay)

        pending = [b"show cpuload\r\nuser 10%, system 5%, idle 85%\r\n(LAB) > "]
        wait_ticks = [0]
        sent_command = [False]

        class DelayedChannel(InteractiveChannel):
            def sendall(self, data):
                text = data.decode() if isinstance(data, bytes) else data
                if text == "show cpuload\n":
                    sent_command[0] = True
                super().sendall(data)

            def recv_ready(self):
                if self.chunks:
                    return True
                if not sent_command[0]:
                    return False
                if wait_ticks[0] < 3 and pending:
                    wait_ticks[0] += 1
                    return False
                if pending:
                    self.chunks.append(pending.pop(0))
                    return True
                return False

        dchan = DelayedChannel([b"(LAB) > "], {})
        session = ShellSession(Transport(dchan), clock.now, recording_sleep)
        self.addCleanup(session.close)
        session.open()
        sleeps.clear()
        # Inject a complete async syslog line into the idle buffer BEFORE the next command.
        dchan.chunks = [b"Dec  6 14:22:01 :304001: <WARN> |AP LAB-AP-01| stm: async notice\r\n"]
        reply = session.run_response("show cpuload", timeout=2.0, idle_timeout=1.0)
        self.assertEqual(reply.text, "user 10%, system 5%, idle 85%")
        # Adaptive backoff started smaller than fixed 0.02s polling.
        self.assertTrue(any(d < 0.02 for d in sleeps))

    def test_non_standard_cli_fixtures_long_ap_special_ssid_and_mid_output_syslog(self):
        # 1. Long AP names (52 chars) preserved intact.
        radio_rows = radio_summary((FIXTURES / "radio_long_ap_name_01.txt").read_text(encoding="utf-8"))
        self.assertEqual(len(radio_rows), 2)
        self.assertEqual(radio_rows[0]["name"], "BLDG-NORTH-FLOOR12-WING-EAST-CONFERENCE-ROOM-AP-0042")
        self.assertEqual(radio_rows[1]["name"], "CAMPUS-LAB-ANNEX-03-RACK-B-EDGE-CORRIDOR-AP-0099")

        db_rows = inventory((FIXTURES / "db_long_ap_name_01.txt").read_text(encoding="utf-8"))
        self.assertEqual([r["name"] for r in db_rows], [
            "BLDG-NORTH-FLOOR12-WING-EAST-CONFERENCE-ROOM-AP-0042",
            "CAMPUS-LAB-ANNEX-03-RACK-B-EDGE-CORRIDOR-AP-0099",
        ])

        # Overlong AP name overflowing column delimiter fails closed.
        with self.assertRaises(ParseError) as overflow_err:
            inventory((FIXTURES / "db_long_ap_overflow_neg_01.txt").read_text(encoding="utf-8"))
        self.assertEqual(overflow_err.exception.code, "AMBIGUOUS_COLUMN_BOUNDARY")

        # 2. SSIDs with spaces and special chars preserved intact.
        bss_rows = bss_table((FIXTURES / "bss_special_ssid_01.txt").read_text(encoding="utf-8"))
        self.assertEqual([r["ssid"] for r in bss_rows], ["Corp Guest Wi-Fi (2F)", "Lab_Dev #1 & IoT-5G"])

        assoc_rows = associations((FIXTURES / "assoc_special_ssid_01.txt").read_text(encoding="utf-8"))
        self.assertEqual([r["ssid"] for r in assoc_rows], ["Corp Guest Wi-Fi (2F)", "Cafe & Lounge [Staff]"])

        # 3. Mid-output async syslog and console banner fail closed (never corrupt rows).
        ctx_radio = offline_context("show ap radio-summary")
        with self.assertRaises(ParseError) as syslog_err:
            radio_summary((FIXTURES / "radio_async_syslog_neg_01.txt").read_text(encoding="utf-8"), context=ctx_radio)
        self.assertEqual(syslog_err.exception.code, "TABLE_ROW_COUNT_MISMATCH")

        ctx_assoc = offline_context("show ap association")
        with self.assertRaises(ParseError) as banner_err:
            associations((FIXTURES / "assoc_async_banner_neg_01.txt").read_text(encoding="utf-8"), context=ctx_assoc)
        self.assertEqual(banner_err.exception.code, "TABLE_ROW_COUNT_MISMATCH")

    def test_preflight_validates_active_expiring_expired_disabled_and_invalid_manifests(self):
        now = int(time.time())
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Missing optional manifests select automatic observation without attesting a device.
            empty = evaluate_preflight(root, now=now)
            self.assertEqual(empty["summary"]["overall"], "ok")
            self.assertEqual(empty["service_config"]["status"], "missing")
            for entry in empty["checks"]:
                if entry["id"] == "web_config":
                    self.assertEqual(entry["disabled_reason"], "file_missing")
                    continue
                self.assertEqual(entry["status"], "automatic", entry["id"])
                self.assertFalse(entry["present"])
                self.assertFalse(entry["valid"])
                self.assertIsNone(entry["disabled_reason"])
                self.assertEqual(entry["active_controllers"], 0)
                self.assertIn("현장 미검증", entry["detail"])
            self.assertEqual(empty["summary"]["automatic"], len(empty["checks"]) - 1)
            self.assertFalse(empty["field_validated"])
            self.assertNotIn("기본 비활성", format_preflight_text(empty))
            _write_json(root / "config" / "radio-validation.json", {"version": 1, "enabled": False})
            limited = {c["id"]: c for c in evaluate_preflight(root, now=now)["checks"]}
            self.assertEqual(limited["radio_validation"]["status"], "disabled")
            self.assertEqual(limited["client_validation"]["status"], "disabled")
            self.assertEqual(limited["station_validation"]["status"], "disabled")
            self.assertEqual(limited["manual_detail"]["status"], "disabled")

            # Fully valid active approvals + web cert (fixture cert is 1h -> expiring_soon warning).
            _build_valid_service_root(root, now, radio_valid_until=now + 60 * 86400)
            active_report = preflight_summary(root, now=now)
            self.assertEqual(active_report, operations_config_summary(root, now=now))
            self.assertIn(active_report["summary"]["overall"], ("ok", "warning"))
            by_id = {c["id"]: c for c in active_report["checks"]}
            for key in ("radio_validation", "client_validation",
                        "neighbor_validation", "station_validation", "resource_validation", "manual_detail"):
                self.assertEqual(by_id[key]["status"], "active", key)
                self.assertTrue(by_id[key]["valid"], key)
                self.assertFalse(by_id[key]["expired"], key)
            self.assertIn(by_id["web_config"]["status"], ("active", "expiring_soon"))
            self.assertTrue(by_id["web_config"]["valid"])

            # Privacy check: never expose IP, host key fingerprint, or reviewer string in report/text.
            rendered = json.dumps(active_report, ensure_ascii=False) + "\n" + format_preflight_text(active_report)
            self.assertNotIn("192.0.2.1", rendered)
            self.assertNotIn(HOST_KEY, rendered)
            self.assertNotIn("fixture-reviewer", rendered)
            self.assertNotIn("svc-readonly", rendered)

            # Expiring soon (5 days left) -> warning.
            _build_valid_service_root(root, now, radio_valid_until=now + 5 * 86400)
            soon_report = evaluate_preflight(root, now=now)
            self.assertEqual(soon_report["summary"]["overall"], "warning")
            soon_by_id = {c["id"]: c for c in soon_report["checks"]}
            self.assertEqual(soon_by_id["radio_validation"]["status"], "expiring_soon")
            self.assertEqual(soon_by_id["radio_validation"]["days_remaining"], 5)

            # Expired radio approval cascades dependency_inactive to dependent approvals -> error.
            _build_valid_service_root(root, now, radio_valid_until=now - 60)
            exp_report = evaluate_preflight(root, now=now)
            self.assertEqual(exp_report["summary"]["overall"], "error")
            exp_by_id = {c["id"]: c for c in exp_report["checks"]}
            self.assertEqual(exp_by_id["radio_validation"]["status"], "expired")
            self.assertTrue(exp_by_id["radio_validation"]["expired"])
            self.assertEqual(exp_by_id["radio_validation"]["disabled_reason"], "expired")
            self.assertEqual(exp_by_id["client_validation"]["status"], "dependency_inactive")
            self.assertEqual(exp_by_id["neighbor_validation"]["status"], "dependency_inactive")
            self.assertEqual(exp_by_id["resource_validation"]["status"], "dependency_inactive")

            # Explicitly disabled & invalid JSON reporting.
            _write_json(root / "config" / "neighbor-validation.json", {"version": 1, "enabled": False})
            (root / "config" / "resource-validation.json").write_text("{broken-json", encoding="utf-8")
            mixed = evaluate_preflight(root, now=now)
            mixed_by_id = {c["id"]: c for c in mixed["checks"]}
            self.assertEqual(mixed_by_id["neighbor_validation"]["status"], "disabled")
            self.assertEqual(mixed_by_id["neighbor_validation"]["disabled_reason"], "explicitly_disabled")
            self.assertEqual(mixed_by_id["resource_validation"]["status"], "invalid")
            self.assertEqual(mixed_by_id["resource_validation"]["disabled_reason"], "invalid_json")

    def test_launcher_preflight_cli_and_operations_api(self):
        now = int(time.time())
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            _build_valid_service_root(root, now, radio_valid_until=now + 60 * 86400)
            ok_proc = subprocess.run(
                [sys.executable, str(REPO_ROOT / "launcher.py"), "--preflight", "--root", str(root), "--json"],
                cwd=REPO_ROOT, capture_output=True, text=True, encoding="utf-8", check=False,
            )
            self.assertEqual(ok_proc.returncode, 0, ok_proc.stderr)
            payload = json.loads(ok_proc.stdout)
            self.assertIn(payload["summary"]["overall"], ("ok", "warning"))

            # Human-readable mode also succeeds cleanly.
            txt_proc = subprocess.run(
                [sys.executable, str(REPO_ROOT / "launcher.py"), "--preflight", "--root", str(root)],
                cwd=REPO_ROOT, capture_output=True, text=True, encoding="utf-8", check=False,
            )
            self.assertEqual(txt_proc.returncode, 0, txt_proc.stderr)
            self.assertIn("AWQM 수집 설정 프리플라이트 진단", txt_proc.stdout)

            # Corrupt manifest yields exit code 2.
            (root / "config" / "client-validation.json").write_text('{"version": 99}', encoding="utf-8")
            err_proc = subprocess.run(
                [sys.executable, str(REPO_ROOT / "launcher.py"), "--preflight", "--root", str(root), "--json"],
                cwd=REPO_ROOT, capture_output=True, text=True, encoding="utf-8", check=False,
            )
            self.assertEqual(err_proc.returncode, 2)
            err_payload = json.loads(err_proc.stdout)
            self.assertEqual(err_payload["summary"]["overall"], "error")

            # Desktop operations summary API exposes /api/operations/preflight cleanly.
            desktop_root = Path(tmp) / "desktop"
            web = DeviceWeb(Profiles(desktop_root), DeviceMonitor(lambda *a, **k: None))
            try:
                status, data = web.operations.dispatch({"source": "/api/operations/preflight"})
                self.assertEqual(status, 200)
                self.assertEqual(data["summary"]["overall"], "ok")
                self.assertIn("checks", data)
            finally:
                web.close()


if __name__ == "__main__":
    unittest.main()
