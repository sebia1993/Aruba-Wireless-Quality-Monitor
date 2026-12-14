"""Exact selection operates on the complete cached observation before pagination."""
from contextlib import nullcontext
from http.client import HTTPConnection
import json
from threading import Thread
import unittest
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from awqm.desktop_web import desktop_server
from awqm.device_monitor import ACTIVE, ASSOCIATION, BSS, RADIO, DeviceMonitor, _ObservationHistory, _tables
from awqm.device_profiles import DeviceProfile, Profiles
from awqm.device_web import DeviceWeb


BSS_TABLE = "SSID / BSSID"
ALL = {"band": "all", "ssid": {"kind": "all"}}


def exact(value, band="all"):
    return {"band": band, "ssid": {"kind": "exact", "value": value}}


class ObservationFilterTests(unittest.TestCase):
    def setUp(self):
        root = TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.states = {}
        self.monitor = Mock(spec=DeviceMonitor)
        self.monitor.ownership_state.return_value = "idle"
        self.monitor.state.side_effect = lambda slot: self.states.get(slot, {})
        self.web = DeviceWeb(Profiles(root.name), self.monitor)

    def observe(self, number, entries):
        slot = f"WLC-{number}"
        profile = DeviceProfile(slot, f"192.0.2.{number}", "fixture")
        self.web.profiles.save(profile, "", False)
        command = "show ap bss-table"
        run = str(number) * 32
        self.states[slot] = dict(profile=profile, sources=[{
            "command": command, "status": "parsed", "run_id": run, "diagnostics": {
                "command_key": command, "structure": {"trace": {"storage_kind": "memory",
                "projected_rows": len(entries), "stored_rows": len(entries), "run_id": run}}}}],
            tables={BSS_TABLE: (("AP", "SSID", "BSSID", "대역", "채널", "연결", "활성", "시각"),
                                [("AP-1", name or "미확인", "LAB", band, "1", "0", "0", "date")
                                 for band, name in entries])},
            row_filter_keys={BSS_TABLE: tuple({"band": band, "ssid": name} for band, name in entries)})

    def read(self, **extra):
        return self.web.dispatch(dict(action="read", id="WLC-1", table=BSS_TABLE, page=0) | extra)

    def search(self, **extra):
        return self.web.dispatch(dict(action="search", query="AP-1", table=BSS_TABLE, page=0) | extra)

    def test_exact_preserves_every_value_without_interpreting_display(self):
        values = ["", "미확인", "전체", "Staff", "staff", " Staff ", "a"*95, "é", "e\u0301"]
        entries = [("5GHz", name) for name in values] + [(None, None), ("6GHz", "six"), ("2.4GHz", "two")]
        self.observe(1, entries)
        self.assertEqual(self.read()["table"]["base_total"], len(entries))
        for value in values:
            with self.subTest(value=value):
                table = self.read(filters=exact(value, "5GHz"))["table"]
                self.assertEqual(table["total"], 1)
                self.assertEqual(table["filters"], exact(value, "5GHz"))
                self.assertEqual(table["filter_capabilities"], {"band": True, "ssid": True})
                self.assertEqual([o["value"] for o in table["ssid_options"]], sorted(values))
        self.assertEqual(self.read(filters=ALL)["table"]["total"], len(entries))
        self.assertEqual(self.read(filters=dict(ALL, band="2.4GHz"))["table"]["total"], 1)
        self.assertEqual(self.read(table="장비")["table"]["filter_capabilities"], {"band": False, "ssid": False})

    def test_scope_before_band_options_before_exact_and_trace_after_paging(self):
        self.observe(1, [("5GHz", str(i)) for i in range(101)] + [("5GHz", "beyond")])
        self.observe(2, [("5GHz", "beyond"), ("2.4GHz", "only-two")])
        before = self.read()["table"]
        self.assertEqual(len(before["rows"]), 100)
        self.assertEqual(len(before["ssid_options"]), 102)
        self.assertEqual(self.read(filters=exact("beyond"))["table"]["source_slots"], ["WLC-1"])
        data = self.search(filters=exact("beyond", "5GHz"), page=9)
        after = data["table"]
        self.assertEqual((after["base_total"], after["total"], after["page"], after["scope"]), (104, 2, 0, "all"))
        self.assertEqual(after["source_slots"], ["WLC-1", "WLC-2"])
        self.assertEqual([r[0] for r in after["rows"]], after["source_slots"])
        self.assertEqual([s["sources"][0]["diagnostics"]["structure"]["trace"]["displayed_rows"]
                          for s in data["slots"]], [1, 1])
        self.assertNotIn({"kind": "exact", "value": "only-two"}, after["ssid_options"])
        missing = self.search(query="WLC-2", page=8, filters=exact("beyond", "2.4GHz"))["table"]
        self.assertEqual((missing["base_total"], missing["total"], missing["page"], missing["rows"],
                          missing["source_slots"], missing["filters"]), (2, 0, 0, [], [], exact("beyond", "2.4GHz")))
        self.assertEqual(missing["ssid_options"], [{"kind": "exact", "value": "only-two"}])
        self.assertEqual(self.search(page=99)["table"]["page"], 1)
        self.assertEqual(self.read(page=99)["table"]["page"], 1)
        self.monitor.start.assert_not_called()
        self.monitor.reset_login_block.assert_not_called()
        self.monitor.stop.assert_not_called()
        self.assertTrue(all(c[0] in ("state", "ownership_state") for c in self.monitor.method_calls))

    def test_invalid_nested_requests_and_unsupported_dimensions(self):
        invalid = [None, [], True, {}, {"band": "all"}, {"ssid": {"kind": "all"}}, dict(ALL, more=True)]
        for band in ("2.4", "5", "6GHz", [], None, 5, True):
            invalid.append(dict(ALL, band=band))
        for ssid in ([], None, "", {}, {"kind": "all", "value": ""}, {"kind": "exact"},
                     {"kind": "none"}, {"kind": []}, {"kind": "exact", "value": 1},
                     {"kind": "exact", "value": "", "more": 0}):
            invalid.append(dict(ALL, ssid=ssid))
        for request in (self.read, self.search):
            for value in invalid:
                with self.subTest(value=value), self.assertRaises(ValueError):
                    request(filters=value)
            with self.assertRaises(ValueError):
                request(filters=ALL, unexpected=True)
            for table, filters in (("Radio", exact("")), ("AP", dict(ALL, band="5GHz")), ("AP", exact("x"))):
                with self.assertRaises(ValueError):
                    request(table=table, filters=filters)
        with self.assertRaises(ValueError):
            self.web.dispatch({"action": "start_all", "filters": ALL})
        self.monitor.state.assert_not_called()

    def test_http_filters_legacy_invalid_integrity_and_expired_session(self):
        self.observe(1, [("5GHz", "fixture")])
        self.addCleanup(self.web.close)
        server = self.enterContext(desktop_server(0, settings_token="fixture", devices=self.web))
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": .02}, daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        conn = HTTPConnection("127.0.0.1", server.server_port, timeout=3)
        self.addCleanup(conn.close)

        def read(**extra):
            body = dict(action="read", id="WLC-1", table=BSS_TABLE, page=0) | extra
            conn.request("POST", "/api/desktop/devices", json.dumps(body), headers={
                "X-AWQM-Settings": "fixture", "Origin": f"http://127.0.0.1:{server.server_port}",
                "Content-Type": "application/json"})
            response = conn.getresponse()
            return response.status, json.loads(response.read())

        self.assertEqual(read()[0], 200)
        for bad in (None, {}, {"band": "2.4", "ssid": {"kind": "all"}}, exact(None)):
            self.assertEqual(read(filters=bad)[0], 400)
        self.assertEqual(read(filters=exact("fixture"), table="Radio")[0], 400)
        unusual = exact("\ud800")
        self.assertEqual(read(filters=unusual)[1]["table"]["filters"], unusual)
        with (patch("awqm.device_monitor.open_session") as ssh, patch("awqm.device_monitor.collect_readings") as parse,
              patch("awqm.storage.Store.save_cycle") as save):
            self.assertEqual(read(filters=exact("fixture"))[1]["table"]["total"], 1)
            ssh.assert_not_called()
            parse.assert_not_called()
            save.assert_not_called()
        del self.states["WLC-1"]["row_filter_keys"]
        self.assertEqual(read()[0], 503)
        self.web.close()
        status, data = read()
        self.assertEqual((status, data.get("reason")), (503, "session_closed"))

    def test_sidecar_integrity_checked_only_for_queried_scope_before_matching(self):
        self.observe(1, [("5GHz", "fixture")])
        self.observe(2, [("5GHz", "other")])
        for sidecar in (None, {}, {BSS_TABLE: []}, {BSS_TABLE: [None]}, {BSS_TABLE: [{"band": "5GHz"}]}):
            self.states["WLC-2"]["row_filter_keys"] = sidecar
            with self.subTest(sidecar=sidecar):
                self.assertEqual(self.read()["table"]["total"], 1)
                with self.assertRaisesRegex(RuntimeError, "정확한 필터"):
                    self.search(query="WLC-1")
                with self.assertRaisesRegex(RuntimeError, "정확한 필터"):
                    self.read(id="WLC-2", filters=ALL)

    def test_monitor_projection_initial_restart_stop_and_forget(self):
        profile = DeviceProfile("WLC-1", "192.0.2.1", "fixture")
        radio = dict(name="AP", ip=profile.host, band="5GHz", channel="36", mode="AP", utilization=None,
                     interference=None, noise=None, clients=1)
        active = dict(name="AP", ip=profile.host, radios=[dict(band="6GHz", channel="1", clients=2, radio_id="1")])
        bss = dict(ap_name="AP", bssid="bss", ssid="", band="2.4GHz", channel="6", clients=3)
        history = _ObservationHistory(values={RADIO: [radio], ACTIVE: [active], BSS: [bss],
                                             ASSOCIATION: (1, {("AP", "other", "미확인"): 1})})
        tables, keys = _tables(profile, history, {})
        self.assertEqual(list(keys["Radio"]), [{"band": "5GHz", "ssid": None}, {"band": "6GHz", "ssid": None}])
        self.assertEqual(list(keys[BSS_TABLE]), [{"band": "2.4GHz", "ssid": ""}, {"band": None, "ssid": "미확인"}])
        self.assertEqual([len(tables[t][1]) for t in keys], [len(k) for k in keys.values()])
        with self.assertRaises(TypeError):
            keys[BSS_TABLE][0]["ssid"] = "changed"
        monitor = DeviceMonitor(owner_factory=nullcontext)
        self.addCleanup(monitor.close)
        initial = monitor.state(profile.id)
        self.assertFalse(initial["row_filter_keys"].get(BSS_TABLE))
        monitor._states[profile.id] = dict(initial, profile=profile, tables=tables, row_filter_keys=keys, observed_at=1)
        with patch("awqm.device_monitor.Thread.start"):
            monitor.start(profile, "fixture")
        # This projection-only fixture did not start the owner worker. Drain
        # its cancelled slot explicitly so close verifies a real drain.
        slot = monitor._slots[profile.id]
        def drain_fixture_slot():
            monitor.stop(profile.id)
            monitor._serve(profile.id, slot)
        self.addCleanup(drain_fixture_slot)
        self.assertEqual(monitor.state(profile.id)["row_filter_keys"], keys)
        monitor.stop(profile.id)
        self.assertEqual(monitor.state(profile.id)["row_filter_keys"], keys)
        monitor.forget(profile.id)
        self.assertFalse(monitor.state(profile.id)["row_filter_keys"].get(BSS_TABLE))
