"""Unclipped table diagnostics must never establish an observation by themselves."""
import json
import unittest
from unittest.mock import Mock

from awqm.aos8 import ParseError
from awqm.cli_response import ParseContext, offline_context, sanitize_diagnostics, synthetic_context
import test_cli_aos810_terminal as terminal
from test_counted_table_legends import CASES, fixture_parts


class FullTableEvidenceTests(unittest.TestCase):
    def test_footer_in_clipped_reply_is_visible_after_rejected_second_header(self):
        command, parse, _, _, total, _ = CASES[0]
        pre, header, rows, legends, _ = fixture_parts(CASES[0])
        # An empty first block deliberately cannot be joined to the second header.
        # The first clip boundary is inside the 720 valid data lines of the latter.
        body = [*pre, *header, *header[2:],
                *(rows[i % len(rows)] for i in range(720)), *legends]
        session_fixture = terminal.LocalCaptureTests()
        self.addCleanup(session_fixture.doCleanups)
        for footer, expected in (([total + "720"], 1), ([], 0),
                                 (["Num Associations:720", "prefix Num APs:720", total + "x"], 0),
                                 ([total + "720", "Total APs:720"], 2)):
            with self.subTest(footer=footer):
                physical = "\r\n".join([command, *body, *footer, "(demo)>"]).encode()
                capture = Mock()
                reply = session_fixture.session([physical], name=command).run_response(command, capture=capture)
                captured = capture.receive.call_args.kwargs
                self.assertEqual((captured["status"], captured["prompt_seen"]), ("capture_limit", True))
                self.assertNotIn(total.encode(), captured["raw"])
                context = ParseContext.from_reply(reply)
                with self.assertRaises(ParseError) as error:
                    parse(reply.text, context=context)
                self.assertEqual(error.exception.code, "AMBIGUOUS_TABLE_BLOCKS")
                public = sanitize_diagnostics(context.diagnostics.to_dict())
                stage = public["structure"]["stage1"]
                self.assertEqual((stage["full_response_footer_count"], stage["stopped_header_number"]),
                                 (expected, 2))
                self.assertIsNone(public["declared_row_count"])

    def test_footerless_exit_at_end_has_no_rejected_header(self):
        for case in CASES:
            command, parse, _, _, _, _ = case
            pre, header, rows, legends, _ = fixture_parts(case)
            with self.subTest(command=command):
                ctx = synthetic_context(command)
                with self.assertRaises(ParseError) as error:
                    parse("\n".join(pre + header + rows[:1] + header[2:] + rows[1:] + legends), context=ctx)
                self.assertEqual(error.exception.code, "AMBIGUOUS_TABLE_BLOCKS")
                stage = ctx.diagnostics.to_dict()["structure"]["stage1"]
                self.assertEqual(stage["full_response_footer_count"], 0)
                self.assertIsNone(stage["stopped_header_number"])

    def test_mixed_and_unattributed_replies_have_no_whole_reply_facts(self):
        command, parse, _, _, total, _ = CASES[0]
        pre, header, rows, legends, _ = fixture_parts(CASES[0])
        base = pre + header + header[2:] + rows + legends
        for context, extra in ((synthetic_context(command), ["(demo)>show ap database long"]),
                               (synthetic_context(command, prompt_status="lost"), []),
                               (offline_context(command), [])):
            with self.subTest(source=context.evidence.source, extra=bool(extra)):
                with self.assertRaises(ParseError):
                    parse("\n".join(base + extra + [total + "2"]), context=context)
                stage = context.diagnostics.to_dict()["structure"]["stage1"]
                self.assertIsNone(stage["full_response_footer_count"])
                self.assertIsNone(stage["stopped_header_number"])

    def test_unverified_cached_reply_cannot_claim_whole_response_evidence(self):
        safe = synthetic_context("show ap active details").diagnostics.to_dict()
        safe["structure"]["stage1"].update(full_response_footer_count=1, stopped_header_number=2)
        for uncertainty in ({"source_kind": "offline"}, {"prompt_status": "lost"}, {"echo_status": "mismatch"},
                            {"reason_code": "CLI_RESPONSE_MIXED"}, {"reason_code": "CLI_BOUNDARY_UNCONFIRMED"}):
            with self.subTest(uncertainty=uncertainty):
                stage = sanitize_diagnostics(safe | uncertainty)["structure"]["stage1"]
                self.assertIsNone(stage["full_response_footer_count"])
                self.assertIsNone(stage["stopped_header_number"])

    def test_cached_diagnostic_fields_accept_only_bounded_counts(self):
        ctx = synthetic_context("show ap active details")
        safe = ctx.diagnostics.to_dict()
        one = safe["structure"]["stage1"]
        for value in ("private-device", {}, True, -1, 99999999999):
            one.update(full_response_footer_count=value, stopped_header_number=value)
            public = sanitize_diagnostics(safe)
            status = public["structure"]["stage1"]
            self.assertIsNone(status["full_response_footer_count"])
            self.assertIsNone(status["stopped_header_number"])
            self.assertNotIn("private-device", json.dumps(public))
