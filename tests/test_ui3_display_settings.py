"""UI 3 T05/T10/T11/T15/T16: synthetic data, real profile and loopback auth boundary."""
import copy
from contextlib import closing
from http.client import HTTPConnection
import json
from pathlib import Path
import sqlite3
import tempfile
import threading
from types import SimpleNamespace
import unittest

from awqm.desktop_web import desktop_server
from awqm.device_monitor import DeviceMonitor
from awqm.device_profiles import DeviceProfile, Profiles
from awqm.device_web import DeviceWeb
from awqm.diagnostic_view import DiagnosticView
from awqm.observations_view import summarize_wlcs
from awqm.storage import Store


PAIR = {"id": "pair-1", "type": "ha", "name": "본관 HA",
        "members": [{"controller": "WLC-1", "role": "Active"}, {"controller": "WLC-2", "role": "Standby"}]}
LABEL = {"id": "lab", "type": "cluster", "name": "연구소",
         "members": [{"controller": "WLC-3", "role": ""}, {"controller": "WLC-4", "role": ""}]}
ADDRESSES = [f"192.0.2.{i}" for i in range(1, 5)]


class DisplaySettings(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.profiles = Profiles(self.root)
        self.profiles.configure_shared("fixture", "fixture-only", False, ADDRESSES)
        self.logins = []
        self.web = DeviceWeb(self.profiles, DeviceMonitor(lambda *a, **k: self.logins.append(True)))
        self.addCleanup(self.web.close)

    def groups(self):
        return self.web.dispatch({"action": "display_groups"})

    def save(self, groups, revision=None):
        return self.web.dispatch({"action": "set_display_groups", "groups": groups,
                                  "revision": self.groups()["revision"] if revision is None else revision})

    def test_atomic_edit_remove_stale_tab_and_no_ssh(self):
        old = self.groups()
        self.assertEqual(old["groups"], [])
        self.save([PAIR, LABEL])
        with self.assertRaisesRegex(ValueError, "새로"):
            self.save([], old["revision"])
        self.assertCountEqual(self.groups()["groups"], [PAIR, LABEL])
        updated = dict(PAIR, name="새 이름")
        self.save([updated])
        self.assertEqual(Profiles(self.root).display_groups()["groups"], [updated])
        self.web.dispatch({"action": "prepare_handoff"})
        with self.assertRaises(RuntimeError):
            self.save([])
        self.web.dispatch({"action": "enable_local"})
        self.save([])
        self.assertEqual(self.groups()["groups"], [])
        self.assertEqual(self.logins, [])

    def test_reject_unknown_or_duplicate_members_and_untrusted_fields(self):
        self.save([LABEL])
        invalid = [
            [PAIR, PAIR], [PAIR, dict(PAIR, id="pair-2")], [PAIR, dict(LABEL, id="pair-1")],
            [dict(PAIR, members=PAIR["members"][:1])], [dict(PAIR, members=PAIR["members"]*2)],
            [dict(PAIR, members=[dict(m, role="Standby") for m in PAIR["members"]])],
            [dict(PAIR, members=[dict(m, controller="WLC-5") for m in PAIR["members"]])],
            [dict(PAIR, members=[dict(m, controller="WLC-1") for m in PAIR["members"]])],
            [dict(PAIR, name="<script>")], [dict(PAIR, name="a\n")], [dict(PAIR, name="x"*49)],
            [dict(PAIR, id="../pair")], [dict(PAIR, type="auto")], [dict(PAIR, observed=True)],
            [dict(PAIR, type="cluster")], [dict(LABEL, members=[])], [None], {}, None,
        ]
        for groups in invalid:
            with self.subTest(groups=groups), self.assertRaises(ValueError):
                self.save(groups)
            self.assertEqual(self.groups()["groups"], [LABEL])

    def test_legacy_upgrade_preserves_trust_and_reused_slot_does_not_inherit_group(self):
        path = self.root / "devices.sqlite3"
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("INSERT INTO ssh_host_keys(host,port,fingerprint) VALUES(?,22,'trusted')", (ADDRESSES[0],))
            before = db.execute("SELECT * FROM profiles ORDER BY id").fetchall()
        self.save([PAIR, LABEL])
        # Simulate old-version reads and an edit using just the original columns.
        with closing(sqlite3.connect(path)) as db, db:
            self.assertEqual(db.execute("SELECT * FROM profiles ORDER BY id").fetchall(), before)
            self.assertEqual(db.execute("SELECT fingerprint FROM ssh_host_keys").fetchone(), ("trusted",))
            db.execute("UPDATE profiles SET host='192.0.2.40' WHERE id='WLC-1'")
        reopened = Profiles(self.root)
        self.assertEqual(reopened.display_groups()["groups"], [LABEL])
        reopened.remove("WLC-3")
        reopened.save(DeviceProfile("WLC-3", ADDRESSES[2], "fixture"), "", False)
        self.assertEqual(reopened.display_groups()["groups"], [])

    def test_address_reordering_keeps_pairs_and_replacements_invalidate_drafts(self):
        self.save([PAIR, LABEL])
        self.profiles.configure_shared("fixture", "", False, ADDRESSES[::-1])
        self.assertCountEqual(self.groups()["groups"], [PAIR, LABEL])
        before = self.groups()["revision"]
        self.profiles.configure_shared("fixture", "", False, ["192.0.2.40", *ADDRESSES[1:]])
        with self.assertRaises(ValueError):
            self.save([PAIR], before)
        self.assertEqual(self.groups()["groups"], [LABEL])

    def test_overview_and_wlc_rows_expose_configuration_separate_from_observations(self):
        self.save([PAIR, LABEL])
        view = DiagnosticView(Store(self.root/"data", mode="diagnostic"), lambda: 1000, key=b"test")
        view.publish({"expected_controllers": 4, "coherent_controllers": 0, "mapped_radios": 0}, ())
        overview = self.web.operations.overview(view, {})
        row = overview["topology"]["nodes"][0]
        self.assertEqual(row["display_group"]["role"], "Active")
        self.assertIsNone(row["membership"]["role"])
        self.assertFalse(overview["topology"]["links"])
        self.assertEqual(overview["controllers"][2]["display_group"]["name"], "연구소")
        rows = summarize_wlcs(view, self.web.operations.overview, source="desktop")["rows"]
        self.assertEqual(rows[0]["display_group"], row["display_group"])
        self.assertEqual(self.logins, [])

    def test_protected_service_config_ignores_local_metadata_and_fails_closed(self):
        from awqm.display_settings import service_groups
        self.save([PAIR])
        cfg = SimpleNamespace(root=self.root, targets=self.profiles.list())
        self.assertEqual(service_groups(cfg), ({}, False))
        folder = self.root / "config"
        folder.mkdir()
        path = folder / "display-groups.json"
        path.write_text(json.dumps({"version": 1, "groups": [LABEL]}), encoding="utf8")
        groups, error = service_groups(cfg)
        self.assertFalse(error)
        self.assertEqual(set(groups), {"WLC-3", "WLC-4"})
        for bad in ({"version": True, "groups": []}, {"version": 1, "groups": [PAIR, PAIR]}, {}):
            path.write_text(json.dumps(bad), encoding="utf8")
            self.assertEqual(service_groups(cfg), ({}, True))
        self.assertEqual(self.groups()["groups"], [PAIR])

    def test_site_labels_are_projected_without_establishing_topology(self):
        self.save([PAIR])
        state = self.web.dispatch({"action": "wlc_sites"})
        self.web.dispatch({"action": "set_wlc_sites", "group_names": {"WLC-1":"본관", "WLC-3":"본관"},
                           "revision": state["revision"]})
        view = DiagnosticView(Store(self.root/"site-test", mode="diagnostic"), lambda: 1000, key=b"test")
        view.publish({"expected_controllers": 4, "coherent_controllers": 0, "mapped_radios": 0}, ())
        data = self.web.operations.overview(view, {})
        rows = {row["id"]: row for row in data["controllers"]}
        self.assertEqual(rows["WLC-1"]["group_name"], "본관")
        self.assertEqual(rows["WLC-3"]["group_name"], "본관")
        self.assertNotIn("group_name", rows["WLC-2"])
        self.assertEqual(rows["WLC-1"]["display_group"]["name"], "본관 HA")
        self.assertFalse(data["topology"]["links"])
        self.assertFalse(self.logins)
        self.web.dispatch({"action": "prepare_handoff"})
        with self.assertRaises(RuntimeError):
            self.web.dispatch({"action":"set_wlc_sites", "group_names":{},
                               "revision": self.profiles.wlc_sites()["revision"]})

    def test_preferences_merge_in_user_profile_and_validate(self):
        store = self.profiles
        self.assertEqual(self.web.dispatch({"action": "display_preferences"}), {})
        columns = {"observations-ap": {"version": 1, "order": ["id", "model"], "hidden": ["model"]}}
        def patch(value):
            self.web.dispatch({"action": "set_display_preferences", "preferences": value})
        patch({"theme": "light", "collapsed": True})
        patch({"columns": columns})
        expected = {"theme": "light", "collapsed": True, "columns": columns}
        self.assertEqual(Profiles(self.root).display_preferences(), expected)
        self.assertEqual(Profiles(self.root/"other").display_preferences(), {})
        for bad in ({"theme": "default"}, {"collapsed": 1}, {"columns": []}, {"query": "x"},
                    {"columns": {"__proto__": {}}}, {"password": "not-stored"}):
            with self.assertRaises(ValueError):
                patch(bad)
        for field, value in (("order", ["id", "id"]), ("hidden", ["private"]), ("version", True),
                             ("order", ["bad\n"]), ("order", [{}]), ("version", 2)):
            bad = copy.deepcopy(columns)
            bad["observations-ap"][field] = value
            with self.assertRaises(ValueError):
                patch({"columns": bad})
        self.assertEqual(store.display_preferences(), expected)
        patch({"columns": {}})
        self.assertEqual(store.display_preferences()["columns"], {})

    def test_column_patches_merge_by_table_and_obey_profile_limit(self):
        first, second = self.profiles, Profiles(self.root)
        base = {"version": 1, "order": ["id", "metric"], "hidden": []}
        changed = {**base, "hidden": ["metric"]}
        first.set_display_preferences({"theme": "light", "columns": {"obs-radios": base}})
        second.set_display_preferences({"columns": {"obs-wlc": base}})
        first.set_display_preferences({"columns": {"obs-radios": changed}})
        self.assertEqual(second.display_preferences(), {
            "theme": "light", "columns": {"obs-radios": changed, "obs-wlc": base}})
        first.set_display_preferences({"columns": {f"table-{i}": base for i in range(98)}})
        with self.assertRaises(ValueError):
            second.set_display_preferences({"columns": {"one-too-many": base}})
        self.assertEqual(len(first.display_preferences()["columns"]), 100)
        second.set_display_preferences({"columns": {}})
        self.assertEqual(first.display_preferences(), {"theme": "light", "columns": {}})

    def test_local_session_and_origin_required_for_site_writes(self):
        token = "synthetic-only"
        with desktop_server(0, settings_token=token, devices=self.web) as http:
            worker = threading.Thread(target=http.serve_forever, daemon=True)
            worker.start()
            try:
                origin = f"http://127.0.0.1:{http.server_port}"
                payload = {"action":"set_wlc_sites", "group_names":{"WLC-1":"본관"},
                           "revision":self.profiles.wlc_sites()["revision"]}
                for claimed_origin, secret, expected in (("https://invalid.example", token, 403),
                                                           (origin, "wrong", 403), (origin, token, 200)):
                    with closing(HTTPConnection("127.0.0.1", http.server_port, timeout=5)) as conn:
                        conn.request("POST", "/api/desktop/devices", body=json.dumps(payload), headers={
                            "Origin":claimed_origin, "X-AWQM-Settings":secret, "Content-Type":"application/json"})
                        self.assertEqual(conn.getresponse().status, expected)
                    self.assertEqual(self.profiles.wlc_sites()["group_names"],
                                     payload["group_names"] if expected == 200 else {})
            finally:
                http.shutdown()
                worker.join()

    def test_local_session_and_origin_required_for_group_writes(self):
        token = "synthetic-only"
        with desktop_server(0, settings_token=token, devices=self.web) as http:
            worker = threading.Thread(target=http.serve_forever, daemon=True)
            worker.start()
            try:
                origin = f"http://127.0.0.1:{http.server_port}"
                body = json.dumps({"action": "set_display_groups", "groups": [PAIR],
                                   "revision": self.groups()["revision"]})
                for origin_value, secret, expected in (("https://invalid.example", token, 403),
                                                        (origin, "wrong", 403), (origin, token, 200)):
                    conn = HTTPConnection("127.0.0.1", http.server_port, timeout=5)
                    try:
                        conn.request("POST", "/api/desktop/devices", body=body, headers={
                            "Origin": origin_value, "X-AWQM-Settings": secret, "Content-Type": "application/json"})
                        self.assertEqual(conn.getresponse().status, expected)
                    finally:
                        conn.close()
                    self.assertEqual(self.groups()["groups"], [PAIR] if expected == 200 else [])
            finally:
                http.shutdown()
                worker.join()

    def test_named_columns_restore_is_revision_guarded_and_preserves_unrelated_tables(self):
        generic = {"version": 1, "order": ["id", "model"], "hidden": ["model"]}
        old_ap = {"version": 1, "order": ["clients", "ap"], "hidden": []}
        self.profiles.set_display_preferences({"theme": "light", "collapsed": True,
                                               "columns": {"diagnostic-captures": generic, "obs-ap": old_ap}})
        def read():
            return self.web.dispatch({"action": "backup_observation_columns"})
        def restore(columns, revision):
            return self.web.dispatch({"action": "restore_observation_columns", "columns": columns, "revision": revision})
        original = read()
        self.assertEqual(set(original), {"columns", "revision"})
        portable = original["columns"]
        self.assertEqual(set(portable), {"obs-ap"})
        self.assertEqual(portable["obs-ap"]["order"][:2], ["clients", "ap"])
        self.assertIn("model", portable["obs-ap"]["hidden"])
        self.assertNotIn("ap", portable["obs-ap"]["hidden"])
        self.assertEqual(restore(portable, original["revision"]), {"ok": True, "changed": False})
        self.assertEqual(self.profiles.display_preferences()["columns"]["obs-ap"], old_ap)
        Profiles(self.root).set_display_preferences({"collapsed": False})
        with self.assertRaisesRegex(ValueError, "새로"):
            restore({}, original["revision"])
        with self.assertRaises(ValueError):
            restore({"diagnostic-captures": generic}, read()["revision"])
        with self.assertRaises(ValueError):
            restore({"obs-ap": {**portable["obs-ap"], "hidden": ["ap"]}}, read()["revision"])
        self.assertEqual(read()["columns"], portable)
        self.assertEqual(restore({}, read()["revision"]), {"ok": True, "changed": True})
        self.assertEqual(self.profiles.display_preferences(),
                         {"theme":"light","collapsed":False,"columns":{"diagnostic-captures":generic}})
        self.assertEqual(self.logins, [])

    def test_observation_column_restore_requires_admitted_origin_and_token(self):
        token = "synthetic-only"
        snap = getattr(self.profiles, "backup_observation_columns", lambda: {"revision": "0"*64})()
        with desktop_server(0, settings_token=token, devices=self.web) as http:
            worker = threading.Thread(target=http.serve_forever, daemon=True)
            worker.start()
            try:
                origin = f"http://127.0.0.1:{http.server_port}"
                payload = {"action":"restore_observation_columns", "columns":{}, "revision":snap["revision"]}
                for claimed, secret, expected in (
                        ("https://invalid.example", token, 403), (origin, "wrong", 403),
                        (origin, token, 200)):
                    with closing(HTTPConnection("127.0.0.1", http.server_port, timeout=5)) as conn:
                        conn.request("POST", "/api/desktop/devices", body=json.dumps(payload), headers={
                            "Origin":claimed,"X-AWQM-Settings":secret,"Content-Type":"application/json"})
                        self.assertEqual(conn.getresponse().status, expected)
            finally:
                http.shutdown()
                worker.join()
