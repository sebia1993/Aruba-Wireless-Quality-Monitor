"""Synthetic ArubaOS show switches membership evidence."""
import unittest

from awqm.cli_response import CliReply, ReceiveEvidence
from awqm.mm_collection import Grant, SWITCHES, parse_status


class ManagementAreaEvidenceTests(unittest.TestCase):
    def parse(self, *, footer=True, extra_role="standby", member_role="MD", include_second=True, total=None, pager_break_offsets=(), echo_status="matched"):
        source = "192.0.2.1"
        members = ("192.0.2.2", "192.0.2.3")
        rows = [(source, "conductor", "up"), (members[0], member_role, "up"),
                ("192.0.2.10", extra_role, "up")]
        if include_second:
            rows.append((members[1], "MD", "down"))
        lines = ["All Switches", "------------", "IP Address          Type          Status",
                 "----------          ----          ------"]
        lines.extend(f"{address:20}{role:14}{status}" for address, role, status in rows)
        if footer:
            lines.append(f"Total Switches: {len(rows) if total is None else total}")
        body = "\n".join(lines)
        evidence = ReceiveEvidence(SWITCHES, source="ssh", sequence=1,
                                   received_bytes=len(body), prompt_status="matched",
                                   echo_status=echo_status, pager_break_offsets=pager_break_offsets)
        roster = {}
        status, observed = parse_status(Grant(SWITCHES, 180, members, 3600, source),
                                        CliReply(body, evidence), membership=roster)
        return status, observed, roster

    def test_typed_complete_table_keeps_only_md_rows_including_down(self):
        status, rows, roster = self.parse()
        self.assertEqual(status, "parsed")
        self.assertEqual([row["state"] for row in rows], ["UP", "DOWN"])
        self.assertEqual(roster, {"members": ("192.0.2.2", "192.0.2.3")})

    def test_missing_footer_cannot_be_used_for_area_membership(self):
        status, _, roster = self.parse(footer=False)
        self.assertEqual(status, "parsed")  # legacy diagnostics still usable
        self.assertEqual(roster, {})

    def test_out_of_scope_md_remains_rejected(self):
        status, _, roster = self.parse(extra_role="MD")
        self.assertEqual((status, roster), ("parse_error", {}))

    def test_unknown_member_role_produces_no_area_membership(self):
        _, _, roster = self.parse(member_role="unknown")
        self.assertEqual(roster, {})

    def test_counted_absence_is_separate_from_legacy_diagnostic_status(self):
        status, rows, roster = self.parse(include_second=False)
        self.assertEqual(status, "partial")
        self.assertEqual(rows[1]["state"], "UNKNOWN")
        self.assertEqual(roster, {"members": ("192.0.2.2",)})

    def test_mismatched_footer_is_not_negative_evidence(self):
        status, _, roster = self.parse(include_second=False, total=4)
        self.assertEqual((status, roster), ("parse_error", {}))

    def test_page_transition_or_unmatched_echo_never_changes_membership(self):
        for opts in ({"pager_break_offsets": (10,)}, {"echo_status": "absent"}):
            with self.subTest(opts=opts):
                status, _, roster = self.parse(**opts)
                self.assertEqual(status, "parsed")  # status display remains unchanged
                self.assertEqual(roster, {})
