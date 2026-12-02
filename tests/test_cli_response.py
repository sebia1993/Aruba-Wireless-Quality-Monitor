"""Receive evidence, pager offsets, no paging status, and boundary failure tests (T2)."""
import ast
import json
from pathlib import Path
import unittest

from awqm.aos8 import ParseError, radio_summary
from awqm.cli_response import (
    CliReply,
    ParseContext,
    ParseDiagnostics,
    ReceiveEvidence,
    receive_reply,
)
from awqm.ssh_shell import (
    ShellDisconnected,
    ShellError,
    ShellPromptTimeout,
    ShellSession,
)
from test_scheduler import Channel, Clock, Transport


class InteractiveChannel:
    """Channel that emits scripted chunks only after sendall and checks pending bytes."""

    detect_pending_before_send = True

    def __init__(self, greeting, script=None):
        self.chunks = list(greeting)
        self.script = dict(script or {})
        self.sent = []
        self.closed = False

    def recv_ready(self):
        return bool(self.chunks)

    def recv(self, n):
        return self.chunks.pop(0)

    def sendall(self, data):
        self.sent.append(data)
        action = self.script.get(data)
        if callable(action):
            self.chunks.extend(action(self))
        elif isinstance(action, list):
            if action and isinstance(action[0], list):
                self.chunks.extend(action.pop(0))
            else:
                self.chunks.extend(action)

    def close(self):
        self.closed = True


class CliResponseTests(unittest.TestCase):
    def test_cli_response_has_no_ssh_or_parser_imports(self):
        source = (Path(__file__).resolve().parents[1] / "awqm" / "cli_response.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module.split(".")[0])
        for forbidden in ("paramiko", "ssh_shell", "aos8", "client", "cli_tables", "collector"):
            self.assertNotIn(forbidden, imported)

    def test_run_compatibility_sends_one_command(self):
        script = {
            "no paging\n": [b"no paging\r\n(LAB-WLC) [mynode] # "],
            "show cpuload\n": [
                [b"show cpuload\r\nuser 6.9%, system 7.7%, idle 85.4%\r\n(LAB-WLC) [mynode] # "],
                [b"show cpuload\r\nuser 10.0%, system 5.0%, idle 85.0%\r\n(LAB-WLC) [mynode] # "],
            ],
        }
        channel = InteractiveChannel([b"(LAB-WLC) [mynode] # "], script)
        clock = Clock()
        session = ShellSession(Transport(channel), clock.now, clock.sleep)
        self.addCleanup(session.close)
        session.open()

        text = session.run("show cpuload")
        self.assertIsInstance(text, str)
        self.assertEqual(text, "user 6.9%, system 7.7%, idle 85.4%")
        self.assertEqual(channel.sent, ["no paging\n", "show cpuload\n"])

        reply = session.run_response("show cpuload")
        self.assertIsInstance(reply, CliReply)
        self.assertEqual(reply.text, "user 10.0%, system 5.0%, idle 85.0%")
        self.assertEqual(channel.sent, ["no paging\n", "show cpuload\n", "show cpuload\n"])
        self.assertEqual(reply.evidence.command_key, "show cpuload")
        self.assertEqual(reply.evidence.source, "ssh")
        self.assertEqual(reply.evidence.sequence, 2)
        self.assertEqual(reply.evidence.prompt_status, "matched")
        self.assertEqual(reply.evidence.echo_status, "matched")
        self.assertEqual(reply.evidence.no_paging_status, "completed_no_error")
        self.assertEqual(reply.evidence.pager_break_offsets, ())
        self.assertGreater(reply.evidence.received_bytes, 0)
        self.assertIsInstance(reply.evidence.elapsed_ms, int)

        # Immutable reply and evidence objects.
        with self.assertRaises(Exception):
            reply.text = "mutated"
        with self.assertRaises(Exception):
            reply.evidence.prompt_status = "lost"

    def test_receive_reply_legacy_adapter_calls_once_without_fake_evidence(self):
        class LegacySession:
            def __init__(self):
                self.calls = []

            def run(self, name, timeout=30):
                self.calls.append((name, timeout))
                return "user 10%, system 10%, idle 80%"

        legacy = LegacySession()
        reply = receive_reply(legacy, "show cpuload", timeout=15, idle_timeout=5)
        self.assertEqual(legacy.calls, [("show cpuload", 15)])
        self.assertEqual(reply.text, "user 10%, system 10%, idle 80%")
        self.assertEqual(reply.evidence.source, "legacy")
        self.assertEqual(reply.evidence.pager_break_offsets, ())
        self.assertEqual(reply.evidence.prompt_status, "absent")
        self.assertEqual(reply.evidence.echo_status, "absent")
        self.assertEqual(reply.evidence.no_paging_status, "unknown")
        self.assertIsNone(reply.evidence.sequence)
        self.assertIsNone(reply.evidence.received_bytes)
        self.assertIsNone(reply.evidence.elapsed_ms)
        ctx = ParseContext.from_reply(reply)
        self.assertIsNone(ctx.diagnostics.page_transition_count)

    def test_split_pager_utf8_and_echo_offsets(self):
        # Split multi-byte UTF-8 ("한글"), ANSI escape, and pager marker across recv() chunks.
        korean = "한글-AP".encode("utf-8")
        page1_part_a = b"(wlc) # show ap radio-summary\r\nAPs Radios information\r\n" + korean[:4]
        page1_part_b = korean[4:] + b"  row1\r\n  \x1b["
        page1_part_c = b"7m-- Mo"
        page1_part_d = b"re --\x1b[0m"

        page2_chunks = [
            b"\x08" * 10 + b" " * 10,
            b"\x08" * 10 + b"APs Radios information\r\n",
            b"  row2\r\n--More--",
        ]
        page3_chunks = [
            b"\r\x1b[2K",
            b"  row3\r\n(wlc) ",
            b"# ",
        ]

        space_calls = [0]

        def on_space(_ch):
            space_calls[0] += 1
            return page2_chunks if space_calls[0] == 1 else page3_chunks

        channel = InteractiveChannel(
            [b"(wlc) # "],
            {
                "no paging\n": [b"no paging\r\n% Permission denied\r\n(wlc) # "],
                "show ap radio-summary\n": [page1_part_a, page1_part_b, page1_part_c, page1_part_d],
                " ": on_space,
            },
        )
        clock = Clock()
        session = ShellSession(Transport(channel), clock.now, clock.sleep)
        self.addCleanup(session.close)
        session.open()

        reply = session.run_response("show ap radio-summary")
        expected = "APs Radios information\n한글-AP  row1\nAPs Radios information\n  row2\n  row3"
        self.assertEqual(reply.text, expected)
        self.assertEqual(reply.evidence.no_paging_status, "denied")
        self.assertEqual(reply.evidence.echo_status, "matched")
        self.assertEqual(reply.evidence.prompt_status, "matched")
        # 2 pager transitions even though 10 recv() chunks arrived.
        self.assertEqual(len(reply.evidence.pager_break_offsets), 2)
        off1, off2 = reply.evidence.pager_break_offsets
        self.assertTrue(reply.text[off1:].startswith("APs Radios information\n  row2\n"))
        self.assertTrue(reply.text[off2:].startswith("  row3"))
        # Offsets are character positions, not UTF-8 byte positions.
        self.assertEqual(off1, len("APs Radios information\n한글-AP  row1\n"))

    def test_radio_pager_repeated_header_during_legend_and_after_total(self):
        fixture = Path(__file__).parent / "fixtures" / "aruba_cli" / "radio_doc_01.txt"
        lines = fixture.read_text(encoding="utf-8").splitlines()
        header = lines[:4]
        rows = lines[4:-3]
        nf, td, total = lines[-3:]
        expected = radio_summary("\n".join(lines))
        cases = (
            ("during legend", header + rows + [nf], header + [td, total], True),
            ("after total", header + rows + [nf, total], header + [td], True),
            ("independent complete table", lines, lines, False),
        )
        for label, first_page, next_page, accepted in cases:
            with self.subTest(label=label):
                first = "\r\n".join(["show ap radio-summary", *first_page, "-- More --"])
                second = "\r\n".join(["", *next_page, "(LAB-WLC) # "])
                channel = InteractiveChannel([b"(LAB-WLC) # "], {
                    "no paging\n": [b"no paging\r\n% Permission denied\r\n(LAB-WLC) # "],
                    "show ap radio-summary\n": [first.encode("utf-8")],
                    " ": [second.encode("utf-8")],
                })
                clock = Clock()
                session = ShellSession(Transport(channel), clock.now, clock.sleep)
                self.addCleanup(session.close)
                session.open()
                reply = session.run_response("show ap radio-summary")
                self.assertEqual(channel.sent, ["no paging\n", "show ap radio-summary\n", " "])
                self.assertEqual(reply.evidence.pager_break_offsets, (len("\n".join(first_page)) + 1,))
                ctx = ParseContext(reply.evidence)
                if accepted:
                    self.assertEqual(radio_summary(reply.text, context=ctx), expected)
                    self.assertEqual(ctx.diagnostics.repeated_headers_accepted, 1)
                    self.assertEqual(ctx.diagnostics.primary_footer_count, 1)
                else:
                    with self.assertRaises(ParseError) as error:
                        radio_summary(reply.text, context=ctx)
                    self.assertEqual(error.exception.code, "MULTIPLE_TABLE_BLOCKS")

    def test_full_pager_menu_fragments_and_delayed_suffix(self):
        menu = b" (q) quit (u) pageup (/) search (n) repeat"
        first = "    Header\n    한글  --More--"
        second = "    다음 행"
        start = ("show ap radio-summary\r\n" + first + "\r\n").encode("utf-8")
        marker = b"\x1b[7m--More--"
        # Some devices finish printing the menu after the short marker has
        # already prompted a Space. Test every TCP cut independently of that.
        for delayed in (False, True):
            for cut in range(len(menu) + 1):
                with self.subTest(delayed=delayed, cut=cut):
                    suffix = [part for part in (menu[:cut], menu[cut:]) if part]
                    erase = [b"\x1b[", b"0m\r   ", b"   \r"]
                    next_row = (second + "\r\n(wlc) # ").encode("utf-8")
                    channel = InteractiveChannel([b"(wlc) > "], {
                        "show ap radio-summary\n": [start + marker] + ([] if delayed else suffix),
                        " ": (suffix if delayed else []) + erase + [next_row],
                    })
                    clock = Clock()
                    session = ShellSession(Transport(channel), clock.now, clock.sleep)
                    self.addCleanup(session.close)
                    session.open()
                    reply = session.run_response("show ap radio-summary")
                    self.assertEqual(channel.sent, ["show ap radio-summary\n", " "])
                    self.assertEqual(reply.text, first + "\n" + second)
                    self.assertEqual(reply.evidence.pager_break_offsets, (len(first) + 1,))

    def test_first_cell_pager_text_across_an_idle_poll(self):
        clock = Clock()
        channel = InteractiveChannel([b"wlc>"], {
            "show ap radio-summary\n": [b"show ap radio-summary\r\n--More--"],
        })
        def finish_row(delay):
            clock.sleep(delay)
            if not channel.chunks:
                channel.chunks.append(b"   5GHz   1\r\nwlc>")
        session = ShellSession(Transport(channel), clock.now, finish_row)
        self.addCleanup(session.close)
        session.open()
        reply = session.run_response("show ap radio-summary")
        self.assertEqual(channel.sent, ["show ap radio-summary\n"])
        self.assertEqual(reply.text, "--More--   5GHz   1")
        self.assertEqual(reply.evidence.pager_break_offsets, ())

    def test_full_pager_limits_cancel_and_changed_prompt_fail_closed(self):
        marker = b"row\r\n--More-- (q) quit (u) pageup (/) search (n) repeat"
        for end, expected_code, expected_pages in (
            ("page_limit", "PAGING_INCOMPLETE", 1000),
            ("cancel", "CLI_BOUNDARY_UNCONFIRMED", 1),
            ("changed_prompt", "CLI_BOUNDARY_UNCONFIRMED", 1),
        ):
            with self.subTest(end=end):
                channel = InteractiveChannel([b"(wlc) >"], {
                    "show ap radio-summary\n": [marker],
                })
                clock = Clock()
                session = ShellSession(Transport(channel), clock.now, clock.sleep)
                def next_page(_channel):
                    if end == "cancel":
                        session.cancel()
                    if end == "changed_prompt":
                        return [b"\r\nlast row\r\n(other) >"]
                    return [b"\r\n" + marker]
                channel.script[" "] = next_page
                session.open()
                with self.assertRaises(ShellError) as error:
                    session.run_response("show ap radio-summary")
                self.assertEqual(error.exception.reason_code, expected_code)
                self.assertEqual(error.exception.diagnostics.page_transition_count, expected_pages)
                self.assertEqual(channel.sent.count(" "), expected_pages)
                self.assertTrue(channel.closed)

    def test_no_paging_outcomes(self):
        cases = [
            (b"wlc*#", b"no paging\r\nwlc*#", "completed_no_error"),
            (b"wlc*#", b"no paging\r\n% Permission denied\r\nwlc*#", "denied"),
            (b"wlc#", b"no paging\r\n% Invalid input detected\r\nwlc#", "unsupported"),
            (b"wlc#", "권한 없음\r\nwlc#".encode("cp949"), "unknown"),
            (b"wlc>", None, "not_attempted"),
        ]
        for greeting, setup, expected_status in cases:
            with self.subTest(expected=expected_status):
                channel = Channel([greeting], paging_response=setup)
                clock = Clock()
                session = ShellSession(Transport(channel), clock.now, clock.sleep)
                self.addCleanup(session.close)
                session.open()
                self.assertEqual(session.no_paging_status, expected_status)
                channel.chunks = [b"show cpuload\r\nuser 1%, system 2%, idle 97%\r\n" + greeting]
                reply = session.run_response("show cpuload")
                self.assertEqual(reply.evidence.no_paging_status, expected_status)

    def test_foreign_echo_and_pending_bytes(self):
        # 1. Unexpected pending bytes before sending command -> CLI_BOUNDARY_UNCONFIRMED, no send!
        channel = InteractiveChannel(
            [b"(wlc) # "],
            {"no paging\n": [b"no paging\r\n(wlc) # "]},
        )
        clock = Clock()
        session = ShellSession(Transport(channel), clock.now, clock.sleep)
        session.open()
        channel.chunks = [b"stale residual bytes\r\n(wlc) # "]
        with self.assertRaises(ShellDisconnected) as ctx:
            session.run_response("show cpuload")
        self.assertEqual(ctx.exception.reason_code, "CLI_BOUNDARY_UNCONFIRMED")
        self.assertEqual(channel.sent, ["no paging\n"])
        self.assertTrue(channel.closed)

        # 2. Foreign command echo on first line -> CLI_RESPONSE_MIXED
        channel = InteractiveChannel(
            [b"(wlc) # "],
            {
                "no paging\n": [b"no paging\r\n(wlc) # "],
                "show ap radio-summary\n": [b"show ap database long\r\nAP Database\r\n(wlc) # "],
            },
        )
        session = ShellSession(Transport(channel), clock.now, clock.sleep)
        session.open()
        with self.assertRaises(ShellDisconnected) as ctx:
            session.run_response("show ap radio-summary")
        self.assertEqual(ctx.exception.reason_code, "CLI_RESPONSE_MIXED")
        self.assertTrue(channel.closed)

        # 3. Embedded prompt / second command echo mid-response -> CLI_RESPONSE_MIXED
        channel = InteractiveChannel(
            [b"(wlc) # "],
            {
                "no paging\n": [b"no paging\r\n(wlc) # "],
                "show ap radio-summary\n": [
                    b"show ap radio-summary\r\nline1\r\n(wlc) # show ap active details\r\nActive AP Table\r\n(wlc) # "
                ],
            },
        )
        session = ShellSession(Transport(channel), clock.now, clock.sleep)
        session.open()
        with self.assertRaises(ShellDisconnected) as ctx:
            session.run_response("show ap radio-summary")
        self.assertEqual(ctx.exception.reason_code, "CLI_RESPONSE_MIXED")
        self.assertTrue(channel.closed)

        # 4. Data row containing a command string inside an ESSID/AP cell is NOT response mixing.
        channel = InteractiveChannel(
            [b"(wlc) # "],
            {
                "no paging\n": [b"no paging\r\n(wlc) # "],
                "show ap association\n": [
                    b"show ap association\r\nLAB-AP-1  02:00:00:00:00:01  02:00:00:00:00:02  y  y  show cpuload  WAB\r\n(wlc) # "
                ],
            },
        )
        session = ShellSession(Transport(channel), clock.now, clock.sleep)
        self.addCleanup(session.close)
        session.open()
        reply = session.run_response("show ap association")
        self.assertIn("show cpuload", reply.text)
        self.assertFalse(channel.closed)

    def test_receive_failure_exposes_safe_diagnostics(self):
        secret_marker = "SECRET-SSID-192.0.2.99-PRIVATE"

        # Timeout after partial output -> ShellDisconnected + safe diagnostics without raw text
        channel = InteractiveChannel(
            [b"(wlc) # "],
            {
                "no paging\n": [b"no paging\r\n(wlc) # "],
                "show ap radio-summary\n": [
                    ("show ap radio-summary\r\n" + secret_marker + "\r\n--More--").encode("utf-8")
                ],
                " ": [b""],  # Closed mid-page
            },
        )
        clock = Clock()
        session = ShellSession(Transport(channel), clock.now, clock.sleep)
        session.open()
        with self.assertRaises(ShellDisconnected) as ctx:
            session.run_response("show ap radio-summary")
        self.assertEqual(ctx.exception.reason_code, "CLI_BOUNDARY_UNCONFIRMED")
        self.assertIsInstance(ctx.exception.diagnostics, ParseDiagnostics)
        serialized = json.dumps(ctx.exception.diagnostics.to_dict(), ensure_ascii=False)
        self.assertNotIn(secret_marker, serialized)
        self.assertNotIn(secret_marker, str(ctx.exception))
        self.assertEqual(ctx.exception.diagnostics.page_transition_count, 1)
        self.assertEqual(ctx.exception.diagnostics.prompt_status, "lost")
        self.assertGreater(ctx.exception.diagnostics.received_bytes, 0)

        # Size limit preserves ShellError (not ShellDisconnected) + safe diagnostics
        channel = InteractiveChannel(
            [b"(wlc) # "],
            {
                "no paging\n": [b"no paging\r\n(wlc) # "],
                "show ap radio-summary\n": [secret_marker.encode("utf-8") * 5],
            },
        )
        session = ShellSession(Transport(channel), clock.now, clock.sleep, max_bytes=40)
        session.open()
        with self.assertRaises(ShellError) as ctx:
            session.run_response("show ap radio-summary")
        self.assertIs(type(ctx.exception), ShellError)
        self.assertEqual(ctx.exception.reason_code, "RESPONSE_INVALID")
        self.assertNotIn(secret_marker, json.dumps(ctx.exception.diagnostics.to_dict()))

        # Missing initial prompt preserves ShellPromptTimeout
        channel = InteractiveChannel([b"banner without prompt " + secret_marker.encode("utf-8")])
        session = ShellSession(Transport(channel), clock.now, clock.sleep)
        with self.assertRaises(ShellPromptTimeout) as ctx:
            session.open()
        self.assertEqual(ctx.exception.reason_code, "CLI_BOUNDARY_UNCONFIRMED")
        self.assertNotIn(secret_marker, json.dumps(ctx.exception.diagnostics.to_dict()))


if __name__ == "__main__":
    unittest.main()
