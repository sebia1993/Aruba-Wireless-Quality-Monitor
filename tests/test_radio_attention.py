"""RE-002 (S03) tests: separated observation-based Radio attention candidates vs. attested quality."""
import json
import sqlite3
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from awqm.aos8 import ControllerSnapshot
from awqm.diagnostic_view import DiagnosticView
from awqm.engine import Engine
from awqm.live_clients import LiveClients
from awqm.live_neighbors import LiveNeighbors
from awqm.model import Radio
from awqm.observation_scope import Scope, scoped_view
from awqm.operations_overview import summarize
from awqm.quality_ledger import QualityLedger
from awqm.radio_attention import (
    OBSERVATION_ATTENTION_LIMIT,
    REFERENCE_THRESHOLDS,
    evaluate_current_candidate,
    evaluate_radio_observation_attention,
    summarize_radio_attention,
)
from awqm.storage import Store
from awqm.worker import ControllerWorker
from test_aos8 import sample, table


class Clock:
    def __init__(self, start=2000):
        self.t = start

    def now(self):
        return self.t


class FakeSession:
    def __init__(self, responses):
        self.responses = dict(responses)
        self.calls = []
        self.closed = False

    def open(self):
        self.closed = False

    def run(self, name, timeout=30):
        self.calls.append(name)
        return self.responses[name]

    def close(self):
        self.closed = True


def _radio(idx, *, controller="WLC-1", band="5GHz", channel=44, observed_at=2000,
           util=20, intf=2, noise=-95):
    ap_id = f"site:02:00:00:00:{idx // 256:02x}:{idx % 256:02x}"
    slot = 0 if band == "5GHz" else 1
    return Radio(
        radio_id=f"{ap_id}:{slot}",
        ap_id=ap_id,
        ap_name=f"AP-{idx:03d}",
        controller=controller,
        band=band,
        channel=channel,
        observed_at=observed_at,
        utilization=util,
        interference=intf,
        noise=noise,
        source="aos8-cli-unvalidated",
    )


class RadioAttentionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.store = Store(self.root / "data", mode="diagnostic")
        self.ledger = QualityLedger(self.store)

    def test_candidate_retains_only_verified_sample_for_inclusive_three_periods(self):
        row = {"observed_at": 2000, "utilization": 80}
        state = dict(observation_status="delayed", reason="refresh_delayed", connected=True,
                     last_radio_success_at=2000, last_db_commit_at=2000,
                     sample_radio_interval=60, scheduled_radio_interval=600)
        def ev(now, **overrides):
            return evaluate_current_candidate(row, now=now, publication={"status": "ok"},
                                              controller={**state, **overrides})
        self.assertTrue(ev(2180)["candidate"])
        self.assertFalse(ev(2181)["candidate"])
        self.assertFalse(ev(2240)["candidate"])
        self.assertFalse(ev(1999)["candidate"])
        self.assertFalse(ev(2060, last_db_commit_at=1999)["candidate"])
        self.assertFalse(ev(2060, reason="session_reconnected")["candidate"])
        self.assertFalse(ev(2060, observation_status="failed")["candidate"])
        self.assertEqual(ev(2060, sample_radio_interval=None)["reason"], "candidate_period_unconfirmed")

    def test_same_two_band_candidate_order_for_top_five_and_all_pages(self):
        clock = Clock(2180)
        view = DiagnosticView(self.store, clock.now, key=b"final-candidate-pages", incidents=self.ledger.incidents)
        radios = [_radio(i, observed_at=2000, band="5GHz" if i % 2 else "2.4GHz",
                        util=90 - (i // 2) % 10) for i in range(1, 54)]
        radios.extend([_radio(60, observed_at=2000, band="6GHz", channel=5, util=100),
                       _radio(61, observed_at=2000, util=100),
                       _radio(62, observed_at=1999, util=100)])
        self.store.save_batch(radios)
        pipeline = {"mode": "standard", "generation": 1, "connected": True,
                    "commands": {"show ap radio-summary": {"status": "success",
                    "last_success_at": 2000, "last_success_generation": 1,
                    "sample_interval": 60, "scheduled_interval": 60}}}
        counts = dict(pipeline=pipeline, strict_fresh=False, identified_count=54, last_db_commit_at=2000)
        view.publish({"radio_observation": {"controllers": {"WLC-1": counts}},
                      "wips_ap_ids": [radios[-2].ap_id], "coherent_controllers": 1,
                      "expected_controllers": 1}, current=[])
        top = summarize(view, {"rf_band": "5GHz"}, source="service")["rf_candidates"]
        all1 = summarize(view, {"rf_band": "2.4GHz", "band": "2.4GHz", "candidate_page": "1"},
                         source="service")["rf_candidates"]
        all2 = summarize(view, {"candidate_page": "2"}, source="service")["rf_candidates"]
        self.assertEqual(top["candidate_total"], 53)
        self.assertEqual(top["items"], all1["items"][:5])
        self.assertEqual({r["band"] for r in top["items"]}, {"5GHz", "2.4GHz"})
        self.assertTrue(all1["has_next"])
        self.assertFalse(all2["has_next"])
        self.assertEqual(len(all2["items"]), 3)
        self.assertEqual(len({r["id"] for r in all1["items"] + all2["items"]}), 53)
        self.assertTrue(all(r["observed_at"] == 2000 for r in all1["items"] + all2["items"]))

    def test_suspected_ap_projection_from_published_radios_preserves_physical_scope(self):
        clock = Clock(2000)
        view = DiagnosticView(self.store, clock.now, key=b"suspected-physical-scope",
                              incidents=self.ledger.incidents)
        first = _radio(1, util=80, intf=35)
        other_band = _radio(1, controller="WLC-2", band="2.4GHz", noise=-72)
        same_name = replace(_radio(2, controller="WLC-2", util=82), ap_name=first.ap_name)
        old = _radio(3, controller="WLC-2", observed_at=1999, util=99)
        self.store.save_batch([first, other_band, same_name, old])
        pipeline = {"mode": "standard", "generation": 1, "connected": True,
                    "commands": {"show ap radio-summary": {"status": "success",
                    "last_success_at": 2000, "last_success_generation": 1,
                    "sample_interval": 60, "scheduled_interval": 60}}}
        view.publish({"radio_observation": {"controllers": {
            slot: dict(pipeline=pipeline, strict_fresh=True, identified_count=n,
                       last_db_commit_at=2000) for slot, n in [("WLC-1", 1), ("WLC-2", 3)]}},
            "coherent_controllers": 2, "expected_controllers": 2}, current=[])
        def overview(**filters):
            return summarize(view, filters, source="service")["rf_candidates"]
        full = overview()
        self.assertEqual(full["candidate_total"], 3)
        self.assertEqual(full["suspected_aps"]["total"], 2)
        items = full["suspected_aps"]["items"]
        both = next(ap for ap in items if len(ap["radios"]) == 2)
        self.assertEqual(set(both["controllers"]), {"WLC-1", "WLC-2"})
        self.assertEqual({r["band"] for r in both["radios"]}, {"5GHz", "2.4GHz"})
        self.assertEqual({t["metric"] for r in both["radios"] for t in r["triggers"]},
                         {"utilization", "interference", "noise"})
        self.assertEqual({ap["ap_name"] for ap in items}, {first.ap_name})
        self.assertEqual(overview(controller="WLC-1")["suspected_aps"]["total"], 1)
        hidden = view.token("maintenance-ap\0" + first.ap_id)
        self.assertEqual(overview(maintenance=hidden)["suspected_aps"]["total"], 2)
        self.assertEqual(overview(candidate_page="1", candidate_mode="attention",
                                  band="2.4GHz")["suspected_aps"]["total"], 1)
        clock.t += 181
        self.assertIsNone(overview()["suspected_aps"]["total"])

        # Source ownership moves to WLC-2 at a new publication epoch. The
        # same physical AP retains one row and an older observation is not
        # inherited from WLC-1 or from the different AP with the same name.
        stamp = clock.t
        self.store.save_batch([
            replace(first, controller="WLC-2", observed_at=stamp),
            replace(other_band, observed_at=stamp),
        ])
        moved_pipeline = {"mode": "standard", "generation": 2, "connected": True,
                          "commands": {"show ap radio-summary": {"status": "success",
                          "last_success_at": stamp, "last_success_generation": 2,
                          "sample_interval": 60, "scheduled_interval": 60}}}
        view.publish({"radio_observation": {"controllers": {"WLC-2": dict(
            pipeline=moved_pipeline, strict_fresh=True, identified_count=2,
            last_db_commit_at=stamp)}}, "coherent_controllers": 1,
            "expected_controllers": 2}, current=[])
        moved = overview()["suspected_aps"]
        self.assertEqual(moved["total"], 1)
        self.assertEqual(moved["items"][0]["controllers"], ["WLC-2"])
        self.assertEqual(moved["items"][0]["observed_at"], stamp)
        self.assertEqual(len(moved["items"][0]["radios"]), 2)
        self.assertIsNone(overview(controller="WLC-1")["suspected_aps"]["total"])

    def test_legacy_maintenance_keeps_current_rows_and_pagination(self):
        clock = Clock(2000)
        view = DiagnosticView(self.store, clock.now, key=b"ui-maintenance-scope", incidents=self.ledger.incidents)
        rows = [_radio(1, util=93), _radio(2, util=80), _radio(3, util=10)]
        self.store.save_batch(rows)
        pipeline = {"mode":"standard","generation":1,"connected":True,
                    "commands":{"show ap radio-summary":{"status":"success","last_success_at":2000,
                    "last_success_generation":1,"sample_interval":60,"scheduled_interval":60}}}
        view.publish({"radio_observation":{"controllers":{"WLC-1":dict(
            pipeline=pipeline,strict_fresh=True,identified_count=3,last_db_commit_at=2000)}},
            "coherent_controllers":1,"expected_controllers":1},current=[])
        hidden = view.token("maintenance-ap\0" + rows[0].ap_id)
        baseline = summarize(view, {}, source="service")
        self.assertEqual(baseline["rf_candidates"]["candidate_total"], 2)
        self.assertEqual(baseline["operator_noc"]["candidate_total"], 2)
        result = summarize(view, {"maintenance": hidden}, source="service")
        self.assertEqual(result["operator_noc"], baseline["operator_noc"])
        self.assertNotIn("id", result["operator_noc"]["items"][0])
        self.assertEqual(summarize(view, {"band":"2.4GHz"}, source="service")["operator_noc"]["candidate_total"], 0)
        self.assertEqual(result["rf_candidates"], baseline["rf_candidates"])
        for index in (1,2,3):
            args = dict(sort="utilization", size=1, page=index, operator_summary=True)
            self.assertEqual(view.page(**args, maintenance=hidden),view.page(**args))
        self.assertEqual(summarize(view, {}, source="service")["rf_candidates"]["candidate_total"], 2)

    def test_review_mode_is_opt_in_scoped_and_paginated_after_filter(self):
        clock = Clock(2000)
        view = DiagnosticView(self.store, clock.now, key=b"incident-reference-mode",
                              incidents=self.ledger.incidents)
        rows = [_radio(1, util=20), _radio(2, util=75), _radio(3, band="2.4GHz", util=98),
                _radio(4, observed_at=1999, util=100), _radio(5, util=60)]
        self.store.save_batch(rows)
        pipeline = {"mode": "standard", "generation": 1, "connected": True,
                    "commands": {"show ap radio-summary": {"status": "success",
                    "last_success_at": 2000, "last_success_generation": 1,
                    "sample_interval": 60, "scheduled_interval": 60}}}
        view.publish({"radio_observation": {"controllers": {"WLC-1": dict(
            pipeline=pipeline, strict_fresh=True, identified_count=5, last_db_commit_at=2000)}},
            "coherent_controllers":1, "expected_controllers":1}, current=[])
        def overview(**params):
            return summarize(view, {"candidate_page": "1", **params}, source="service")["rf_candidates"]
        default = overview(band="5GHz")
        self.assertEqual(default["candidate_total"], 3)
        self.assertNotIn("review_matches", default)
        all_rows = overview(candidate_mode="all", band="5GHz")
        self.assertEqual(all_rows["review_matches"], 3)
        self.assertEqual(all_rows["candidate_total"], 2)
        self.assertEqual(summarize(view, {"q":"AP-005"}, source="service")["rf_candidates"]["suspected_aps"]["total"], 1)
        self.assertEqual(default["suspected_aps"]["total"], 2)
        self.assertEqual([row["status"] for row in all_rows["items"]],
                         ["danger", "watch", "normal_reference"])
        high = overview(candidate_mode="high_utilization", band="5GHz")
        self.assertEqual(high["review_matches"], 1)
        self.assertEqual(high["items"][0]["ap_name"], "AP-002")
        self.assertTrue(high["items"][0]["reference_only"])
        search = overview(candidate_mode="attention", q="AP-005")
        self.assertEqual(search["review_matches"], 1)
        self.assertEqual(search["items"][0]["ap_name"], "AP-005")
        absent = overview(candidate_mode="attention", q="unmatched")
        self.assertEqual(absent["items"], [])
        self.assertEqual(absent["scope_rows"], 0)
        with self.assertRaises(ValueError):
            overview(candidate_mode="invalid")

    def test_review_client_sort_only_uses_fresh_counts_before_slicing(self):
        def row(idx, clients, util, *, fresh=True, available=True):
            value = {"id": str(idx), "ap_name": "AP-" + str(idx), "clients": clients,
                     "utilization": util, "interference": 0, "noise": -100}
            return value, {"display_fresh": fresh}, evaluate_radio_observation_attention(value, eligible=available)
        values = [row(1, 1, 80), row(2, 17, 20), row(3, 42, 30, fresh=False),
                  row(4, 99, 99, available=False), row(5, 10, 75)]
        def page(n):
            return summarize_radio_attention(values, available=True, display_limit=1, page=n,
                                             review_mode="clients")["observation_candidates"]
        self.assertEqual(page(1)["review_matches"], 4)
        self.assertEqual(page(1)["items"][0]["clients"], 17)
        self.assertEqual(page(2)["items"][0]["clients"], 10)
        self.assertIsNone(page(4)["items"][0]["clients"])
        self.assertFalse(page(4)["has_next"])

    def test_delayed_scoped_read_cannot_replace_new_radio_scores(self):
        clock = Clock()
        view = DiagnosticView(self.store, clock.now)
        def publish(util):
            row = _radio(1, util=util, observed_at=clock.t)
            self.store.save(row)
            view.publish({"coherent_controllers": 1, "expected_controllers": 1},
                         current=[(row.radio_id, clock.t)])

        publish(10)
        previous = scoped_view(view, Scope(frozenset({"WLC-1"}), ("WLC-1",), (), (), (), None, clock.t))
        clock.t += 1
        publish(95)
        # A read bound to the previous publication only gets to score its
        # retained rows after the writer has published the next generation.
        self.assertEqual(previous.page(operator_summary=True)["operator_summary"]["danger"], 0)
        self.assertEqual(view.page(operator_summary=True)["operator_summary"]["danger"], 1)
        self.assertEqual(view.page(quick="attention")["total"], 1)

    def test_radio_scores_keep_live_eligibility_rows_and_maintenance_independent(self):
        clock = Clock(2000)
        view = DiagnosticView(self.store, clock.now, key=b"published-radio-scope")
        def publish(util):
            rows = [_radio(1, util=util, observed_at=clock.t),
                    _radio(2, util=80, observed_at=clock.t)]
            self.store.save_batch(rows)
            view.publish({"coherent_controllers": 1, "expected_controllers": 1},
                         current=[(r.radio_id, clock.t) for r in rows])
            return view.token("maintenance-ap\0" + rows[0].ap_id)

        hidden = publish(85)
        def page(**kw):
            return view.page(sort="severity", operator_summary=True, **kw)

        first = page()
        self.assertEqual(first["operator_summary"]["danger"], 2)
        first["rows"][0]["observation_attention"]["triggers"].clear()
        self.assertEqual(page(maintenance=hidden)["operator_summary"]["danger"], 2)
        self.assertTrue(page(query="AP-001")["rows"][0]["observation_attention"]["triggers"])
        self.assertEqual(page()["operator_summary"]["danger"], 2)
        clock.t += 100
        self.assertEqual(page(quick="attention")["total"], 0)
        self.assertIsNone(page()["operator_summary"]["danger"])
        publish(10)
        result = page()
        self.assertEqual(result["operator_summary"]["danger"], 1)
        self.assertEqual([r["ap_name"] for r in result["rows"]], ["AP-002", "AP-001"])
        self.assertEqual(result["rows"][1]["observation_attention"]["observed_at"], clock.t)

    def test_quick_radio_filter_applies_to_population_before_pagination(self):
        clock = Clock(2000)
        view = DiagnosticView(self.store, clock.now, key=b"quick-radio-population",
                              incidents=self.ledger.incidents)
        rows = [_radio(1, util=20), _radio(2, util=75), _radio(3, util=85),
                _radio(4, band="2.4GHz", util=98),
                _radio(5, observed_at=1000, util=99), _radio(6, util=55)]
        self.store.save_batch(rows)
        pipeline = {"mode": "standard", "generation": 1, "connected": True,
                    "commands": {"show ap radio-summary": {"status": "success",
                    "last_success_at": 2000, "last_success_generation": 1,
                    "sample_interval": 60, "scheduled_interval": 60}}}
        view.publish({"radio_observation": {"controllers": {"WLC-1": dict(
            pipeline=pipeline, strict_fresh=True, identified_count=5, last_db_commit_at=2000)}},
            "coherent_controllers":1, "expected_controllers":1}, current=[])
        all_rows = view.page(band="5GHz", operator_summary=True)
        self.assertEqual(all_rows["operator_summary"]["inventory"], 6)
        first = view.page(band="5GHz", quick="high_utilization", size=1, sort="utilization")
        last = view.page(band="5GHz", quick="high_utilization", size=1, page=2, sort="utilization")
        self.assertEqual(first["total"], 2)
        self.assertEqual(first["operator_summary"]["danger"], 2)
        self.assertEqual(first["operator_summary"]["watch"], 0)
        self.assertEqual([first["rows"][0]["ap_name"],last["rows"][0]["ap_name"]],["AP-003","AP-002"])
        attention = view.page(band="5GHz", quick="attention", size=1)
        self.assertEqual(attention["total"], 3)
        self.assertEqual(attention["operator_summary"]["watch"], 1)
        self.assertEqual(view.page(query="no such AP", quick="attention")["total"],0)

        from awqm.observations_view import summarize_aps
        first_ap = summarize_aps(view, source="service", band="5GHz", quick="high_utilization",
                                 sort="utilization", size=1)
        second_ap = summarize_aps(view, source="service", band="5GHz", quick="high_utilization",
                                  sort="utilization", size=1, page=2)
        self.assertEqual(first_ap["total"], 2)
        self.assertEqual([first_ap["rows"][0]["ap_name"], second_ap["rows"][0]["ap_name"]], ["AP-003","AP-002"])
        self.assertEqual(first_ap["operator_summary"]["danger"],2)
        self.assertEqual(first_ap["operator_summary"]["watch"],0)
        clock.t += 100
        self.assertEqual(view.page(quick="high_utilization")["total"],0)
        self.assertIsNone(view.page(quick="attention")["operator_summary"]["danger"])
        with self.assertRaises(ValueError):
            view.page(quick="bad mode")

    def test_ap_missing_metric_requires_evidence_for_the_full_selected_scope(self):
        from awqm.observations_view import _ap_operator_reading
        fresh = dict(band="5GHz", display_fresh=True, observation_status="observed",
                     observed_at=100, utilization=None, interference=0, clients=None)
        old = dict(fresh, display_fresh=False, observation_status="delayed", observed_at=90)
        def missing(*rows):
            return _ap_operator_reading({"_radios":rows}, "5GHz")["metric_availability"]
        self.assertEqual(missing(fresh), {"utilization":"device_omission", "clients":"device_omission"})
        self.assertEqual(missing(fresh, old), {"utilization":"refresh_delayed", "clients":"refresh_delayed"})
        self.assertEqual(missing(old), {"utilization":"refresh_delayed", "interference":"refresh_delayed",
                                        "clients":"refresh_delayed"})
        self.assertEqual(missing(dict(fresh, utilization=101, clients=-1)), {})
        self.assertEqual(missing(dict(fresh, band="2.4GHz")), {})

    def test_ap_operator_reading_does_not_sum_clients_or_use_stale_metrics(self):
        from awqm.observations_view import _ap_operator_reading
        def row(band, current, clients, util, level):
            return {"band":band, "display_fresh":current, "clients":clients, "utilization":util,
                    "observation_attention":{"status":level}, "channel":44 if band=="5GHz" else 6}
        ap = {"_radios":[row("5GHz",True,0,20,"normal_reference"),
                         row("5GHz",False,99,100,"unavailable"),
                         row("2.4GHz",True,9,80,"danger")]}
        result = _ap_operator_reading(ap,"5GHz")
        self.assertEqual((result["utilization"], result["concurrent_clients"]), (20,0))
        self.assertEqual((result["fresh_rows"], result["scope_rows"]), (1,2))
        self.assertIsNone(result["level"])
        result = _ap_operator_reading(ap,"")
        self.assertEqual((result["utilization"], result["concurrent_clients"], result["level"]), (80,9,"danger"))
        self.assertIsNone(_ap_operator_reading(ap,"6GHz")["concurrent_clients"])

    def test_exact_threshold_boundaries_and_invalid_values(self):
        self.assertEqual(OBSERVATION_ATTENTION_LIMIT, 12)
        self.assertEqual(REFERENCE_THRESHOLDS["utilization"]["watch"], 50)
        self.assertEqual(REFERENCE_THRESHOLDS["utilization"]["danger"], 75)
        self.assertEqual(REFERENCE_THRESHOLDS["interference"]["watch"], 10)
        self.assertEqual(REFERENCE_THRESHOLDS["interference"]["danger"], 30)
        self.assertEqual(REFERENCE_THRESHOLDS["noise"]["watch"], -90)
        self.assertEqual(REFERENCE_THRESHOLDS["noise"]["danger"], -80)

        def ev(u, i, n):
            return evaluate_radio_observation_attention(
                {"utilization": u, "interference": i, "noise": n, "observed_at": 2000},
                eligible=True,
            )

        # Utilization exact boundaries (50 / 75 >=).
        self.assertEqual(ev(49.9, 0, -95)["status"], "normal_reference")
        self.assertEqual(ev(50, 0, -95)["status"], "watch")
        self.assertEqual(ev(74.9, 0, -95)["status"], "watch")
        self.assertEqual(ev(75, 0, -95)["status"], "danger")
        self.assertEqual(ev(100, 0, -95)["status"], "danger")

        # Interference exact boundaries (10 / 30 >=).
        self.assertEqual(ev(10, 9.9, -95)["status"], "normal_reference")
        self.assertEqual(ev(10, 10, -95)["status"], "watch")
        self.assertEqual(ev(10, 29.9, -95)["status"], "watch")
        self.assertEqual(ev(10, 30, -95)["status"], "danger")

        # Noise Floor exact boundaries (-90 / -80 strict >).
        self.assertEqual(ev(10, 2, -130)["status"], "normal_reference")
        self.assertEqual(ev(10, 2, -90)["status"], "normal_reference")
        self.assertEqual(ev(10, 2, -89.9)["status"], "watch")
        self.assertEqual(ev(10, 2, -80)["status"], "watch")
        self.assertEqual(ev(10, 2, -79.9)["status"], "danger")
        self.assertEqual(ev(10, 2, 0)["status"], "danger")

        # Invalid/out-of-range/bool/NaN values treated as missing (never normal, never coerced).
        bad = ev(True, 101, float("nan"))
        self.assertEqual(bad["status"], "unmeasured")
        self.assertEqual(bad["reason"], "all_metrics_missing")
        self.assertEqual(bad["missing_fields"], ["utilization", "interference", "noise"])
        self.assertTrue(bad["reference_only"])
        self.assertFalse(bad["field_validated"])

        # Unavailable/stale row does not evaluate stale metrics as active triggers.
        stale = evaluate_radio_observation_attention(
            {"utilization": 99, "interference": 80, "noise": -60, "observed_at": 1500},
            eligible=False,
            unavailable_reason="refresh_delayed",
        )
        self.assertEqual(stale["status"], "unavailable")
        self.assertEqual(stale["reason"], "refresh_delayed")
        self.assertFalse(stale["candidate"])
        self.assertEqual(stale["triggers"], [])

    def test_missing_fields_never_assumed_normal_and_partial_trigger_reported(self):
        now = 2000
        view = DiagnosticView(self.store, lambda: now, key=b"s03-missing", incidents=self.ledger.incidents)

        # 1) All metrics missing -> unmeasured, candidate_total is None (NEVER 0).
        r_none = _radio(1, util=None, intf=None, noise=None, observed_at=now)
        self.store.save(r_none)
        view.publish(
            {"coherent_controllers": 1, "expected_controllers": 1, "mapped_radios": 1},
            [(r_none.radio_id, now)],
        )
        ov_none = summarize(view, {}, source="service")
        obs_none = ov_none["radio_attention"]["observation_candidates"]
        self.assertIsNone(obs_none["candidate_total"])
        self.assertEqual(obs_none["status"], "unmeasured")
        self.assertEqual(obs_none["reason"], "all_metrics_missing")
        self.assertEqual(obs_none["unmeasured_rows"], 1)
        self.assertIsNone(ov_none["kpis"]["observation_candidates"])

        # 2) Partial metrics below baseline (util=20, intf=2, noise=None) -> incomplete, NEVER 0/normal!
        r_inc = _radio(1, util=20, intf=2, noise=None, observed_at=now + 1)
        now += 1
        self.store.save(r_inc)
        view.publish(
            {"coherent_controllers": 1, "expected_controllers": 1, "mapped_radios": 1},
            [(r_inc.radio_id, now)],
        )
        ov_inc = summarize(view, {}, source="service")
        obs_inc = ov_inc["radio_attention"]["observation_candidates"]
        self.assertIsNone(obs_inc["candidate_total"])
        self.assertEqual(obs_inc["status"], "incomplete_metrics_only")
        self.assertEqual(obs_inc["reason"], "missing_metrics_not_assumed_normal")
        self.assertEqual(obs_inc["partial_metric_rows"], 1)
        self.assertEqual(obs_inc["complete_metric_rows"], 0)
        self.assertEqual(view.page()["rows"][0]["observation_attention"]["status"], "incomplete")
        self.assertEqual(view.page()["rows"][0]["observation_attention"]["missing_fields"], ["noise"])

        # 3) Partial metrics with valid exceeded field (util=82, intf=None, noise=None) -> flagged as danger candidate!
        r_part_bad = _radio(1, util=82, intf=None, noise=None, observed_at=now + 1)
        now += 1
        self.store.save(r_part_bad)
        view.publish(
            {"coherent_controllers": 1, "expected_controllers": 1, "mapped_radios": 1},
            [(r_part_bad.radio_id, now)],
        )
        ov_part = summarize(view, {}, source="service")
        obs_part = ov_part["radio_attention"]["observation_candidates"]
        self.assertEqual(obs_part["candidate_total"], 1)
        self.assertEqual(obs_part["danger_count"], 1)
        self.assertEqual(obs_part["partial_metric_rows"], 1)
        self.assertTrue(obs_part["items"][0]["partial_metrics"])
        self.assertEqual(obs_part["items"][0]["missing_fields"], ["interference", "noise"])
        self.assertEqual(obs_part["items"][0]["triggers"][0]["metric"], "utilization")

    def test_unapproved_valid_and_expired_approval_separation(self):
        clock = Clock(2000)
        view = DiagnosticView(self.store, clock.now, key=b"s03-approval", incidents=self.ledger.incidents)

        # 1) Unapproved Radio with high utilization (91%) -> observation candidate visible, formal policy unassessed!
        r = _radio(1, util=91, intf=5, noise=-94, observed_at=2000)
        self.store.save(r)
        view.publish(
            {"coherent_controllers": 1, "expected_controllers": 1, "mapped_radios": 1},
            [(r.radio_id, 2000)],
        )
        ov_unapp = summarize(view, {}, source="service")
        ra = ov_unapp["radio_attention"]
        self.assertEqual(ra["observation_candidates"]["candidate_total"], 1)
        self.assertEqual(ra["observation_candidates"]["danger_count"], 1)
        self.assertTrue(ra["observation_candidates"]["reference_only"])
        self.assertFalse(ra["observation_candidates"]["field_validated"])
        self.assertEqual(ra["observation_candidates"]["items"][0]["attestation_status"], "unattested")
        self.assertEqual(ra["observation_candidates"]["items"][0]["risk_status"], "UNKNOWN")
        self.assertIsNone(ra["observation_candidates"]["items"][0]["incident_id"])
        self.assertEqual(ra["attested_policy"]["assessed_rows"], 0)
        self.assertIsNone(ra["attested_policy"]["candidate_total"])
        self.assertEqual(ra["attested_policy"]["reason"], "field_approval_missing_or_expired")
        self.assertIsNone(ov_unapp["kpis"]["attention"])
        self.assertEqual(ov_unapp["kpis"]["observation_candidates"], 1)
        self.assertEqual(ov_unapp["attention"], [])
        row_unapp = view.page()["rows"][0]
        self.assertEqual(row_unapp["quality"], "unvalidated")
        self.assertIsNone(row_unapp["quality_score"])
        self.assertEqual(row_unapp["risk_status"], "UNKNOWN")
        self.assertEqual(row_unapp["observation_attention"]["status"], "danger")

        # 2) Valid field approval across 3 samples -> formal PERSISTENT incident + observation candidate both present.
        quality = {}
        for at in (2000, 2060, 2120):
            clock.t = at
            r_step = replace(r, observed_at=at)
            self.store.save(r_step)
            snap = ControllerSnapshot(
                r.controller, at, [], [], [],
                field_tag="s03-valid-tag", field_until=2135,
                field_connection="conn:1", field_profile="standard",
            )
            quality = self.ledger.evaluate([r_step], [snap], at, {r.radio_id: at})
        view.publish(
            {"coherent_controllers": 1, "expected_controllers": 1, "mapped_radios": 1},
            [(r.radio_id, 2120)],
            quality=quality,
        )
        ov_valid = summarize(view, {}, source="service")
        self.assertEqual(ov_valid["kpis"]["attention"], 1)
        self.assertEqual(ov_valid["kpis"]["observation_candidates"], 1)
        self.assertEqual(ov_valid["radio_attention"]["attested_policy"]["assessed_rows"], 1)
        self.assertEqual(ov_valid["radio_attention"]["attested_policy"]["candidate_total"], 1)
        self.assertEqual(ov_valid["radio_attention"]["attested_policy"]["items"][0]["risk_status"], "PERSISTENT")
        self.assertIsNotNone(ov_valid["radio_attention"]["attested_policy"]["items"][0]["incident_id"])
        self.assertEqual(ov_valid["radio_attention"]["observation_candidates"]["items"][0]["attestation_status"], "attested")

        # 3) Approval expires at t=2135 (publication still fresh: 2135 - 2120 = 15s <= 20s):
        #    attested policy immediately withdraws, while observation candidate stays visible with zero quality leakage!
        clock.t = 2135
        ov_exp = summarize(view, {}, source="service")
        self.assertIsNone(ov_exp["kpis"]["attention"])
        self.assertEqual(ov_exp["attention"], [])
        self.assertEqual(ov_exp["radio_attention"]["attested_policy"]["assessed_rows"], 0)
        self.assertIsNone(ov_exp["radio_attention"]["attested_policy"]["candidate_total"])
        self.assertEqual(ov_exp["radio_attention"]["attested_policy"]["reason"], "field_approval_missing_or_expired")
        self.assertEqual(ov_exp["kpis"]["observation_candidates"], 1)
        obs_exp_item = ov_exp["radio_attention"]["observation_candidates"]["items"][0]
        self.assertEqual(obs_exp_item["status"], "danger")
        self.assertEqual(obs_exp_item["risk_status"], "UNKNOWN")
        self.assertIsNone(obs_exp_item["incident_id"])

    def test_empty_zero_and_mixed_candidates_and_stale_partial_filters(self):
        clock = Clock(2000)
        view = DiagnosticView(self.store, clock.now, key=b"s03-filters", incidents=self.ledger.incidents)

        # 1) Empty store -> unavailable (None, NEVER 0).
        view.publish({"coherent_controllers": 0, "expected_controllers": 1, "mapped_radios": 0}, ())
        ov_empty = summarize(view, {}, source="service")
        self.assertIsNone(ov_empty["kpis"]["observation_candidates"])
        self.assertEqual(ov_empty["radio_attention"]["observation_candidates"]["reason"], "no_observations_in_scope")

        # 2) Valid radios all within baseline -> exact 0 candidates (NOT None).
        r1 = _radio(1, controller="WLC-1", band="5GHz", util=25, intf=3, noise=-95, observed_at=2000)
        r2 = _radio(2, controller="WLC-1", band="2.4GHz", util=49, intf=9, noise=-90, observed_at=2000)
        self.store.save_batch([r1, r2])
        view.publish(
            {"coherent_controllers": 1, "expected_controllers": 1, "mapped_radios": 2},
            [(r1.radio_id, 2000), (r2.radio_id, 2000)],
        )
        ov_zero = summarize(view, {}, source="service")
        obs_zero = ov_zero["radio_attention"]["observation_candidates"]
        self.assertEqual(obs_zero["candidate_total"], 0)
        self.assertEqual(obs_zero["status"], "none_exceeded")
        self.assertEqual(obs_zero["normal_reference_count"], 2)
        self.assertEqual(obs_zero["coverage_status"], "full")
        self.assertEqual(ov_zero["kpis"]["observation_candidates"], 0)

        # 3) Partial freshness & multi-WLC/band filters:
        #    r1 (WLC-1 5GHz fresh danger), r2 (WLC-1 2.4GHz fresh normal), r3 (WLC-2 5GHz STALE danger!)
        r1_bad = replace(r1, utilization=80, observed_at=2005)
        r2_ok = replace(r2, observed_at=2005)
        r3_stale = _radio(3, controller="WLC-2", band="5GHz", util=98, intf=50, noise=-65, observed_at=1500)
        clock.t = 2005
        self.store.save_batch([r1_bad, r2_ok, r3_stale])
        # Only r1_bad and r2_ok are in current (r3_stale is stale_or_unconfirmed!).
        view.publish(
            {"coherent_controllers": 1, "expected_controllers": 2, "mapped_radios": 2},
            [(r1_bad.radio_id, 2005), (r2_ok.radio_id, 2005)],
        )
        ov_part = summarize(view, {}, source="service")
        obs_part = ov_part["radio_attention"]["observation_candidates"]
        self.assertEqual(obs_part["scope_rows"], 3)
        self.assertEqual(obs_part["eligible_rows"], 2)
        self.assertEqual(obs_part["unavailable_rows"], 1)
        self.assertEqual(obs_part["coverage_status"], "partial")
        self.assertEqual(obs_part["candidate_total"], 1)
        self.assertEqual([item["ap_name"] for item in obs_part["items"]], ["AP-001"])

        # Band filter: 2.4GHz has 1 normal fresh radio -> candidate_total == 0.
        ov_24 = summarize(view, {"band": "2.4GHz"}, source="service")
        self.assertEqual(ov_24["radio_attention"]["observation_candidates"]["candidate_total"], 0)
        self.assertEqual(ov_24["radio_attention"]["observation_candidates"]["scope_rows"], 1)

        # Controller filter: WLC-2 has only stale radio -> candidate_total is None.
        ov_w2 = summarize(view, {"controller": "WLC-2"}, source="service")
        self.assertIsNone(ov_w2["radio_attention"]["observation_candidates"]["candidate_total"])
        self.assertEqual(ov_w2["radio_attention"]["observation_candidates"]["unavailable_rows"], 1)

        # Policy risk_status filter semantics MUST stay preserved!
        # Unapproved high-util AP-001 has risk_status == "UNKNOWN", NOT "PERSISTENT".
        ov_pers = summarize(view, {"risk_status": "PERSISTENT"}, source="service")
        self.assertEqual(ov_pers["radio_attention"]["observation_candidates"]["scope_rows"], 0)
        self.assertIsNone(ov_pers["radio_attention"]["observation_candidates"]["candidate_total"])
        ov_unk = summarize(view, {"risk_status": "UNKNOWN"}, source="service")
        self.assertEqual(ov_unk["radio_attention"]["observation_candidates"]["candidate_total"], 1)

        # Publication expiry (>20s) withdraws both observation candidates and attested attention.
        clock.t = 2026
        ov_stale_pub = summarize(view, {}, source="service")
        self.assertIsNone(ov_stale_pub["kpis"]["observation_candidates"])
        self.assertEqual(ov_stale_pub["radio_attention"]["observation_candidates"]["status"], "unavailable")
        self.assertEqual(ov_stale_pub["radio_attention"]["observation_candidates"]["reason"], "publication_expired")
        self.assertEqual(ov_stale_pub["radio_attention"]["observation_candidates"]["items"], [])
        self.assertEqual(ov_stale_pub["attention"], [])

    def test_over_12_candidates_separates_total_from_top12_display(self):
        clock = Clock(2000)
        view = DiagnosticView(self.store, clock.now, key=b"s03-cap12", incidents=self.ledger.incidents)

        radios = []
        # 8 danger radios (utilization 76..90), 7 watch radios (utilization 51..63), 3 normal radios.
        for i in range(1, 9):
            radios.append(_radio(i, util=74 + i * 2, intf=5, noise=-95, observed_at=2000))
        for i in range(9, 16):
            radios.append(_radio(i, util=50 + (i - 8) * 2, intf=5, noise=-95, observed_at=2000))
        for i in range(16, 19):
            radios.append(_radio(i, util=20, intf=2, noise=-95, observed_at=2000))

        self.store.save_batch(radios)
        current = [(r.radio_id, 2000) for r in radios]
        view.publish(
            {"coherent_controllers": 1, "expected_controllers": 1, "mapped_radios": len(radios)},
            current,
        )
        ov = summarize(view, {}, source="service")
        obs = ov["radio_attention"]["observation_candidates"]
        self.assertEqual(obs["scope_rows"], 18)
        self.assertEqual(obs["candidate_total"], 15)
        self.assertEqual(obs["danger_count"], 8)
        self.assertEqual(obs["watch_count"], 7)
        self.assertEqual(obs["normal_reference_count"], 3)
        self.assertEqual(obs["display_limit"], 12)
        self.assertEqual(obs["displayed_count"], 12)
        self.assertTrue(obs["truncated"])
        self.assertEqual(len(obs["items"]), 12)
        # First 8 items must be all 8 danger radios (highest util first), next 4 highest watch radios.
        self.assertEqual([item["status"] for item in obs["items"][:8]], ["danger"] * 8)
        self.assertEqual([item["status"] for item in obs["items"][8:]], ["watch"] * 4)
        self.assertEqual(obs["items"][0]["utilization"], 90)
        self.assertEqual(obs["items"][7]["utilization"], 76)
        self.assertEqual(obs["items"][8]["utilization"], 64)

        # Also verify attested_policy separates candidate_total (15) from top-12 items when approved!
        quality = {}
        for at in (2000, 2060, 2120):
            clock.t = at
            step_radios = [replace(r, observed_at=at) for r in radios]
            self.store.save_batch(step_radios)
            snap = ControllerSnapshot(
                "WLC-1", at, [], [], [],
                field_tag="s03-cap-tag", field_until=2500,
                field_connection="conn:1", field_profile="standard",
            )
            quality = self.ledger.evaluate(step_radios, [snap], at, {r.radio_id: at for r in step_radios})
        view.publish(
            {"coherent_controllers": 1, "expected_controllers": 1, "mapped_radios": len(radios)},
            [(r.radio_id, 2120) for r in radios],
            quality=quality,
        )
        ov_att = summarize(view, {}, source="service")
        att = ov_att["radio_attention"]["attested_policy"]
        self.assertEqual(att["assessed_rows"], 18)
        self.assertEqual(att["candidate_total"], 15)
        self.assertEqual(att["display_limit"], 12)
        self.assertEqual(att["displayed_count"], 12)
        self.assertTrue(att["truncated"])
        self.assertEqual(len(ov_att["attention"]), 12)
        self.assertEqual(ov_att["kpis"]["attention"], 15)

    def test_observation_candidates_never_create_incidents_causes_or_auto_detail_jobs(self):
        clock = Clock(2000)
        inv_text, act_text, rf_text, assoc_text = sample()
        # Extreme danger RF on BOTH radios (util=95%, intf=40%, noise=-70).
        extreme_rf = table(
            "APs Radios information",
            ["Name", "Group", "AP Type", "IP Address", "Band", "Mode", "EIRP/MaxEIRP", "NF/U/I", "TD", "TM", "TC"],
            [
                ["DEMO-AP", "demo", "535", "192.0.2.10", "5", "AP:44+", "18/24", "-70/ 95/ 40", "1/2/3/4/5/6", "0/0/0/0/0/0", "0/0/0/0/0/0"],
                ["DEMO-AP", "demo", "535", "192.0.2.10", "2.4", "AP:6", "12/20", "-72/ 88/ 35", "1/2/3/4/5/6", "0/0/0/0/0/0", "0/0/0/0/0/0"],
            ],
            "Total Radios:2",
        )
        responses = {
            "show cpuload": "user 10%, system 10%, idle 80%",
            "show ap radio-summary": extreme_rf,
            "show ap database long": inv_text,
            "show ap active details": act_text,
            "show ap association": assoc_text,
            "show version": "ArubaOS (MODEL: Fixture), Version 8.10.0.0",
        }
        session = FakeSession(responses)
        # NO field_approval! Attach LiveClients and LiveNeighbors to prove reference candidates never trigger them.
        worker = ControllerWorker("WLC-1", lambda: session, clock.now, clock.now, mode="standard")
        live_clients = LiveClients({})
        live_neighbors = LiveNeighbors({}, incidents=self.ledger.incidents)
        engine = Engine(
            [worker],
            self.store,
            clock=clock.now,
            wall=clock.now,
            quality_ledger=self.ledger,
            live_clients=live_clients,
            live_neighbors=live_neighbors,
        )
        self.addCleanup(engine.close)
        view = DiagnosticView(self.store, clock.now, key=b"s03-no-side-effect", incidents=self.ledger.incidents)

        # Run 3 consecutive cycles (enough to open PERSISTENT incident IF approval existed).
        for t in (2000, 2060, 2120):
            clock.t = t
            last = None
            for _ in range(6):
                r = worker.tick()
                if r is not None:
                    last = r
            res = engine.pulse(external_frames={"WLC-1": engine.observation_frame(worker, last)})
            view.publish(res, engine.published_radios, available=True, quality=engine.field_quality)

        calls_before_read = list(session.calls)
        page = view.page()
        ov = summarize(view, {}, source="service")

        # Observation candidates MUST be visible without approval.
        obs = ov["radio_attention"]["observation_candidates"]
        self.assertEqual(obs["candidate_total"], 2)
        self.assertEqual(obs["danger_count"], 2)
        self.assertEqual(len(obs["items"]), 2)
        self.assertTrue(all(item["reference_only"] and not item["field_validated"] for item in obs["items"]))

        # ZERO formal Incidents, ZERO quality ledger writes, ZERO automatic detail/neighbor jobs, ZERO extra SSH!
        self.assertEqual(view.incident_list(1, "all", 0, 5000)["total"], 0)
        conn = sqlite3.connect(self.store.root / "core.db")
        try:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM radio_quality_latest").fetchone()[0], 0)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM radio_quality_events").fetchone()[0], 0)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM rf_incidents").fetchone()[0], 0)
        finally:
            conn.close()
        self.assertEqual(worker.jobs.list(clock.now()), [])
        self.assertEqual(session.calls, calls_before_read)
        for detail_cmd in ("show ap debug client-table", "show ap debug client-stats", "show ap arm rf-summary"):
            self.assertNotIn(detail_cmd, session.calls)

        # Privacy check: zero wired MAC, client MAC, BSSID, SSID, or AP IP in radio_attention / observation_attention.
        serialized = json.dumps(
            {
                "radio_attention": ov["radio_attention"],
                "rows": [r["observation_attention"] for r in page["rows"]],
            },
            ensure_ascii=False,
        )
        for secret in ("02:00:00:00:00:10", "02:00:00:00:00:11", "02:00:00:00:01:01", "Demo SSID", "192.0.2.10"):
            self.assertNotIn(secret, serialized)


if __name__ == "__main__":
    unittest.main()
