"""Boundaries for explicit SSH capture and terminal replay on synthetic CLI sessions."""
import unittest
from unittest.mock import Mock

from awqm.cli_display import TerminalStructureUncertain
from awqm.cli_sanitize import sanitize_cli_output
from awqm.ssh_shell import ShellDisconnected, ShellError, ShellSession
from test_cli_response import InteractiveChannel
from test_scheduler import Clock, Transport


class TerminalReplayTests(unittest.TestCase):
    def test_verified_single_line_edits_retain_the_untouched_suffix(self):
        for raw, expected in (
            ("ABCDEF\rXY", "XYCDEF"),
            ("ABCDEF\r\x1b[3CZ", "ABCZEF"),
            ("AB\bZ", "AZ"),
            ("ABCDEFGH9\r\tX", "ABCDEFGHX"),
            ("한글\r\x1b[2C새", "한새"),
            ("stale\r\x1b[2Kfresh", "fresh"),
        ):
            with self.subTest(raw=repr(raw)):
                self.assertEqual(sanitize_cli_output(raw), expected)

    def test_unverified_controls_do_not_produce_plausible_observations(self):
        for raw in ("A\x1b[1AB", "A\x1b[2JB", "A\x1b[", "A\x1b]0;title\x07B", "한\r\x1b[CX"):
            with self.subTest(raw=repr(raw)):
                with self.assertRaises(TerminalStructureUncertain):
                    sanitize_cli_output(raw)

    def test_copied_marker_cannot_reconstruct_an_unobserved_numeric_value(self):
        self.assertEqual(sanitize_cli_output("192.0.2.1-- More --2"), "192.0.2.1-- More --2")
        self.assertIn("--More--", sanitize_cli_output("data\r\n--More--\r\nmore data"))


class LocalCaptureTests(unittest.TestCase):
    name = "show cpuload"

    def session(self, response, *, name=None, max_bytes=16_000_000):
        command = name or self.name
        self.channel = InteractiveChannel([b"(demo)>"], {command + "\n": response})
        self.clock = Clock()
        sess = ShellSession(Transport(self.channel), self.clock.now, self.clock.sleep, max_bytes=max_bytes)
        self.addCleanup(sess.close)
        sess.open()
        return sess

    def test_named_command_captures_verbatim_and_final_normalized_text(self):
        raw = b"show cpuload\r\n000\r123\r\n(demo)>"
        session = self.session([raw[:8], raw[8:]])
        self.channel.chunks = [b"stale private value\r\n(demo)>"]
        capture = Mock()
        reply = session.run_response(self.name, capture=capture)
        self.assertEqual(reply.text, "123")
        capture.receive.assert_called_once_with(self.name, raw=raw, normalized="123", status="complete",
                                                page_transitions=0, prompt_seen=True)

    def test_partial_capture_keeps_only_this_echoed_command_and_failure_metadata(self):
        for fail in ("timeout", "disconnected", "cancelled", "byte_limit", "terminal_uncertain"):
            with self.subTest(fail=fail):
                raw = b"show cpuload\r\npartial row"
                if fail == "terminal_uncertain":
                    raw += b"\x1b[3A\r\n(demo)>"
                response = [raw, b""] if fail == "disconnected" else [raw]
                session = self.session(response, max_bytes=20 if fail == "byte_limit" else 4096)
                if fail == "cancelled":
                    session.sleep = lambda _: session.cancel()
                capture = Mock()
                with self.assertRaises(ShellError) as err:
                    session.run_response(self.name, timeout=.1, idle_timeout=.1, capture=capture)
                fields = capture.receive.call_args.kwargs
                self.assertEqual(fields["raw"], raw if fail != "byte_limit" else raw[:20])
                self.assertEqual(fields["status"], fail)
                self.assertFalse(fields["prompt_seen"])
                self.assertEqual(err.exception.diagnostics.structure["collection_status"], fail)
                if fail in ("timeout", "disconnected", "cancelled"):
                    self.assertEqual(fields["normalized"], "partial row")

    def test_foreign_or_auth_outputs_are_never_exposed(self):
        for body in (b"show ap database long\r\nOther AP",
                     b"show cpuload\r\nx\r\n(demo)>show running-config\r\nprivate config",
                     b"show cpuload\r\nPassword: private",
                     b"show cpuload\r\nx\r\n(demo)>show ap radio-summary\r\nOther AP"):
            with self.subTest():
                capture = Mock()
                session = self.session([body + b"\r\n(demo)>"])
                try:
                    session.run_response(self.name, capture=capture)
                except ShellError:
                    pass
                fields = capture.receive.call_args.kwargs
                self.assertEqual((fields["raw"], fields["normalized"], fields["status"]), (b"", "", "unavailable"))

    def test_prompt_shaped_ap_name_remains_in_the_three_local_views(self):
        from pathlib import Path
        from awqm.aos8 import radio_summary
        from awqm.cli_response import ParseContext
        from awqm.cli_observation import LocalTable
        from awqm.local_capture import CaptureStore

        name = "show ap radio-summary"
        fixture = Path(__file__).parent / "fixtures/aruba_cli/radio_doc_01.txt"
        body = fixture.read_text(encoding="utf-8").strip().replace("LAB-AP-01", "LAB #1   ")
        wire = (name + "\r\n" + body.replace("\n", "\r\n") + "\r\n(demo)>").encode()
        store = CaptureStore()
        self.addCleanup(store.close)
        key = "2" * 64
        run = store.start("fixture", key)
        reply = self.session([wire], name=name).run_response(name, capture=run)
        context = ParseContext.from_reply(reply)
        context.local_table = LocalTable(run)
        rows = radio_summary(reply.text, context=context)
        self.assertEqual([row["name"] for row in rows].count("LAB #1"), 2)
        run.finish(name, None, context.local_table.view(), context.diagnostics.to_dict(), status="parsed")
        view = store.read("fixture", key, run.run_id, name)
        self.assertIsNotNone(view)
        self.assertIn("LAB #1", view["raw"])
        self.assertIn("LAB #1", view["normalized"])
        self.assertEqual(view["table"]["blocks"][0]["rows"][0][0], "LAB #1")
        self.assertFalse(view["incomplete"])

    def test_prompt_shaped_text_outside_selected_table_does_not_release_capture(self):
        from pathlib import Path

        command = "show ap radio-summary"
        fixture = Path(__file__).parent / "fixtures/aruba_cli/radio_doc_01.txt"
        radio = fixture.read_text(encoding="utf-8").strip()
        other = "Health history\n--------------\nName        Count\n----        -----\nLAB #1      12\nTotal entries:1"
        body = (command + "\r\n" + (other + "\n" + radio).replace("\n", "\r\n") + "\r\n(demo)>").encode()
        capture = Mock()
        self.session([body], name=command).run_response(command, capture=capture)
        self.assertEqual(capture.receive.call_args.kwargs["status"], "unavailable")
        self.assertEqual(capture.receive.call_args.kwargs["raw"], b"")

    def test_non_observation_command_not_tapped(self):
        name = "show hostname"
        capture = Mock()
        self.session([b"show hostname\r\ndemo\r\n(demo)>"], name=name).run_response(name, capture=capture)
        capture.receive.assert_not_called()

    def test_expiring_view_releases_capture_while_the_command_continues(self):
        session = self.session([b"show cpuload\r\npartial-private"])
        capture = Mock()
        def expire_then_resume(delay):
            self.clock.sleep(delay)
            session.sleep = self.clock.sleep
            discard = capture.on_discard.call_args.args[0]
            self.assertIn(b"partial-private", discard.__self__.raw)
            discard()
            self.assertEqual(discard.__self__.raw, b"")
            self.channel.chunks.append(b" completed\r\n(demo)>")
        session.sleep = expire_then_resume
        self.assertEqual(session.run_response(self.name, capture=capture).text, "partial-private completed")
        capture.receive.assert_not_called()
        capture.remove_discard_callback.assert_called_once()

    def test_viewer_prefix_clipped_does_not_truncate_the_observation(self):
        from awqm.ssh_shell import _LOCAL_CAPTURE_LIMIT
        payload = b"x" * (_LOCAL_CAPTURE_LIMIT + 17)
        raw = b"show cpuload\r\n" + payload + b"\r\n(demo)>"
        session = self.session([raw])
        capture = Mock()
        self.assertEqual(len(session.run_response(self.name, capture=capture).text), len(payload))
        fields = capture.receive.call_args.kwargs
        self.assertEqual(fields["raw"], raw[:_LOCAL_CAPTURE_LIMIT])
        self.assertEqual(fields["normalized"], "x" * _LOCAL_CAPTURE_LIMIT)
        self.assertEqual((fields["status"], fields["prompt_seen"]), ("capture_limit", True))

    def test_partial_capture_preserves_both_timeout_and_clipping(self):
        from awqm.ssh_shell import _LOCAL_CAPTURE_LIMIT
        raw = b"show cpuload\r\n" + b"x" * _LOCAL_CAPTURE_LIMIT
        session = self.session([raw])
        capture = Mock()
        with self.assertRaises(ShellDisconnected):
            session.run_response(self.name, capture=capture, timeout=.2)
        fields = capture.receive.call_args.kwargs
        self.assertTrue(fields["truncated"])
        self.assertEqual(fields["status"], "timeout")
        self.assertEqual(fields["raw"], raw[:_LOCAL_CAPTURE_LIMIT])

    def test_short_inline_erase_or_unexplained_repaint_cannot_join_page_values(self):
        page = b"show cpuload\r\nleft\x1b[7m-- More --\x1b[0m"
        for redraw in (b"\b\b", b"\r\x1b[2K", b""):
            with self.subTest(redraw=redraw):
                session = self.session([page])
                self.channel.script[" "] = [redraw + b"right\r\n(demo)>"]
                capture = Mock()
                with self.assertRaises(ShellError) as caught:
                    session.run_response(self.name, capture=capture)
                self.assertEqual(caught.exception.diagnostics.structure["collection_status"], "terminal_uncertain")
                self.assertEqual(capture.receive.call_args.kwargs["page_transitions"], 1)

    def test_split_prompt_shaped_prefix_is_not_a_completion(self):
        session = self.session([b"show cpuload\r\n(demo)>"])
        def continuation(delay):
            self.clock.sleep(delay)
            session.sleep = self.clock.sleep
            self.channel.chunks.append(b" embedded value\r\nend\r\n(demo)>")
        session.sleep = continuation
        self.assertEqual(session.run_response(self.name).text, "(demo)> embedded value\nend")

    def test_unreliable_precommand_repaint_prevents_dispatch(self):
        for stale in (b"console notice\r", b"notice\x1b[2J\r\n(demo)>"):
            session = self.session([b"show cpuload\r\nfresh\r\n(demo)>"])
            self.channel.chunks = [stale]
            with self.assertRaises(ShellDisconnected):
                session.run_response(self.name)
            self.assertEqual(self.channel.sent, [])
