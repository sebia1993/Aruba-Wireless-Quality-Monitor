"""Site display metadata never changes controller registration or topology."""
from dataclasses import replace
from tempfile import TemporaryDirectory
from unittest import TestCase

from awqm.device_profiles import DeviceProfile, Profiles


class WlcSiteLabelsTests(TestCase):
    def setUp(self):
        root = TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.profiles = Profiles(root.name)
        self.a = DeviceProfile("WLC-1", "192.0.2.10", "fixture", "", "")
        self.b = DeviceProfile("WLC-2", "192.0.2.11", "fixture", "", "")
        for row in (self.a, self.b):
            self.profiles.save(row, "", False)

    def test_separate_shared_labels_without_altering_registration_or_groups(self):
        before = self.profiles.display_groups()
        state = self.profiles.wlc_sites()
        self.assertEqual(state["group_names"], {})
        self.profiles.set_wlc_sites({"WLC-1": "연구동 · A", "WLC-2": "연구동 · A"}, state["revision"])
        saved = self.profiles.wlc_sites()
        self.assertEqual(saved["group_names"], {"WLC-1": "연구동 · A", "WLC-2": "연구동 · A"})
        self.assertEqual(set(saved), {"group_names", "revision"})
        self.assertEqual(self.profiles.display_groups(), before)
        self.assertEqual(self.profiles.list(), [self.a, self.b])
        with self.assertRaises(ValueError):
            self.profiles.set_wlc_sites({}, state["revision"])
        self.profiles.set_wlc_sites({"WLC-2": "별동"}, saved["revision"])
        self.assertEqual(self.profiles.wlc_sites()["group_names"], {"WLC-2": "별동"})

    def test_validates_whole_replacement_and_withholds_stale_slot(self):
        state = self.profiles.wlc_sites()
        self.profiles.set_wlc_sites({"WLC-1": "본관"}, state["revision"])
        state = self.profiles.wlc_sites()
        for malformed in ({"WLC-3": "본관"}, {"WLC-1": ["본관"]}, {"WLC-1": "<script>"},
                          {"WLC-1": " 본관"}, {"WLC-1": "가"*49}):
            with self.subTest(malformed=malformed), self.assertRaises(ValueError):
                self.profiles.set_wlc_sites(malformed, state["revision"])
            self.assertEqual(self.profiles.wlc_sites(), state)
        self.profiles.save(replace(self.a, host="192.0.2.12"), "", False)
        self.assertEqual(self.profiles.wlc_sites()["group_names"], {})
        with self.assertRaises(ValueError):
            self.profiles.set_wlc_sites({"WLC-1": "본관"}, state["revision"])
        self.profiles.save(self.a, "", False)
        self.assertEqual(self.profiles.wlc_sites()["group_names"], {})

    def test_same_address_new_profile_revision_invalidates_old_site_edit(self):
        peers={"WLC-1":"같은 구역","WLC-2":"같은 구역"}
        self.profiles.set_wlc_sites(peers,self.profiles.wlc_sites()["revision"])
        prior=self.profiles.wlc_sites()
        self.profiles.save(self.a,"",False)  # Exact same ID/IP/trust; fresh stored registration revision.
        current=self.profiles.wlc_sites()
        self.assertEqual(current["group_names"],peers)
        self.assertNotEqual(current["revision"],prior["revision"])
        with self.assertRaisesRegex(ValueError,"새로 불러오세요"):
            self.profiles.set_wlc_site_row(self.a.id,self.a.host,"오래된 입력",prior["revision"])
        self.assertEqual(self.profiles.wlc_sites(),current)
        updated=self.profiles.set_wlc_site_row(self.a.id,self.a.host,"다른 구역",current["revision"])
        self.assertEqual(updated["group_names"],{**peers,self.a.id:"다른 구역"})

    def test_old_app_profile_change_cannot_reassign_label(self):
        self.profiles.set_wlc_sites({"WLC-1": "본관"}, self.profiles.wlc_sites()["revision"])
        with self.profiles._database() as db:
            db.execute("UPDATE profiles SET known_hosts=? WHERE id=?", ("fixture-updated", self.a.id))
        self.assertEqual(self.profiles.wlc_sites()["group_names"], {})


class ServiceSiteLabelsTests(TestCase):
    def test_opt_in_labels_are_bound_to_exact_configured_target_and_fail_closed(self):
        import json
        from pathlib import Path
        from types import SimpleNamespace

        from tools.fixtures.https.display import service_wlc_sites
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            config = root/"config"
            config.mkdir()
            targets = (SimpleNamespace(id="WLC-1", ip="192.0.2.10"),
                       SimpleNamespace(id="WLC-2", ip="192.0.2.11"))
            cfg = SimpleNamespace(root=root, targets=targets)
            self.assertEqual(service_wlc_sites(cfg), ({}, False))
            valid = {"controller":"WLC-1", "management_ip":"192.0.2.10", "group_name":"본관"}
            sidecar = config/"wlc-site-display.json"
            sidecar.write_text(json.dumps({"version":1, "sites":[valid, {
                "controller":"WLC-2", "management_ip":"192.0.2.11", "group_name":"본관"}]}))
            self.assertEqual(service_wlc_sites(cfg), ({"WLC-1":"본관", "WLC-2":"본관"}, False))
            for sites in ([valid,valid], [{**valid,"management_ip":"192.0.2.12"}],
                          [{**valid,"controller":"other"}], [{**valid,"group_name":"<img>"}],
                          [{**valid,"password":"unsupported"}]):
                sidecar.write_text(json.dumps({"version":1,"sites":sites}))
                self.assertEqual(service_wlc_sites(cfg), ({}, True))
            sidecar.write_text('{"version": 1, "version": 1, "sites": []}')
            self.assertEqual(service_wlc_sites(cfg), ({}, True))
