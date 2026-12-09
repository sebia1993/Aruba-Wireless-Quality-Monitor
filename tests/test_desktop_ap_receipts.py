"""Synthetic desktop D01 receipts joined to independent U01, B01 and R01 data."""
from dataclasses import replace
import unittest

from awqm.ap_detail_evidence import AP, traffic_report
from awqm.ap_detail_receipts import ReadScope
from awqm.client import client_table
from awqm.desktop_ap_receipts import ClientSnapshot, DesktopReceipts
from test_table_v2_client_neighbors import CLIENT_88, CLIENT_LEGEND, fixed_table


D01 = {**CLIENT_88, "Tx_Bytes": "5000", "Rx_Bytes": "200"}


class DesktopReceiptTests(unittest.TestCase):
    def setUp(self):
        self.mapper = DesktopReceipts(b"k" * 32)
        self.scope = ReadScope(AP("g", "opaque-ap"), "AP-Lab", "wlc", "session", "binding")
        self.station = dict(ap_name=self.scope.name, client_mac=D01["MAC"], bssid=D01["BSSID"],
                            ssid=D01["ESSID"], active=True, aid=33, num_assoc=2, association_time="50s")
        self.bss = dict(ap_name=self.scope.name, ip="192.0.2.3", bssid=D01["BSSID"], ssid=D01["ESSID"],
                        band="5GHz", channel=36, service=True)
        self.radio = dict(name=self.scope.name, ip=self.bss["ip"], band="5GHz", channel=36, service=True)
        self.ids = {("5GHz", 36): "b" * 32}

    def get(self, n=1, *, scope=None, rows=None, **overrides):
        scope = scope or self.scope
        at = 100 + n * 5
        rows = [D01] if rows is None else rows
        raw = fixed_table("Client Table", list(D01), rows) + CLIENT_LEGEND
        received = ClientSnapshot(scope, at, n, tuple(client_table(raw)))
        args = dict(associations=[dict(self.station, association_time=f"{45 + 5*n}s")],
                    bsses=[self.bss], radios=[self.radio], identity_at=at-1, direction=None, radio_ids=self.ids)
        args.update(overrides)
        return self.mapper.packet(scope, received, **args)

    def test_no_inferred_direction_or_rf_and_no_raw_identity(self):
        packet = self.get()
        sample, = packet.clients
        self.assertTrue(packet.clients_complete)
        self.assertEqual((sample.radio, sample.tx_packets, sample.rx_packets), ("b"*32, 41, 59))
        self.assertEqual((sample.down, sample.up, sample.bytes_verified), (None, None, False))
        self.assertEqual((packet.rf, packet.scan_complete, packet.neighbors), (None, False, ()))
        for raw in (D01["MAC"], D01["BSSID"], D01["ESSID"], self.scope.name, self.bss["ip"]):
            self.assertNotIn(raw, repr(packet))

    def test_default_direction_is_not_attestation_and_never_bridges_other_sources(self):
        def report(a, b):
            return traffic_report([a, b], self.scope.ap, 105, 110, max_gap=10)
        for direction, expected in (("aos8_ap", (2, 1)), ("rx_down", (1, 2)), ("tx_down", (2, 1))):
            with self.subTest(direction=direction):
                self.mapper = DesktopReceipts(b"k" * 32)
                a, = self.get(direction=direction).clients
                b, = self.get(2, direction=direction, rows=[dict(D01, Tx_Bytes="1255000", Rx_Bytes="625200")]).clients
                self.assertEqual(a.bytes_verified, direction != "aos8_ap")
                r = report(a, b)
                self.assertEqual(r["direction_basis"], "aos8_ap" if direction == "aos8_ap" else "configured")
                d, = r["devices"]
                self.assertEqual((d["down_mbps"], d["up_mbps"]), expected)
                for invalid in (replace(b, down=0), replace(b, up=None), replace(b, up=2**64),
                                replace(b, source="other"), replace(b, session="rejoined"),
                                replace(b, sequence=9)):
                    self.assertIsNone(report(a, invalid)["simultaneous"])

    def test_explicit_direction_and_association_continuity(self):
        a, = self.get(direction="rx_down").clients
        b, = self.get(2, direction="rx_down").clients
        self.assertEqual((a.down, a.up, a.bytes_verified), (200, 5000, True))
        self.assertEqual((a.source, a.session), (b.source, b.session))
        c, = self.get(3, associations=[dict(self.station, num_assoc=3, association_time="60s")]).clients
        self.assertNotEqual(b.session, c.session)
        d, = self.get(4, scope=replace(self.scope, connection_generation="new"), direction="rx_down").clients
        self.assertNotEqual(b.source, d.source)
        self.assertNotEqual(b.session, d.session)

    def test_missing_age_or_nonadvancing_identity_never_reuses_epoch(self):
        a, = self.get().clients
        b, = self.get(2, identity_at=104, associations=[self.station]).clients
        c, = self.get(3, associations=[dict(self.station, association_time=None)]).clients
        d, = self.get(4, associations=[dict(self.station, association_time=None)]).clients
        self.assertEqual(len({s.session for s in (a, b, c, d)}), 4)

    def test_ambiguous_stale_and_incomplete_censuses_fail_closed(self):
        other = dict(self.station, client_mac="02:00:00:00:00:12")
        for overrides in (
            dict(associations=[]), dict(associations=[self.station, other]),
            dict(associations=[self.station, dict(self.station, ap_name="roamed")]),
            dict(associations=[dict(self.station, active=False)]),
            dict(rows=[D01, dict(D01, MAC=other["client_mac"])]),
            dict(rows=[dict(D01, ESSID="different")]),
            dict(bsses=[self.bss, self.bss]), dict(bsses=[dict(self.bss, ssid="different")]),
            dict(bsses=[dict(self.bss, service=False)]), dict(bsses=[dict(self.bss, ap_name="other")]),
            dict(radios=[self.radio, self.radio]), dict(radios=[dict(self.radio, ip="192.0.2.5")]),
            dict(radios=[dict(self.radio, service=False)]), dict(radio_ids={}),
            dict(radio_ids={("5GHz", 36): "private-radio-id"}), dict(identity_at=94), dict(identity_at=106),
        ):
            with self.subTest(overrides=overrides):
                self.mapper = DesktopReceipts(b"k" * 32)
                packet = self.get(**overrides)
                self.assertFalse(packet.clients_complete)
                self.assertEqual(packet.clients, ())

    def test_scope_mismatch_rejected_and_failed_census_breaks_continuity(self):
        args = dict(associations=[], bsses=[], radios=[], identity_at=100, direction=None, radio_ids={})
        with self.assertRaises(ValueError):
            self.mapper.packet(self.scope, ClientSnapshot(replace(self.scope, name="other"), 100, 1, ()), **args)
        a, = self.get().clients
        self.assertFalse(self.get(2, bsses=[]).clients_complete)
        b, = self.get(3).clients
        self.assertNotEqual(a.session, b.session)

    def test_unrelated_and_inactive_associations_do_not_change_census(self):
        unrelated = dict(self.station, ap_name="other", bssid="02:00:00:00:00:31", client_mac="02:00:00:00:00:32")
        packet = self.get(associations=[unrelated, dict(self.station, active=False), self.station])
        self.assertTrue(packet.clients_complete)
        self.assertEqual(len(packet.clients), 1)

    def test_duplicate_receipts_do_not_reset_high_water_or_bridge_missing_data(self):
        first, = self.get(3).clients
        for n in (3, 2, 3):
            self.assertFalse(self.get(n).clients_complete)
        last, = self.get(4).clients
        self.assertNotEqual(first.session, last.session)

    def test_repeated_physical_ap_after_cache_eviction_has_fresh_epoch(self):
        original, = self.get().clients
        for i in range(32):
            other = replace(self.scope, ap=AP("g", f"other-{i}"))
            self.assertTrue(self.get(scope=other).clients_complete)
        latest, = self.get(2).clients
        self.assertNotEqual(original.session, latest.session)

    def test_two_radio_fixture_requires_all_eight_stations_and_both_radio_tokens(self):
        from awqm.worker import PARSERS
        from tools.fixtures.fixture_session import fixtures

        name, raw = fixtures(1)
        scope = replace(self.scope, name=name)
        commands = ("show ap association", "show ap bss-table", "show ap radio-summary")
        associations, bsses, radios = (PARSERS[key](raw[key]) for key in commands)
        ids = {("5GHz", 44): "d"*32, ("2.4GHz", 6): "e"*32}
        args = dict(associations=associations, bsses=bsses, radios=radios, radio_ids=ids, identity_at=100,
                    direction=None)
        received = ClientSnapshot(scope, 100, 1, tuple(client_table(raw["show ap debug client-table"])))
        packet = self.mapper.packet(scope, received, **args)
        self.assertTrue(packet.clients_complete)
        self.assertEqual(len(packet.clients), 8)
        self.assertEqual({s.radio for s in packet.clients}, set(ids.values()))
        ids.pop(("5GHz", 44))
        incomplete = self.mapper.packet(scope, replace(received, sequence=2, received_at=101), **args)
        self.assertFalse(incomplete.clients_complete)
        self.assertFalse(incomplete.clients)
