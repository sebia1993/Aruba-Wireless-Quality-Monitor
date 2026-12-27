"""S08 (RE-007) regression tests: simplified global WLC scope, 6GHz/unknown band & exact SSID filters,
collapsed source diagnostics, and common diagnostics drawer payload integrity."""
import json
import tempfile
import unittest
from dataclasses import replace
from types import SimpleNamespace
from urllib.parse import urlencode

from awqm.diagnostic_view import DiagnosticView
from awqm.observations_view import (
    summarize_aps,
    summarize_clients,
    summarize_diagnostics,
    summarize_ssids,
)
from awqm.operations_overview import summarize as summarize_overview
from awqm.operations_queries import local_path, read_query
from awqm.operations_shell import operations_shell
from awqm.quality_ledger import QualityLedger
from awqm.search_filters import band_matches, matches, validate_filters
from awqm.storage import Store
from test_incidents import feed, observation, snap


class S08ShellAndFilterTests(unittest.TestCase):
    def test_shell_removes_global_scope_buttons_uses_wlc_select_and_collapses_diagnostics(self):
        for desktop in (True, False):
            for role in ("operator", "admin"):
                with self.subTest(desktop=desktop, role=role):
                    html = operations_shell(desktop=desktop, role=role, csrf="fixture-csrf").decode("utf-8")
                    for removed in ('id="apply-scope"', 'id="reset-scope"', 'id="scope-ssid"', 'id="board-filters"'):
                        self.assertNotIn(removed, html)
                    self.assertIn('<select id="global-wlc"', html)
                    self.assertNotIn('<input id="global-wlc"', html)
                    self.assertNotIn('<details id="settings-advanced"', html)
                    self.assertNotIn('id="advanced-diagnostics"', html)
                    self.assertIn('data-settings-tab="collection"', html)
                    self.assertIn('<details id="operator-display-settings"', html)
                    self.assertIn('<summary>글자, 색상 및 표 설정</summary>', html)
                    for removed in ("operator-display-settings-btn", "operator-palette-open", "operator-display-freeze", "operator-apply-update", "refresh"):
                        self.assertNotIn(f'id="{removed}"', html)
                    self.assertIn('id="operator-collection-control"', html)
                    self.assertNotIn('id="topbar-diagnostics"', html)
                    self.assertIn('id="scope-bar"', html)
                    self.assertIn('id="clear-global-wlc"', html)
                    self.assertIn('<details id="global-search-advanced"', html)
                    self.assertNotIn('<details id="global-search-advanced" open', html)
                    self.assertIn('<option value="6GHz">', html)
                    self.assertIn('<option value="unknown">미확인</option>', html)
                    if desktop:
                        self.assertIn('<details id="source-diagnostics-panel"', html)
                        self.assertNotIn('<details id="source-diagnostics-panel" open', html)
                    else:
                        self.assertNotIn("source-diagnostics-panel", html)
                        self.assertNotIn("local-capture.js", html)

    def test_band_filters_support_6ghz_and_unknown_without_accepting_invalid_values(self):
        for valid in ("", "2.4GHz", "5GHz", "6GHz", "unknown"):
            validate_filters("WLC-1", valid)
        for bad in ("5", "2.4", "7GHz", "UNKNOWN", None):
            with self.assertRaises(ValueError):
                validate_filters("WLC-1", bad)

        self.assertTrue(band_matches("6GHz", "6GHz"))
        self.assertFalse(band_matches("5GHz", "6GHz"))
        for unconfirmed in (None, "", "미확인", "unknown", "custom"):
            self.assertTrue(band_matches(unconfirmed, "unknown"), unconfirmed)
            self.assertFalse(band_matches(unconfirmed, "5GHz"), unconfirmed)
        for known in ("2.4GHz", "5GHz", "6GHz"):
            self.assertFalse(band_matches(known, "unknown"))
        self.assertTrue(matches({"controller": "WLC-1", "band": None}, "WLC-1", "unknown"))
        self.assertFalse(matches({"controller": "WLC-2", "band": None}, "WLC-1", "unknown"))

    def test_observation_views_filter_6ghz_unknown_band_and_exact_ssids(self):
        with tempfile.TemporaryDirectory() as work:
            store = Store(work, mode="diagnostic")
            ledger = QualityLedger(store)
            now = 2000
            r5 = replace(observation(now), radio_id="s:02:00:00:00:00:01:0", ap_id="s:02:00:00:00:00:01",
                         ap_name="AP-5G", controller="WLC-1", band="5GHz", channel=36)
            r6 = replace(observation(now), radio_id="s:02:00:00:00:00:02:0", ap_id="s:02:00:00:00:00:02",
                         ap_name="AP-6G", controller="WLC-1", band="6GHz", channel=5)
            ru = replace(observation(now), radio_id="s:02:00:00:00:00:03:0", ap_id="s:02:00:00:00:00:03",
                         ap_name="AP-UNK", controller="WLC-2", band="unknown", channel=0)
            for row in (r5, r6, ru):
                store.save(row)
            view = DiagnosticView(store, lambda: now, incidents=ledger.incidents)
            clients = [
                dict(id="1" * 32, ap_name="AP-5G", controller="WLC-1", band="5GHz", valid_until=2600, observed_at=now, health=90, snr=30),
                dict(id="2" * 32, ap_name="AP-6G", controller="WLC-1", band="6GHz", valid_until=2600, observed_at=now, health=85, snr=28),
                dict(id="3" * 32, ap_name="AP-UNK", controller="WLC-2", band="", valid_until=2600, observed_at=now, health=70, snr=20),
            ]
            view.publish(
                {"nodes": [{"controller": "WLC-1", "state": "self_only"}, {"controller": "WLC-2", "state": "self_only"}]},
                [(r5.radio_id, now), (r6.radio_id, now), (ru.radio_id, now)],
                client_views=clients,
                client_enabled=True,
            )

            from unittest.mock import patch
            full=view.page(sort="name",operator_summary=True)
            with patch("awqm.diagnostic_view.matches",side_effect=AssertionError("empty scope is a no-op")):
                self.assertEqual(view.page(sort="name",operator_summary=True),full)
            self.assertEqual({r["ap_name"] for r in full["rows"]},{"AP-5G","AP-6G","AP-UNK"})
            self.assertEqual([r["ap_name"] for r in view.page(band="6GHz")["rows"]], ["AP-6G"])
            self.assertEqual([r["ap_name"] for r in view.page(band="unknown")["rows"]], ["AP-UNK"])
            self.assertEqual([r["ap_name"] for r in view.clients_page(band="6GHz")["rows"]], ["AP-6G"])
            self.assertEqual([r["ap_name"] for r in view.clients_page(band="unknown")["rows"]], ["AP-UNK"])

            desktop_cache = {
                "slots": {
                    "WLC-1": {
                        "hostname": "wlc1",
                        "running": True,
                        "stale": False,
                        "current_command": None,
                        "sources": [{
                            "command": "show ap bss-table",
                            "label": "SSID / BSSID",
                            "status": "parsed",
                            "rows": 5,
                            "reason_code": None,
                            "last_success_at": now,
                            "next_due_at": now + 60,
                            "run_id": "a" * 32,
                            "diagnostics": {
                                "parser_contract": "aos8_bss_table_v2",
                                "command_key": "show ap bss-table",
                                "reason_code": None,
                                "warning_codes": ["BSS_SECONDARY_TOTAL_MISMATCH"],
                                "received_row_count": 5,
                                "declared_row_count": 5,
                                "field_validated": False,
                            },
                            "capture": {
                                "availability": "available",
                                "snapshot_id": "b" * 32,
                                "run_id": "a" * 32,
                                "captured_at": now,
                            },
                        }],
                    },
                    "WLC-2": {"hostname": "wlc2", "running": False, "stale": True, "current_command": None, "sources": []},
                },
                "ap_rows": [],
                "bss_rows": [
                    {"controller": "WLC-1", "ap_name": "AP-5G", "ssid": "", "bssid": "02:00:00:00:01:01", "band": "5GHz", "channel": "36", "bss_clients": 1, "assoc_clients": 1},
                    {"controller": "WLC-1", "ap_name": "AP-5G", "ssid": "미확인", "bssid": "02:00:00:00:01:02", "band": "5GHz", "channel": "36", "bss_clients": 2, "assoc_clients": 2},
                    {"controller": "WLC-1", "ap_name": "AP-5G", "ssid": "__EMPTY__", "bssid": "02:00:00:00:01:03", "band": "5GHz", "channel": "36", "bss_clients": 3, "assoc_clients": 3},
                    {"controller": "WLC-1", "ap_name": "AP-6G", "ssid": "Corp-6G", "bssid": "02:00:00:00:02:01", "band": "6GHz", "channel": "5", "bss_clients": 4, "assoc_clients": 4},
                    {"controller": "WLC-2", "ap_name": "AP-UNK", "ssid": "Staff", "bssid": "02:00:00:00:03:01", "band": None, "channel": None, "bss_clients": 0, "assoc_clients": 0},
                ],
            }

            aps_6g = summarize_aps(view, source="desktop", band="6GHz", desktop_cache=desktop_cache)
            self.assertEqual([r["ap_name"] for r in aps_6g["rows"]], ["AP-6G"])
            aps_unk = summarize_aps(view, source="desktop", band="unknown", desktop_cache=desktop_cache)
            self.assertEqual([r["ap_name"] for r in aps_unk["rows"]], ["AP-UNK"])

            # Exact SSID selection preserves "", literal "미확인", literal "__EMPTY__", and 6GHz/unknown bands.
            ssids_5g_empty = summarize_ssids(
                source="desktop", band="5GHz", ssid="", ssid_kind="exact", desktop_cache=desktop_cache
            )
            self.assertEqual(ssids_5g_empty["base_bssid_total"], 3)
            self.assertEqual(ssids_5g_empty["bssid_total"], 1)
            self.assertEqual(ssids_5g_empty["bssids"][0]["ssid"], "")
            self.assertEqual([o["value"] for o in ssids_5g_empty["ssid_options"]], ["", "__EMPTY__", "미확인"])

            ssids_literal_empty_token = summarize_ssids(
                source="desktop", band="5GHz", ssid="__EMPTY__", ssid_kind="exact", desktop_cache=desktop_cache
            )
            self.assertEqual(ssids_literal_empty_token["bssid_total"], 1)
            self.assertEqual(ssids_literal_empty_token["bssids"][0]["ssid"], "__EMPTY__")

            ssids_literal_unknown = summarize_ssids(
                source="desktop", band="5GHz", ssid="미확인", ssid_kind="exact", desktop_cache=desktop_cache
            )
            self.assertEqual(ssids_literal_unknown["bssid_total"], 1)
            self.assertEqual(ssids_literal_unknown["bssids"][0]["ssid"], "미확인")

            ssids_6g = summarize_ssids(source="desktop", band="6GHz", desktop_cache=desktop_cache)
            self.assertEqual([r["ssid"] for r in ssids_6g["bssids"]], ["Corp-6G"])

            ssids_unk = summarize_ssids(source="desktop", band="unknown", desktop_cache=desktop_cache)
            self.assertEqual([r["ssid"] for r in ssids_unk["bssids"]], ["Staff"])

            # Service fails closed on SSID/BSSID.
            svc_ssids = summarize_ssids(source="service", band="5GHz", ssid="미확인", ssid_kind="exact", desktop_cache=desktop_cache)
            self.assertFalse(svc_ssids["available"])
            self.assertEqual(svc_ssids["reason"], "service_raw_ssid_bssid_not_published")
            self.assertEqual(svc_ssids["ssid_options"], [])
            self.assertEqual(svc_ssids["bssids"], [])

            # Query routing supports ssid_kind=exact via shared read_query.
            status, body = read_query(
                local_path("/api/observations/ssids?" + urlencode({"band": "5GHz", "ssid_kind": "exact", "ssid": ""})),
                view,
                lambda *a, **k: None,
                overview=lambda v, f: summarize_overview(v, f, source="desktop"),
                source="desktop",
                role="operator",
                desktop_cache=desktop_cache,
            )
            self.assertEqual(status, 200)
            self.assertEqual(body["bssid_total"], 1)
            self.assertEqual(body["bssids"][0]["ssid"], "")

            # Client summary supports unknown band without leaking other bands.
            cl_unk = summarize_clients(
                view,
                lambda v, f: summarize_overview(v, f, source="desktop"),
                source="desktop",
                role="operator",
                band="unknown",
                desktop_cache=desktop_cache,
            )
            self.assertEqual([r["ap_name"] for r in cl_unk["attested_detail"]["rows"]], ["AP-UNK"])
            self.assertEqual([r["ap_name"] for r in cl_unk["general_association"]["desktop_ap_summary"]], ["AP-UNK"])

            # Diagnostics returns sanitized structure diagnostics on Desktop and hides raw captures on Service.
            diag_desk = summarize_diagnostics(
                view,
                lambda v, f: summarize_overview(v, f, source="desktop"),
                controller="WLC-1",
                desktop_cache=desktop_cache,
            )
            self.assertTrue(diag_desk["raw_capture_supported"])
            self.assertFalse(diag_desk["extra_ssh_triggered"])
            self.assertEqual(len(diag_desk["controllers"]), 1)
            src = diag_desk["controllers"][0]["desktop_sources"][0]
            self.assertEqual(src["diagnostics"]["warning_codes"], ["BSS_SECONDARY_TOTAL_MISMATCH"])
            self.assertTrue(diag_desk["controllers"][0]["desktop_slot_state"]["running"])

            diag_svc = summarize_diagnostics(
                view,
                lambda v, f: summarize_overview(v, f, source="service"),
                desktop_cache=desktop_cache,
            )
            self.assertFalse(diag_svc["raw_capture_supported"])
            self.assertEqual(diag_svc["controllers"][0]["desktop_sources"], [])
            self.assertIsNone(diag_svc["controllers"][0]["desktop_slot_state"])

            # Incident list supports unknown band SQL filter cleanly.
            for at in (1000, 1180):
                feed(store, ledger, at)
                unk_obs = replace(observation(at), radio_id="s:02:00:00:00:00:99:0",
                                  ap_id="s:02:00:00:00:00:99", ap_name="AP-UNK-INC", band="unknown")
                store.save(unk_obs)
                ledger.evaluate([unk_obs], [snap(at)], at, {unk_obs.radio_id: at})
            self.assertEqual(view.incident_list(1, "all", 0, 3000, band="5GHz")["total"], 1)
            self.assertEqual(view.incident_list(1, "all", 0, 3000, band="6GHz")["total"], 0)
            self.assertEqual(view.incident_list(1, "all", 0, 3000, band="unknown")["total"], 1)
            self.assertEqual(view.incident_list(1, "all", 0, 3000, band="unknown")["rows"][0]["ap_name"], "AP-UNK-INC")


if __name__ == "__main__":
    unittest.main()
