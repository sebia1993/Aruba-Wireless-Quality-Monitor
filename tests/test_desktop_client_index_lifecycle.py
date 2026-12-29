"""Desktop exact association index lifetime and disclosure under real controller identities."""
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

from awqm.desktop_clients import AssociationIndex, dispatch, matches, normalize_mac
from awqm.device_monitor import DeviceMonitor, _Slot, _initial
from awqm.device_profiles import Profiles
from awqm.device_web import DeviceWeb
from test_desktop_clients import MAC, ROW
from test_hang_roles import KEY, OTHER, Shell
from tools.desktop_client_scale_validation import verify


class AssociationLifetime(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.profiles = Profiles(Path(tmp.name))
        self.profiles.configure_shared("fixture", "fixture-only", False, ["192.0.2.1"])
        self.profile = self.profiles.list()[0]
        self.id = self.profile.id
        self.monitor = m = DeviceMonitor()
        self.web = DeviceWeb(self.profiles, m)
        self.addCleanup(self.web.close)
        self.addCleanup(m._slots.clear)
        self.slot = m._slots[self.id] = _Slot(routine=True, session=Shell(), active_host=self.profile.host)
        self.state = m._states[self.id] = dict(_initial(self.profile), running=True, host_key_fingerprint=KEY,
                                              collection_role="wlc")
        self.now = int(time.time())
        self.index = self.slot.client_index = AssociationIndex.build([ROW], self.now, 300)

    def read(self, profile=None, key=KEY):
        return self.monitor.client_indexes({self.id:profile or self.profile}, [self.id], self.now, {self.id:(key,)})

    def test_emergency_lookup_stop_retires_index_without_disabling_table(self):
        def query(action):
            return dispatch(self.web, action, owner="fixture", authorized=lambda:True)
        request = {"action":"lookup", "mac":MAC}
        status = {"action":"status", "ap_token":"fixture-token"}
        with patch.dict("os.environ", {"AWQM_DISABLE_CLIENT_LOOKUP":"1"}):
            self.monitor._update_clients(self.id, self.slot.stopped, True, self.index, False)
            self.assertIsNone(self.slot.client_index)
            self.assertEqual(query(request)["reason"], "disabled")
            self.assertNotEqual(query(status)["reason"], "disabled")
        with patch.dict("os.environ", {"AWQM_DISABLE_CLIENT_TABLE":"1"}):
            self.monitor._update_clients(self.id, self.slot.stopped, True, self.index, False)
            self.assertIs(self.slot.client_index, self.index)
            self.assertEqual(query(status)["reason"], "disabled")
            self.assertNotEqual(query(request).get("reason"), "disabled")

    def test_partial_resume_reads_only_the_requested_active_indexes(self):
        self.profiles.configure_shared("fixture", "fixture-only", False, ["192.0.2.1", "192.0.2.2"])
        self.web._paused_targets = (next(p for p in self.profiles.list() if p.id == "WLC-2"),)

        def query(**scope):
            return dispatch(self.web, dict(action="lookup", mac=MAC, **scope),
                            owner="fixture", authorized=lambda: True)

        with (patch.object(self.profiles, "trusted_role_keys", return_value=(KEY,)),
              patch.object(self.monitor, "client_indexes", wraps=self.monitor.client_indexes) as read):
            self.assertEqual(query(controller="WLC-1")["status"], "observed")
            self.assertEqual(query(controller="WLC-2"), dict(status="blocked", reason="paused"))
            mixed = query()
            self.assertEqual(mixed["status"], "partial")
            self.assertEqual([row["controller"] for row in mixed["rows"]], ["WLC-1"])
            self.assertEqual([row["state"] for row in mixed["coverage"]], ["observed", "unavailable"])
            self.assertEqual([call.args[1] for call in read.call_args_list], [{"WLC-1"}, {"WLC-1"}])
        self.assertFalse(self.slot.session.calls)

    def test_prior_wire_cannot_serve_queries_during_reconnect(self):
        self.assertEqual(self.read()[self.id], (self.index, False))
        self.monitor._close_session(self.id, self.slot, self.slot.session)
        self.assertFalse(self.read())
        self.assertIsNone(self.slot.client_index)
        self.slot.session = Shell()
        self.assertIsNone(self.read()[self.id][0])

    def test_binding_change_permanently_retires_cache_even_with_empty_profile_pin(self):
        different = str(self.profiles.root / "known_hosts")
        for change in (dict(username="other"), dict(host="192.0.2.2"), dict(known_hosts=different)):
            self.slot.client_index = self.index
            self.assertFalse(self.read(replace(self.profile, **change)))
            self.assertIsNone(self.read()[self.id][0])
        self.slot.client_index = self.index
        self.assertFalse(self.read(key=OTHER))
        self.assertIsNone(self.read()[self.id][0])
        self.slot.client_index = self.index
        self.state["profile"] = pinned = replace(self.profile, fingerprint=OTHER)
        self.assertFalse(self.read(pinned, OTHER))
        self.assertIsNone(self.slot.client_index)

    def test_saved_exception_uses_its_actual_account_and_current_pin_without_decrypting(self):
        self.state["profile"] = replace(self.profile, username="separate")

        def keys(slot, ip):
            self.assertFalse(self.monitor._lock.locked())
            self.assertEqual((slot, ip), (self.id, self.profile.host))
            return KEY,

        with (patch.object(self.profiles, "trusted_role_keys", keys),
              patch.object(self.profiles, "account_override", side_effect=AssertionError("read password")),
              patch.object(self.profiles, "exception_metadata", return_value={self.id:{"username":"separate"}})):
            result = dispatch(self.web, {"action":"lookup","mac":MAC}, owner="fixture", authorized=lambda:True)
        self.assertEqual(result["status"], "observed")
        self.assertEqual(self.slot.session.calls, [])
        self.assertNotIn(MAC, str(result))

    def test_changed_registration_before_next_round_retires_old_wlc(self):
        prior = self.web.operations.rf_context()
        self.profiles.set_device_role(self.profile, "mm")
        with (patch.object(self.web.operations, "rf_context", return_value=prior),
              patch.object(self.profiles, "trusted_role_keys", return_value=(KEY,))):
            result = dispatch(self.web, {"action":"lookup","mac":MAC}, owner="fixture", authorized=lambda:True)
        self.assertFalse(result["rows"])
        self.assertIsNone(self.slot.client_index)

    def test_last_complete_survives_partial_only_until_superseded_or_expired(self):
        def publish(index, *, wireless=True, incomplete=True):
            self.monitor._update_clients(self.id, self.slot.stopped, wireless, index, incomplete)

        publish(None)
        self.assertEqual(self.read()[self.id], (self.index, True))
        publish(AssociationIndex.build([], self.now-10, 300))
        result = matches(self.read(), [self.id], normalize_mac(MAC), self.now)
        self.assertEqual((result["status"], len(result["rows"])), ("partial", 1))
        publish(AssociationIndex.build([], self.now+1, 300))
        self.now += 1
        self.assertEqual(matches(self.read(), [self.id], normalize_mac(MAC), self.now)["status"], "no_match")
        with self.monitor._lock:
            self.monitor._expire_client_indexes_locked(self.now + 600)
        self.assertIsNone(self.slot.client_index)
        publish(self.index)
        publish(None, wireless=False)
        self.assertIsNone(self.slot.client_index)

    def test_expiry_cannot_be_extended_by_reading_or_ambiguous_band(self):
        index = AssociationIndex.build([ROW], 900, 300, [dict(ROW, band="5GHz"),dict(ROW, band="6GHz")])
        for now in (1482, 1499):
            result = matches({self.id:(index, False)}, [self.id], normalize_mac(MAC), now)
            self.assertEqual((result["expires_at"],result["status"]), (1500, "stale"))
            self.assertIsNone(result["rows"][0]["band"])
        self.assertEqual(matches({self.id:(index, False)}, [self.id], normalize_mac(MAC), 1500)["rows"], [])

    def test_malformed_labels_never_echo_the_private_station_address(self):
        for change in (dict(ap_name="ap-"+MAC), dict(ssid="HOTSPOT-"+MAC), dict(bssid=MAC)):
            index = AssociationIndex.build([dict(ROW, **change)], 900, 300)
            self.assertTrue(index.partial)
            self.assertEqual(index.count, 0)
            self.assertNotIn(MAC, str(index.entries))

    def test_two_thousand_ap_row_and_memory_caps(self):
        for wide in (False, True):
            result = verify(wide=wide)
            self.assertTrue(result["partial"])
            self.assertEqual(result["station_identifiers_in_projection"], 0)
