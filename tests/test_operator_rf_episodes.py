import unittest

from awqm.operator_rf_episodes import OperatorRFEpisodes


class EpisodeTests(unittest.TestCase):
    def test_transitions_and_scope(self):
        status = OperatorRFEpisodes()
        rows = lambda level: {"ap": ((("radio", ("5GHz", 36, 1)),), level, "AP-1", "safe-token")}
        for at, level in ((60, 0), (120, 1), (180, 2), (240, 0), (300, 1), (360, 0)):
            status.advance("wlc", at, rows(level), continuous=at != 60)
        got = status.read(360, {"wlc"}, set())
        self.assertEqual(got["repeat"][0]["count"], 2)
        self.assertEqual(got["returned"][0]["at"], 360)
        self.assertFalse(status.read(360, {"other"}, set())["repeat"])
        self.assertFalse(status.read(360, {"wlc"}, {"ap"})["repeat"])
        self.assertFalse(status.read(960, {"wlc"}, set())["returned"])

    def test_missing_changed_cohort_and_gap_never_recover(self):
        for cohort, observed, continuous in (("same", False, True), ("other", True, True),
                                              ("same", True, False), ("same", True, True)):
            with self.subTest(cohort=cohort, observed=observed, continuous=continuous):
                status = OperatorRFEpisodes()
                status.advance("w", 60, {"id": (("same",), 2, "AP", "tok")}, continuous=False)
                current = {"id": ((cohort,), None, "AP", "tok")} if observed else {}
                status.advance("w", 120, current, continuous=continuous)
                view = status.read(120, {"w"}, set())
                self.assertFalse(view["returned"])
                self.assertEqual(bool(view["missing"]), continuous)
                status.advance("w", 180, {"id": (("same",), 0, "AP", "tok")}, continuous=True)
                self.assertFalse(status.read(180, {"w"}, set())["returned"])

    def test_duplicate_out_of_order_and_midnight(self):
        status = OperatorRFEpisodes()
        values = lambda n: {"id": (("same",), n, "AP", "tok")}
        start = 54000
        for at, level in ((start-180, 0), (start-120, 2), (start-60, 0),
                          (start-60, 2), (start-120, 1), (start, 2)):
            status.advance("w", at, values(level), continuous=True)
        self.assertFalse(status.read(start, {"w"}, set())["repeat"])
        status.retain(set())
        self.assertFalse(status.read(start, {"w"}, set())["returned"])

    def test_top_five_and_duplicate_physical_ap(self):
        status = OperatorRFEpisodes()
        def state(level):
            return {str(i): (("same",), level, f"AP-{i}", f"token-{i}") for i in range(7)}
        for at, level in ((60, 0), (120, 2), (180, 0), (240, 1)):
            status.advance("w", at, state(level), continuous=at != 60)
        status.advance("w2", 240, {"0": (("same",), 0, "AP-0", "token-0")}, continuous=False)
        result = status.read(240, {"w", "w2"}, set())
        self.assertEqual([item["ap_name"] for item in result["repeat"]],
                         ["AP-1", "AP-2", "AP-3", "AP-4", "AP-5"])
