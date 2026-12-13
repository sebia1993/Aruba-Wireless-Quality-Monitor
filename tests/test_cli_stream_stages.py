"""Synthetic terminal display and SSH framing checks for the staged table pipeline."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from awqm.cli_response import receive_reply
from awqm.cli_sanitize import sanitize_cli_output, sanitization_metrics
from awqm.ssh_shell import ShellSession, ShellDisconnected, ShellError, ShellPromptTimeout
from test_cli_response import InteractiveChannel
from test_scheduler import Clock, Transport


class TerminalStreamTests(unittest.TestCase):
    def open(self, channel):
        clock = Clock()
        session = ShellSession(Transport(channel), clock.now, clock.sleep)
        self.addCleanup(session.close)
        session.open()
        return session

    def test_session_trace_records_only_bounded_categorical_boundaries(self):
        from awqm.cli_response import TerminalState

        channel = InteractiveChannel([
            b"synthetic banner password: secret 02:00:00:00:00:01\r\n",
            b"(lab) >",
        ])
        session = self.open(channel)
        self.assertEqual(session.prompt, "(lab)")
        trace = session.terminal_trace()
        self.assertEqual(trace, (TerminalState.AUTH_BANNER, TerminalState.PROMPT_BOUNDARY,
                                 TerminalState.QUIET_WINDOW))
        self.assertNotIn("secret", repr(trace))
        self.assertNotIn("02:00", repr(trace))

    def test_corrupt_bytes_never_create_a_successful_numeric_value(self):
        command = "show cpuload"
        for damaged, nul, invalid in ((b"1\x002", 1, 0), (b"1\xff\xfe2", 0, 2)):
            with self.subTest(nul=nul, invalid=invalid):
                packet = command.encode() + b"\r\nCPU " + damaged + b"%\r\n(lab)>"
                session = self.open(InteractiveChannel([b"(lab)>"], {command + "\n": [packet]}))
                with self.assertRaises(ShellError) as failure:
                    session.run_response(command)
                diag = failure.exception.diagnostics
                self.assertEqual(diag.structure["collection_status"], "terminal_uncertain")
                self.assertEqual(diag.structure["nul_byte_count"], nul)
                self.assertEqual(diag.structure["invalid_utf8_byte_count"], invalid)
                from awqm.cli_structure import public_structure
                safe = public_structure(diag)
                self.assertEqual(safe["nul_byte_count"], nul)
                self.assertEqual(safe["invalid_utf8_byte_count"], invalid)

    def test_cursor_and_display_tabs(self):
        raw = "Seoul:\tAP\r\n한글\tX\x1b[4C끝\r\ne\u0301\tX\x1b[C!\x1b[0C?"
        expected = "Seoul:  AP\n한글    X    끝\ne\u0301       X ! ?"
        self.assertEqual(sanitize_cli_output(raw), expected)
        metrics = sanitization_metrics(raw, expected)
        self.assertEqual(metrics[6:], (len(raw.encode("utf-8")), 3, 2, 3))

    def test_uncertain_hostname_text_is_not_a_prompt(self):
        raw = "(lab) # show hostname\r\nhostname is Lab\r\n  AD-HOC#"
        self.assertTrue(sanitize_cli_output(raw).endswith("  AD-HOC#"))
        self.assertTrue(sanitize_cli_output(raw.replace("  AD-HOC#", "Guest#")).endswith("Guest#"))
        with self.assertRaises(ShellPromptTimeout):
            self.open(InteractiveChannel([b"(SSID > room) #"]))

    def test_stale_output_is_drained_and_does_not_enter_the_current_reply(self):
        reply_bytes = "show ap radio-summary\r\n서울\t한\x1b[4C#\r\nssid> group#\r\n(lab)>".encode()
        channel = InteractiveChannel([b"(lab)>"], {"show ap radio-summary\n": [bytes((b,)) for b in reply_bytes]})
        session = self.open(channel)
        channel.chunks = [b"async stale id\x1b[10C", b"\r\n(lab)>"]
        result = session.run_response("show ap radio-summary")
        self.assertEqual(result.text, "서울    한    #\nssid> group#")
        self.assertEqual(result.evidence.received_bytes, len(reply_bytes))
        self.assertEqual(result.evidence.sanitize_metrics[6:], (len(reply_bytes), 1, 1, 1))
        self.assertEqual(channel.sent, ["show ap radio-summary\n"])

    def test_complete_reply_remains_identical_across_2k_and_64k_packet_boundaries(self):
        command = "show ap radio-summary"
        prefix = b"show ap radio-summary\r\n"
        chunk = b"row-fixture only\r\n"
        data = prefix + chunk * 4200 + b"note " + "무선".encode() + b"\r\n(lab)>"
        for boundary in (2048, 65536):
            with self.subTest(boundary=boundary):
                packets = [data[start:start+boundary] for start in range(0, len(data), boundary)]
                channel = InteractiveChannel([b"(lab)>"], {command + "\n": packets})
                session = self.open(channel)
                reply = session.run_response(command)
                self.assertEqual(reply.evidence.received_bytes, len(data))
                self.assertEqual(reply.text.splitlines()[-1], "note 무선")
                self.assertEqual(reply.text.count("row-fixture only"), 4200)
                self.assertEqual(channel.sent, [command + "\n"])

    def test_incomplete_or_flooding_residue_cannot_start_a_new_command(self):
        for chunks in ([b"unfinished"], [b"x" * 65536, b"\n(lab)>"]):
            with self.subTest():
                channel = InteractiveChannel([b"(lab)>"])
                session = self.open(channel)
                channel.chunks = list(chunks)
                with self.assertRaises(ShellDisconnected) as error:
                    session.run_response("show cpuload")
                self.assertEqual(error.exception.reason_code, "CAPTURE_INCOMPLETE")
                self.assertEqual(channel.sent, [])

    def test_timeout_and_byte_limit_discard_wire_before_any_new_command(self):
        command = "show cpuload"
        for case, chunks in (("timeout", [b"unfinished"]), ("size", [b"x" * 1024])):
            with self.subTest(case=case):
                clock = Clock()
                stale = InteractiveChannel([b"(lab)>"], {command + "\n": chunks})
                fresh = InteractiveChannel([b"(lab)>"], {command + "\n":
                    [b"show cpuload\r\nuser 10%, system 10%, idle 80%\r\n(lab)>"]})
                wires = [stale, fresh]
                def connect():
                    return ShellSession(Transport(wires.pop(0)), clock.now, clock.sleep,
                                        max_bytes=256)
                from awqm.worker import ControllerWorker
                worker = ControllerWorker("fixture", connect, clock.now, clock.now, mode="standard")
                self.assertEqual(worker.tick().status, "transport_error")
                self.assertIsNone(worker.session)
                self.assertTrue(stale.closed)
                self.assertEqual(stale.sent, [command + "\n"])
                clock.t = worker.next_connect - 1
                self.assertIsNone(worker.tick())
                clock.t = worker.next_connect
                self.assertEqual(worker.tick().status, "success")
                self.assertEqual(fresh.sent, [command + "\n"])
                self.assertEqual(stale.sent, [command + "\n"])
                self.assertFalse(wires)
                worker.session.close()

    def test_console_log_without_repaint_requires_this_commands_echo(self):
        for echo in (True, False):
            with self.subTest(echo=echo):
                response = (b"show cpuload\r\n" if echo else b"") + b"fresh\r\n(lab)>"
                channel = InteractiveChannel([b"(lab)>"], {"show cpuload\n": [response]})
                session = self.open(channel)
                channel.chunks = [b"synthetic console notice\r\n"]
                if echo:
                    self.assertEqual(receive_reply(session, "show cpuload").text, "fresh")
                else:
                    with self.assertRaises(ShellDisconnected) as rejection:
                        receive_reply(session, "show cpuload")
                    self.assertEqual(rejection.exception.reason_code, "CAPTURE_INCOMPLETE")

    def test_indented_prompt_like_data_and_delayed_hash_text_preserve_the_frame(self):
        command = "show ap radio-summary"
        channel = InteractiveChannel([b"(lab)>"], {command + "\n": [b"show ap radio-summary\r\nSSID > #"]})
        session = self.open(channel)
        old_sleep = session.sleep
        def finish_later(delay):
            old_sleep(delay)
            session.sleep = old_sleep
            channel.chunks = [b"\r\n  (lab)>\r\nnext#value\r\n(lab)>"]
        session.sleep = finish_later
        result = session.run_response(command)
        self.assertEqual(result.text, "SSID > #\n  (lab)>\nnext#value")

    def test_loopback_paramiko_shell_uses_the_production_collection_entry(self):
        from paramiko import RSAKey
        from tools import ssh_validation
        from awqm.aos8 import cpu_load
        from awqm.collector import PinnedSSH

        capture = "user\x1b[2C10%,\tsystem 10%, idle 80%"
        key = RSAKey.generate(2048)
        with tempfile.TemporaryDirectory() as temporary, patch.object(ssh_validation, "CPU", capture):
            with ssh_validation.server(key) as (port, interface, _):
                pins = ssh_validation.known_file(Path(temporary), port, key)
                ssh = PinnedSSH("127.0.0.1", str(pins), port=port)
                session = ShellSession(ssh)
                try:
                    ssh.connect(ssh_validation.USER, ssh_validation.PASSWORD)
                    session.open()
                    reply = receive_reply(session, "show cpuload", timeout=5, idle_timeout=5)
                    self.assertEqual(cpu_load(reply.text), 20)
                    self.assertIn("user  10%", reply.text)
                    self.assertNotIn("\t", reply.text)
                    self.assertEqual(reply.evidence.sanitize_metrics[7:], (1, 0, 1))
                    self.assertEqual(interface.commands, ["no paging", "show cpuload"])
                finally:
                    session.close()

    def test_partial_reply_records_only_safe_metrics_and_truncation_marker(self):
        raw = "show ap radio-summary\r\n사내\t#id\x1b[3C>\r\n".encode()
        channel = InteractiveChannel([b"(lab)>"], {"show ap radio-summary\n": [raw, b""]})
        session = self.open(channel)
        with self.assertRaises(ShellDisconnected) as error:
            session.run_response("show ap radio-summary")
        diag = error.exception.diagnostics
        self.assertEqual(diag.received_bytes, len(raw))
        self.assertTrue(diag.structure["prompt_truncation_suspected"])
        self.assertEqual(diag.structure["raw_bytes"], len(raw))
        self.assertEqual(diag.structure["cursor_ansi_count"], 1)
        self.assertNotIn("사내", str(diag.structure))

    def test_cursor_expansion_is_bounded_for_live_and_offline_readers(self):
        from awqm.cli_display import TerminalOutputLimit
        for encoded in ("\x1b[999999999999999999C", "\x1b[9000000C" * 2):
            with self.assertRaises(TerminalOutputLimit):
                sanitize_cli_output(encoded)
        channel = InteractiveChannel([b"(lab)>"], {"show cpuload\n": [b"show cpuload\r\n\x1b[999999999999C\r\n(lab)>"]})
        session = self.open(channel)
        with self.assertRaises(ShellError) as error:
            session.run_response("show cpuload")
        self.assertEqual(error.exception.reason_code, "CAPTURE_INCOMPLETE")

    def test_midrow_page_resumes_tabs_in_the_same_display_column(self):
        raw1 = "show ap radio-summary\r\n한글\x1b[7m-- More --\x1b[0m".encode()
        raw2 = b"\b"*10 + b" "*10 + b"\b"*10 + b"\tvalue\r\n(lab)>"
        channel = InteractiveChannel([b"(lab)>"], {"show ap radio-summary\n": [raw1], " ": [raw2]})
        session = self.open(channel)
        result = session.run_response("show ap radio-summary")
        self.assertEqual(result.text, "한글    value ")
        self.assertEqual(result.evidence.pager_break_offsets, (2,))
        self.assertEqual(result.evidence.sanitize_metrics[6:], (len(raw1 + raw2), 0, 1, 1))
