"""Local test-only collection; no authenticated network target."""
import time
import unittest
from unittest.mock import patch

from awqm.device_monitor import DeviceMonitor
from test_device_monitor import Session, profile, until
from tools.fixtures.fixture_session import table


class WlcBackupObservationTests(unittest.TestCase):
    key = "SHA256:" + "A" * 43

    def start(self, owner, *, once=False):
        session = Session()
        session.host_key_fingerprint = self.key
        session.responses["show ap database long"] = table(
            "AP Database", ["Name", "AP Type", "IP Address", "Status", "Switch IP", "Wired MAC Address"],
            [[session.ap, "535", "192.0.2.11", "Up 1d", owner, "02:00:00:00:00:01"]], "Total APs:1")
        monitor = DeviceMonitor(session_factory=lambda *a, **kw: session, interval=.10)
        self.addCleanup(monitor.close)
        device = profile()
        self.assertEqual(monitor.start(device, "fixture", once=once).result(3), "success")
        def both_parsed():
            current = monitor.state(device.id)
            statuses = {x["command"]: x["status"] for x in current["sources"]}
            return (all(statuses.get(command) == "parsed" for command in
                        ("show ap database long", "show ap active details"))
                    and (not once or not current["running"]))
        until(both_parsed)
        return monitor, device, session

    def test_live_exact_owner_proof_is_private_and_expires(self):
        monitor, device, session = self.start(profile().host)
        expected = frozenset({(device.host, self.key)})
        result = monitor.verified_wlc_backup_targets()
        self.assertEqual(result, expected)
        self.assertTrue(set(session.calls) <= set(session.responses))
        self.assertNotIn("_wlc_backup_proof", monitor.state(device.id))
        with patch("awqm.device_monitor.time.monotonic", return_value=time.monotonic() + 661):
            self.assertEqual(monitor.verified_wlc_backup_targets(), frozenset())
        monitor.stop(device.id)
        self.assertEqual(monitor.verified_wlc_backup_targets(), frozenset())

    def test_peer_inventory_and_one_shot_are_not_registered_wlc_proof(self):
        peer, _, _ = self.start("192.0.2.9")
        self.assertEqual(peer.verified_wlc_backup_targets(), frozenset())
        once, _, _ = self.start(profile().host, once=True)
        self.assertEqual(once.verified_wlc_backup_targets(), frozenset())
