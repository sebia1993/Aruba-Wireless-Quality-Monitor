"""Stage 4 verification tests: UI-010, UI-011, UI-012 + FIX-02, UI-021, UI-022."""
from __future__ import annotations

from contextlib import closing
import json
from pathlib import Path
import re
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from awqm.control_ledger import ControlLedger, ControlRestoreBlocked
from awqm.device_monitor import DeviceMonitor
from awqm.device_profiles import Profiles
from awqm.device_web import CollectionBusy, DeviceWeb
from awqm.maintenance import restore_live_protected, verified_backup
from awqm.model import Radio
from awqm.operations_shell import operations_shell
from awqm.portable_settings_backup import (
    V15_POLICY_BUNDLE_KIND,
    decode_device_policy_bundle,
    detect_backup_format,
    encode_backup,
    encode_device_policy_bundle,
    migrate_user_settings_backup,
)
from awqm.storage import Store, day_start
from awqm.v15_api import V15Services
from test_device_monitor import until
from tools.fixtures.fixture_session import FixtureSession
from tools.windows_runtime import WEB_ASSETS


def _radio(rid: str, wlc: str, ts: int) -> Radio:
    return Radio(rid, f"AP-{rid}", "BLDG-1", wlc, "5GHz", 44, ts, 35, 5, -92, source="aos8-cli-unvalidated")


class Stage4Tests(unittest.TestCase):
    def test_t010_t011_consolidated_settings_tabs_and_static_invariants(self):
        for desktop in (True, False):
            html = operations_shell(desktop=desktop, role="admin", csrf="csrf-token").decode("utf-8")
            tabs = re.findall(r'data-settings-tab="([^"]+)"', html)
            self.assertEqual(tabs, ["devices", "collection", "quality", "data", "display"])
            self.assertIn('data-settings-tab="display"', html)
            self.assertNotIn('data-settings-tab="hang"', html)
            self.assertNotIn('id="settings-advanced"', html)
            self.assertIn('<details id="operator-display-settings"', html)
            self.assertIn('<summary>글자, 색상 및 표 설정</summary>', html)
            for removed in ("operator-display-settings-btn", "operator-palette-open", "operator-display-freeze", "operator-apply-update", "refresh"):
                self.assertNotIn(f'id="{removed}"', html)
            self.assertIn('id="operator-collection-control"', html)

        static_dir = Path(__file__).resolve().parent.parent / "awqm" / "static"
        disk_assets = sorted(p.name for p in static_dir.iterdir() if p.is_file())
        self.assertEqual(sorted(WEB_ASSETS), disk_assets)
        forbidden = "inner" + "HTML"
        for js in static_dir.glob("*.js"):
            text = js.read_text(encoding="utf-8")
            self.assertNotIn(forbidden, text, f"forbidden DOM sink in {js.name}")
            self.assertNotRegex(text, r"https?://(cdn|unpkg|jsdelivr|cdnjs)\.", f"CDN in {js.name}")

    def test_t012_policy_bundle_migration_secrets_and_staged_rollback(self):
        # Legacy user settings migration strips removed overviewLayout while keeping density='roomy'
        legacy_raw = encode_backup({
            "display": {"theme": "dark", "density": "roomy"},
            "overviewLayout": {"order": ["rf", "history", "radio", "client"], "hidden": ["rf"]},
        })
        det = detect_backup_format(legacy_raw)
        self.assertEqual(det["category"], "user_settings")
        self.assertIn("overviewLayout", det["excluded_removed"])
        migrated = migrate_user_settings_backup(legacy_raw)
        self.assertNotIn("overviewLayout", migrated["settings"])
        self.assertEqual(migrated["settings"]["display"]["density"], "roomy")
        self.assertEqual(len(migrated["excluded"]), 1)

        # Secret rejection in device/policy bundle
        with self.assertRaises(ValueError):
            encode_device_policy_bundle(wlc_metadata={"WLC-1": {"password": "secret"}})
        bad_raw = json.dumps({
            "kind": V15_POLICY_BUNDLE_KIND,
            "version": 1,
            "sections": {"wlc_metadata": {"known_hosts": "ssh-rsa AAA"}},
        }).encode()
        with self.assertRaises(ValueError):
            decode_device_policy_bundle(bad_raw)

        # Round-trip preview & staged multi-store rollback on partial failure
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            svc = V15Services(root, data_dir=root / "data", owner="desktop")
            try:
                svc.update_collection_policy({
                    "business_start_hour": 8,
                    "business_end_hour": 17,
                    "business_interval": 60,
                    "offhours_interval": 120,
                    "holidays": ["2026-01-01"],
                })
                svc.area_store.set_assignment(
                    physical_ap_id="default:aa:bb:cc:dd:ee:01",
                    site="default",
                    building="본관",
                    floor="3F",
                    zone="동관",
                    source="manual",
                    actor="operator",
                    ap_name="AP-01",
                )
                ctype, fname, bundle_bytes = svc.export_policy_bundle(wlc_metadata={"WLC-1": {"site": "본관"}})
                self.assertEqual(ctype, "application/json; charset=utf-8")
                self.assertEqual(fname, "AWQM-device-policy-backup.json")
                self.assertEqual(detect_backup_format(bundle_bytes)["category"], "device_policy")

                # Modify current state and preview diff
                svc.update_collection_policy({
                    "business_start_hour": 9,
                    "business_end_hour": 18,
                    "business_interval": 120,
                    "offhours_interval": 180,
                    "holidays": [],
                })
                svc.update_rf_policy({"util_watch": 55})
                prev = svc.preview_policy_bundle(bundle_bytes, mode="merge", selected_sections=["collection_policy", "rf_policy"])
                self.assertEqual(prev["counts"]["conflict"], 2)
                self.assertEqual(prev["counts"]["excluded"], 2)

                # Trigger partial failure mid-apply -> collection_policy MUST roll back to 9..18!
                def boom(step):
                    if step == "rf_policy":
                        raise RuntimeError("simulated disk error")

                with self.assertRaises(RuntimeError):
                    svc.apply_policy_bundle(
                        bundle_bytes,
                        mode="replace",
                        selected_sections=["collection_policy", "rf_policy"],
                        fail_hook=boom,
                    )
                rolled_back = svc.collection_policy()
                self.assertEqual(rolled_back.business_start_hour, 9)
                self.assertEqual(rolled_back.business_interval, 120)
                self.assertEqual(svc.rf_policy().util_watch, 55)

                # Clean apply succeeds
                res = svc.apply_policy_bundle(
                    bundle_bytes,
                    mode="replace",
                    selected_sections=["collection_policy"],
                )
                self.assertTrue(res["ok"])
                self.assertEqual(svc.collection_policy().business_start_hour, 8)
                self.assertEqual(svc.collection_policy().holidays, ("2026-01-01",))
            finally:
                svc.close_observation_stores()

    def test_t012_fix02_restore_live_protected_blocks_during_reboot_and_preserves_control_ledger(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            data_dir = root / "data"
            backup_dir = root / "backup"
            t0 = day_start("20261214") + 3600
            store = Store(data_dir, mode="diagnostic")
            store.save(_radio("r-before", "WLC-1", t0))
            verified_backup(store, backup_dir)

            # Mutate live store after backup
            store.save(_radio("r-after", "WLC-2", t0 + 60))

            ledger = ControlLedger(root)
            ledger.record_action(
                request_id="req-rb-1",
                intent_id="intent-1",
                idempotency_key="idem-rb-1",
                ap_mac="aa:bb:cc:dd:ee:01",
                ap_name="AP-01",
                owner_wlc_id="WLC-1",
                owner_wlc_ip="192.0.2.1",
                command_scope="apboot wired-mac aa:bb:cc:dd:ee:01",
                actor="admin",
                state="SENT_OBSERVING",
                acquire_lock=True,
            )
            # Active reboot observation MUST block online restore
            with self.assertRaises(ControlRestoreBlocked):
                restore_live_protected(backup_dir, root, data_dir=data_dir, control_ledger=ledger)

            # Resolve reboot action -> restore allowed and MUST preserve control/ ledger
            ledger.transition_action(
                "req-rb-1",
                "OBSERVED_REBOOT_COMPLETE",
                actor="admin",
                reason="verified_recovery",
                release_lock=True,
            )
            events = []
            reopened = []

            def close_stores():
                store.close()
                events.append("closed")

            def reopen_stores():
                reopened.append(Store(data_dir, mode="diagnostic"))
                events.append("reopened")

            result = restore_live_protected(
                backup_dir,
                root,
                data_dir=data_dir,
                stop_collection=lambda: events.append("stopped"),
                close_stores=close_stores,
                reopen_stores=reopen_stores,
                resume_collection=lambda: events.append("resumed"),
                control_ledger=ledger,
                audit_hook=lambda ev, target: events.append((ev, target)),
            )
            self.assertTrue(result["ok"])
            self.assertTrue(result["control_continuity"]["ok"])
            self.assertEqual(events[:3], ["stopped", "closed", "reopened"])
            self.assertEqual(events[-1], "resumed")
            # Restored observation DB has r-before from backup, NOT r-after
            radio_ids = {r["radio_id"] for r in reopened[0].snapshot()["radios"]}
            self.assertEqual(radio_ids, {"r-before"})
            reopened[0].close()

            # Control ledger entry MUST still exist with continuity intact!
            self.assertIsNotNone(ledger.get_action("req-rb-1"))
            self.assertEqual(ledger.get_action("req-rb-1")["state"], "OBSERVED_REBOOT_COMPLETE")
            self.assertTrue(ledger.verify_continuity()["ok"])

            # Post-swap reopen failure rolls back data_dir cleanly
            def bad_reopen():
                raise OSError("simulated reopen failure")

            with self.assertRaises(OSError):
                restore_live_protected(
                    backup_dir,
                    root,
                    data_dir=data_dir,
                    reopen_stores=bad_reopen,
                    control_ledger=ledger,
                )
            with Store(data_dir, mode="diagnostic") as check_store:
                radio_ids = {r["radio_id"] for r in check_store.snapshot()["radios"]}
                self.assertEqual(radio_ids, {"r-before"})
            self.assertTrue(ledger.verify_continuity()["ok"])

    def test_t021_self_diagnostics_snapshot(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            svc = V15Services(root, data_dir=root / "data", owner="desktop")
            try:
                snap = svc.self_diag.snapshot()
                self.assertEqual(snap["owner"], "desktop")
                self.assertIn("process", snap)
                self.assertIn("storage", snap)
                self.assertIn("forecast", snap["storage"])
                self.assertEqual(snap["storage_failures"]["count_24h"], 0)
            finally:
                svc.close_observation_stores()

    def test_t022_header_control_start_password_stop_all_and_reboot_guard(self):
        with TemporaryDirectory() as tmp:
            base = Path(tmp)
            profiles = Profiles(base)

            def factory(profile, *args, **kwargs):
                return FixtureSession(int(profile.id[-1]))

            mon = DeviceMonitor(factory)
            web = DeviceWeb(profiles, mon)
            try:
                # 1. No devices -> state == no_devices
                snap0 = web.dispatch({"action": "read", "id": None, "table": "장비", "page": 0})
                self.assertEqual(snap0["header_control"]["state"], "no_devices")
                self.assertEqual(snap0["header_control"]["device_count"], 0)

                # 2. Configure shared username & hosts WITHOUT keeping password in memory (simulate restart)
                profiles.configure_shared("fixture", "initial-pw", False, ["192.0.2.1", "192.0.2.2"])
                profiles.forget_session()
                snap1 = web.dispatch({"action": "read", "id": "WLC-1", "table": "장비", "page": 0})
                self.assertEqual(snap1["header_control"]["state"], "stopped")
                self.assertFalse(snap1["header_control"]["has_password"])
                self.assertEqual(snap1["header_control"]["username"], "fixture")

                # 3. Start via top-header inline session password popover (must NOT leak password to audit)
                sentinel_pw = "fixture-secret-pw-9988"
                web.dispatch({
                    "action": "start_with_session_password",
                    "password": sentinel_pw,
                    "remember": False,
                })
                until(lambda: not web.dispatch({"action": "read", "id": "WLC-1", "table": "장비", "page": 0})["testing"]
                      and all(mon.state(i)["running"] for i in ("WLC-1", "WLC-2")))

                snap2 = web.dispatch({"action": "read", "id": "WLC-1", "table": "장비", "page": 0})
                self.assertEqual(snap2["header_control"]["state"], "running")
                self.assertEqual(snap2["header_control"]["running_count"], 2)

                # Verify audit recorded desktop_collection_started and NEVER contains password
                with closing(sqlite3.connect(web.operations._audit.path)) as ac:
                    audit_rows = ac.execute("SELECT event, target FROM audit").fetchall()
                self.assertIn(("desktop_collection_started", "session_password"), audit_rows)
                self.assertNotIn(sentinel_pw, json.dumps(audit_rows))

                # 4. Active reboot observation blocks stop_all AND owner pause_wlc without confirmation
                ledger = web.operations.v15.control_ledger
                ledger.record_action(
                    request_id="req-t022",
                    intent_id="int-t022",
                    idempotency_key="idem-t022",
                    ap_mac="aa:bb:cc:dd:ee:11",
                    ap_name="AP-11",
                    owner_wlc_id="WLC-1",
                    owner_wlc_ip="192.0.2.1",
                    command_scope="apboot wired-mac aa:bb:cc:dd:ee:11",
                    actor="operator",
                    state="SENT_OBSERVING",
                    acquire_lock=True,
                )
                snap_rb = web.dispatch({"action": "read", "id": "WLC-1", "table": "장비", "page": 0})
                self.assertTrue(snap_rb["header_control"]["reboot_observation_active"])

                blocked_stop = web.dispatch({"action": "stop_all"})
                self.assertFalse(blocked_stop["ok"])
                self.assertTrue(blocked_stop["requires_reboot_confirmation"])

                blocked_pause = web.dispatch({"action": "pause_wlc", "id": "WLC-1"})
                self.assertFalse(blocked_pause["ok"])
                self.assertTrue(blocked_pause["requires_reboot_confirmation"])

                # Confirming reboot warning lets stop_all proceed atomically
                stopped = web.dispatch({"action": "stop_all", "confirm_reboot_observation": True})
                self.assertTrue(stopped["ok"])
                until(lambda: all(not mon.state(i)["running"] for i in ("WLC-1", "WLC-2")))
                snap3 = web.dispatch({"action": "read", "id": "WLC-1", "table": "장비", "page": 0})
                self.assertEqual(snap3["header_control"]["state"], "stopped")
                with closing(sqlite3.connect(web.operations._audit.path)) as ac:
                    events_only = [r[0] for r in ac.execute("SELECT event FROM audit")]
                self.assertIn("desktop_collection_stopped", events_only)

                # Resolve reboot and test header_start + tray pause/resume sync
                ledger.transition_action(
                    "req-t022",
                    "OBSERVED_REBOOT_COMPLETE",
                    actor="operator",
                    reason="verified_recovery",
                    release_lock=True,
                )
                web.dispatch({"action": "header_start"})
                until(lambda: all(mon.state(i)["running"] for i in ("WLC-1", "WLC-2")))
                web.toggle_collection_pause()  # simulate tray pause
                until(lambda: all(not mon.state(i)["running"] for i in ("WLC-1", "WLC-2")))
                snap_paused = web.dispatch({"action": "read", "id": "WLC-1", "table": "장비", "page": 0})
                self.assertTrue(snap_paused["header_control"]["tray_paused"])
                self.assertEqual(snap_paused["header_control"]["state"], "stopped")

                resumed = web.dispatch({"action": "header_start"})
                self.assertTrue(resumed["ok"])
                self.assertTrue(resumed.get("resumed"))
                until(lambda: all(mon.state(i)["running"] for i in ("WLC-1", "WLC-2")))

                # 5. Service handoff disables header_start cleanly
                web.handoff_pending = True
                snap_ho = web.dispatch({"action": "read", "id": "WLC-1", "table": "장비", "page": 0})
                self.assertEqual(snap_ho["header_control"]["state"], "handoff")
                with self.assertRaises(CollectionBusy):
                    web.dispatch({"action": "header_start"})
            finally:
                web.close()


if __name__ == "__main__":
    unittest.main()
