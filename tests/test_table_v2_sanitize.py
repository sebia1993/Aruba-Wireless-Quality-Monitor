"""Synthetic transcriptions and channel scripts for CLI terminal cleanup."""
import unittest
from unittest.mock import patch

from awqm.cli_sanitize import pending_pager_prefix, sanitize_cli_output, sanitization_metrics
from awqm.ssh_shell import ShellSession
from test_cli_response import InteractiveChannel
from test_scheduler import Clock, Transport


class SanitizerTests(unittest.TestCase):
    def test_copy_from_terminal_preserves_table_columns(self):
        raw = (
            "(lab) ^*[mm] (config) # show ap active\r\n"
            "\x1b[1mName         Status\x1b[0m\r\n"
            "----         ------\r\n"
            "AP-1         U\rp 20d\r\n"
            "  -- More -- \r\n"
            "AP-2         Down\r\n"
            "(lab) ^*[mm] (config) # \r\n"
        )
        clean = "Name         Status\n----         ------\nAP-1         Up 20d\nAP-2         Down"
        self.assertEqual(sanitize_cli_output(raw), clean)
        self.assertEqual(sanitize_cli_output(clean), clean)

    def test_midrow_pager_erasure_preserves_spacing_and_literal_cell_contents(self):
        for erase in ("\b" * 10 + " " * 10 + "\b" * 10, "\r\x1b[2K"):
            with self.subTest(erase=repr(erase)):
                raw = "AP-1  -- More --" + erase + "  2 [0x5]    "
                self.assertEqual(sanitize_cli_output(raw), "AP-1    2 [0x5]    ")
        literal = "AP name: Floor -- More --\r\n  LAB --More-- SSID   "
        self.assertEqual(sanitize_cli_output(literal), literal.replace("\r\n", "\n"))
        self.assertEqual(sanitize_cli_output("a\x08b"), "ab")

    def test_spaced_pager_inside_a_structured_numeric_field(self):
        for row, expected in (
            ("  lab  -96/ 7-- More --0/ 4   ", "  lab  -96/ 70/ 4   "),
            ("02:00:00:-- More --00:01:9f   lab", "02:00:00:00:01:9f   lab"),
            ("  192.0.2.1-- More --9   Up", "  192.0.2.19   Up"),
            ("Floor 7-- More --0 Guest", "Floor 7-- More --0 Guest"),
            ("AP192.0.2.1-- More --9", "AP192.0.2.1-- More --9"),
        ):
            with self.subTest(row=row):
                self.assertEqual(sanitize_cli_output(row), expected)

    def test_incomplete_paging_and_cli_errors_remain_visible(self):
        for end in ("", "\r\n", "\r\n(lab) # "):
            with self.subTest(end=repr(end)):
                self.assertIn("--More--", sanitize_cli_output("data\r\n--More--" + end))
        self.assertIn("--More--", sanitize_cli_output("data\r\n--More--\b\b \r\n(lab) #"))
        self.assertEqual(sanitize_cli_output("a\n  --More--\b\b\r\n  b"), "a\n  b")
        self.assertIn("Permission denied", sanitize_cli_output("show cpuload\r\n% Permission denied\r\n(lab)#"))

    def test_explicit_command_preserves_foreign_echo(self):
        expected = ("show ap active", "show ap active details")
        self.assertEqual(sanitize_cli_output("show ap active details\r\nraw\r\n(lab)#", command=expected), "raw")
        self.assertIn("show ap database", sanitize_cli_output("show ap database\nraw\n(lab)#", command=expected))
        self.assertEqual(sanitize_cli_output("show ap arm neighbors ap-name AP-1\ndata", command="show ap arm neighbors"), "data")

    def test_metrics_are_numeric_only_and_count_real_capture_shape(self):
        raw = "show cpuload\r\n\x1b[7m-- More --\x1b[0m\r\nsample\r\n(lab) #"
        clean = sanitize_cli_output(raw)
        self.assertEqual(clean, "sample")
        self.assertEqual(sanitization_metrics(raw, clean), (4, 18, 1, 6, 1, 2, len(raw.encode()), 0, 0, 0))
        self.assertEqual(sanitization_metrics("", ""), (0,) * 10)

    def test_newly_arrived_data_invalidates_a_pending_pager(self):
        command = "show ap radio-summary"
        channel = InteractiveChannel([b"(lab)>"], {
            command + "\n": [b"show ap radio-summary\r\n  -- More --"],
        })
        clock = Clock()
        session = ShellSession(Transport(channel), clock.now, clock.sleep)
        self.addCleanup(session.close)
        session.open()

        def data_arrives_while_normalizing(raw, clean):
            prefix = pending_pager_prefix(raw, clean)
            if prefix is not None:
                channel.chunks.append(b" literal cell\r\n(lab)>")
            return prefix

        with patch("awqm.ssh_shell.pending_pager_prefix", side_effect=data_arrives_while_normalizing):
            reply = session.run_response(command)
        self.assertEqual(channel.sent, [command + "\n"])
        self.assertEqual(reply.text, "  -- More -- literal cell")
        self.assertEqual(reply.evidence.pager_break_offsets, ())

    def test_live_inline_pager_and_metrics_survive_split_packets(self):
        command = "show ap radio-summary"
        first = command + "\r\n  AP-01      Val\x1b[7m-- More --\x1b[0m"
        last = "\b" * 10 + " " * 10 + "\b" * 10 + "ue  \r\n(lab)> "
        channel = InteractiveChannel([b"(lab)>"], {
            command + "\n": [first[:-1].encode(), first[-1:].encode()],
            " ": [last[:12].encode(), last[12:].encode()],
        })

        class SizedTransport(Transport):
            def invoke_shell(self, **options):
                self.options = options
                return super().invoke_shell(**options)

        transport = SizedTransport(channel)
        clock = Clock()
        session = ShellSession(transport, clock.now, clock.sleep)
        self.addCleanup(session.close)
        session.open()
        reply = session.run_response(command)
        self.assertEqual(transport.options, {"term": "vt100", "width": 512, "height": 1000})
        self.assertEqual(channel.sent, [command + "\n", " "])
        self.assertEqual(reply.text, "  AP-01      Value  ")
        self.assertEqual(reply.evidence.pager_break_offsets, (len("  AP-01      Val"),))
        self.assertEqual(reply.evidence.sanitize_metrics, sanitization_metrics(first + last, reply.text))
        self.assertEqual(reply.evidence.echo_status, "matched")
