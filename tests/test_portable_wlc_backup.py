import json
import unittest

from awqm import portable_wlc_backup as backup


class WlcBackupTests(unittest.TestCase):
    secret = b"\x99" * 32
    fingerprint = "SHA256:" + "A" * 43

    def binding(self, host="192.0.2.10", fp=fingerprint, scope="desk-a", secret=secret):
        return backup.wlc_reference(secret, scope, host, fp)

    def test_reference_binds_management_address_host_key_and_scope(self):
        ref = self.binding()
        self.assertRegex(ref, r"^wlc-[0-9a-f]{64}$")
        self.assertEqual(ref, self.binding())
        self.assertEqual(self.binding("2001:db8::1"), self.binding("2001:0db8:0:0::1"))
        for other in (self.binding("192.0.2.11"), self.binding(fp="SHA256:"+"B"*42+"A"),
                      self.binding(scope="desk-b"), self.binding(secret=b"x"*32)):
            self.assertNotEqual(ref, other)
        for host, fp in (("fake.example", self.fingerprint), ("fe80::1%en0", self.fingerprint),
                         ("192.0.2.10", ""), ("192.0.2.10", "SYNTHETIC")):
            with self.subTest(host=host), self.assertRaisesRegex(ValueError, "^Invalid WLC preferences backup$"):
                self.binding(host, fp)

    def test_file_exports_only_boolean_and_blind_binding(self):
        ref = self.binding()
        value = {ref: {"wanSlowLink": True}}
        raw = backup.encode_wlc_backup(value)
        self.assertEqual(backup.decode_wlc_backup(raw), value)
        self.assertNotIn(b"192.0.2.10", raw)
        self.assertNotIn(self.fingerprint.encode(), raw)
        self.assertNotIn(b"desk-a", raw)
        for spec in ({"wanSlowLink": 1}, {"wanSlowLink": True, "host": "192.0.2.10"},
                     {"wanSlowLink": True, "password": "SYNTHETIC"}, {}, {"wanSlowLink": "off"}):
            with self.assertRaises(ValueError):
                backup.encode_wlc_backup({ref: spec})
        for raw in (b'{"version":1,"version":1,"wlc":{}}', b'{"version":1,"wlc":{},"key":"x"}',
                    json.dumps({"version": True, "wlc": {}}).encode(),
                    json.dumps({"version": 1, "wlc": {"192.0.2.10": {"wanSlowLink": False}}}).encode(),
                    b' ' * 65537, b'\xff'):
            with self.assertRaisesRegex(ValueError, "^Invalid WLC preferences backup$"):
                backup.decode_wlc_backup(raw)

    def test_preview_does_not_rebind_unknown_or_clear_unlisted(self):
        a, b, c, d = [self.binding(f"192.0.2.{i}") for i in range(10, 14)]
        current = {a: {"wanSlowLink": True}, b: None, c: {"wanSlowLink": True}}
        raw = backup.encode_wlc_backup({a: {"wanSlowLink": False}, b: {"wanSlowLink": True}, d: {"wanSlowLink": True}})
        self.assertEqual(backup.preview_wlc_backup(current, raw, "merge"),
                         {"changes": {b: {"wanSlowLink": True}}, "unavailable": 1})
        self.assertEqual(backup.preview_wlc_backup(current, raw, "replace"),
                         {"changes": {a: {"wanSlowLink": False}, b: {"wanSlowLink": True}}, "unavailable": 1})
        self.assertEqual(current, {a: {"wanSlowLink": True}, b: None, c: {"wanSlowLink": True}})
        for mode in ("", "delete", None):
            with self.assertRaises(ValueError):
                backup.preview_wlc_backup(current, raw, mode)


class WlcBackupStoreTests(unittest.TestCase):
    def test_explicit_snapshot_binds_verified_inventory_and_reuses_protected_key(self):
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        from awqm import dpapi
        from awqm.device_profiles import DeviceProfile, Profiles

        fingerprint = WlcBackupTests.fingerprint
        a = DeviceProfile("WLC-1", "192.0.2.10", "tester", fingerprint)
        b = DeviceProfile("WLC-2", "192.0.2.11", "tester", fingerprint)
        c = DeviceProfile("WLC-3", "192.0.2.12", "tester")
        unknown = "SHA256:" + "B" * 42 + "A"
        prefix = b"fixture:"
        with tempfile.TemporaryDirectory() as folder, patch.object(dpapi, "protect", side_effect=lambda value: prefix+value) as protect, patch.object(dpapi, "unprotect", side_effect=lambda blob: blob[len(prefix):]):
            store = Profiles(folder)
            for profile in (a, b, c):
                store.save(profile, "synthetic-pass", False)
            with store._database() as db:
                db.executemany("INSERT INTO ssh_host_keys VALUES (?,22,?)",
                               [(a.host, fingerprint), (b.host, unknown)])
            store.set_wan_slow_link(a, True)
            verified = frozenset({(a.host,fingerprint), (b.host,unknown), (c.host,fingerprint)})
            self.assertIsNone(store.backup_wlc_links(verified, create_key=False))
            snapshot = store.backup_wlc_links(verified, create_key=True)
            self.assertEqual(len(snapshot["current"]), 1)
            ref, = snapshot["current"]
            self.assertEqual(snapshot["current"][ref], {"wanSlowLink": True})
            self.assertEqual(Profiles(folder).backup_wlc_links(verified, create_key=False), snapshot)
            self.assertEqual(protect.call_count, 1)
            self.assertTrue(protect.call_args.args[0].startswith(b"AWQM-WLC-BACKUP-v1\0"))
            self.assertNotIn(a.id, json.dumps(snapshot))
            self.assertNotIn(a.host, json.dumps(snapshot))
            self.assertNotIn(fingerprint, json.dumps(snapshot))
            self.assertNotIn("synthetic-pass", json.dumps(snapshot))
            store.set_wan_slow_link(a, False)
            changed=store.backup_wlc_links(verified, create_key=False)
            self.assertEqual(changed["current"], {ref: {"wanSlowLink": False}})
            self.assertNotEqual(changed["revision"], snapshot["revision"])
            with store._database() as db:
                db.execute("UPDATE wlc_backup_identity SET sealed=? WHERE id=1", (b"corrupted",))
            with self.assertRaisesRegex(ValueError, "WLC"):
                store.backup_wlc_links(verified, create_key=True)
            self.assertEqual(protect.call_count, 1)
            self.assertTrue((Path(folder)/"devices.sqlite3").is_file())

    def test_restore_is_atomic_and_never_writes_unavailable_or_stale_records(self):
        import tempfile
        from unittest.mock import patch
        from awqm import dpapi
        from awqm.device_profiles import DeviceProfile, Profiles

        fp = WlcBackupTests.fingerprint
        a = DeviceProfile("WLC-1", "192.0.2.10", "tester", fp)
        b = DeviceProfile("WLC-2", "192.0.2.11", "tester", fp)
        allowed = frozenset({(a.host,fp), (b.host,fp)})
        with tempfile.TemporaryDirectory() as folder, patch.object(dpapi, "protect", side_effect=lambda value: b"stub"+value), patch.object(dpapi, "unprotect", side_effect=lambda blob: blob[4:]):
            store = Profiles(folder)
            for profile in (a,b):
                store.save(profile,"synthetic-pass",False)
                with store._database() as db:
                    db.execute("INSERT OR IGNORE INTO ssh_host_keys VALUES (?,22,?)", (profile.host,fp))
            store.set_memory_enabled(a,False)
            store.set_collection_paused(b,True)
            exported = store.export_wlc_links(allowed)
            self.assertEqual(len(backup.decode_wlc_backup(exported)), 2)
            self.assertNotIn(a.host.encode(), exported)
            self.assertNotIn(a.id.encode(), exported)
            self.assertNotIn(fp.encode(), exported)
            ref_a, = store.backup_wlc_links(frozenset({(a.host,fp)}))["current"]
            ref_b, = set(backup.decode_wlc_backup(exported)) - {ref_a}
            desired = backup.encode_wlc_backup(
                {ref_a:{"wanSlowLink": True}, ref_b:{"wanSlowLink": True},
                 "wlc-"+"a"*64:{"wanSlowLink": True}})
            preview = store.preview_wlc_links(allowed, desired, "replace")
            self.assertEqual({k: v for k, v in preview.items() if k not in ("revision","details")},
                             {"enabled": 2, "disabled": 0, "unavailable": 1})
            self.assertEqual({row["label"] for row in preview["details"]},{"WLC-1","WLC-2"})
            self.assertNotIn(ref_a, json.dumps(preview))
            self.assertFalse(store.wan_slow_link(a))
            self.assertFalse(store.wan_slow_link(b))
            for changed_scope, changed_file, changed_mode in (
                    (frozenset({(a.host,fp)}), desired, "replace"),
                    (allowed, backup.encode_wlc_backup({ref_b: {"wanSlowLink": True}}), "replace"),
                    (allowed, desired+b" ", "replace"),
                    (allowed, desired, "merge")):
                with self.assertRaisesRegex(ValueError, "다시 확인"):
                    store.restore_wlc_links(changed_scope, changed_file, changed_mode, preview["revision"])
            self.assertFalse(store.wan_slow_link(a))
            self.assertFalse(store.wan_slow_link(b))
            store.set_wan_slow_link(a,True)
            with self.assertRaisesRegex(ValueError, "다시 확인"):
                store.restore_wlc_links(allowed, desired, "replace", preview["revision"])
            self.assertFalse(store.wan_slow_link(b))
            fresh = store.preview_wlc_links(allowed, desired, "replace")
            self.assertEqual(store.restore_wlc_links(allowed, desired, "replace", fresh["revision"]), 1)
            self.assertTrue(store.wan_slow_link(a) and store.wan_slow_link(b))
            with self.assertRaisesRegex(ValueError, "다시 확인"):
                store.restore_wlc_links(allowed, desired, "replace", fresh["revision"])
            clear_a = backup.encode_wlc_backup({ref_a: {"wanSlowLink": False}})
            merge = store.preview_wlc_links(allowed, clear_a, "merge")
            self.assertEqual(store.restore_wlc_links(allowed, clear_a, "merge", merge["revision"]), 0)
            replace = store.preview_wlc_links(allowed, clear_a, "replace")
            self.assertEqual(replace["disabled"], 1)
            self.assertEqual(store.restore_wlc_links(allowed, clear_a, "replace", replace["revision"]), 1)
            self.assertFalse(store.wan_slow_link(a))
            self.assertTrue(store.wan_slow_link(b))
            self.assertFalse(store.memory_enabled(a))
            self.assertIn(b.host,store.paused_hosts())
            self.assertEqual(store.password(a),"synthetic-pass")


class WlcGroupBackupTests(unittest.TestCase):
    def test_backup_keeps_groups_whole_and_does_not_overwrite_unrelated_memberships(self):
        from awqm import portable_wlc_groups as groups
        a,b,c,d=("wlc-"+ch*64 for ch in "abcd")
        slots={"WLC-1":a,"WLC-2":b,"WLC-3":c,"WLC-4":d}
        current=[{"id":"old1","type":"ha","name":"기존 동관","members":[
            {"controller":"WLC-1","role":"Active"},{"controller":"WLC-2","role":"Standby"}]}]
        raw,skipped=groups.export_groups(current,slots)
        self.assertEqual(skipped,0)
        self.assertNotIn(b"WLC-1",raw)
        self.assertNotIn(b"old1",raw)
        self.assertEqual(groups.export_groups(current,{"WLC-1":a})[1],1)
        backed=groups.decode_groups(raw)
        backed[0]["name"]="새 동관"
        incoming=groups.encode_groups(backed+[
            {"type":"cluster","name":"서관","members":[{"ref":c,"role":""},{"ref":d,"role":""}]}])
        mapping={ref:slot for slot,ref in slots.items()}
        merge=groups.preview_groups(current,mapping,incoming,"merge")
        replace=groups.preview_groups(current,mapping,incoming,"replace")
        self.assertEqual((merge["changed"],replace["changed"]),(1,2))
        self.assertEqual((merge["groups"][0]["name"],replace["groups"][0]["name"]),("기존 동관","새 동관"))
        self.assertEqual(replace["groups"][0]["id"],"old1")
        overlap=groups.encode_groups([{"type":"cluster","name":"조합","members":[{"ref":b,"role":""},{"ref":c,"role":""}]}])
        self.assertEqual(groups.preview_groups(current,mapping,overlap,"replace"),
                         {"groups":current,"changed":0,"unavailable":1})
        one_unknown=groups.preview_groups([], {a:"WLC-1"},raw,"replace")
        self.assertEqual(one_unknown,{"groups":[],"changed":0,"unavailable":1})
        for name in ("pass word test","192.0.2.10","/private/path"):
            with self.assertRaises(ValueError):
                groups.encode_groups([{**backed[0],"name":name}])
        with self.assertRaises(ValueError):
            groups.encode_groups(backed+backed)

    def test_group_restore_rechecks_roster_and_preserves_other_profile_settings(self):
        import tempfile
        from unittest.mock import patch
        from awqm import dpapi
        from awqm.device_profiles import DeviceProfile,Profiles
        from awqm.portable_wlc_groups import decode_groups,encode_groups

        fp=WlcBackupTests.fingerprint
        with tempfile.TemporaryDirectory() as folder, patch.object(dpapi,"protect",side_effect=lambda b:b"fixture:"+b), patch.object(dpapi,"unprotect",side_effect=lambda b:b[8:]):
            store=Profiles(folder)
            a,b=(DeviceProfile("WLC-"+str(i),"192.0.2."+str(i),"tester",fp) for i in (1,2))
            for profile in (a,b):
                store.save(profile,"synthetic-pass",False)
                with store._database() as db:
                    db.execute("INSERT OR IGNORE INTO ssh_host_keys VALUES (?,22,?)",(profile.host,fp))
            verified=frozenset({(a.host,fp),(b.host,fp)})
            old={"id":"local-east","name":"동관","type":"cluster","members":[
                 {"controller":a.id,"role":""},{"controller":b.id,"role":""}]}
            store.set_display_groups([old],store.display_groups()["revision"])
            store.set_wan_slow_link(a,True)
            exported=store.export_wlc_groups(verified)
            self.assertEqual(exported["omitted"],0)
            raw=exported["raw"]
            self.assertNotIn(b"WLC-1",raw)
            self.assertNotIn(b"local-east",raw)
            templ=decode_groups(raw)
            templ[0]["name"]="새 동관"
            plan=store.preview_wlc_groups(verified,encode_groups(templ),"replace")
            self.assertEqual((plan["changed"],plan["unavailable"]),(1,0))
            self.assertEqual(plan["details"],[{"before":"동관","after":"새 동관","kind":"cluster","roles_changed":False}])
            with self.assertRaisesRegex(ValueError,"다시 확인"):
                store.restore_wlc_groups(frozenset({(a.host,fp)}),encode_groups(templ),"replace",plan["revision"])
            self.assertEqual(store.display_groups()["groups"],[old])
            self.assertEqual(store.restore_wlc_groups(verified,encode_groups(templ),"replace",plan["revision"]),1)
            self.assertEqual(store.display_groups()["groups"],[{**old,"name":"새 동관"}])
            self.assertTrue(store.wan_slow_link(a))
            self.assertEqual(store.password(a),"synthetic-pass")
            with self.assertRaisesRegex(ValueError,"다시 확인"):
                store.restore_wlc_groups(verified,encode_groups(templ),"replace",plan["revision"])


class WlcSiteBackupTests(unittest.TestCase):
    def test_site_names_are_separate_preserve_unlisted_and_recheck_same_file(self):
        import tempfile
        from unittest.mock import patch
        from awqm import dpapi, portable_wlc_groups as groups
        from awqm.device_profiles import DeviceProfile, Profiles

        fp = WlcBackupTests.fingerprint
        with tempfile.TemporaryDirectory() as folder, patch.object(dpapi, "protect", side_effect=lambda x: b"x"+x), patch.object(dpapi, "unprotect", side_effect=lambda x: x[1:]):
            store = Profiles(folder)
            a, b, c = (DeviceProfile(f"WLC-{i}", f"192.0.2.{i}", "tester", fp) for i in (1,2,3))
            for row in (a,b,c):
                store.save(row,"fixture",False)
                with store._database() as db:
                    db.execute("INSERT INTO ssh_host_keys VALUES (?,22,?)", (row.host, fp))
            proof = frozenset({(a.host,fp), (b.host,fp)})
            store.set_wlc_sites({a.id:"동관",b.id:"서관",c.id:"관제실"},store.wlc_sites()["revision"])
            exported = store.export_wlc_sites(proof)
            self.assertEqual(exported["omitted"], 1)
            doc = groups.decode_sites(exported["raw"])
            self.assertEqual(set(doc.values()), {"동관","서관"})
            for value in (a.id,a.host,c.host,fp):
                self.assertNotIn(value, exported["raw"].decode())
            self.assertNotIn("관제실", exported["raw"].decode())
            with self.assertRaises(ValueError):
                groups.encode_sites({next(iter(doc)): "token test"})
            with self.assertRaises(ValueError):
                groups.decode_sites(b'{"version":1,"siteNames":{},"siteNames":{}}')
            c_before = store.wlc_sites()["group_names"][c.id]
            store.set_wlc_sites({a.id:"변경 전",c.id:c_before},store.wlc_sites()["revision"])
            merge = store.preview_wlc_sites(proof,exported["raw"],"merge")
            self.assertEqual(merge["changes"], [{"before":None,"after":"서관"}])
            self.assertEqual(store.restore_wlc_sites(proof,exported["raw"],"merge",merge["revision"]),1)
            replace = store.preview_wlc_sites(proof,exported["raw"],"replace")
            self.assertEqual(replace["changes"], [{"before":"변경 전","after":"동관"}])
            with self.assertRaisesRegex(ValueError, "다시 확인"):
                store.restore_wlc_sites(proof,exported["raw"]+b" ","replace",replace["revision"])
            with self.assertRaisesRegex(ValueError, "다시 확인"):
                store.restore_wlc_sites(frozenset({(b.host,fp)}),exported["raw"],"replace",replace["revision"])
            self.assertEqual(store.wlc_sites()["group_names"][a.id],"변경 전")
            self.assertEqual(store.restore_wlc_sites(proof,exported["raw"],"replace",replace["revision"]),1)
            self.assertEqual(store.wlc_sites()["group_names"],{a.id:"동관",b.id:"서관",c.id:c_before})
            self.assertEqual(store.display_groups()["groups"],[])
            self.assertFalse(store.wan_slow_link(a))
