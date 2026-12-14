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

    def test_recovered_window_extends_only_the_explicit_history_and_recurrence_withdraws(self):
        status = OperatorRFEpisodes()
        def step(at, level, continuous=True, cohort="same"):
            status.advance("w", at, {"ap": ((cohort,), level, "AP-1", "tok")}, continuous=continuous)
        step(60, 2, False)
        step(120, 0)
        for at in range(180, 1861, 60):
            step(at, 0)
        self.assertFalse(status.read(1860, {"w"}, set())["returned"])
        got = status.read(1860, {"w"}, set())["recently_resolved"]
        self.assertEqual(got, {"rows": [{"ap_name": "AP-1", "ap_id": "tok", "at": 120}], "total": 1})
        self.assertFalse(status.read(1860, {"w"}, {"ap"})["recently_resolved"]["rows"])
        self.assertFalse(status.read(1920, {"w"}, set())["recently_resolved"]["rows"])
        step(1920, 1)
        step(1980, 0)
        self.assertEqual(status.read(1980, {"w"}, set())["recently_resolved"]["rows"][0]["at"], 1980)
        step(2040, 1)
        self.assertFalse(status.read(2040, {"w"}, set())["recently_resolved"]["rows"])
        step(2100, 0)
        step(2160, 0, False)
        self.assertFalse(status.read(2160, {"w"}, set())["recently_resolved"]["rows"])

    def test_recent_recovery_cap_verified_identity_and_no_duplicates(self):
        status = OperatorRFEpisodes()
        def state(level):
            return {str(i): (("same",), level, f"AP-{i:02}", f"tok-{i}") for i in range(22)}
        status.advance("a", 60, state(1), continuous=False)
        status.advance("a", 120, state(0), continuous=True)
        status.advance("b", 120, {"0": (("same",), 0, "AP-00", "tok-0")}, continuous=False)
        got = status.read(120, {"a", "b"}, set())["recently_resolved"]
        self.assertEqual(got["total"], 21)
        self.assertEqual(len(got["rows"]), 20)
        self.assertNotIn("AP-00", {item["ap_name"] for item in got["rows"]})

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


class RadioDurationTests(unittest.TestCase):
    def test_ack_revision_remains_until_confirmed_worsening_or_new_episode(self):
        from awqm.operator_rf_episodes import OperatorRadioDuration
        view = OperatorRadioDuration()
        watch = [("utilization", "watch")]
        danger = [("noise", "danger")]
        def submit(at, prior, triggers, channel=44):
            view.advance("w", at, {"r": (("ap", "5GHz", channel, 1), triggers)}, prior)
            return view.acknowledgment_revision("w", "r", at, triggers[0][1]) if triggers else None
        first = submit(60, None, watch)
        self.assertEqual(first, 60)
        self.assertEqual(submit(120, 60, watch), first)
        worse = submit(180, 120, danger)
        self.assertEqual(worse, 180)
        self.assertEqual(submit(240, 180, watch), worse)
        self.assertIsNone(view.acknowledgment_revision("w", "r", 241, "watch"))
        submit(300, 240, [])
        self.assertEqual(submit(360, 300, watch), 360)
        self.assertEqual(submit(420, None, watch), 420)
        self.assertEqual(submit(480, 420, watch, channel=48), 480)

    def test_individual_metric_severity_and_identity_are_not_interchangeable(self):
        from awqm.operator_rf_episodes import OperatorRadioDuration
        view = OperatorRadioDuration()

        def step(at, prior, *triggers, channel=44):
            view.advance("wlc", at, {"radio": (("ap", "5GHz", channel, 1), triggers)}, prior)

        load = ("utilization", "watch")
        noise = ("noise", "watch")
        step(60, None, load)
        step(120, 60, noise)
        self.assertIsNone(view.read("wlc", "radio", 120, "watch"))
        step(180, 120, load, noise)
        self.assertEqual(view.read("wlc", "radio", 180, "watch"),
                         {"metric": "noise", "level": "watch", "seconds": 60})
        step(240, 180, load, noise, channel=48)
        self.assertIsNone(view.read("wlc", "radio", 240, "watch"))
        self.assertIsNone(view.read("other", "radio", 240, "watch"))
        self.assertIsNone(view.read("wlc", "radio", 180, "watch"))
        step(300, None, load)
        self.assertIsNone(view.read("wlc", "radio", 300, "watch"))
        step(360, 300, load)
        self.assertIsNone(view.read("wlc", "radio", 360, "danger"))
        self.assertEqual(view.read("wlc", "radio", 360, "watch")["seconds"], 60)
        view.retain(())
        self.assertIsNone(view.read("wlc", "radio", 360, "watch"))
