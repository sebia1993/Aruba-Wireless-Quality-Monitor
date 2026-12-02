import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

from awqm import aos8
from awqm.cli_capabilities import matrix as cli_capabilities_matrix
from awqm.cli_response import (
    ALLOWED_DIAGNOSTIC_KEYS,
    FAILURE_SHAPES,
    FAILURE_STAGES,
    MAX_DIAGNOSTICS_BYTES,
    MAX_POSITION_ITEMS,
    PARSE_REASON_LABELS,
    TABLE_BLOCK_EVIDENCE,
    WARNING_REASON_LABELS,
    CliReply,
    ParseContext,
    ParseDiagnostics,
    ReceiveEvidence,
    offline_context,
    sanitize_diagnostics,
    synthetic_context,
)
from awqm.cli_tables import RADIO_SUMMARY_POLICY, TableScanError, parse_cli_table
from awqm.client import bss_table
from awqm.device_monitor import DeviceMonitor
from awqm.device_profiles import Profiles
from awqm.device_web import DeviceWeb
from awqm.diagnostic import collect_readings
from awqm.ssh_shell import ShellError
from awqm.worker import ControllerWorker

REPO_ROOT = Path(__file__).resolve().parents[1]
FIXTURES = REPO_ROOT / "tests" / "fixtures" / "aruba_cli"

SECRETS = (
    "198.51.100.77",
    "02:de:ad:be:ef:99",
    "SECRET-AP-MARKER-99",
    "CORP-SECRET-SSID-42",
    "admin-secret-user",
    "pw-secret",
    "RAW-PAYLOAD-LEAK-TOKEN",
)


def _assert_clean_diagnostics(test: unittest.TestCase, diag: dict, extra_secrets=()):
    test.assertIsInstance(diag, dict)
    test.assertEqual(set(diag.keys()), ALLOWED_DIAGNOSTIC_KEYS)
    test.assertIs(diag["field_validated"], False)
    serialized = json.dumps(diag, ensure_ascii=False)
    test.assertLessEqual(len(serialized.encode("utf-8")), MAX_DIAGNOSTICS_BYTES)
    test.assertLessEqual(len(diag["title_line_numbers"]), MAX_POSITION_ITEMS)
    for marker in (*SECRETS, *extra_secrets):
        test.assertNotIn(marker, serialized)


class _DummySession:
    def __init__(self, responses):
        self._responses = responses
        self.closed = False

    def open(self):
        pass

    def close(self):
        self.closed = True

    def run_response(self, name, *, target=None, timeout=30, idle_timeout=10):
        item = self._responses[name]
        if isinstance(item, Exception):
            raise item
        return item

    def run(self, name, *, target=None, timeout=30, idle_timeout=10):
        return self.run_response(name, target=target, timeout=timeout, idle_timeout=idle_timeout).text


class CliParseDiagnosticsTests(unittest.TestCase):
    def test_table_block_evidence_is_optional_and_limited_to_multiple_tables(self):
        kinds = ("before_target", "same_header_at_page", "same_header_without_page",
                 "different_header_at_page", "different_header_without_page")
        for kind in kinds:
            source = {"reason_code": "MULTIPLE_TABLE_BLOCKS", "table_block_evidence": kind}
            self.assertEqual(sanitize_diagnostics(source).get("table_block_evidence"), kind)
            self.assertEqual(ParseDiagnostics(**source).to_dict()["table_block_evidence"], kind)
        for reason, value in ((None, kinds[0]), ("TABLE_ROW_LAYOUT", kinds[1]),
                              ("MULTIPLE_TABLE_BLOCKS", SECRETS[0]), ("MULTIPLE_TABLE_BLOCKS", [kinds[0]]),
                              ("MULTIPLE_TABLE_BLOCKS", "__proto__")):
            diag = sanitize_diagnostics({"reason_code": reason, "table_block_evidence": value})
            _assert_clean_diagnostics(self, diag)
            self.assertIsNone(diag["table_block_evidence"])
        self.assertIsNone(sanitize_diagnostics({"reason_code": "MULTIPLE_TABLE_BLOCKS"})["table_block_evidence"])

    def test_failure_location_is_structural_and_optional_for_older_results(self):
        fields = ("failure_line", "failure_stage", "failure_shape")
        failure = {"reason_code": "TABLE_ROW_LAYOUT", "failure_line": 9,
                   "failure_stage": "data", "failure_shape": "empty_first_column"}
        cleaned = sanitize_diagnostics(failure)
        self.assertEqual(tuple(cleaned.get(k) for k in fields), (9, "data", "empty_first_column"))
        for invalid_line in (True, "10", -1, 0, 16_000_002):
            dirty = {**failure, "failure_line": invalid_line, "failure_stage": SECRETS[0],
                     "failure_shape": [SECRETS[1]]}
            sanitized = sanitize_diagnostics(dirty)
            _assert_clean_diagnostics(self, sanitized)
            self.assertEqual(tuple(sanitized[k] for k in fields), (None,) * 3)
        for record in ({"reason_code": "TABLE_ROW_LAYOUT"}, {**failure, "reason_code": None}):
            self.assertEqual(tuple(sanitize_diagnostics(record)[k] for k in fields), (None,) * 3)

    def test_diagnostics_contain_no_identifiers_or_raw(self):
        # 1. Direct sanitize_diagnostics with adversarial / secret inputs
        dirty = {
            "parser_contract": "SECRET-AP-MARKER-99 invalid contract!",
            "command_key": "show ap radio-summary; RAW-PAYLOAD-LEAK-TOKEN",
            "reason_code": "RAW-PAYLOAD-LEAK-TOKEN",
            "warning_codes": ["BSS_SECONDARY_TOTAL_MISMATCH", "CORP-SECRET-SSID-42"],
            "title_count": 3,
            "title_line_numbers": [1, 5, "198.51.100.77", -2],
            "raw": "02:de:ad:be:ef:99 admin-secret-user",
            "hostname": "SECRET-AP-MARKER-99",
            "field_validated": True,
        }
        cleaned = sanitize_diagnostics(dirty)
        _assert_clean_diagnostics(self, cleaned)
        self.assertEqual(cleaned["parser_contract"], "")
        self.assertEqual(cleaned["command_key"], "")
        self.assertIsNone(cleaned["reason_code"])
        self.assertEqual(cleaned["warning_codes"], ["BSS_SECONDARY_TOTAL_MISMATCH"])
        self.assertEqual(cleaned["title_line_numbers"], [1, 5])

        # 2. Direct parser success & failure with secrets embedded in CLI payload
        secret_radio = (
            "APs Radios information\n"
            "----------------------\n"
            "Name                 Group      AP Type  IP Address     Band  Mode    EIRP/MaxEIRP  NF/U/I      TD           TM                 TC\n"
            "----                 -----      -------  ----------     ----  ----    ------------  ------      --           --                 --\n"
            "SECRET-AP-MARKER-99  LAB-GROUP  535      198.51.100.77  2.4   AP:1    18.0/24.0     -96/ 67/ 5  0/0/0/0/0/0  33/33/33/32/32/32  0/0/0/0/0/0\n"
            "SECRET-AP-MARKER-99  LAB-GROUP  535      198.51.100.77  5     AP:44+  21.0/24.0     -95/ 27/ 3  4/3/5/4/3/4  12/11/12/12/12/11  1/1/1/1/1/1\n"
            "LAB-AP-02            LAB-GROUP  635      192.0.2.12     6     AP:37S  15.0/21.8     -94/ 12/ 0  0/0/0/0/0/0  2/2/2/2/2/2        0/0/0/0/0/0\n"
            "Total Radios:3\n"
        )
        ctx_ok = offline_context("show ap radio-summary", received_bytes=len(secret_radio.encode()))
        rows = aos8.radio_summary(secret_radio, context=ctx_ok)
        self.assertEqual(len(rows), 3)
        _assert_clean_diagnostics(self, ctx_ok.diagnostics.to_dict())

        bad_bss = (
            "Aruba AP BSS Table\n"
            "------------------\n"
            "bss                ess                  port  ip             phy\n"
            "---                ---                  ----  --             ---\n"
            "02:de:ad:be:ef:99  CORP-SECRET-SSID-42  ?/?   198.51.100.77  a-HT  RAW-PAYLOAD-LEAK-TOKEN\n"
        )
        ctx_bad = offline_context("show ap bss-table", received_bytes=len(bad_bss.encode()))
        with self.assertRaises(aos8.ParseError) as cm:
            bss_table(bad_bss, context=ctx_bad)
        self.assertIsNotNone(cm.exception.diagnostics)
        _assert_clean_diagnostics(self, cm.exception.diagnostics.to_dict())
        _assert_clean_diagnostics(self, ctx_bad.diagnostics.to_dict())
        location_keys = ("failure_stage", "failure_line", "failure_shape")
        bad_diag = ctx_bad.diagnostics.to_dict()
        failure_location = tuple(bad_diag[key] for key in location_keys)
        self.assertIn(failure_location[0], FAILURE_STAGES)
        self.assertIn(failure_location[2], FAILURE_SHAPES)

        bad_cpu = "RAW-PAYLOAD-LEAK-TOKEN admin-secret-user 198.51.100.77"
        ctx_cpu = offline_context("show cpuload", received_bytes=len(bad_cpu.encode()))
        with self.assertRaises(aos8.ParseError) as cpu_cm:
            aos8.cpu_load(bad_cpu, context=ctx_cpu)
        _assert_clean_diagnostics(self, cpu_cm.exception.diagnostics.to_dict())

        # 3. Local diagnostic.collect_readings (parsed + parse_error + transport_error with secret exception text)
        cpu_txt = (FIXTURES / "cpu_normal_01.txt").read_text(encoding="utf-8")
        active_txt = (FIXTURES / "active_6ghz_sparse_01.txt").read_text(encoding="utf-8")
        inv_txt = (FIXTURES / "db_long_normal_01.txt").read_text(encoding="utf-8")
        assoc_txt = (
            "Association Table\n"
            "-----------------\n"
            "Name                 bssid              mac                auth  assoc  essid                Flags\n"
            "----                 -----              ---                ----  -----  -----                -----\n"
            "SECRET-AP-MARKER-99  02:00:00:00:00:01  02:de:ad:be:ef:99  y     y      CORP-SECRET-SSID-42  W\n"
            "Num Clients:1\n"
        )
        def _reply(cmd, txt):
            return CliReply(
                text=txt,
                evidence=ReceiveEvidence(
                    command_key=cmd, source="ssh", received_bytes=len(txt.encode()),
                    elapsed_ms=12, prompt_status="matched", echo_status="matched",
                    no_paging_status="completed_no_error",
                ),
            )
        session = _DummySession({
            "show hostname": _reply("show hostname", "Hostname is SECRET-AP-MARKER-99\n"),
            "show cpuload": _reply("show cpuload", cpu_txt),
            "show ap radio-summary": _reply("show ap radio-summary", secret_radio),
            "show ap active details": _reply("show ap active details", active_txt),
            "show ap database long": _reply("show ap database long", inv_txt),
            "show ap association": _reply("show ap association", assoc_txt),
            "show ap bss-table": _reply("show ap bss-table", bad_bss),
        })
        _, _, out_list = collect_readings(session, wall=lambda: 1700000100)
        readings = {entry["command"]: entry for entry in out_list}
        for cmd, entry in readings.items():
            _assert_clean_diagnostics(self, entry["diagnostics"])
        self.assertEqual(readings["show ap bss-table"]["status"], "parse_error")
        self.assertEqual(tuple(readings["show ap bss-table"]["diagnostics"][key] for key in location_keys),
                         failure_location)

        # Transport error containing secret text in ShellError message
        err_session = _DummySession({
            "show cpuload": _reply("show cpuload", cpu_txt),
            "show ap radio-summary": ShellError(
                "mixed output from 198.51.100.77 RAW-PAYLOAD-LEAK-TOKEN admin-secret-user",
                reason_code="CLI_RESPONSE_MIXED",
                diagnostics=ParseDiagnostics(
                    command_key="show ap radio-summary",
                    reason_code="CLI_RESPONSE_MIXED",
                    prompt_status="lost",
                    echo_status="mismatch",
                    source_kind="ssh",
                ),
            ),
        })
        _, _, err_out = collect_readings(err_session, wall=lambda: 1700000100)
        err_readings = {entry["command"]: entry for entry in err_out}
        self.assertEqual(err_readings["show ap radio-summary"]["reason_code"], "CLI_RESPONSE_MIXED")
        _assert_clean_diagnostics(self, err_readings["show ap radio-summary"]["diagnostics"])

        # 4. Worker + cli_capabilities projection
        now_val = 1700000100
        worker = ControllerWorker(
            "WLC-1",
            lambda: session,
            lambda: now_val,
            lambda: now_val,
            mode="standard",
            enable_bss=True,
        )
        for _ in range(6):
            worker.tick()
        self.assertIn("show ap radio-summary", worker.outcomes)
        for cmd, outcome in worker.outcomes.items():
            _assert_clean_diagnostics(self, outcome.diagnostics)
        caps = cli_capabilities_matrix(worker)
        diag_entries = [entry for entry in caps if entry["diagnostics"] is not None]
        self.assertGreaterEqual(len(diag_entries), 5)
        for entry in diag_entries:
            _assert_clean_diagnostics(self, entry["diagnostics"])
        bss = next(entry["diagnostics"] for entry in diag_entries if entry["command"] == "show ap bss-table")
        self.assertEqual(tuple(bss[key] for key in location_keys), failure_location)

        # 5. DeviceMonitor + DeviceWeb snapshot sanitization
        with tempfile.TemporaryDirectory() as tmp:
            profiles = Profiles(tmp)
            profiles.configure_shared("admin-secret-user", "pw-secret", False, ["198.51.100.77"])
            profile = profiles.list()[0]
            monitor = DeviceMonitor(
                session_factory=lambda device, password, *, stopped: session,
                interval=600,
            )
            monitor.start(profile, "pw-secret", once=True).result(timeout=5)
            import time
            deadline = time.monotonic() + 5
            while monitor.state(profile.id).get("running") and time.monotonic() < deadline:
                time.sleep(0.01)
            state = monitor.state(profile.id)
            self.assertGreaterEqual(len(state["sources"]), 6)
            for src in state["sources"]:
                _assert_clean_diagnostics(self, src["diagnostics"])
            web = DeviceWeb(profiles, monitor)
            try:
                snap = web._snapshot(profile.id, "Radio", 0)
                self.assertGreaterEqual(len(snap["slots"][0]["sources"]), 6)
                for src in snap["slots"][0]["sources"]:
                    _assert_clean_diagnostics(self, src["diagnostics"])
                failed = next(src for src in snap["slots"][0]["sources"] if src["command"] == "show ap bss-table")
                self.assertEqual(tuple(failed["diagnostics"][key] for key in location_keys), failure_location)
            finally:
                web.close()
                monitor.close()

            # Also verify DeviceWeb defensively strips poisoned keys if a monitor supplies dirty diagnostics
            class _PoisonMonitor:
                def state(self, slot):
                    return {
                        "sources": [{
                            "command": "show ap radio-summary",
                            "label": "Radio",
                            "status": "parse_error",
                            "reason_code": "RAW-PAYLOAD-LEAK-TOKEN",
                            "diagnostics": dict(dirty),
                        }],
                        "tables": {},
                    }
                def ownership_state(self):
                    return "idle"
                def close(self):
                    pass

            poison_web = DeviceWeb(profiles, _PoisonMonitor())
            try:
                poison_snap = poison_web._snapshot(profile.id, "Radio", 0)
                src0 = poison_snap["slots"][0]["sources"][0]
                self.assertIsNone(src0["reason_code"])
                _assert_clean_diagnostics(self, src0["diagnostics"])
            finally:
                poison_web.close()

    def test_diagnostics_size_and_position_limits(self):
        # Direct ParseDiagnostics with 35 title line numbers
        diag = ParseDiagnostics(
            parser_contract="aos8_radio_summary_v2",
            command_key="show ap radio-summary",
            reason_code="TABLE_TITLE_AMBIGUOUS",
            title_count=35,
            title_line_numbers=tuple(range(1, 36)),
            header_count=35,
            header_column_count=11,
            page_transition_count=34,
            repeated_headers_accepted=34,
            received_row_count=350,
            primary_footer_count=1,
            declared_row_count=350,
            prompt_status="matched",
            echo_status="matched",
            no_paging_status="denied",
            received_bytes=123456,
            elapsed_ms=250,
            attempt_at=1700000000,
            last_success_at=1700000000,
            source_kind="synthetic",
        )
        out = diag.to_dict()
        self.assertEqual(out["title_count"], 35)
        self.assertEqual(len(out["title_line_numbers"]), MAX_POSITION_ITEMS)
        self.assertEqual(out["title_line_numbers"], list(range(1, 21)))
        self.assertLessEqual(len(json.dumps(out).encode("utf-8")), MAX_DIAGNOSTICS_BYTES)

        # End-to-end 25-page synthetic radio summary through aos8.radio_summary / parse_cli_table
        header_block = (
            "APs Radios information\n"
            "----------------------\n"
            "Name       Group      AP Type  IP Address    Band  Mode    EIRP/MaxEIRP  NF/U/I      TD           TM                 TC\n"
            "----       -----      -------  ----------    ----  ----    ------------  ------      --           --                 --\n"
        )
        parts = []
        offsets = []
        pos = 0
        for idx in range(25):
            if idx > 0:
                offsets.append(pos)
            row = (
                f"LAB-AP-{idx:02d}  LAB-GROUP  535      192.0.2.{idx+1:<4d}  5     AP:44+  21.0/24.0     -95/ 27/ 3  4/3/5/4/3/4  12/11/12/12/12/11  1/1/1/1/1/1\n"
            )
            chunk = header_block + row
            parts.append(chunk)
            pos += len(chunk)
        parts.append("Total Radios:25\n")
        text = "".join(parts)

        ctx = synthetic_context(
            "show ap radio-summary",
            pager_break_offsets=tuple(offsets),
            prompt_status="matched",
            echo_status="matched",
            no_paging_status="denied",
        )
        rows = aos8.radio_summary(text, context=ctx)
        self.assertEqual(len(rows), 25)
        d = ctx.diagnostics.to_dict()
        self.assertEqual(d["title_count"], 25)
        self.assertEqual(d["repeated_headers_accepted"], 24)
        self.assertEqual(len(d["title_line_numbers"]), MAX_POSITION_ITEMS)
        self.assertLessEqual(len(json.dumps(d).encode("utf-8")), MAX_DIAGNOSTICS_BYTES)

        # Same 25-header text without pager offsets must fail closed and cap positions at 20
        ctx_unconfirmed = offline_context("show ap radio-summary")
        with self.assertRaises(aos8.ParseError) as cm:
            aos8.radio_summary(text, context=ctx_unconfirmed)
        self.assertEqual(cm.exception.code, "TABLE_TITLE_AMBIGUOUS")
        d_fail = cm.exception.diagnostics.to_dict()
        self.assertEqual(d_fail["title_count"], 25)
        self.assertEqual(len(d_fail["title_line_numbers"]), MAX_POSITION_ITEMS)
        self.assertLessEqual(len(json.dumps(d_fail).encode("utf-8")), MAX_DIAGNOSTICS_BYTES)

    def test_probe_preserves_exit_codes_and_verification_flags(self):
        manifest = json.loads((FIXTURES / "manifest.json").read_text(encoding="utf-8"))
        by_id = {entry["id"]: entry for entry in manifest["fixtures"]}
        cases = [
            ("cpu", "cpu_normal_01", "cpu_percent"),
            ("radio", "radio_doc_01", "count"),
            ("active", "active_6ghz_sparse_01", "count"),
            ("inventory", "db_long_normal_01", "count"),
            ("association", "assoc_normal_01", "count"),
            ("bss", "bss_89_810_01", "count"),
        ]
        for kind, fid, key in cases:
            entry = by_id[fid]
            expected = entry["expected_cpu_percent"] if key == "cpu_percent" else entry["expected_count"]
            fpath = FIXTURES / entry["file"]
            with self.subTest(kind=kind, diagnostics=False):
                proc = subprocess.run(
                    [sys.executable, "-m", "awqm.probe", kind, str(fpath)],
                    cwd=REPO_ROOT, capture_output=True, text=True, encoding="utf-8", check=False,
                )
                self.assertEqual(proc.returncode, 0, proc.stderr)
                payload = json.loads(proc.stdout)
                self.assertEqual(payload["status"], "parsed")
                self.assertEqual(payload["kind"], kind)
                self.assertEqual(payload[key], expected)
                self.assertIs(payload["field_validated"], False)
                self.assertNotIn("diagnostics", payload)

            with self.subTest(kind=kind, diagnostics=True):
                proc = subprocess.run(
                    [sys.executable, "-m", "awqm.probe", kind, str(fpath), "--diagnostics"],
                    cwd=REPO_ROOT, capture_output=True, text=True, encoding="utf-8", check=False,
                )
                self.assertEqual(proc.returncode, 0, proc.stderr)
                payload = json.loads(proc.stdout)
                self.assertEqual(payload["status"], "parsed")
                self.assertEqual(payload["kind"], kind)
                self.assertEqual(payload[key], expected)
                self.assertIs(payload["field_validated"], False)
                _assert_clean_diagnostics(
                    self,
                    payload["diagnostics"],
                    extra_secrets=("LAB-AP", "LAB-SSID", "192.0.2.", "02:00:00"),
                )
                self.assertEqual(payload["diagnostics"]["source_kind"], "offline")

        # Parse failure with --diagnostics: exit code 2, valid raw-free JSON, no secret/path leakage
        with tempfile.TemporaryDirectory() as tmp:
            no_footer = (
                "APs Radios information\n"
                "----------------------\n"
                "Name                 Group      AP Type  IP Address     Band  Mode    EIRP/MaxEIRP  NF/U/I      TD           TM                 TC\n"
                "----                 -----      -------  ----------     ----  ----    ------------  ------      --           --                 --\n"
                "SECRET-AP-MARKER-99  LAB-GROUP  535      198.51.100.77  5     AP:44+  21.0/24.0     -95/ 27/ 3  4/3/5/4/3/4  12/11/12/12/12/11  1/1/1/1/1/1\n"
            )
            secret_file = Path(tmp) / "SECRET-AP-MARKER-99-capture.txt"
            secret_file.write_text(no_footer, encoding="utf-8")
            proc = subprocess.run(
                [sys.executable, "-m", "awqm.probe", "radio", str(secret_file), "--diagnostics"],
                cwd=REPO_ROOT, capture_output=True, text=True, encoding="utf-8", check=False,
            )
            self.assertEqual(proc.returncode, 2)
            payload = json.loads(proc.stdout)
            self.assertEqual(payload["status"], "parse_error")
            self.assertEqual(payload["reason_code"], "TABLE_FOOTER_MISSING")
            self.assertIs(payload["field_validated"], False)
            _assert_clean_diagnostics(self, payload["diagnostics"])
            combined = proc.stdout + proc.stderr
            for marker in SECRETS:
                self.assertNotIn(marker, combined)
            self.assertNotIn(str(secret_file), combined)

            # Without --diagnostics: still exit 2
            proc_plain = subprocess.run(
                [sys.executable, "-m", "awqm.probe", "radio", str(secret_file)],
                cwd=REPO_ROOT, capture_output=True, text=True, encoding="utf-8", check=False,
            )
            self.assertEqual(proc_plain.returncode, 2)

            # Missing file with secret filename + --diagnostics: exit 2, raw-free JSON, no filename leak
            missing = Path(tmp) / "admin-secret-user-198.51.100.77.txt"
            proc_missing = subprocess.run(
                [sys.executable, "-m", "awqm.probe", "radio", str(missing), "--diagnostics"],
                cwd=REPO_ROOT, capture_output=True, text=True, encoding="utf-8", check=False,
            )
            self.assertEqual(proc_missing.returncode, 2)
            payload_m = json.loads(proc_missing.stdout)
            self.assertEqual(payload_m["status"], "parse_error")
            self.assertEqual(payload_m["reason_code"], "RESPONSE_INVALID")
            self.assertIs(payload_m["field_validated"], False)
            _assert_clean_diagnostics(self, payload_m["diagnostics"])
            self.assertNotIn("admin-secret-user", proc_missing.stdout + proc_missing.stderr)
            self.assertNotIn("198.51.100.77", proc_missing.stdout + proc_missing.stderr)

    def test_reason_codes_registered_across_backend_and_ui(self):
        devices_js = (REPO_ROOT / "awqm" / "static" / "devices.js").read_text(encoding="utf-8")
        diagnostic_js = (REPO_ROOT / "awqm" / "static" / "diagnostic.js").read_text(encoding="utf-8")
        for name, allowed in (("failureStages", FAILURE_STAGES), ("failureShapes", FAILURE_SHAPES),
                              ("tableBlockLabels", TABLE_BLOCK_EVIDENCE)):
            maps = []
            for js in (devices_js, diagnostic_js):
                match = re.search(r"const " + name + r"\s*=\s*\{([^}]+)\}", js)
                self.assertIsNotNone(match)
                labels = dict(re.findall(r'(\w+):\s*"([^"]+)"', match[1]))
                self.assertEqual(set(labels), allowed)
                maps.append(labels)
            self.assertEqual(*maps)
        for code in PARSE_REASON_LABELS:
            self.assertIn(code, devices_js, f"{code} missing from devices.js")
            self.assertIn(code, diagnostic_js, f"{code} missing from diagnostic.js")
        for warn in WARNING_REASON_LABELS:
            self.assertIn(warn, devices_js, f"{warn} missing from devices.js")
            self.assertIn(warn, diagnostic_js, f"{warn} missing from diagnostic.js")
        # Ensure every code= passed in cli_tables.py, aos8.py, ssh_shell.py is in PARSE_REASON_LABELS
        code_re = re.compile(r'code="([A-Z0-9_]+)"|reason_code="([A-Z0-9_]+)"')
        for rel in ("awqm/cli_tables.py", "awqm/aos8.py", "awqm/ssh_shell.py"):
            src = (REPO_ROOT / rel).read_text(encoding="utf-8")
            for m in code_re.finditer(src):
                found = m.group(1) or m.group(2)
                self.assertIn(found, PARSE_REASON_LABELS, f"unregistered code {found} in {rel}")


if __name__ == "__main__":
    unittest.main()
