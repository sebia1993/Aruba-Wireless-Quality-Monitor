"""Synthetic UTC fixtures at the post-peer, pre-publication transaction boundary."""

import tempfile
import unittest

from awqm.ap_stability_detector import confirm_common, crash_evidence, evaluate
from awqm.storage import Store


T = 1_800_000_000
DAY = 86400


def sample(t, state, n=1, interval=600, **fields):
    row = dict(
        uid=f"lab:02:00:00:00:00:{n:02x}",
        at=T + t,
        site="lab",
        scope="alpha",
        state=state,
        name=f"AP-{n}",
        controller="C",
        group="G",
        deadline=T + t + interval + 30,
        interval=interval,
        db_flags="",
        active_flags="",
        uptime_source="database",
        uptime_verified=True,
        uptime=None,
    )
    row.update(fields)
    return row


class StabilityDetectorTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = self.enterContext(Store(tmp.name))
        self.tx = self.enterContext(self.store.stability.write())

    def mark(self, n=1):
        return self.tx.get("watermarks", sample(0, "UP", n)["uid"])

    def poll(self, t, state="UP", n=1, **fields):
        evaluate(self.tx, [sample(t, state, n, **fields)], T + t)
        return self.mark(n)

    def count(self, window="60m", n=1):
        metrics = self.mark(n)["metrics"][window]
        return tuple(metrics[k] for k in ("transitions", "cycles", "occurrences"))

    def rows(self, kind):
        return [e for e in self.tx.rows("events") if e["kind"] == kind]

    def test_a01_short_gap_replay_and_reordered_coverage(self):
        for t, state in enumerate(("UP", "DOWN", "DOWN", "UP")):
            self.poll(t * 60, state)
        self.assertEqual(self.count(), (2, 1, 1))
        self.assertEqual(self.mark()["metrics"]["60m"]["down_total"], 60)
        self.assertEqual(self.rows("STATE_DOWN")[0]["previous_at"], T)
        before = self.tx.rows("events")
        self.poll(180, "UP")
        self.poll(30, "DOWN")
        self.assertEqual(self.tx.rows("events"), before)
        self.assertEqual(self.mark()["state"], "UP")
        self.assertFalse(self.mark()["inspection"])

    def test_a02_initial_down_is_observed_but_not_an_occurrence(self):
        self.assertEqual(self.poll(0, "DOWN")["state"], "DOWN")
        self.poll(60, "DOWN")
        self.poll(70)
        self.assertEqual(self.count(), (1, 0, 0))

    def test_a03_c01_repeat_priority_independent_of_availability(self):
        self.poll(0)
        for t in (60, 300, 600):
            self.poll(t, "DOWN")
            row = self.poll(t + 60)
            if t == 300:
                self.assertEqual(self.count(), (4, 2, 2))
                self.assertEqual((row["state"], row["severity"], row["risk"]), ("UP", "normal", "R2"))
                self.assertTrue(row["rapid"] and row["repeat"])
        self.assertEqual(self.count(), (6, 3, 3))
        self.assertTrue(self.mark()["mandatory"])
        self.assertEqual(len(self.tx.rows("inspections")), 1)

    def test_a04_24h_v_acute_and_new_crash(self):
        for t in range(0, 14600, 60):
            row = self.poll(t, "DOWN" if t in (60, 7260, 14460) else "UP", interval=60)
            if t == 7260:
                self.assertEqual(row["risk"], "R1")
        self.assertEqual(row["risk"], "R2")
        self.assertEqual(self.count("24h"), (6, 3, 3))
        self.assertEqual(self.count("60m"), (2, 1, 1))
        for t in range(0, 8000, 300):
            self.poll(t, "DOWN" if t in (300, 7500) else "UP", 2)
        self.assertEqual(self.mark(2)["risk"], "R1")
        crash_evidence(self.tx, self.mark(2)["uid"], T + 8000)
        self.assertEqual(self.mark(2)["risk"], "R2")
        self.assertEqual(self.mark(2)["at"], T + 7800)

    def test_a05_recurrence_counts_kst_dates(self):
        for t in range(0, 3 * DAY + 601, 600):
            row = self.poll(t, "DOWN" if t in (600, DAY + 600, 3 * DAY + 600) else "UP")
        self.assertEqual(row["metrics"]["d7"], 3)
        self.assertEqual(self.count("24h")[2], 1)
        self.assertEqual(row["risk"], "R1")

    def test_a06_seven_days_do_not_multiply_starts(self):
        self.poll(0)
        for t in range(600, 7 * DAY + 601, 600):
            row = self.poll(t, "DOWN")
            if t == 7800:
                self.assertEqual(row["severity"], "urgent")
                self.assertEqual(row["metrics"]["60m"]["down_total"], 3600)
        self.assertEqual(row["severity"], "stale")
        self.assertEqual(self.count("30d"), (1, 0, 1))
        self.assertFalse(row["repeat"])
        self.assertTrue(row["inspection"])

    def test_a07_a08_reset_and_comparison_contract(self):
        for t, value in enumerate((3600, 90, 390, 90, 390, 90)):
            self.poll(t * 300, uptime=value)
        self.poll(1500, uptime=90)
        self.assertEqual(self.count(), (0, 0, 3))
        for n, seconds in enumerate((30, -30, -60, -61), 2):
            self.poll(0, n=n, uptime=3600)
            self.poll(300, n=n, uptime=3600 + seconds)
            self.assertEqual(self.count(n=n)[2], int(seconds < -60))
        self.poll(0, n=6, uptime=45)
        self.poll(300, n=6, uptime=120)
        self.assertEqual(self.count(n=6)[2], 0)
        self.assertTrue(self.rows("RESET_CLUE"))
        for n, override in enumerate(
            (
                {"uptime_verified": False},
                {"uptime_source": "active"},
                {"controller": "other", "moved": True},
            ),
            7,
        ):
            self.poll(0, n=n, uptime=3600)
            self.poll(300, n=n, uptime=90, **override)
            self.assertEqual(self.count(n=n)[2], 0)

    def test_a09_a14_quality_breaks_observed_span(self):
        for n, middle in enumerate(("DOWN", "UNKNOWN"), 1):
            self.poll(0, "DOWN", n)
            self.poll(600, middle, n, reason="TRUNCATED" if n == 2 else "")
            row = self.poll(1200, "DOWN", n)
            self.assertEqual(row["severity"], "urgent" if n == 1 else "watch")
            self.assertEqual(row["metrics"]["60m"]["down_total"], 1200 if n == 1 else 0)
        self.poll(0, n=3)
        self.poll(700, "DOWN", n=3)
        self.poll(750, "UNKNOWN", n=3)
        self.poll(810, "UP", n=3)
        self.assertEqual(self.count(n=3), (0, 0, 0))
        self.assertTrue(self.mark(3)["metrics"]["60m"]["gaps"])

    def test_a10_exclusive_lower_bound_and_overlap(self):
        self.poll(0)
        for t in range(600, 4201, 600):
            row = self.poll(t, "DOWN" if t < 2400 else "UP")
        self.assertEqual(self.count(), (1, 1, 0))
        self.assertEqual(row["metrics"]["60m"]["longest_down"], 1200)
        self.assertEqual(row["metrics"]["30m"]["down_total"], 0)

    def test_a11_no_early_recovery_and_no_invented_short_outage(self):
        for t in (0, 300, 600):
            self.poll(t, uptime=900 + t)
        self.assertEqual(self.count(), (0, 0, 0))
        for t, state in ((900, "DOWN"), (1200, "UP"), (1500, "DOWN"), (1800, "UP"), (2400, "UP")):
            self.poll(t, state)
        self.assertEqual(len(self.tx.rows("incidents")), 1)
        self.assertIsNone(self.mark()["recovered_at"])
        self.poll(3000)
        self.assertEqual(self.mark()["recovered_at"], T + 3000)
        self.assertEqual(len(self.rows("RECOVERED")), 1)

    def test_a12_downshift_does_not_close_review(self):
        for n in (1, 2):
            for t in range(0, DAY + 2401, 600):
                down = t in (600, 1800) or (n == 2 and t == 2400 + 77400)
                row = self.poll(t, "DOWN" if down else "UP", n)
                if t == 2400:
                    inspection = row["inspection"]
                if t == 2400 + 43200:
                    self.assertEqual(row["risk"], "R2")  # two starts still in 24h
                if t == DAY + 600 and n == 1:
                    self.assertEqual(row["risk"], "R1")
            self.assertEqual(row["risk"], "R0" if n == 1 else "R2")
            self.assertEqual(self.tx.get("inspections", inspection)["state"], "open")

    def test_a13_recurrence_exact_inclusive_horizon(self):
        for n in (1, 2):
            self.poll(0, n=n)
            one = self.poll(600, "DOWN", n)
            for t in range(1200, 2400 + DAY, 600):
                self.poll(t, n=n)
            two = self.poll(2400 + DAY + n - 1, "DOWN", n)
            self.assertNotEqual(one["incident"], two["incident"])
            self.assertEqual(one["family"] == two["family"], n == 1)
            self.assertEqual(two["recurrence"], n == 1)
            self.assertEqual(two["mandatory"], n == 1)

    def test_a15_a16_rename_move_new_hardware(self):
        self.poll(0, name="first", uptime=600)
        self.poll(600, name="second", controller="D", moved=True, uptime=1200)
        self.assertEqual(self.count(), (0, 0, 0))
        self.assertEqual(self.rows("OWNER_MOVED")[0]["exclusion"], "CLUSTER_HITLESS_FAILOVER")
        self.assertEqual(len(self.tx.rows("observations")), 2)
        self.poll(1200, "DOWN", name="second", controller="D")
        self.poll(1500, "UP", n=2, name="second", controller="D")
        self.assertEqual(self.count(n=2), (0, 0, 0))
        self.assertEqual(self.count()[2], 1)

    def cohort(self, count, **fields):
        for offset, state in ((0, "UP"), (600, "DOWN")):
            batch = [sample(offset, state, n, **fields) for n in range(1, count + 1)]
            evaluate(self.tx, batch + batch, T + offset)
        return self.mark()["common_candidate"]

    def test_a18_switch_and_wlc_denominators(self):
        for n, total, switch, match in (
            (1, 1, True, False),
            (2, 4, True, True),
            (2, 5, True, False),
            (4, 20, False, True),
            (4, 21, False, False),
            (5, 200, False, True),
        ):
            with self.subTest(n=n, total=total, switch=switch):
                with (
                    tempfile.TemporaryDirectory() as tmp,
                    Store(tmp) as store,
                    store.stability.write() as tx,
                ):
                    old, self.tx = self.tx, tx
                    try:
                        fields = (
                            dict(chassis="switch-id", port="1", lldp_at=T, switch_total=total)
                            if switch
                            else dict(controller_total=total)
                        )
                        self.assertEqual(bool(self.cohort(n, **fields)), match)
                    finally:
                        self.tx = old

    def test_a19_incomplete_or_stale_membership_never_supplies_ratio(self):
        self.assertFalse(self.cohort(2, chassis="switch-id", port="1", lldp_at=T - 400, switch_total=4))
        self.assertFalse(self.cohort(2, chassis="switch-id", port="1", lldp_at=T, switch_total=None))

    def test_a19_late_common_evidence_corrects_scores_without_erasing_history(self):
        parent = self.cohort(5, chassis="switch-id", port="1", lldp_at=T, switch_total=None)
        self.assertTrue(parent)
        self.assertEqual(self.count(), (1, 0, 1))
        self.assertEqual(len(self.tx.get("incidents", parent)["members"]), 5)
        before = self.rows("STATE_DOWN")
        result = confirm_common(self.tx, parent, T + 1200, "operator", "verified common outage")
        self.assertEqual(result["state"], "open")
        self.assertEqual(self.rows("STATE_DOWN"), before)
        self.assertEqual(len(self.rows("CORRECTION")), 5)
        self.assertEqual(self.count(), (0, 0, 0))
        self.assertEqual(self.mark()["state"], "DOWN")
        self.assertEqual(self.mark()["common"], parent)
        self.assertEqual(len(self.tx.rows("inspections")), 1)
        for t in (1200, 1800, 2400):
            for n in range(1, 6):
                self.poll(t, n=n)
        self.assertEqual(self.tx.get("incidents", parent)["state"], "recovered")
        self.assertEqual(self.count(), (0, 0, 0))

    def test_a20_maintenance_half_open_window_and_unapproved_clues(self):
        for n, kind in enumerate(("MAINTENANCE_MODE", "ADMIN_INITIATED_REBOOT", "PLANNED_UPGRADE"), 1):
            one = self.poll(0, n=n)
            self.tx.put(
                "maintenance",
                str(n),
                {
                    "uid": one["uid"],
                    "at": T,
                    "start": T + 60,
                    "end": T + 600,
                    "reason": "approved work",
                    "kind": kind,
                    "approved_by": "owner",
                },
            )
            self.assertEqual(self.poll(60, "DOWN", n)["exclusion"], kind)
            row = self.poll(600, "DOWN", n)
            self.assertEqual(row["first_down"], T + 600)
            self.assertEqual(self.count(n=n), (0, 0, 0))
        self.poll(0, n=4)
        self.assertEqual(self.poll(60, "DOWN", 4, db_flags="X")["exclusion"], "MAINTENANCE_MODE")
        self.poll(0, n=5)
        self.assertFalse(
            self.poll(60, "UNKNOWN", 5, reason="Rebooting")["exclusion"] == "PLANNED_UPGRADE"
        )
        self.poll(120, n=5)
        self.poll(180, "DOWN", n=5, boots_sent=2)
        self.assertEqual(self.count(n=5)[2], 1)

    def test_a17_excluded_or_unclassified_never_create_down(self):
        for n, mode in enumerate(("excluded", "unclassified"), 1):
            self.poll(0, "UP", n)
            inactive = self.poll(60, "DOWN", n, service=mode)
            self.assertEqual(inactive["state"], "UNKNOWN")
            self.assertTrue(inactive[mode])
            self.assertEqual(inactive["last_valid"], T)
            restored = self.poll(120, "UP", n, service="service")
            self.assertFalse(restored[mode])
            self.assertEqual(self.count(n=n), (0, 0, 0))
            self.assertFalse(restored["incident"])

    def test_a19_new_observation_without_denominator_replaces_old_count(self):
        for n in (1, 2, 3):
            self.poll(0, n=n, controller_total=10)
            self.poll(600, n=n)
        for n in (1, 2, 3):
            self.poll(1200, "DOWN", n=n)
        self.assertFalse(self.mark()["common_candidate"])

    def test_a19_disjoint_outages_and_review_transfer(self):
        self.cohort(5)
        for t in (1200, 1800, 2400):
            for n in range(1, 6):
                self.poll(t, "UP", n=n)
        common = self.mark()["common_candidate"]
        parent = confirm_common(self.tx, common, T + 2460, "admin", "power feed")
        self.assertEqual(parent["state"], "recovered")
        self.assertNotEqual(self.mark()["inspection"], "")
        self.assertEqual(self.count(), (0, 0, 0))
        self.poll(3000, "DOWN")
        next_case = self.poll(3600, "DOWN")
        self.assertFalse(next_case["common"])
        self.assertNotEqual(next_case["inspection"], parent["inspection"])
        self.assertEqual(self.count()[2], 1)

    def test_b02_time_gap_preserves_last_valid_observation(self):
        self.poll(0, "UP", uptime=3000)
        gap = self.poll(600, "UNKNOWN", uptime=None)
        self.assertEqual(gap["last_state"], "UP")
        self.assertEqual(gap["last_sample"]["uptime"], 3000)
        self.assertEqual(gap["last_valid"], T)
        row = self.poll(1200, "DOWN")
        self.assertIsNone(row["first_up"])
        self.assertEqual(self.count(), (0, 0, 0))

    def test_a16_identity_conflict_never_replaces_prior_serial_or_owner(self):
        self.poll(0, serial="A")
        row = self.poll(600, "UNKNOWN", controller="D", serial="B", reason="IDENTITY_UNRESOLVED")
        self.assertEqual((row["controller"], row["serial"]), ("C", "A"))
        self.assertEqual(self.tx.rows("observations")[-1]["serial"], "B")
