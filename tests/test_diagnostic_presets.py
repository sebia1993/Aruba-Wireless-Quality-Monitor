import unittest
from unittest.mock import Mock

from awqm.analysis import RF_NOISE_DBM, RF_INTERFERENCE_PERCENT, RF_TX_EIRP_DBM, radio_score
from awqm.aos8 import radio_power
from awqm.cli_schema import ParseError
from awqm.manual_jobs import COMMAND, PRESETS, ReservationRejected, preset_snapshot
from awqm.model import Radio


class DiagnosticPresetTests(unittest.TestCase):
    def test_units_and_bounds_distinguish_power_noise_and_airtime(self):
        self.assertEqual(RF_TX_EIRP_DBM[0], "dBm")
        self.assertEqual(RF_NOISE_DBM, ("dBm", (-130, 0)))
        self.assertEqual(RF_INTERFERENCE_PERCENT, ("%", (0, 100)))
        for value in ("-10", "0", "27.5"):
            self.assertEqual(radio_power(value), value)
        for value in ("-" + "9" * 400, "25%", "10dBm"):
            with self.assertRaises(ParseError):
                radio_power(value)
        row = lambda interference, noise: Radio("r", "a", "ap", "c", "5GHz", 40, 10, 100, interference, noise)
        self.assertIsNotNone(radio_score(row(100, -130)))
        self.assertIsNotNone(radio_score(row(0, 0)))
        self.assertIsNone(radio_score(row(101, -90)))
        self.assertIsNone(radio_score(row(1, 1)))

    def test_ap_snapshot_caps_inventory_and_does_not_display_stale_metrics(self):
        view = Mock()
        view.ap_radios.return_value = {"rows": [
            {"id": "opaque", "ap_name": "example", "band": "5GHz", "channel": 40, "utilization": 99}
        ] * 30, "total": 30, "published_at": 990}
        data = preset_snapshot(view, "ap_diagnose", "a" * 32, 1_000)
        self.assertEqual((data["tier"], data["ttl_seconds"], data["truncated"]),
                         ("static", 300, True))
        self.assertEqual(len(data["rows"]), 20)
        self.assertNotIn("utilization", data["rows"][0])
        self.assertEqual(PRESETS["ap_diagnose"].reservation_seconds, 180)
        self.assertEqual(PRESETS["ap_diagnose"].command, COMMAND)
        view.ap_radios.assert_called_once_with("a" * 32, size=20)
        view.neighbors.assert_not_called()

    def test_client_and_rf_use_existing_freshness_and_never_schedule_a_command(self):
        view = Mock()
        ident = "a" * 32
        view.clients_page.return_value = {"rows": [{"id": ident}], "refresh_after": 5, "available": True}
        client = preset_snapshot(view, "client_diagnose", ident, 1000)
        self.assertEqual((client["tier"], client["valid_for_seconds"]), ("realtime", 5))
        view.clients_page.assert_called_once_with(token=ident, size=1)
        view.neighbors.return_value = {"rows": [{"neighbor_id": ident}] * 60, "observed_at": 990,
                                       "truncated": False, "available": True}
        rf = preset_snapshot(view, "rf_diagnose", ident, 1000)
        self.assertEqual((rf["tier"], rf["valid_for_seconds"], len(rf["rows"]), rf["truncated"]),
                         ("near_realtime", 80, 50, True))
        self.assertEqual(preset_snapshot(view,"rf_diagnose",ident,1080)["rows"], [])
        self.assertIsNone(PRESETS["client_diagnose"].command)
        self.assertIsNone(PRESETS["rf_diagnose"].command)
        with self.assertRaises(ReservationRejected):
            preset_snapshot(view, "show version", ident, 1000)
        with self.assertRaises(ReservationRejected):
            preset_snapshot(view, "rf_diagnose", "10.0.0.1", 1000)
