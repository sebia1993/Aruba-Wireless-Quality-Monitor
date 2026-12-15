import tempfile
import unittest
from dataclasses import replace

from awqm.aos8 import ControllerSnapshot, active_details, inventory, merge_radios, radio_summary
from awqm.diagnostic_view import DiagnosticView
from awqm.engine import Engine
from awqm.operations_overview import summarize
from awqm.quality_ledger import QualityLedger
from awqm.service_ap_scope import is_monitor_radio, is_wips_model
from awqm.storage import Store
from awqm.worker import ControllerWorker
from test_aos8 import sample
from tools.fixtures.fixture_session import FixtureSession


def snapshot(controller, at, *, suffix="10", model="535", name="SYNTHETIC", bands=("AP", "AP"), roles=("A",), status="Up 1d"):
    inv_text, active_text, radio_text, assoc_text = sample()
    inv = [dict(row, name=name, mac=f"02:00:00:00:00:{suffix}", ip=f"192.0.2.{int(suffix)}", model=model,
                status=status) for row in inventory(inv_text)]
    active = [dict(row, name=name, ip=inv[0]["ip"], roles=roles) for row in active_details(active_text)]
    radios = []
    for row, mode in zip(radio_summary(radio_text), bands):
        if mode is None:
            continue
        radios.append(dict(row, name=name, ip=inv[0]["ip"], mode=mode, service=mode == "AP",
                            utilization=100 if model == "AP-505" or mode != "AP" else row["utilization"]))
    return ControllerSnapshot(controller, at, inv, active, radios, inventory_at=at, anchor_at=at)


class ServiceApScopeTests(unittest.TestCase):
    def test_exact_model_mode_and_peer_corroborated_identity(self):
        for model in ("505", "AP-505", " ap-505 ", "aP-505"):
            self.assertTrue(is_wips_model(model))
            s = snapshot("w1", 1000, model=model)
            self.assertEqual(merge_radios([s]), ([], []))
            self.assertEqual((len(s.inventory), len(s.radios)), (1, 2))
        for model in ("AP-5050", "x505", "505H", "AP505", None, "535"):
            self.assertFalse(is_wips_model(model))
            s = snapshot("w1", 1000, model=model, name="WIPS-505-lab")
            self.assertEqual(len(merge_radios([s])[0]), 2)
        for mode in ("AM", "AM:44", "Monitor", "monitor^"):
            self.assertTrue(is_monitor_radio({"mode": mode}))
        for mode in ("Down", "Off", None, "AMAZING"):
            self.assertFalse(is_monitor_radio({"mode": mode}))
        owner = snapshot("w1", 1000)
        peer = snapshot("w2", 1000, model="AP-505", roles=("S",))
        self.assertEqual(merge_radios([owner], identity_only=[peer]), ([], []))
        # The model printed in a raw Radio row is not inventory evidence.
        raw_override = replace(owner, radios=[dict(row, model="AP-505") for row in owner.radios])
        self.assertEqual(len(merge_radios([raw_override])[0]), 2)

    def test_mixed_service_precedes_standby_down_and_monitor_only(self):
        mixed = snapshot("w1", 1000, bands=("AP", "AM:6"))
        standby = snapshot("w2", 1000, status="Down", bands=(None, None), roles=("S",))
        all_am = snapshot("w3", 1000, model="535", suffix="11", bands=("Monitor", "AM"), name="MONITOR-ONLY")
        radios, unresolved = merge_radios([mixed, standby, all_am])
        self.assertEqual(unresolved, [])
        self.assertEqual([(r.ap_name, r.band) for r in radios], [("SYNTHETIC", "5GHz")])
        self.assertEqual(standby.inventory[0]["status"], "Down")
        self.assertEqual([r["mode"] for r in all_am.radios], ["Monitor", "AM"])
        self.assertEqual([r["mode"] for r in mixed.radios], ["AP", "AM:6"])

    def test_unknown_radios_do_not_assert_service_or_monitor_mode(self):
        from awqm.service_ap_scope import is_service_radio

        unknown = snapshot("w1", 1000, model="535", bands=("Unknown", "Off"))
        for row in unknown.radios:
            self.assertFalse(is_service_radio(row))
            self.assertFalse(is_monitor_radio(row))
        self.assertEqual(merge_radios([unknown])[0], [])
        self.assertEqual(len(unknown.inventory), 1)
        self.assertEqual(len(unknown.radios), 2)

    def test_engine_persists_and_evaluates_service_only_and_keeps_prior_data(self):
        now = 1000
        clock = lambda: now
        workers = [ControllerWorker(f"w{i}", lambda: FixtureSession(1), clock, clock) for i in range(1, 5)]
        for worker in workers:
            for _ in worker.schedule.polls:
                self.assertEqual(worker.tick().status, "success")
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(tmp, mode="diagnostic")
            ledger = QualityLedger(store)
            engine = Engine(workers, store, clock=clock, wall=clock, quality_ledger=ledger)
            try:
                for worker in workers:
                    engine.next_tick[worker.controller] = 2000
                mixed = snapshot("w1", now, bands=("AP", "AM"))
                wips = snapshot("w2", now, suffix="11", model="AP-505", name="WIPS")
                second = snapshot("w4", now, suffix="12", name="OTHER")
                duplicate = snapshot("w3", now, roles=("S",), status="Down", bands=(None, None))
                engine.snapshots = {s.controller: replace(s, field_tag="fixture", field_connection="ssh-fixture",
                                                        field_until=1500)
                                    for s in (mixed, wips, duplicate, second)}
                legacy = merge_radios([replace(wips, inventory=[dict(wips.inventory[0], model=None)],
                                               observed_at=now - 10)], site=engine.site)[0][0]
                store.save(legacy)
                result = engine.pulse()
                self.assertEqual(result["mapped_radios"], 3)
                self.assertEqual(result["unresolved_radios"], 0)
                self.assertEqual(len(engine.published_radios), 3)
                self.assertEqual(set(engine.field_quality), {rid for rid, _ in engine.published_radios})
                self.assertNotIn(legacy.radio_id, engine.field_quality)
                self.assertEqual(len(store.snapshot()["radios"]), 4)
                view = DiagnosticView(store, clock)
                view.publish(result, engine.published_radios)
                page = view.page()
                self.assertEqual({r["ap_name"] for r in page["rows"]}, {"SYNTHETIC", "OTHER"})
                with self.assertRaisesRegex(ValueError, "unknown Radio"):
                    view.history(view.token(legacy.radio_id), 900, 1100)
                current = next(r for r in page["rows"] if r["ap_name"] == "SYNTHETIC")
                self.assertEqual(view.history(current["id"], 900, 1100)["count"], 1)

                configs = [{"id": slot, "display_group": {
                    "id": "first" if i < 2 else "second", "type": "cluster", "name": "Group 1" if i < 2 else "Group 2",
                    "role": ""
                }} for i, slot in enumerate(("w1", "w2", "w3", "w4"))]
                overview = summarize(view, {"cluster_group": "first"}, source="desktop",
                                     controller_status=configs)["service_ap_monitoring"]
                self.assertEqual((overview["service_aps"], overview["service_radios"]), (1, 1))
                self.assertEqual([r["ap_name"] for r in overview["top_channel_utilization"]], ["SYNTHETIC"])
                self.assertEqual([r["ap_name"] for r in overview["top_channel_interference"]], ["SYNTHETIC"])
                with self.assertRaisesRegex(ValueError, "unknown configured cluster"):
                    summarize(view, {"cluster_group": "not-configured"}, source="desktop", controller_status=configs)
                with self.assertRaisesRegex(ValueError, "not in selected"):
                    summarize(view, {"cluster_group": "first", "controller": "w4"}, source="desktop",
                              controller_status=configs)
                for now in (1060, 1120):
                    engine.snapshots = {name: replace(s, observed_at=now, anchor_at=now, inventory_at=now)
                                        for name, s in engine.snapshots.items()}
                    engine.pulse()
                service_quality = engine.field_quality[view.index[current["id"]]]
                self.assertEqual(service_quality["status"], "PERSISTENT")
                self.assertIsNotNone(service_quality["incident_id"])
                with store._db(store.root / "core.db") as conn:
                    self.assertFalse(conn.execute("SELECT 1 FROM rf_incidents WHERE ap_name = 'WIPS'").fetchall())
            finally:
                engine.close()
                store.close()
