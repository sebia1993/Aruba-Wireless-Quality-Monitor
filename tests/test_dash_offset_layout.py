import unittest

from awqm.cli_tables import ArubaTableParser


class DashOffsetLayoutTests(unittest.TestCase):
    def test_offsets_are_column_starts_and_keep_compound_and_empty_cells(self):
        header = "bss                 ess              Flags    NF/U/I"
        separator = "---                 ---              -----    ------"
        layout = ArubaTableParser.from_header(header, separator)
        self.assertEqual(layout.starts, (0, 20, 37, 46))
        row = layout.row("02:00:00:00:00:19   Lab  Guest                -96/ 70/ 4")
        self.assertEqual(row, {"bss": "02:00:00:00:00:19", "ess": "Lab  Guest",
                               "flags": "", "nf/u/i": "-96/ 70/ 4"})

    def test_adjusts_two_character_overflow_and_early_next_value(self):
        layout = ArubaTableParser.from_header("Name      Group       Status",
                                              "----      -----       ------")
        self.assertEqual(layout.cells("ABCDEFGHIJKL Guest    Up 2d"),
                         ("ABCDEFGHIJKL", "Guest", "Up 2d"))
        self.assertEqual(layout.cells("short   AGroup        Up 2d"),
                         ("short", "AGroup", "Up 2d"))
        two = ArubaTableParser.from_header("Name      Flags", "----      -----")
        self.assertEqual(two.cells("ABCDEFGHIJKL"), ("ABCDEFGHIJKL", ""))

    def test_each_line_of_an_indented_titled_header_must_fit_its_ruler(self):
        lines = ["Table", "-----", "        AP       IP", "        Name     Address", "        --       -------"]
        _, layout = ArubaTableParser.after_title(lines, 0)
        self.assertEqual(layout.columns, ("ap name", "ip address"))
        for index in (2, 3):
            damaged = list(lines)
            damaged[index] = "END" + damaged[index][3:]
            with self.subTest(index=index), self.assertRaises(ValueError):
                ArubaTableParser.after_title(damaged, 0)

    def test_requires_distinct_dash_groups_and_merges_stacked_labels(self):
        lines = ["Table", "-------", "AP        IP          Standby",
                 "Name      Address     IP", "--        -------     -------"]
        idx, layout = ArubaTableParser.after_title(lines, 0, {"ap name": "name"})
        self.assertEqual(idx, 4)
        self.assertEqual(layout.columns, ("name", "ip address", "standby ip"))
        for line in ("----", "-  -", "--  192.0", "--- ---  extra"):
            self.assertFalse(ArubaTableParser.is_separator(line))
