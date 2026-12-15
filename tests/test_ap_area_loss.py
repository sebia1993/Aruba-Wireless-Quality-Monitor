import unittest

from awqm.ap_area_loss import APAreaLoss


class APAreaLossTests(unittest.TestCase):
    owner = "192.0.2.1"
    context = ("fixture-slot", 1)

    def rows(self, after=False):
        return [
            dict(mac=f"02:11:22:33:44:{i:02x}", name=f"HQ-{'2F' if i < 4 else '3F'}-{i}",
                 ip=f"192.0.2.{10+i}", switch_ip=self.owner, model="AP-535",
                 status="Down" if after and i < 4 else "Up 1d")
            for i in range(1, 5)
        ]

    def step(self, tracker, rows, stamp, *, context=None, diagnostic=None, service=None, pre_loss=None):
        counted = {
            "parser_contract": "aos8_database_long_v2", "primary_footer_count": 1,
            "declared_row_count": len(rows),
            "structure": {"stage2": {"batch_complete": True,
                                     "parsed_record_count": len(rows), "dropped_row_count": 0}},
        }
        tracker.observe(
            rows, diagnostic if diagnostic is not None else counted,
            stamp, context or self.context, self.owner,
            frozenset(r["mac"] for r in self.rows()) if service is None else service, pre_loss=pre_loss,
        )

    def test_three_explicit_transitions_with_an_unaffected_service_witness(self):
        tracker = APAreaLoss()
        self.step(tracker, self.rows(), 100)
        self.assertEqual(tracker.reports(101), ())
        self.step(tracker, self.rows(True), 400)
        self.assertEqual(tracker.reports(400), (("HQ-2F", 3, 400),))
        self.assertEqual(tracker.reports(1061), ())
        recovered = self.rows(True)
        recovered[0]["status"] = "Up"
        self.step(tracker, recovered, 450)
        self.assertEqual(tracker.reports(450), ())

    def test_24h_signal_counts_only_observed_edges_and_expires(self):
        tracker = APAreaLoss()
        mac = self.rows()[0]["mac"]
        for stamp, down in ((100, False), (400, True), (10900, True), (11200, False),
                            (22000, False), (22300, True)):
            self.step(tracker, self.rows(down), stamp)
            if stamp < 11200:
                self.assertIsNone(tracker.intermittent_reference(mac, stamp))
            elif stamp < 22300:
                self.assertEqual(tracker.intermittent_reference(mac, stamp), (2, 11200))
        lookup = getattr(tracker, "intermittent_reference", lambda *_: None)
        self.assertEqual(lookup(mac, 22300), (3, 22300))
        # Refresh with an identical event: no extra edge, inclusive 24h boundary.
        self.step(tracker, self.rows(True), 86800)
        self.assertEqual(lookup(mac, 86800), (3, 22300))
        self.step(tracker, self.rows(True), 86801)
        self.assertEqual(lookup(mac, 86801), (2, 22300))
        self.step(tracker, self.rows(True), 97601)
        self.assertIsNone(lookup(mac, 97601))

    def test_entire_day_counts_transitions_beyond_previous_64_event_cap(self):
        tracker = APAreaLoss()
        mac = self.rows()[0]["mac"]
        for n in range(71):
            stamp = 100 + n * 60
            self.step(tracker, self.rows(n % 2 == 1), stamp)
        self.assertEqual(tracker.intermittent_reference(mac, stamp), (70, stamp))
        self.assertEqual(tracker.recent_intermittent(stamp)[0][2], (70, stamp))
        self.step(tracker, self.rows(), 86400 + 161)
        self.assertEqual(tracker.intermittent_reference(mac, 86400 + 161), (69, stamp))

    def test_24h_signal_never_counts_gaps_or_crosses_identities(self):
        tracker = APAreaLoss()
        mac = self.rows()[0]["mac"]
        lookup = getattr(tracker, "intermittent_reference", lambda *_: None)
        for stamp, down in ((100, False), (400, True), (1200, False), (1700, True)):
            self.step(tracker, self.rows(down), stamp)
        self.assertEqual(lookup(mac, 1700), (2, 1700))  # The gap itself is not a transition.
        self.step(tracker, self.rows(), 1810)
        self.assertEqual(lookup(mac, 1810), (3, 1810))
        self.step(tracker, self.rows(True)[1:], 1910)
        self.assertIsNone(lookup(mac, 1910))
        for stamp, down in ((2010, True), (2110, False), (2210, True)):
            self.step(tracker, self.rows(down), stamp)
            self.assertEqual(lookup(mac, stamp), (2, 2210) if stamp == 2210 else None)
        self.step(tracker, self.rows(), 2310, context=("fixture-slot", 2))
        self.assertIsNone(lookup(mac, 2310))
        self.step(tracker, self.rows(True), 2410, context=("fixture-slot", 2))
        self.step(tracker, self.rows(), 2510, context=("fixture-slot", 2))
        self.assertEqual(lookup(mac, 2510), (2, 2510))

    def test_timeline_keeps_each_new_qualified_transition_but_not_repeated_poll(self):
        tracker=APAreaLoss()
        mac,name=self.rows()[0]["mac"],self.rows()[0]["name"]
        for stamp,down in ((100,False),(200,True),(300,False),(400,True),(500,False),(550,False)):
            frame=self.rows()
            frame[0]["status"]="Down" if down else "Up 1d"
            self.step(tracker,frame,stamp)
        self.assertEqual(tracker.recent_intermittent(550),((mac,name,(4,500)),))
        self.assertEqual(tracker.recent_warning_events(550),((mac,name,(2,500)),(mac,name,(2,400)),(mac,name,(2,300))))

    def test_timeline_drops_untrustworthy_sequence_on_gap_missing_or_owner_change(self):
        for change in ("gap","rename","absent","scope","same-time-conflict"):
            with self.subTest(change=change):
                tracker=APAreaLoss()
                for stamp,down in ((100,False),(200,True),(300,False),(400,True)):
                    self.step(tracker,self.rows(down),stamp)
                self.assertEqual(len(tracker.recent_warning_events(400)),6)
                new=self.rows()
                args,when={},500
                if change=="gap":
                    when=1100
                if change=="rename":
                    for row in new[:3]:
                        row["name"]+="A"
                if change=="absent":
                    new=new[3:]
                if change=="scope":
                    args["context"]=("fixture-slot",2)
                if change=="same-time-conflict":
                    when=400
                self.step(tracker,new,when,**args)
                self.assertEqual(tracker.recent_warning_events(when),())

    def test_down_event_uses_frozen_previous_counts_for_individual_and_group(self):
        from awqm.ap_loss_impact import APPreLossCounts
        tracker, history = APAreaLoss(), APPreLossCounts()
        old, down = self.rows(), self.rows(True)
        victims = [row["mac"] for row in down[:3]]
        self.step(tracker, old, 100)
        history.record(dict(zip(victims, (20, 0, 27))), 200, self.context)
        capture = history.freeze(399.5, self.context)
        self.step(tracker, down, 400, pre_loss=capture)
        expected = (47, 3, 3, 400, 199.5)
        self.assertEqual(tracker.group_impact("HQ-2F", 400), expected)
        self.assertEqual(tracker.ap_impact(victims[1], 400), (0, 1, 1, 400, 199.5))
        history.record(dict.fromkeys(victims, 100), 420, self.context)
        self.step(tracker, down, 450, pre_loss=history.freeze(449, self.context))
        self.assertEqual(tracker.group_impact("HQ-2F", 450), expected)
        down[1]["status"] = "Up"
        self.step(tracker, down, 470)
        self.assertIsNone(tracker.ap_impact(victims[1], 470))
        self.assertIsNone(tracker.group_impact("HQ-2F", 470))

    def test_no_area_name_does_not_prevent_individual_loss_but_rename_does(self):
        tracker = APAreaLoss()
        old, down = self.rows(), self.rows(True)
        old[0]["name"] = down[0]["name"] = "PlainAP"
        old[1]["name"], down[1]["name"] = "PlainB", "Renamed"
        self.step(tracker, old, 100)
        self.step(tracker, down, 400)
        self.assertEqual(tracker.ap_impact(down[0]["mac"], 400), (None, 0, 1, 400, None))
        self.assertIsNone(tracker.ap_impact(down[1]["mac"], 400))
        self.assertEqual(tracker.reports(400), ())
        self.assertIsNone(tracker.ap_impact(down[0]["mac"], 1061))

    def test_recent_individual_loss_does_not_expose_address_shaped_names(self):
        tracker = APAreaLoss()
        old, down = self.rows(), self.rows(True)
        for i, name in enumerate(("Lobby", "02:11:22:33:44:02", "192.0.2.20")):
            old[i]["name"] = down[i]["name"] = name
        self.step(tracker, old, 100)
        self.step(tracker, down, 400)
        self.assertEqual(tracker.recent_individual_impacts(400),
                         ((down[0]["mac"], "Lobby", (None, 0, 1, 400, None)),))
        self.assertEqual(tracker.recent_individual_impacts(1061), ())
        tracker.clear()
        self.assertEqual(tracker.recent_individual_impacts(400), ())

    def test_incomplete_unknown_different_generation_or_entire_scope_never_alert(self):
        for change in ("missing", "no-witness", "new-context", "partial", "foreign-owner",
                       "wips", "no-prior-service", "renamed", "expired"):
            with self.subTest(change=change):
                tracker = APAreaLoss()
                old, new = self.rows(), self.rows(True)
                service = frozenset(r["mac"] for r in old[1:]) if change == "no-prior-service" else None
                self.step(tracker, old, 100, service=service)
                args, stamp = {}, 400
                if change == "missing": new.pop(0)
                if change == "no-witness": new[-1]["status"] = "Down"
                if change == "new-context": args["context"] = ("fixture-slot", 2)
                if change == "partial": args["diagnostic"] = {"parser_contract": "aos8_database_long_v2"}
                if change == "foreign-owner": new[0]["switch_ip"] = "192.0.2.2"
                if change == "wips": new[0]["model"] = "AP-505"
                if change == "renamed": new[0]["name"] = "HQ-3F-99"
                if change == "expired": stamp = 761
                self.step(tracker, new, stamp, **args)
                self.assertEqual(tracker.reports(stamp), ())

    def test_repeated_confirmed_down_reports_original_time_not_a_new_transition(self):
        tracker = APAreaLoss()
        self.step(tracker, self.rows(), 100)
        self.step(tracker, self.rows(True), 400)
        self.step(tracker, self.rows(True), 650)
        self.assertEqual(tracker.reports(650), (("HQ-2F", 3, 400),))
        self.assertEqual(tracker.reports(1061), ())

    def test_same_time_conflict_and_lost_scope_terminate_publication(self):
        for change in ("same-time", "loss"):
            tracker = APAreaLoss()
            self.step(tracker, self.rows(), 100)
            self.step(tracker, self.rows(True), 400)
            if change == "same-time":
                self.step(tracker, self.rows(), 400)
            else:
                tracker.clear()
            self.assertEqual(tracker.reports(401), ())
            self.step(tracker, self.rows(True), 430)
            self.assertEqual(tracker.reports(430), ())

    def test_source_requires_fresh_counted_active_and_explicit_service_role(self):
        from dataclasses import replace
        from awqm.ap_area_loss import prepare_area_loss_frame
        from awqm.ap_owner_transition import OwnerFrame, OWNER_FRAME_BUSY
        inv = self.rows(True)
        active = [{"name": inv[-1]["name"], "ip": inv[-1]["ip"], "roles": ("A",),
                   "radios": [{"radio_id": 0, "band": "5GHz", "channel": 44}]}]

        def diag(contract, count):
            return {"parser_contract": contract, "primary_footer_count": 1, "declared_row_count": count,
                    "structure": {"stage2": {"batch_complete": True, "parsed_record_count": count,
                                             "dropped_row_count": 0}}}

        def build(items, **kwargs):
            base = OwnerFrame("auth-fixture", 100, 110, inv, items,
                              diag("aos8_database_long_v2", len(inv)),
                              diag("aos8_active_details_v2", len(items)))
            return prepare_area_loss_frame(replace(base, **kwargs), 120)

        self.assertEqual(build(active)[1], frozenset({inv[-1]["mac"]}))
        self.assertIs(build(active, active_at=99), OWNER_FRAME_BUSY)
        self.assertIsNone(build(active, active_at=121))
        self.assertIsNone(build(active, active_diagnostics={}))
        self.assertEqual(build([{**active[0], "roles": ("SA",)}])[1], frozenset())
        self.assertEqual(build([{**active[0], "radios": []}])[1], frozenset())
        self.assertEqual(build([{**active[0], "ip": inv[0]["ip"]}])[1], frozenset())
        conflict = {"name": inv[0]["name"], "ip": inv[0]["ip"], "roles": ("A",),
                    "radios": active[0]["radios"]}
        amended, safe, _ = build([*active, conflict])
        self.assertNotEqual(amended[0]["status"], "Down")
        self.assertEqual(safe, frozenset({inv[-1]["mac"]}))
        self.assertEqual(inv[0]["status"], "Down")

    def test_coordinator_registry_withholds_busy_and_invalidates_scope(self):
        from awqm.ap_area_loss import APAreaLossRegistry
        from awqm.ap_owner_transition import OwnerFrame, OWNER_FRAME_BUSY

        def shape(items, contract):
            return {"parser_contract": contract, "primary_footer_count": 1,
                    "declared_row_count": len(items),
                    "structure": {"stage2": {"batch_complete": True,
                                             "parsed_record_count": len(items), "dropped_row_count": 0}}}

        def make(after, stamp):
            rows = self.rows(after)
            active = [{"name": r["name"], "ip": r["ip"], "roles": ("A",),
                       "radios": [{"radio_id": 0, "band": "5GHz", "channel": 44}]}
                      for r in rows if r["status"].startswith("Up")]
            return OwnerFrame("auth-fixture", stamp, stamp + 1, rows, active,
                              shape(rows, "aos8_database_long_v2"), shape(active, "aos8_active_details_v2"))

        target = {"WLC-A": self.owner, "WLC-B": "192.0.2.2"}
        pair = (("WLC-A", "WLC-B"),)
        for branch in ("busy", "missing", "changed-scope", "suppressed"):
            registry = APAreaLossRegistry()
            old, new = make(False, 100), make(True, 400)
            def update(groups, reading, now, suppressed=frozenset()):
                return registry.update(target, groups,
                    lambda slot: reading if slot == "WLC-A" else old, now, suppressed)
            self.assertEqual(update(pair, old, 101), ())
            if branch == "busy":
                self.assertEqual(update(pair, OWNER_FRAME_BUSY, 120), ())
            elif branch == "missing":
                self.assertEqual(update(pair, None, 120), ())
            elif branch == "changed-scope":
                self.assertEqual(update((), old, 120), ())
            else:
                self.assertEqual(update(pair, old, 120, frozenset({"WLC-B"})), ())
            expected = (("WLC-A", "HQ-2F", 3, 400),) if branch == "busy" else ()
            self.assertEqual(update(pair, new, 401), expected)
            if expected:
                self.assertEqual(update(pair, new, 402), expected)  # repeated view, not another event
                self.assertEqual(update(pair, new, 560), ())  # Active freshness expired

    def test_service_engine_shares_passive_frame_and_honors_planned_maintenance(self):
        import json
        import tempfile
        from unittest.mock import Mock
        from awqm.ap_owner_transition import OwnerFrame
        from awqm.cluster import ClusterMonitor
        from awqm.engine import Engine
        from awqm.storage import Store
        from awqm.worker import ControllerWorker

        tick = [101]
        def clock():
            return tick[0]

        def no_transport():
            self.fail("reference work requested transport")

        def frame(after, stamp):
            inv = self.rows(after)
            active = [{"name": r["name"], "ip": r["ip"], "roles": ("A",),
                       "radios": [{"radio_id": 0, "band": "5GHz", "channel": 44}]}
                      for r in inv if r["status"].startswith("Up")]
            def diag(contract, length):
                return {"parser_contract": contract, "primary_footer_count": 1,
                        "declared_row_count": length,
                        "structure": {"stage2": {"batch_complete": True,
                                                 "parsed_record_count": length, "dropped_row_count": 0}}}
            return OwnerFrame("engine-fixture", stamp, stamp + 1, inv, active,
                              diag("aos8_database_long_v2", len(inv)),
                              diag("aos8_active_details_v2", len(active)))

        targets = {"WLC-A": self.owner, "WLC-B": "192.0.2.2"}
        workers = [ControllerWorker(s, no_transport, clock, clock, enable_cluster=True) for s in targets]
        monitor = ClusterMonitor(targets)
        monitor.verified_ap_owner_groups = Mock(return_value=(tuple(targets),))
        with tempfile.TemporaryDirectory() as temp:
            e = Engine(workers, Store(temp, mode="diagnostic"), clock=clock, wall=clock,
                       cluster_monitor=monitor)
            try:
                for worker in workers:
                    e.next_tick[worker.controller] = 10000
                    worker.ap_owner_frame = Mock(return_value=frame(False, 100))
                e.pulse()
                self.assertEqual(e._ap_area_loss_references, ())
                tick[0] = 401
                for worker in workers:
                    worker.ap_owner_frame = Mock(return_value=frame(True, 400))
                result = e.pulse()
                self.assertEqual(e._ap_area_loss_references, (("WLC-A", "HQ-2F", 3, 400),))
                ref = e.ap_loss_reference("WLC-A", self.rows()[0]["mac"])
                self.assertEqual(ref, (None, 0, 1, 400, None))
                self.assertEqual(e.ap_group_loss_reference("WLC-A", "HQ-2F"), (None, 0, 3, 400, None))
                self.assertEqual(e.ap_loss_events("WLC-A")[0][1], "HQ-2F-1")
                self.assertNotIn("HQ-2F", json.dumps(result))
                self.assertTrue(all(w.ap_owner_frame.call_count == 1 for w in workers))
                for stamp, down in ((500, False), (600, True), (700, False)):
                    tick[0] = stamp + 1
                    for worker in workers:
                        worker.ap_owner_frame = Mock(return_value=frame(down, stamp))
                    e.pulse()
                mac = self.rows()[0]["mac"]
                lookup = getattr(e, "ap_intermittent_reference", lambda *_: None)
                self.assertEqual(lookup("WLC-A", mac), (4, 700))
                self.assertIsNone(lookup("WLC-B", mac))
                workers[1].set_planned_maintenance("1h")
                self.assertIsNone(lookup("WLC-A", mac))
                self.assertIsNone(e.ap_loss_reference("WLC-A", self.rows()[0]["mac"]))
                self.assertEqual(e.ap_loss_events("WLC-A"), ())
                e.pulse()
                self.assertEqual(e._ap_area_loss_references, ())
                workers[1].set_planned_maintenance("off")
                e.pulse()
                self.assertEqual(e._ap_area_loss_references, ())
            finally:
                e.close()

    def test_desktop_regular_samples_produce_timestamped_projection_and_mute_withdraws(self):
        from threading import Event
        from unittest.mock import patch
        from awqm.device_monitor import DeviceMonitor, _ObservationHistory, INVENTORY, ACTIVE
        from awqm.device_profiles import DeviceProfile

        profile = DeviceProfile("WLC-A", self.owner, "fixture")
        monitor = DeviceMonitor(interval=60)
        self.addCleanup(monitor.close)
        history = _ObservationHistory()
        monitor._histories[profile.id] = ((profile.host, profile.username, "verified-key"), history)

        def batch(down, stamp):
            rows = self.rows(down)
            active = [{"name": r["name"], "ip": r["ip"], "roles": ("A",),
                       "radios": [{"radio_id": 0, "band": "5GHz", "channel": 44}]}
                      for r in rows if r["status"].startswith("Up")]

            def diag(contract, length):
                return {"parser_contract": contract, "primary_footer_count": 1,
                        "declared_row_count": length,
                        "structure": {"stage2": {"batch_complete": True,
                                                 "parsed_record_count": length, "dropped_row_count": 0}}}

            return monitor._update_ap_area_loss(
                profile, history, Event(), "auth-fixture",
                {INVENTORY: rows, ACTIVE: active},
                {INVENTORY: {"status": "parsed", "diagnostics": diag("aos8_database_long_v2", len(rows))},
                 ACTIVE: {"status": "parsed", "diagnostics": diag("aos8_active_details_v2", len(active))}},
                {INVENTORY: stamp, ACTIVE: stamp + 1}, stamp + 2, stamp + 10002,
            )

        self.assertIsNone(batch(False, 100))
        with patch("awqm.device_monitor.time.monotonic", return_value=402), \
                patch("awqm.device_monitor.time.time", return_value=10402):
            history.ap_pre_loss.record({r["mac"]: 0 for r in self.rows()[:3]}, 280, history.ap_loss_scope)
            publication = batch(True, 400)
            monitor._states[profile.id] = {"running": True, "stale": False, "observed_at": 10402,
                                           "_ap_area_loss_publication": publication,
                                           "profile": profile, "host_key_fingerprint": "verified-key"}
            self.assertEqual(monitor.ap_area_loss_reports(profile.id), (("HQ-2F", 3, 10400),))
            self.assertEqual(monitor.ap_loss_reference(profile.id, self.rows()[0]["mac"]), (0, 1, 1, 10400, 120))
            self.assertEqual(monitor.ap_group_loss_reference(profile.id, "HQ-2F"), (0, 3, 3, 10400, 120))
            self.assertEqual(monitor.ap_loss_events(profile.id)[0],
                             (self.rows()[0]["mac"], "HQ-2F-1", (0, 1, 1, 10400, 120)))
        batch(False, 500)
        batch(True, 600)
        with patch("awqm.device_monitor.time.monotonic", return_value=702), \
                patch("awqm.device_monitor.time.time", return_value=10702):
            # A recovered AP has no current Down estimate or AP-group loss.
            publication = batch(False, 700)
            self.assertIsNotNone(publication)
            monitor._states[profile.id].update(observed_at=10702, _ap_area_loss_publication=publication)
            mac = self.rows()[0]["mac"]
            lookup = getattr(monitor, "ap_intermittent_reference", lambda *_: None)
            self.assertEqual(lookup(profile.id, mac), (4, 10700))
            self.assertIsNone(monitor.ap_loss_reference(profile.id, mac))
            monitor._states[profile.id]["host_key_fingerprint"] = "changed"
            self.assertIsNone(lookup(profile.id, mac))
            self.assertIsNone(monitor.ap_loss_reference(profile.id, self.rows()[0]["mac"]))
            monitor._states[profile.id]["host_key_fingerprint"] = "verified-key"
            self.assertEqual(monitor.set_planned_maintenance(profile, "1h"), 3600)
            self.assertIsNone(lookup(profile.id, mac))
            self.assertIsNone(monitor.ap_loss_reference(profile.id, self.rows()[0]["mac"]))
            self.assertFalse(monitor.ap_area_loss_reports(profile.id))
            self.assertIsNone(batch(True, 720))
            monitor.set_planned_maintenance(profile, "off")
            self.assertIsNone(batch(True, 725))
