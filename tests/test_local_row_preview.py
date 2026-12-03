"""Private display candidates never authorize storage of an observation."""
import json
import re
import unittest

from awqm.cli_observation import LocalTable
from awqm.cli_response import CliReply, synthetic_context
from awqm.diagnostic import COMMANDS, collect_readings
from awqm.local_capture import CaptureStore
from tools.fixtures.fixture_session import fixtures


class LocalRowPreviewTests(unittest.TestCase):
    def read(self, command, text, *, transport="complete", prompt=True):
        class Session:
            def run_response(self, name, *, capture, **options):
                body = "user 10%, system 10%, idle 80%" if name == "show cpuload" else text
                capture.receive(name, raw=body.encode(), normalized=body, status=transport,
                                prompt_seen=prompt, page_transitions=0)
                return CliReply(body, synthetic_context(name, prompt_status="matched" if prompt else "lost").evidence)
        store = CaptureStore()
        self.addCleanup(store.close)
        key = "a" * 64
        run = store.start("local", key)
        selected = (COMMANDS[0], next(item for item in COMMANDS if item[0] == command))
        values, _, public = collect_readings(Session(), capture=run, commands=selected)
        self.assertNotIn("Unrecognized vendor", json.dumps(public))
        return values, public[-1], store.read("local", key, run.run_id, command)

    def test_only_typed_rows_in_a_private_failed_observation_for_all_five_profiles(self):
        responses = fixtures(2)[1]
        for command, _, _ in COMMANDS[1:]:
            with self.subTest(command=command):
                title, rule, header, sep, first, *_ = responses[command].splitlines()
                lines = [title, rule, header, sep, first, "Unrecognized vendor message.",
                         "Example only: AP at 192.0.2.250, 6 radios, 25 clients.",
                         header, sep, first, "Unrecognized vendor suffix"]
                values, public, view = self.read(command, "\n".join(lines))
                self.assertNotIn(command, values)
                self.assertEqual(public["status"], "parse_error")
                blocks = view["table"]["blocks"]
                self.assertEqual([(b["kind"], len(b["rows"])) for b in blocks], [("preview", 1), ("preview", 1)])
                self.assertEqual(blocks[0]["rows"], blocks[1]["rows"])
                self.assertNotIn("Unrecognized vendor", json.dumps(blocks))
                self.assertNotIn("192.0.2.250", json.dumps(blocks))

    def test_selected_client_and_neighbors_keep_independently_typed_rows(self):
        from test_cli_schema_stages import cases
        from test_table_v2_client_neighbors import fixed_table
        for command, parse, title, fields, *_ in cases(True):
            if command not in ("show ap debug client-table", "show ap arm neighbors"):
                continue
            with self.subTest(command=command):
                title, rule, header, sep, first = fixed_table(title, list(fields), [fields]).splitlines()
                body = "\n".join([title, rule, header, sep, first, "Unrecognized vendor sentence.", header, sep, first])
                store = CaptureStore()
                self.addCleanup(store.close)
                key = "b" * 64
                run = store.start("local", key)
                run.receive(command, raw=body.encode(), normalized=body, status="complete", prompt_seen=True, page_transitions=0)
                ctx = synthetic_context(command)
                ctx.local_table = LocalTable(run)
                with self.assertRaises(ValueError):
                    parse(body, context=ctx)
                run.finish(command, None, ctx.local_table.view(), ctx.diagnostics.to_dict(), status="parse_error",
                           preview_rows=ctx.local_table.preview_rows)
                view = store.read("local", key, run.run_id, command)
                self.assertEqual([(b["kind"], len(b["rows"])) for b in view["table"]["blocks"]], [("preview", 1)] * 2)

    def test_reprinted_columns_use_each_groups_ruler_for_all_five_commands(self):
        from test_cli_table_selection import SPECTRUM_NOTES
        from test_counted_table_legends import CASES, fixture_parts

        notes = {"show ap radio-summary": SPECTRUM_NOTES}
        for case in CASES:
            pre, _, _, legends, _ = fixture_parts(case)
            notes[case[0]] = legends or pre
        for command, known_notes in notes.items():
            title, rule, header, sep, first, *rest = fixtures(1)[1][command].splitlines()
            second = fixtures(2)[1][command].splitlines()[4]
            footer = rest[-1].split(":")[0] + ":2"
            _, parsed, baseline = self.read(command, "\n".join([title, rule, header, sep, first, second, footer]))
            self.assertEqual(parsed["status"], "parsed", command)
            expected = baseline["table"]["blocks"][0]["rows"]
            self.assertEqual(len(expected), 2)
            self.assertNotEqual(expected[0], expected[1])
            second_start = list(re.finditer(r"-+", sep))[1].start()

            def group(row, extra_spaces=0, indent=0):
                return [" " * indent + s[:second_start] + " " * extra_spaces + s[second_start:]
                        for s in (header, sep, row)]

            for change, first_group, second_group in (
                    ("wider", group(first), group(second, extra_spaces=5)),
                    ("narrower", group(first, extra_spaces=5), group(second)),
                    ("indented", group(first), group(second, indent=4))):
                for prose, declared, verified in ((known_notes, 2, True), (known_notes, 3, False),
                                                  (("Unrecognized vendor message.",), 2, False)):
                    with self.subTest(command=command, change=change, prose=prose[0], declared=declared):
                        total = footer.partition(":")[0] + f":{declared}"
                        text = "\n".join([title, rule, *first_group, *prose, *second_group, total])
                        values, public, view = self.read(command, text)
                        self.assertEqual(command in values, verified)
                        self.assertEqual(public["status"], "parsed" if verified else "parse_error")
                        self.assertFalse(view["truncated"])
                        blocks = view["table"]["blocks"]
                        kinds = ["selected", "repeated"] if verified else ["preview", "preview"]
                        self.assertEqual([b["kind"] for b in blocks], kinds)
                        self.assertEqual([b["rows"] for b in blocks], [[expected[0]], [expected[1]]])

    def test_indented_radio_repeat_cannot_absorb_a_line_before_its_first_column(self):
        command = "show ap radio-summary"
        title, rule, header, sep, first, second, total = fixtures(2)[1][command].splitlines()
        # Each of these fits entirely to the left of the reprinted first column.
        indent = " " * 32
        group = [indent + s for s in (header, sep, second)]
        for preceding in ["END", "new mode", "NF: noise floor", "TD/TM/TC: transmit time"]:
            with self.subTest(preceding=preceding):
                values, source, view = self.read(command, "\n".join([title, rule, header, sep, first, preceding, *group, total]))
                self.assertNotIn(command, values)
                self.assertEqual(source["status"], "parse_error")
                self.assertEqual([(b["kind"], len(b["rows"])) for b in view["table"]["blocks"]], [("preview", 1)] * 2)
        # The scanner can probe a real data row for a stacked header, then read it normally.
        values, source, _ = self.read(command, "\n".join([title, rule, header, sep, first, *group, total]))
        self.assertEqual(source["status"], "parsed")
        self.assertEqual(len(values[command]), 2)
        # Also reject an apparent single-line header with characters outside its ruler.
        group[0] = "END" + group[0][3:]
        values, source, view = self.read(command, "\n".join([title, rule, header, sep, first, *group, total]))
        self.assertNotIn(command, values)
        self.assertEqual(source["status"], "parse_error")
        self.assertEqual([len(b["rows"]) for b in view["table"]["blocks"]], [1])

    def test_preview_stops_when_required_columns_are_reordered(self):
        from test_table_v2_client_neighbors import fixed_table

        command = "show ap database long"
        first = {"Name": "FIRST", "IP Address": "192.0.2.1", "Status": "Up", "Wired MAC Address": "02:00:00:00:00:01"}
        second = {"Name": "SECOND", "IP Address": "192.0.2.2", "Status": "Up", "Wired MAC Address": "02:00:00:00:00:02"}
        opening = fixed_table("AP Database", list(first), [first])
        reordered = ["Name", "Status", "IP Address", "Wired MAC Address"]
        later = fixed_table("AP Database", reordered, [second]).splitlines()[2:]
        _, _, view = self.read(command, "\n".join([opening, "Unrecognized vendor message.", *later, "Total APs:2"]))
        block, = view["table"]["blocks"]
        self.assertEqual(block["kind"], "preview")
        self.assertEqual(block["rows"], [list(first.values())])

    def test_active_ap_with_no_serving_radio_or_cluster_role_keeps_its_row(self):
        from pathlib import Path
        path = Path(__file__).parent / "fixtures/aruba_cli/active_6ghz_sparse_01.txt"
        title, rule, header, sep, first, second, *_ = path.read_text(encoding="utf-8").splitlines()
        am = first.replace("AP:6GHz-HE:37S/15.0/21.8/0", "AM")
        frame = [title, rule, header, sep, second, "Unknown note.", header, sep, am, "Num APs:50"]
        _, _, view = self.read("show ap active details", "\n".join(frame))
        self.assertEqual([len(b["rows"]) for b in view["table"]["blocks"]], [1, 1])
        self.assertIn("AM", view["table"]["blocks"][1]["rows"][0])

    def test_partial_strict_batch_preserves_its_counters_but_previews_only_valid_measurements(self):
        command = "show ap radio-summary"
        title, rule, header, sep, first, second, total = fixtures(2)[1][command].splitlines()
        malformed = second.replace("-96/ 24/ 2", "bad/ 24/ 2")
        values, result, view = self.read(command, "\n".join([title, rule, header, sep, first, malformed, total]))
        self.assertEqual((result["status"], len(values[command])), ("partial", 1))
        stage = result["diagnostics"]["structure"]["stage2"]
        self.assertEqual((stage["parsed_record_count"], stage["dropped_row_count"]), (1, 1))
        block, = view["table"]["blocks"]
        self.assertEqual((block["kind"], len(block["rows"])), ("preview", 1))
        self.assertNotIn("bad/", json.dumps(block))
        _, _, verified = self.read(command, fixtures(2)[1][command])
        self.assertEqual(verified["table"]["blocks"][0]["kind"], "selected")

    def test_inventory_preview_requires_either_valid_address_even_for_down(self):
        from test_table_v2_client_neighbors import fixed_table
        fields = ["Name", "IP Address", "Status", "Wired MAC Address"]
        good = dict(zip(fields, ["offline AP", "-", "Down", "02:00:00:00:00:42"]))
        fake = dict(zip(fields, ["Note", "192.0.2.3", "example", "-"]))
        empty = dict(zip(fields, ["Note", "-", "Down", "-"]))
        raw = fixed_table("AP Database", fields, [good, fake, empty])
        _, _, view = self.read("show ap database long", raw + "\nUnrecognized vendor message.")
        block, = view["table"]["blocks"]
        self.assertEqual((block["kind"], len(block["rows"])), ("preview", 1))
        self.assertIn("offline AP", block["rows"][0])

    def test_preview_does_not_claim_readable_rows_beyond_display_limits(self):
        command = "show ap radio-summary"
        title, rule, header, sep, first, second, total = fixtures(2)[1][command].splitlines()
        frame = [title, rule, header, sep] + [first] * 300 + ["Unrecognized vendor", "Total Radios:1000"]
        _, _, view = self.read(command, "\n".join(frame))
        self.assertTrue(view["truncated"])
        self.assertEqual(len(view["table"]["blocks"][0]["rows"]), 256)

    def test_preview_stops_at_foreign_layout_and_ignores_unpopulated_blocks(self):
        command = "show ap radio-summary"
        title, rule, header, sep, first, second, total = fixtures(2)[1][command].splitlines()
        lines = [title, rule, header, sep, first, "unknown", header, sep, "no row here",
                 header, sep, second, "Band Summary", "------------", header, sep, second]
        _, _, view = self.read(command, "\n".join(lines))
        self.assertEqual([(b["kind"], len(b["rows"])) for b in view["table"]["blocks"]], [("preview", 1)] * 2)
        for boundary in ["Total Radios:1", "Active AP Table", "Unknown report\n----"]:
            _, _, view = self.read(command, "\n".join([title, rule, header, sep, first, boundary, header, sep, second]))
            self.assertEqual([b["kind"] for b in view["table"]["blocks"]], ["preview"])
            self.assertEqual(len(view["table"]["blocks"][0]["rows"]), 1)

    def test_complete_attribution_is_required(self):
        command = "show ap radio-summary"
        title, rule, header, sep, first, second, total = fixtures(2)[1][command].splitlines()
        frame = [title, rule, header, sep, first, "Unknown explanation", header, sep, second, total]
        for suffix, transport, prompt in ((["(lab) #show ap active"], "complete", True),
                                          ([], "capture_limit", True), ([], "complete", False)):
            _, _, view = self.read(command, "\n".join(frame + suffix), transport=transport, prompt=prompt)
            self.assertFalse(any(b["kind"] == "preview" for b in (view or {"table":{"blocks":[]}})["table"]["blocks"]))
