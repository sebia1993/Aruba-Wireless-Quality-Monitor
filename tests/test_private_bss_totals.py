"""Synthetic BSS totals stay with the receive that produced the typed rows."""
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from awqm.cli_response import CliReply, sanitize_diagnostics, synthetic_context
from awqm.client import bss_table
from awqm.diagnostic import COMMANDS, collect_readings
from awqm.local_capture import CaptureStore, TEXT_LIMIT
from test_aos8 import table


BSS = "show ap bss-table"
CPU = "show cpuload"
KEY = "a" * 64
FIXTURE = Path(__file__).parent / "fixtures" / "aruba_cli" / "bss_secondary_mismatch_warn_01.txt"
MISMATCH = dict(consistency="mismatched", row_sum="3", reported_total="9", difference="-6")


def make_table(counts, reported, *, dropped=False):
    fields = ["bss", "ess", "ip", "band/ht-mode/bandwidth", "ch/EIRP/max-EIRP",
              "type", "cur-cl", "ap name", "fm"]
    rows = [[f"02:00:00:00:{i // 256:02x}:{i % 256:02x}", "LAB", "192.0.2.10",
             "5GHz/HE/20MHz", "44/18/24", "ap", count, "LAB-AP", "T"]
            for i, count in enumerate(counts)]
    if dropped:
        rows[-1][0] = "invalid"
    footer = f"Num APs:{len(rows)}"
    if reported is not None:
        footer += f"\nNum Associations:{reported}"
    return table("Aruba AP BSS Table", fields, rows, footer)


class PrivateBssTests(unittest.TestCase):
    def setUp(self):
        self.store = CaptureStore(clock=lambda: 1, wall=lambda: 1700000000)
        self.addCleanup(self.store.close)

    def test_parser_values_nulls_and_native_decimal_precision(self):
        huge = "12345678901234567890"
        cases = (
            ([huge], "1", False, ("mismatched", huge, "1", "12345678901234567889")),
            ([2, 1], "3", False, ("matched", "3", "3", "0")),
            ([], "0", False, ("matched", "0", "0", "0")),
            ([0], None, False, ("not_present", "0", None, None)),
            (["-"], 0, False, ("not_comparable", None, "0", None)),
            ([2, 8], 10, True, ("not_comparable", None, "10", None)),
        )
        for counts, footer, dropped, expected in cases:
            with self.subTest(expected=expected):
                ctx = synthetic_context(BSS)
                data = bss_table(make_table(counts, footer, dropped=dropped), context=ctx)
                self.assertEqual(len(data), len(counts) - int(dropped))
                self.assertEqual(ctx.local_bss_totals, dict(zip(MISMATCH, expected)))
                public = sanitize_diagnostics(ctx.diagnostics.to_dict())
                self.assertNotIn("row_sum", json.dumps(public))
                self.assertNotIn(huge, json.dumps(public))

    def publish(self, owner, totals, *, command=BSS, normalized="fixture",
                parsed_text="fixture", transport="complete", status="parsed", truncated=False):
        run = self.store.begin_recent(owner, self.store.identity_epoch(owner), "request")
        run.receive(command, raw=b"fixture", normalized=normalized, status=transport,
                    page_transitions=0, prompt_seen=True, truncated=truncated)
        diag = {"command_key": command}
        run.finish(command, parsed_text, {}, diag, bss_client_totals=totals, status=status)
        run.finalize_diagnostics(command, diag)
        return self.store.publish_recent(run)[command]

    def grant(self, owner, meta, key=KEY):
        self.assertIsNotNone(self.store.open_recent(owner, key, meta.snapshot_id))
        return self.store.read_recent(owner, key, meta.snapshot_id, meta.run_id, meta.command)

    def test_validate_copy_and_clear_in_recent_and_legacy(self):
        raw_totals = dict(MISMATCH)
        first = self.publish("owner", raw_totals)
        raw_totals["difference"] = "999"
        read = self.grant("owner", first)
        self.assertEqual(read["bss_client_totals"], MISMATCH)
        read["bss_client_totals"]["row_sum"] = "777"
        self.assertEqual(self.store.read_recent("owner", KEY, first.snapshot_id, first.run_id, BSS)
                         ["bss_client_totals"], MISMATCH)
        self.assertNotIn("row_sum", json.dumps(first.to_sidecar()))
        self.assertNotIn("row_sum", json.dumps(read["diagnostics"]))
        self.assertIsNone(self.store.read_recent("other", KEY, first.snapshot_id, first.run_id, BSS))
        self.assertIsNone(self.store.read_recent("owner", KEY, first.snapshot_id, first.run_id, CPU))
        invalid = [None, [], {**MISMATCH, "extra": 2}, {**MISMATCH, "row_sum": True}]
        invalid.extend({**MISMATCH, "row_sum": v} for v in ("00", "+3", "-0", "٣", "9" * 65))
        invalid.extend({**MISMATCH, "difference": v} for v in ("0", "-0", "+3", "4", None))
        legacy = self.store.start("other", "e" * 64)
        legacy.receive(BSS, raw=b"fixture", normalized="fixture", status="complete", page_transitions=0, prompt_seen=True)
        legacy.finish(BSS, "fixture", {}, {"command_key": BSS}, status="parsed", bss_client_totals=MISMATCH)
        legacy_read = lambda: self.store.read("other", "e" * 64, legacy.run_id, BSS)
        legacy_read()["bss_client_totals"]["row_sum"] = "-1"
        self.assertEqual(legacy_read()["bss_client_totals"], MISMATCH)
        for value in invalid:
            with self.subTest(value=value):
                legacy.finish(BSS, "fixture", {}, {"command_key": BSS}, status="parsed", bss_client_totals=value)
                self.assertIsNone(legacy_read()["bss_client_totals"])
                self.assertEqual(legacy_read()["status"], "parsed")
        self.store.invalidate_owner("owner")
        self.assertIsNone(self.store.read_recent("owner", KEY, first.snapshot_id, first.run_id, BSS))

    def test_binding_to_received_text_status_and_budget(self):
        prefix = "x" * TEXT_LIMIT
        cases = (
            (BSS, prefix, prefix + "tail", "capture_limit", "parsed", MISMATCH),
            (BSS, prefix, "other" + prefix, "capture_limit", "parsed", None),
            (BSS, "short", "shorter", "capture_limit", "parsed", None),
            (BSS, "old", "new", "complete", "parsed", None),
            (BSS, "fixture", "fixture", "timeout", "transport_error", None),
            (BSS, "fixture", "fixture", "complete", "parse_error", None),
            (CPU, "fixture", "fixture", "complete", "parsed", None),
        )
        for i, (command, received, parsed, transport, status, expected) in enumerate(cases):
            with self.subTest(command=command, transport=transport, status=status, expected=expected):
                meta = self.publish("owner", MISMATCH, command=command, normalized=received,
                                    parsed_text=parsed, transport=transport, status=status)
                key = f"{i:064x}"
                self.assertEqual(self.grant("owner", meta, key)["bss_client_totals"], expected)
                self.store.discard(key)
        self.publish("owner", None)
        base = self.store.recent_stats()["bytes"]
        self.publish("owner", MISMATCH)
        self.assertGreater(self.store.recent_stats()["bytes"], base)

    def test_shell_receive_does_not_reuse_values_on_the_next_timeout(self):
        from awqm.ssh_shell import ShellSession
        from test_cli_response import InteractiveChannel
        from test_scheduler import Clock, Transport

        prompt = b"(SYNTH) [md] # "
        def response(command, text):
            return [(command + "\r\n" + text.replace("\n", "\r\n") + "\r\n").encode() + prompt]

        assoc = "show ap association"
        script = {"no paging\n": response("no paging", ""),
                  CPU + "\n": response(CPU, "user 10%, system 5%, idle 85%"),
                  BSS + "\n": response(BSS, FIXTURE.read_text(encoding="utf-8").strip()),
                  assoc + "\n": [(assoc + "\r\nAssociation Table\r\n").encode()]}
        clock = Clock()
        shell = ShellSession(Transport(InteractiveChannel([prompt], script)), clock.now, clock.sleep)
        shell.open()
        self.addCleanup(shell.close)
        cmd = {item[0]: item for item in COMMANDS}
        run = self.store.begin_recent("owner", 0, "test")
        _, _, outcomes = collect_readings(shell, commands=(cmd[CPU], cmd[BSS], cmd[assoc]),
                                          capture=run, clock=clock.now, wall=lambda: 1700000000)
        self.assertEqual([item["status"] for item in outcomes], ["parsed", "parsed", "transport_error"])
        published = self.store.publish_recent(run)
        self.assertEqual(self.grant("owner", published[BSS])["bss_client_totals"], MISMATCH)
        self.assertIsNone(self.grant("owner", published[assoc], "b" * 64)["bss_client_totals"])

    def test_next_bss_timeout_keeps_matched_totals_only_in_previous_capture(self):
        from awqm.ssh_shell import ShellSession
        from test_cli_response import InteractiveChannel
        from test_scheduler import Clock, Transport

        prompt = b"(SYNTH) [md] # "
        commands = tuple(cmd for cmd in COMMANDS if cmd[0] in (CPU, BSS))

        def collect(reply, token):
            script = {"no paging\n": [b"no paging\r\n" + prompt],
                      CPU + "\n": [(CPU + "\r\nuser 10%, system 5%, idle 85%\r\n").encode() + prompt],
                      BSS + "\n": [reply]}
            clock = Clock()
            shell = ShellSession(Transport(InteractiveChannel([prompt], script)), clock.now, clock.sleep)
            shell.open()
            self.addCleanup(shell.close)
            run = self.store.begin_recent("owner", 0, token)
            rows, _, outcomes = collect_readings(shell, commands=commands, capture=run, clock=clock.now)
            return rows, outcomes[-1], self.store.publish_recent(run)[BSS]

        body = (BSS + "\r\n" + make_table([2, 1], "3").replace("\n", "\r\n") + "\r\n").encode()
        rows, outcome, full = collect(body + prompt, "matched")
        self.assertIn(BSS, rows)
        self.assertEqual(outcome["status"], "parsed")
        expected = dict(consistency="matched", row_sum="3", reported_total="3", difference="0")
        self.assertEqual(self.grant("owner", full)["bss_client_totals"], expected)

        rows, outcome, partial = collect(body.split(b"Num APs:")[0], "partial")
        self.assertNotIn(BSS, rows)
        self.assertEqual(outcome["status"], "transport_error")
        self.assertNotEqual(full.run_id, partial.run_id)
        self.assertEqual(self.store.recent_metadata("owner", BSS).run_id, partial.run_id)
        payload = self.grant("owner", partial, "b" * 64)
        self.assertTrue(payload["incomplete"])
        self.assertIsNone(payload["bss_client_totals"])
        self.assertEqual(self.store.read_recent("owner", KEY, full.snapshot_id, full.run_id, BSS)
                         ["bss_client_totals"], expected)

    def test_full_collection_keeps_typed_rows_and_pins_totals_across_replacement(self):
        class Session:
            def __init__(self, body):
                self.body = body
                self.calls = []

            def run_response(self, name, *, target, timeout, idle_timeout, capture=None):
                self.calls.append(name)
                text = "user 10%, system 5%, idle 85%" if name == CPU else self.body
                if capture is not None:
                    capture.receive(name, raw=text.encode(), normalized=text[:TEXT_LIMIT],
                                    status="capture_limit" if len(text) > TEXT_LIMIT else "complete",
                                    page_transitions=0, prompt_seen=True)
                return CliReply(text, synthetic_context(name).evidence)

        def collect(text, *, sink=None):
            session = Session(text)
            cmds = [cmd for cmd in COMMANDS if cmd[0] in (CPU, BSS)]
            readings, times, outcomes = collect_readings(session, commands=cmds, capture=sink, wall=lambda: 1700000000)
            self.assertEqual(session.calls, [CPU, BSS])
            self.assertEqual(times[BSS], 1700000000)
            self.assertEqual(outcomes[-1]["status"], "parsed")
            self.assertEqual(outcomes[-1]["diagnostics"]["last_success_at"], 1700000000)
            self.assertNotIn("row_sum", json.dumps(outcomes))
            return readings, outcomes

        first = self.store.begin_recent("owner", 0, "test")
        fixture = FIXTURE.read_text(encoding="utf-8")
        readings, _ = collect(fixture, sink=first)
        self.assertEqual([item["clients"] for item in readings[BSS]], [1, 2])
        meta = self.store.publish_recent(first)[BSS]
        self.assertEqual(self.grant("owner", meta)["bss_client_totals"], MISMATCH)

        n = 1500
        lines = make_table([2] * n, 10).splitlines()
        lines[500:500] = lines[:4]
        text = "\n".join(lines)
        self.assertGreater(len(text), TEXT_LIMIT)
        next_run = self.store.begin_recent("owner", 0, "test")
        next_rows, outcomes = collect(text, sink=next_run)
        self.assertEqual(next_rows, collect(text)[0])
        self.assertEqual(outcomes[-1]["diagnostics"]["repeated_headers_accepted"], 1)
        self.assertEqual(len(next_rows[BSS]), n)
        second = self.store.publish_recent(next_run)[BSS]
        payload = self.grant("owner", second, "b" * 64)
        self.assertTrue(payload["table"]["truncated"])
        self.assertLess(sum(len(block["rows"]) for block in payload["table"]["blocks"]), n)
        self.assertEqual(payload["bss_client_totals"], dict(consistency="mismatched", row_sum="3000",
                                                            reported_total="10", difference="2990"))
        self.assertEqual(self.store.read_recent("owner", KEY, meta.snapshot_id, meta.run_id, BSS)["bss_client_totals"],
                         MISMATCH)

        # The same malformed optional observer cannot affect either writer's raw capture or parser outcome.
        with patch("awqm.local_capture._bounded_bss_totals", side_effect=ValueError("invalid private metadata")):
            recent = self.store.begin_recent("other", 0, "test")
            for writer in (recent, self.store.start("other", "f" * 64)):
                same_readings, _ = collect(fixture, sink=writer)
                self.assertEqual(same_readings, readings)
            other = self.store.publish_recent(recent)[BSS]
            for view in (self.grant("other", other, "8" * 64), self.store.read("other", "f" * 64, writer.run_id, BSS)):
                self.assertIsNone(view["bss_client_totals"])
                self.assertEqual(view["normalized"], fixture)
