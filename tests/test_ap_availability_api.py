"""B05/B07/B09/C01/C09. Both transports use the same committed projection."""

import json
import tempfile
import unittest
from pathlib import Path
from urllib.parse import urlsplit

from awqm import ap_stability_api as api
from awqm.storage import Store


NOW = 1_800_000_000
UID = "site:02:00:00:00:00:01"


class AvailabilityTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.store = Store(self.root)
        self.addCleanup(self.store.close)
        self.s = self.store.stability
        self.s.configure({"enabled": True}, version=0, actor="admin", now=NOW, reason="test")
        with self.s.write() as tx:
            for i in range(8):
                uid = UID if not i else UID + str(i)
                tx.put(
                    "watermarks",
                    uid,
                    dict(
                        at=NOW,
                        scope="east",
                        uid=uid,
                        controller="ctrl",
                        state="UP" if not i else "DOWN",
                        severity="urgent" if i == 4 else "normal",
                        name="=HYPERLINK([test](url))",
                        ip="192.0.2.8",
                        risk="R2" if not i else "R0",
                        inspection="" if i else "inspection",
                        incident="" if i else "incident",
                        metrics={
                            "60m": {"transitions": 4, "cycles": 2, "occurrences": 2},
                            "24h": {"occurrences": 2 if not i else 0},
                        },
                    ),
                )
            tx.put("incidents", "incident", dict(at=NOW, uid=UID, incident="incident", state="open", controller="ctrl"))
            tx.put(
                "inspections",
                "inspection",
                dict(at=NOW, uid=UID, incident="incident", state="open"),
            )
            tx.add(
                "events",
                "event",
                dict(at=NOW, uid=UID, incident="incident", kind="RECOVERY", raw="private"),
            )

    def test_overview_quick_controls_bind_registered_scope_and_existing_authority(self):
        scope = dict(site="fixture", scope="east", controllers=["ctrl"], skew=30, uptime_verified=False)
        self.s.configure({"enabled": False, "scopes": [scope]}, version=1,
                         actor="admin", now=NOW, reason="test")
        def states(admin=True, writable=True, registered=("ctrl",), tray_consent=True):
            return api.query(self.s, {"view": "overview"}, admin=admin, now=NOW,
                quick_context=dict(controllers=registered, writable=writable,
                                   tray_consent=tray_consent))["quick"]
        def toggle(field, value, version, *, admin=True, registered=("ctrl",), tray_consent=True):
            return api.route(self.s, urlsplit(api.ROUTE),
                json.dumps(dict(action="quick_settings", changes={field:value}, version=version,
                                request_id=("watch" if field=="enabled" else "popup") + str(version) + "x"*20)),
                admin=admin, actor="fixture", now=NOW, audit=lambda event:None,
                controllers=registered, tray_consent=tray_consent)
        self.assertEqual(states()["watch"], {"on":False, "blocked":None, "reason":None})
        self.assertEqual(states()["popup"]["blocked"], "monitor_disabled")
        self.assertNotIn("fixture", json.dumps(states()))
        self.assertEqual(states(admin=False)["watch"]["blocked"], "administrator_required")
        self.assertEqual(states(writable=False)["watch"]["blocked"], "writer_required")
        self.assertEqual(states(registered=("someone_else",))["watch"]["blocked"], "scope_required")
        self.assertIsNone(states(tray_consent=None)["popup"])
        self.assertEqual(toggle("auto", True, 2)[0],400)
        self.assertEqual(toggle("enabled", True, 2, admin=False)[0],403)
        self.assertEqual(toggle("enabled", True, 2, registered=())[0],409)
        self.assertEqual(toggle("enabled", True, 2)[0],200)
        self.assertEqual(states()["popup"]["blocked"], "silent_observation")
        self.assertEqual(toggle("tray", True, 3)[0],409)
        self.s.configure({"shadow":False}, version=3, actor="admin", now=NOW, reason="test")
        self.assertEqual(states(tray_consent=False)["popup"]["blocked"], "windows_disabled")
        self.assertEqual(toggle("tray",True,4,tray_consent=False)[0],409)
        self.assertEqual(toggle("tray",True,4,tray_consent=None)[0],409)
        self.assertEqual(toggle("tray",True,4)[0],200)
        self.assertTrue(states()["popup"]["on"])
        blocked_with_consent_saved = states(tray_consent=False)["popup"]
        self.assertEqual(blocked_with_consent_saved,
                         {"on":True, "blocked":None, "reason":"windows_disabled"})
        incomplete = dict(scope, scope="west", controllers=["missing"])
        self.s.configure({"scopes":[scope,incomplete]}, version=5, actor="admin", now=NOW, reason="test")
        self.assertEqual(states()["watch"]["reason"], "scope_required")
        self.assertIsNone(states()["watch"]["blocked"])
        self.assertEqual(toggle("enabled",False,6)[0],200)
        self.assertEqual(toggle("enabled",True,7)[0],409)

    def read(self, admin=True, **params):
        return api.query(self.s, params, admin=admin, now=NOW)

    def write(self, data, admin=True):
        return api.mutate(self.s, data, admin=admin, actor="admin" if admin else "operator", now=NOW)

    def action(self, **params):
        row = self.read(filter="repeat")["rows"][0]
        return dict(
            action="inspection",
            ref=row["ref"],
            revision=row["revision"],
            reason="confirmed",
            request_id="a" * 32,
            **params,
        )

    def test_scoped_rows_counts_and_detail_never_use_other_owners(self):
        with self.s.write() as tx:
            current = tx.get("watermarks",UID)
            tx.put("watermarks",UID,{**current, "controller":"other", "name":"outside-group"})
        scoped = api.query(self.s, {}, admin=True, now=NOW, allowed_slots={"ctrl"})
        self.assertEqual((scoped["counts"]["all"],scoped["total"],len(scoped["rows"])),(7,7,7))
        self.assertNotIn("outside-group",json.dumps(scoped))
        with self.assertRaises(ValueError):
            api.query(self.s,{"view":"detail","ref":api._ref(UID)},admin=True,now=NOW,allowed_slots={"ctrl"})

    def test_connection_overview_counts_each_ap_once_and_does_not_expose_raw_ids(self):
        scope = dict(site="site", scope="east", controllers=["ctrl"], skew=30,
                     uptime_verified=False)
        self.s.configure({"scopes":[scope]}, version=1, actor="admin", now=NOW, reason="test")
        with self.s.write() as tx:
            for row in tx.rows("watermarks"):
                tx.db.execute("DELETE FROM ap_stability_watermarks WHERE key=?", (row["uid"],))
            for i in range(2000):
                uid = f"site:02:00:00:00:{i // 256:02x}:{i % 256:02x}"
                state = "DOWN" if i == 0 else "UNKNOWN" if i == 2 else "UP"
                row = dict(uid=uid, at=NOW, deadline=NOW+660, scope="east", controller="ctrl",
                           name=f"sample-ap-{i}", state=state, reason="STALE" if i==2 else "",
                           severity="normal", risk="R2" if i==3 else "R0", last_valid=NOW-20,
                           metrics={"24h":{"occurrences":3 if i==3 else 0}})
                if i == 1:
                    row["active_edge"] = dict(at=NOW-10, last=NOW-10, expires=NOW+120,
                                              closed=False, incident="private-episode")
                tx.put("watermarks", uid, row)
            tx.put("peers", "east", dict(at=NOW, state="success", scope="east"))
        summary = self.read(admin=False, view="overview")["connection"]
        self.assertEqual(summary["counts"], dict(disconnected=1, checking=1, unavailable=1, connected=1997))
        self.assertEqual(summary["attention_total"], 4)
        self.assertEqual({r["state"] for r in summary["rows"]},
                         {"disconnected","checking","unavailable","connected"})
        self.assertEqual(4, len({r["ref"] for r in summary["rows"]}))
        serialized = json.dumps(summary)
        self.assertNotIn("private-episode", serialized)
        self.assertNotIn("sample-ap-", serialized)

    def test_internal_review_reads_all_attention_without_changing_public_cap(self):
        scope=dict(site="site",scope="east",controllers=["ctrl"],skew=30,uptime_verified=False)
        self.s.configure({"scopes":[scope]},version=1,actor="admin",now=NOW,reason="test")
        with self.s.write() as tx:
            for row in tx.rows("watermarks"):
                tx.db.execute("DELETE FROM ap_stability_watermarks WHERE key=?",(row["uid"],))
            for i in range(40):
                uid=f"site:02:00:00:00:00:{i:02x}"
                tx.put("watermarks",uid,dict(uid=uid,at=NOW,deadline=NOW+660,
                    controller="ctrl",scope="east",name="same",state="DOWN",
                    severity="warning",risk="R0",last_valid=NOW,metrics={}))
            tx.put("peers","east",dict(at=NOW,state="success",scope="east"))
        public=self.read(admin=False,view="overview")["connection"]
        internal=api.query(self.s,{"view":"overview"},admin=False,now=NOW,
                           allowed_slots={"ctrl"},all_attention=True)["connection"]
        self.assertEqual((public["attention_total"],len(public["rows"])),(40,25))
        self.assertEqual((internal["attention_total"],len(internal["rows"])),(40,40))
        self.assertEqual(len({r["ref"] for r in internal["rows"]}),40)
        self.assertNotIn("site:02:",json.dumps(internal))

    def test_overview_enriches_only_scoped_connection_rows_without_raw_identifiers(self):
        from awqm.diagnostic_view import DiagnosticView
        from awqm.model import Radio

        scope = dict(site="site", scope="east", controllers=["ctrl"], skew=30,
                     uptime_verified=False)
        self.s.configure({"scopes":[scope]}, version=1, actor="admin", now=NOW, reason="test")
        view = DiagnosticView(self.store, lambda:NOW)
        radio = Radio(UID + ":0", UID, "Same label", "ctrl", "5GHz", 44, NOW,
                      88, 1, -96, 2, source="aos8-cli-unvalidated")
        self.store.save(radio)
        with self.s.write() as tx:
            existing = tx.get("watermarks", UID)
            tx.put("watermarks", UID, dict(existing, state="DOWN", common="", deadline=NOW+120))
        view.publish({"coherent_controllers":1,"expected_controllers":1},[(radio.radio_id,NOW)])
        overview = api.overview(view, {}, admin=False, controllers=("ctrl",))
        rows = overview["ap_availability"]["connection"]["rows"]
        linked = [row for row in rows if row.get("ap_token")]
        self.assertEqual([row["ref"] for row in linked], [api._ref(UID)])
        self.assertEqual(linked[0]["noc_match"], view.token("noc-ap-owner\0"+UID+"\0ctrl"))
        self.assertNotIn(UID, json.dumps(rows))
        self.assertNotIn("Same label", json.dumps(rows))

    def test_connection_onset_is_available_only_in_its_verified_owner_window(self):
        scope = dict(site="site", scope="east", controllers=["ctrl"], skew=30,
                     uptime_verified=False)
        self.s.configure({"scopes": [scope]}, version=1, actor="admin", now=NOW, reason="test")
        with self.s.write() as tx:
            for row in tx.rows("watermarks"):
                tx.put("watermarks", row["uid"], dict(row, common=""))
            for uid, onset, started in ((UID + "1", NOW-90, NOW-120),
                                       (UID + "2", NOW-90, NOW-80)):
                row = tx.get("watermarks", uid)
                tx.put("watermarks", uid, dict(row, first_down=onset, started_at=started, last_valid=NOW, last_down=NOW, common=""))
        def read(windows=None):
            info = api.query(self.s, {"view": "overview"}, admin=False, now=NOW,
                             allowed_slots={"ctrl"}, history_windows=windows)["connection"]
            return {row["ref"]: row["down_since"] for row in info["rows"]}
        starts = read()
        self.assertEqual(starts[api._ref(UID + "1")], NOW-90)
        self.assertIsNone(starts[api._ref(UID + "2")])
        self.assertIsNone(starts[api._ref(UID)])
        self.assertIsNone(read((("ctrl", NOW-60, NOW+1),))[api._ref(UID + "1")])

    def test_connection_overview_distinguishes_unconfigured_and_empty_observations(self):
        result = self.read(view="overview")["connection"]
        self.assertEqual(result["coverage"], "unconfigured")
        self.assertIsNone(result["counts"])
        self.s.configure({"scopes":[dict(site="site", scope="different", controllers=["missing"],
                                        skew=30, uptime_verified=False)]},
                         version=1, actor="admin", now=NOW, reason="test")
        result = self.read(view="overview", controller="missing")["connection"]
        self.assertEqual(result["coverage"], "pending")
        self.assertIsNone(result["counts"])

    def moved(self):
        # Same AP and still-open case, but the current owner changed in the same cluster.
        with self.s.write() as tx:
            tx.put("watermarks", UID, dict(tx.get("watermarks", UID), controller="B", moved=True))
            old = dict(uid=UID, incident="incident", at=NOW-60, scope="east")
            tx.put("incidents", "incident", dict(old, controller="ctrl", state="open",
                   kind="STATE_DOWN", site="site", started_at=NOW-120, inspection="inspection"))
            tx.put("inspections", "inspection", dict(old, state="working", actor="prior-tech",
                   assignee="prior-tech", note="prior-note", linked=["incident"]))
            tx.add("jobs", "old", dict(old, controller="ctrl", state="complete",
                   summary=[dict(category="prior-summary")]))
            tx.add("evidence", "port", dict(old, job="old", command="D07",
                   port_change=True, link_errors=999))
            tx.add("maintenance", "plan", dict(old, controller="ctrl", reason="prior-plan",
                   actor="prior-tech", kind="PLANNED_UPGRADE", start=NOW-60, end=NOW+60))
            tx.add("events", "move", dict(old, at=NOW, controller="B", kind="OWNER_MOVED"))
            tx.add("events", "previous", dict(old, controller="ctrl", kind="GAP"))

    def test_moved_detail_rejects_foreign_sources_for_both_roles(self):
        self.moved()
        params = dict(view="detail", ref=api._ref(UID))
        for admin in (False, True):
            for slots in (None, {"B"}, {"B", "ctrl"}):
                with self.subTest(admin=admin, slots=slots):
                    d = api.query(self.s, params, admin=admin, now=NOW, allowed_slots=slots)
                    self.assertEqual(d["jobs"] + d["tasks"] + d["maintenance"] + d["evidence"], [])
                    self.assertEqual([e["kind"] for e in d["timeline"]], ["OWNER_MOVED"])
                    self.assertEqual(d["item"]["task"], {})
                    self.assertFalse(d["item"]["has_incident"])
                    self.assertNotIn("tunnel", [c["code"] for c in d["causes"]])
                    self.assertNotIn("prior-", json.dumps(d))
        with self.s.read() as tx:
            self.assertEqual(tx.get("inspections", "inspection")["note"], "prior-note")
            self.assertEqual(tx.get("evidence", "port")["link_errors"], 999)

    def test_moved_queue_snapshot_exports_and_incident_history(self):
        from types import SimpleNamespace
        from awqm.incident_workspace import _availability

        self.moved()
        params = dict(controller="B")
        rows = self.read(**params)
        self.assertEqual(rows["counts"]["queue"], 0)
        self.assertEqual(rows["counts"]["active"], 0)
        self.assertEqual(self.read(filter="queue", **params)["total"], 0)
        self.assertNotIn("prior-", json.dumps(rows))
        for fmt in ("csv", "markdown"):
            content = self.read(format=fmt, snapshot=rows["snapshot"], **params)["content"]
            self.assertNotIn("prior", content)
        old = list(_availability(SimpleNamespace(store=self.store), {"admin":True}, NOW-180, NOW))
        self.assertEqual((old[0]["controller"], old[0]["assignee"], old[0]["ref"]),
                         ("ctrl", "prior-tech", None))
        with self.s.write() as tx:
            tx.put("incidents", "new", dict(tx.get("incidents", "incident"), at=NOW,
                   controller="B", incident="new", started_at=NOW))
        later = list(_availability(SimpleNamespace(store=self.store), {"admin":True}, NOW, NOW+1))
        self.assertEqual((later[0]["assignee"], later[0]["action"], later[0]["noted"]), (None, None, False))

    def test_controller_scope_and_registered_owner_intersect_before_detail(self):
        self.moved()
        for params in ({"controller":"ctrl"}, {"scope":"west"}):
            with self.subTest(params=params), self.assertRaises(ValueError):
                api.query(self.s, dict(view="detail", ref=api._ref(UID), **params),
                          admin=True, now=NOW, allowed_slots={"ctrl", "B"})
        for admin in (True, False):
            code, _ = api.route(self.s, urlsplit(api.ROUTE+"?view=detail&ref="+api._ref(UID)),
                                None, admin=admin, actor="test", now=NOW, audit=lambda *_: None,
                                controllers=("ctrl",))
            self.assertEqual(code, 400)

    def test_explicit_empty_registration_never_enables_reader_or_writer(self):
        def request(controllers):
            return api.route(self.s, urlsplit(api.ROUTE+"?view=detail&ref="+api._ref(UID)),
                             None, admin=False, actor="test", now=NOW, audit=lambda *_: None,
                             controllers=controllers)[0]

        self.assertEqual(request(None), 200)
        self.assertEqual(request(()), 400)
        self.assertEqual(api.query(self.s, {}, admin=True, now=NOW, allowed_slots=set())["total"], 0)
        with self.assertRaises(RuntimeError):
            api.mutate(self.s, self.action(state="ack"), admin=False, actor="tester",
                       now=NOW, controllers=())

    def test_resolve_indirect_owners_before_limits_and_reject_ambiguous_sources(self):
        self.moved()
        with self.s.write() as tx:
            cur = dict(uid=UID, incident="new", at=NOW-30, scope="east")
            tx.put("watermarks", UID, dict(tx.get("watermarks", UID), incident="new", inspection="current"))
            tx.add("incidents", "new", dict(cur, controller="B", started_at=NOW-30))
            tx.add("inspections", "current", dict(cur, state="open", actor="present", linked=["new"]))
            tx.add("inspections", "mixed", dict(cur, state="open", note="prior-mixed", linked=["incident","new"]))
            tx.add("jobs", "current", dict(cur, controller="B", state="complete"))
            tx.add("evidence", "newport", dict(cur, job="current", command="D07", link_errors=5))
            tx.add("evidence", "orphan", dict(cur, job="missing", link_errors=23))
            tx.add("evidence", "conflict", dict(cur, job="old", link_errors=24))
            tx.add("evidence", "wrong-uid", dict(cur, job="other", link_errors=25))
            tx.add("jobs", "other", dict(cur, uid=UID+"1", controller="B", state="complete"))
            tx.add("jobs", "future", dict(cur, controller="B", state="complete", ended_at=NOW+1))
            tx.add("maintenance", "unknown", dict(at=NOW, uid=UID, actor="prior-unknown"))
            tx.add("maintenance", "future", dict(cur, controller="B", at=NOW+1, actor="prior-future"))
            tx.add("maintenance", "current", dict(cur, controller="B", actor="present"))
            for i in range(201):
                key = str(i)
                foreign = dict(cur, at=NOW-1, incident="incident", controller="ctrl")
                tx.add("events", key, dict(foreign, kind="GAP"))
                if i < 41:
                    tx.add("jobs", key, dict(foreign, state="prior-job"))
                    tx.add("evidence", key, dict(foreign, job=key, link_errors=7))
                    tx.add("inspections", key, dict(foreign, state="working", note="prior-note"))
            tx.add("events", "inside", dict(cur, controller="B", kind="RECOVERY"))
        d = api.query(self.s, dict(view="detail", ref=api._ref(UID)), admin=True, now=NOW, allowed_slots={"B"})
        self.assertFalse(d["truncated"])
        self.assertEqual([e["kind"] for e in d["timeline"]], ["OWNER_MOVED", "RECOVERY"])
        self.assertEqual([e["link_errors"] for e in d["evidence"]], [5])
        self.assertEqual([e["state"] for e in d["jobs"]], ["complete"])
        self.assertEqual([e["actor"] for e in d["tasks"]], ["present"])
        self.assertEqual([e["actor"] for e in d["maintenance"]], ["present"])
        self.assertEqual(d["item"]["task"]["actor"], "present")
        self.assertEqual(d["causes"][0]["code"], "tunnel")
        self.assertNotIn("prior-", json.dumps(d))
        diag = api.query(self.s, dict(view="diagnostics"), admin=False, now=NOW, allowed_slots={"B"})
        self.assertEqual([j["state"] for j in diag["jobs"]], ["complete","complete"])

    def test_moved_ownership_does_not_allow_editing_old_task(self):
        self.moved()
        row = self.read(controller="B")["rows"][0]
        with self.assertRaises(RuntimeError):
            self.write(dict(action="inspection", ref=row["ref"], revision=row["revision"],
                            state="ack", request_id="a"*32, reason="attempt"))
        with self.s.read() as tx:
            self.assertEqual(tx.get("inspections", "inspection")["note"], "prior-note")

    def test_unconfirmed_membership_cannot_relabel_prior_history(self):
        from awqm.diagnostic_view import DiagnosticView

        self.moved()
        reg = ("B", "B2", "ctrl")
        view = DiagnosticView(self.store, lambda: NOW, selected_controllers=reg)
        context = dict(registered_controllers=reg,
                       display_groups={s:dict(type="cluster", id="group") for s in ("B","B2")})
        with self.s.write() as tx:
            tx.add("jobs", "new", dict(uid=UID, at=NOW-1, controller="B", state="complete"))
        params = "?view=detail&cluster_group=group&controller=B&ref="+api._ref(UID)
        for admin in (False,True):
            code, data = api.route(self.s, urlsplit(api.ROUTE+params), None, admin=admin,
                                   actor="test", now=NOW, audit=lambda *_: None,
                                   controllers=reg, rf_view=view, rf_context=context)
            self.assertEqual(code, 200)
            self.assertEqual(data["jobs"], [])
            self.assertEqual(data["timeline"], [])
            self.assertEqual(data["history_basis"], "membership_unconfirmed")

    def test_actual_move_preserves_original_incident_and_its_rollup_only_on_that_owner(self):
        from awqm.ap_stability_detector import evaluate

        uid = "site:02:00:00:00:00:29"
        with self.s.write() as tx:
            for delta, state in enumerate(("UP", "DOWN", "UP", "DOWN", "UP", "UP", "UP")):
                at = NOW + 60 * delta
                owner = "ctrl" if delta < 5 else "B"
                evaluate(tx, [dict(uid=uid, controller=owner, name="shared", site="site",
                            scope="east", at=at, interval=60, deadline=at+90, state=state)], at)
            mark = tx.get("watermarks", uid)
            self.assertEqual(mark["metrics"]["24h"]["occurrences"], 2)
            self.assertEqual(mark["risk"], "R2")
            self.assertEqual(tx.get("incidents", mark["incident"])["controller"], "ctrl")
        now = NOW + 360
        listing = api.query(self.s, {}, admin=True, now=now, allowed_slots={"B"})
        self.assertEqual(listing["counts"]["repeat"], 0)
        current = listing["rows"][0]
        self.assertIsNone(current.get("last_down"))
        self.assertEqual(current["metrics"]["24h"]["occurrences"], 0)
        self.assertEqual(current["task"], {})
        with self.s.read() as tx:
            self.assertEqual(tx.get("watermarks", uid), mark)

    def test_unconfirmed_totals_and_foreign_notes_are_hidden(self):
        self.write(dict(self.action(state="working"), reason="old-note"))
        self.moved()
        settings = self.read(view="settings", controller="B")
        self.assertNotIn("old-note", json.dumps(settings))
        detail = api.query(self.s, dict(view="detail", ref=api._ref(UID)), now=NOW, admin=True,
                           allowed_slots={"B"}, history_windows=())
        self.assertEqual(detail["item"]["metrics"], {})
        self.assertNotEqual(detail["item"]["risk"], "R2")

    def test_handover_does_not_carry_last_owner_duration_or_span(self):
        from awqm.ap_stability_detector import evaluate

        for n, states in enumerate((["UP", "UP", "UP"], ["UP", "DOWN", "UP"],
                                    ["UP"] + ["DOWN"] * 11)):
            uid = f"site:02:00:00:00:00:3{n}"
            with self.s.write() as tx:
                for delta, state in enumerate(states):
                    at = NOW + 60 * delta
                    owner = "B" if delta >= (1 if n == 0 else len(states)-1) else "ctrl"
                    evaluate(tx, [dict(uid=uid, controller=owner, name="same", site="site",
                                scope="east", at=at, interval=60, deadline=at+90, state=state)], at)
            detail = api.query(self.s, dict(view="detail", ref=api._ref(uid)),
                               now=at, admin=True, allowed_slots={"B"})
            row = detail["item"]
            self.assertEqual(row["started_at"], NOW+60 if not n else at)
            self.assertNotIn("RANGE_END", [r["kind"] for r in detail["timeline"]])
            self.assertTrue(all(r.get("previous_at", at) >= row["started_at"] for r in detail["timeline"]))
            if n == 2:
                self.assertEqual(row["severity"], "watch")

    def test_current_common_group_must_have_authorized_members(self):
        with self.s.write() as tx:
            members = {UID: {"incident":"incident"}, UID+"1": {"incident":"other"}}
            tx.put("incidents", "other", dict(at=NOW, uid=UID+"1", controller="B", incident="other"))
            tx.put("incidents", "group", dict(at=NOW, uid="group", members=list(members),
                   sources=members, causes=["group-source"], state="candidate"))
            for uid, child in members.items():
                tx.put("watermarks", uid, dict(tx.get("watermarks", uid), **child,
                       controller="ctrl" if uid == UID else "B", common_candidate="group"))
        p = dict(view="detail", ref=api._ref(UID))
        self.assertEqual(self.read(**p)["group"]["causes"], ["group-source"])
        d = api.query(self.s, p, now=NOW, admin=True, allowed_slots={"ctrl"})
        self.assertNotIn("group", d)
        self.assertFalse(d["item"]["candidate"])
        self.assertNotIn(api._ref(UID+"1"), json.dumps(d))
        # A row click pins the AP's expected owner, not the entire selected cluster.
        group = api.query(self.s, dict(p, expected_controller="ctrl"), now=NOW,
                          admin=True, allowed_slots={"ctrl","B"})
        self.assertEqual(len(group["group"]["members"]), 2)
        with self.assertRaises(ValueError):
            self.read(**p, expected_controller="B")

    def test_legacy_opening_owner_requires_unambiguous_proof(self):
        with self.s.write() as tx:
            case = dict(at=NOW, started_at=NOW, uid=UID, incident="incident", state="open")
            tx.put("incidents", "incident", case)
        self.assertEqual(self.read(filter="queue")["total"], 0)
        with self.s.write() as tx:
            tx.add("events", "open", dict(case, kind="OPENED", controller="ctrl"))
        self.assertEqual(self.read(filter="queue")["total"], 1)
        with self.s.write() as tx:
            tx.add("events", "ambiguous", dict(case, kind="OPENED", controller="B"))
        self.assertEqual(self.read(filter="queue")["total"], 0)

    def test_recovery_after_move_is_not_the_original_owners_recovery(self):
        from types import SimpleNamespace
        from awqm.ap_stability_detector import evaluate
        from awqm.incident_workspace import _availability

        uid = "site:02:00:00:00:00:88"
        with self.s.write() as tx:
            for delta in range(15):
                at = NOW + delta*60
                evaluate(tx, [dict(uid=uid, controller="ctrl" if delta < 2 else "B",
                            name="shared", site="site", scope="east", at=at, interval=60,
                            deadline=at+90, state="DOWN" if delta == 1 else "UP")], at)
            self.assertEqual(tx.get("watermarks", uid)["recovered_at"], NOW+720)
        view = SimpleNamespace(store=self.store, observation_scope=SimpleNamespace(slots={"ctrl"}))
        for end, state in ((NOW+120, "open"), (NOW+900, "UNCONFIRMED")):
            history = list(_availability(view, {"admin":True}, NOW, end))
            self.assertEqual(len(history), 1)
            self.assertEqual((history[0]["updated"], history[0]["ended"], history[0]["state"]),
                             (NOW+60, None, state))

    def test_maintenance_saved_on_one_owner_does_not_follow_the_ap(self):
        from awqm.ap_stability_detector import _maintenance

        self.s.configure(dict(scopes=[dict(site="site", scope="east", controllers=["ctrl","B"],
                             skew=30, uptime_verified=True)]), version=1, now=NOW,
                             actor="admin", reason="test")
        with self.s.write() as tx:
            tx.put("watermarks", UID, dict(tx.get("watermarks", UID), site="site"))
        self.write(dict(self.action(), action="maintenance", kind="MAINTENANCE_MODE",
                        start=NOW, end=NOW+60))
        with self.s.read() as tx:
            work = tx.rows("maintenance")
            mark = tx.get("watermarks", UID)
            self.assertEqual(_maintenance(mark, work), "MAINTENANCE_MODE")
            self.assertFalse(_maintenance(dict(mark, controller="B"), work))

    def test_legacy_maintenance_uses_owner_at_approval_not_owner_at_start(self):
        from awqm.ap_stability_detector import evaluate

        uid = "site:02:00:00:00:00:70"
        with self.s.write() as tx:
            for delta, owner in ((0, "ctrl"), (60, "ctrl"), (120, "B")):
                at = NOW+delta
                evaluate(tx, [dict(uid=uid, controller=owner, site="site", scope="east", at=at,
                                   interval=60, deadline=at+90, state="UP")], at)
                if delta == 60:
                    tx.add("maintenance", "old", dict(uid=uid, at=at, kind="MAINTENANCE_MODE",
                           start=NOW+120, end=NOW+180, approved_by="prior", reason="prior"))
            mark = tx.get("watermarks", uid)
            self.assertEqual((mark["controller"], mark["state"]), ("B", "UP"))
            self.assertNotIn("controller", tx.get("maintenance", "old"))

    def test_kpi_queue_masked_view_paging_and_time_windows(self):
        item = self.read(False, filter="repeat")
        self.assertEqual(item["total"], 1)
        self.assertEqual([item["counts"][k] for k in ("DOWN", "UP", "repeat", "queue")], [7, 1, 1, 1])
        self.assertEqual(len(item["top"]["east"]), 5)
        self.assertNotIn("192.0.2.", json.dumps(item))
        self.assertNotIn("02:00:00", json.dumps(item))
        self.assertNotIn("HYPERLINK", json.dumps(item))
        self.assertEqual(self.read(filter="DOWN", size="1")["rows"][0]["severity"], "urgent")
        self.assertEqual(self.read(filter="DOWN", size="2", page="4")["total"], 7)
        for window in ("15m", "30m", "60m", "24h", "7d", "30d"):
            data = self.read(False, view="detail", ref=item["rows"][0]["ref"], window=window)
            self.assertEqual(data["timeline"][0]["kind"], "RECOVERY")
            self.assertNotIn("private", json.dumps(data))
        for q in ({"size": "201"}, {"page": "0"}, {"filter": "bad"}, {"window": "120d"}):
            with self.assertRaises(ValueError):
                self.read(**q)

    def test_connection_timeline_keeps_restart_evidence_separate_from_down_and_gaps(self):
        DAY = 86400

        events = (
            ("ACTIVE_MISSING", {}),
            ("ACTIVE_RETURN", {}),
            ("RESET_CLUE", dict(before=300, after=40, source="active_uptime", weight=0)),
            ("STATE_DOWN", dict(weight=1)),
            ("BASELINE_DOWN", dict(weight=0)),
            ("GAP", dict(reason="PEER_MISSING")),
            ("UPTIME_RESET", dict(before=900, after=30, source="database_status", weight=1)),
            ("UPTIME_RESET", dict(before=900, after=30, source="192.0.2.9 raw fixture", weight=1)),
        )
        with self.s.write() as tx:
            for i, (kind, details) in enumerate(events):
                tx.add("events", "u2"+str(i), dict(at=NOW-(len(events)-i)*60, uid=UID,
                    incident="incident", kind=kind, scope="east", controller="ctrl", **details))
            tx.add("events", "old", dict(at=NOW-DAY-10, uid=UID, kind="STATE_DOWN",
                weight=1, scope="east", controller="ctrl"))
        ref = self.read(False, filter="repeat")["rows"][0]["ref"]
        data = self.read(False, view="detail", ref=ref, window="24h")
        self.assertEqual(data["connection_evidence"], {"observed_down": 1, "restart_evidence": 1,
                                                       "restart_clue": 2, "partial": False})
        resets = [e["restart"] for e in data["timeline"] if "restart" in e]
        self.assertIn(dict(verified=True, before_seconds=900, after_seconds=30,
                           source="database_status"), resets)
        self.assertIn(dict(verified=False, before_seconds=300, after_seconds=40,
                           source="active_uptime"), resets)
        self.assertIn({"verified": False}, resets)
        self.assertNotIn("192.0.2.9", json.dumps(data))
        self.assertEqual(data["item"]["state"], "UP")

    def test_t10_scoped_repeat_detail_reports_three_observed_spans_without_counting_gaps(self):
        from awqm.ap_stability_detector import evaluate
        start = NOW - 158 * 60
        uid = "east:02:00:00:00:00:09"
        episodes = ((10, 20), (70, 80), (130, 150))

        def report(minute, state, *, gap=False):
            at = start + minute * 60
            return dict(uid=uid, at=at, site="east", scope="east", state=state,
                        name="AP-SYNTHETIC-R2", controller="ctrl", group="G",
                        deadline=at + 150, interval=120, db_flags="", active_flags="",
                        uptime=None, break_continuity=gap)

        with self.s.write() as tx:
            for minute in range(0, 160, 2):
                state = "DOWN" if (minute == 0 or 154 <= minute <= 156 or any(
                    a <= minute <= b for a, b in episodes)) else "UP"
                sample = report(minute, state, gap=minute == 154)
                evaluate(tx, [sample], sample["at"])
            # A duplicate or older sample must not become another event.
            duplicate = report(70, "DOWN")
            evaluate(tx, [duplicate], duplicate["at"])
        data = self.read(False, view="detail", ref=api._ref(uid), window="15m")
        self.assertEqual((data["item"]["state"], data["item"]["risk"]), ("UP", "R2"))
        projected = data["repeat_history"]
        self.assertEqual(projected["valid_down_starts"], 3)
        self.assertEqual(projected["observed_seconds"], 2400)
        self.assertEqual(projected["intervals_seconds"], [3600, 3600])
        self.assertEqual([(v["from"], v["through"], v["seconds"]) for v in projected["segments"]],
                         [(start + a*60, start + b*60, (b-a)*60) for a,b in episodes])
        self.assertFalse(projected["partial"])
        self.assertIn("E24>=3", data["item"]["risk_reasons"])

    def test_u3_scope_boundaries_and_later_common_corrections_do_not_leak_spans(self):
        with self.s.write() as tx:
            tx.add("events", "u3-start", dict(at=NOW-200, uid=UID, scope="east",
                controller="ctrl", kind="STATE_DOWN", weight=1, segment="fixture",
                previous_at=NOW-215))
            tx.add("events", "u3-end", dict(at=NOW-60, uid=UID, scope="east",
                controller="ctrl", kind="RANGE_END", segment="fixture",
                start=NOW-200, end=NOW-80))
        ref = api._ref(UID)
        def query(now, windows=None):
            return api.query(self.s, {"view":"detail","ref":ref}, admin=False, now=now,
                             history_windows=windows)["repeat_history"]
        self.assertEqual(query(NOW)["observed_seconds"], 120)
        # No established coverage from the preceding UP sample through the
        # start in the selected management-area history.
        windows = (("ctrl", NOW-205, NOW+10),)
        self.assertEqual(query(NOW, windows)["valid_down_starts"], 0)
        # Disjoint visibility windows must never connect two numeric endpoints.
        windows = (("ctrl", NOW-220, NOW-180), ("ctrl", NOW-100, NOW+10))
        self.assertEqual(query(NOW, windows)["observed_seconds"], 0)
        with self.s.write() as tx:
            tx.add("events", "u3-correction", dict(at=NOW+10, uid=UID, scope="east",
                controller="ctrl", kind="CORRECTION", target="fixture"))
        self.assertEqual(query(NOW)["valid_down_starts"], 1)
        self.assertEqual(query(NOW+10)["valid_down_starts"], 0)

    def test_t11_four_aps_two_wlcs_use_only_observation_time_switch_evidence(self):
        from awqm.ap_stability_detector import evaluate
        from tests.test_ap_stability_detector import sample
        from tests.test_ap_stability_detector import T as epoch

        for stale in (False, True):
            cohort = range(21 if stale else 11, 25 if stale else 15)
            with self.s.write() as tx:
                for offset, state in ((-600, "UP"), (0, "DOWN")):
                    batch = [sample(offset, state, n, site="lab-stale" if stale else "lab",
                                    controller="ctrl" if i<2 else "ctrl-2",
                                    group="synthetic-group", group_total=8,
                                    chassis="sensitive-switch-identifier",
                                    port="1/1/"+str(i+1), switch_total=8,
                                    lldp_at=epoch-(901 if stale else 610))
                             for i,n in enumerate(cohort)]
                    evaluate(tx, batch, epoch+offset)
            uid = batch[0]["uid"]
            params = {"view":"detail", "ref":api._ref(uid)}
            view = api.query(self.s, params, admin=False, now=NOW)
            topology = view["group"]["topology"]
            self.assertNotIn("sensitive-switch-identifier", json.dumps(topology))
            self.assertFalse(topology["cause_confirmed"])
            if stale:
                self.assertEqual(topology["switches"], [])
                self.assertEqual(topology["mapped_aps"], 0)
            else:
                self.assertEqual(topology["mapped_aps"], 4)
                self.assertEqual(topology["switches"][0]["ap_count"], 4)
                members = topology["switches"][0]["members"]
                self.assertEqual({m["controller"] for m in members}, {"ctrl","ctrl-2"})
                self.assertEqual({m["port"] for m in members}, {"1/1/1","1/1/2","1/1/3","1/1/4"})
            scoped = api.query(self.s, params, admin=False, now=NOW, allowed_slots={"ctrl"})
            self.assertNotIn("group", scoped)

    def test_same_snapshot_safe_csv_markdown_and_stale_refresh(self):
        d = self.read(filter="repeat")
        p = dict(filter="repeat", snapshot=d["snapshot"])
        self.assertIn("'=HYPERLINK", self.read(format="csv", **p)["content"])
        self.assertNotIn("[test](url)", self.read(format="markdown", **p)["content"])
        self.assertNotIn("HYPERLINK", self.read(False, format="csv", **p)["content"])
        with self.s.write() as tx:
            tx.put("watermarks", UID, {**tx.get("watermarks", UID), "at": NOW + 1})
        with self.assertRaises(RuntimeError):
            self.read(format="csv", **p)

    def test_ack_replay_snooze_and_conflict(self):
        body = self.action(state="ack")
        self.assertEqual(self.write(body), self.write(body))
        with self.assertRaises(RuntimeError):
            self.write({**body, "request_id": "b" * 32})
        body = self.action(state="working")
        for hours in (0, 1, 24.0, True, "24", None, 169):
            with self.assertRaises(ValueError):
                self.write({**body, "action": "snooze", "hours": hours, "request_id": "c" * 32})
        snooze = {**body, "action": "snooze", "hours": 168, "request_id": "c" * 32}
        snooze.pop("state")
        with self.assertRaises(ValueError):
            self.write({**snooze, "reason": ""})
        self.write(snooze)
        with self.s.read() as tx:
            self.assertEqual(tx.get("inspections", "inspection")["snooze_until"], NOW + 7 * 86400)
        self.write({**self.action(state="done"), "request_id": "d" * 32})
        self.assertEqual(self.read(filter="queue")["total"], 0)

    def test_admin_only_settings_persist_and_invalid_policy_rejected(self):
        req = dict(
            action="settings",
            changes={"history_days": 100},
            version=1,
            reason="longer",
            request_id="b" * 32,
        )
        with self.assertRaises(PermissionError):
            self.write(req, False)
        for invalid in (0, -1, 2.1, "", None):
            with self.assertRaises(ValueError):
                self.write({**req, "changes": {"history_days": invalid}})
        self.write(req)
        self.write(req)
        with Store(self.root) as other:
            data = api.query(other.stability, {"view": "settings"}, admin=True, now=NOW)
            self.assertEqual(data["settings"]["history_days"], 100)
            self.assertEqual(data["settings"]["version"], 2)
        with self.assertRaises(RuntimeError):
            self.write({**req, "request_id": "c" * 32})

    def test_transport_bounds_and_denied_actions(self):
        def dispatch(admin=False, data=None, suffix=""):
            path = urlsplit("/api/ap-availability" + suffix)
            return api.route(
                self.s,
                path,
                data,
                admin=admin,
                actor="actor",
                now=NOW,
                audit=lambda *a: None,
                controllers=("ctrl",),
            )[0]

        self.assertEqual(dispatch(suffix="?size=1&size=2"), 400)
        self.assertEqual(dispatch(data=json.dumps({"action": "diagnose"})), 403)
        self.assertEqual(dispatch(data="[]"), 400)
        self.assertEqual(dispatch(suffix="?view=settings"), 200)
        self.assertEqual(
            dispatch(
                True,
                json.dumps(
                    {
                        "action": "settings",
                        "version": 1,
                        "changes": {
                            "scopes": [
                                {
                                    "controllers": ["missing"],
                                    "scope": "s",
                                    "site": "site",
                                    "skew": 5,
                                    "uptime_verified": False,
                                }
                            ]
                        },
                        "reason": "bad",
                        "request_id": "e" * 32,
                    }
                ),
            ),
            400,
        )

    def test_invalid_scope_objects_are_not_persisted(self):
        for invalid in (
            None,
            True,
            "ctrl",
            {},
            [None],
            [{}],
            [{"controllers": [[]]}],
            [{"controllers": 42}],
        ):
            body = json.dumps(
                {
                    "action": "settings",
                    "version": 1,
                    "request_id": "g" * 32,
                    "reason": "check",
                    "changes": {"scopes": invalid},
                }
            )
            result = api.route(
                self.s,
                urlsplit(api.ROUTE),
                body,
                admin=True,
                actor="tester",
                now=NOW,
                audit=lambda *a: None,
                controllers=("ctrl",),
            )
            self.assertEqual(result[0], 400)
        self.assertEqual(self.read(view="settings")["version"], 1)

    def test_actor_notes_and_private_coverage_never_leak_to_operator(self):
        with self.s.write() as tx:
            tx.add(
                "coverage",
                "raw",
                dict(
                    at=NOW,
                    command="show ap active details",
                    controller="ctrl",
                    role="WLC_VERIFIED",
                    state="success",
                    generation="private",
                    raw="private",
                    host="192.0.2.8",
                ),
            )
            tx.add(
                "jobs",
                "job",
                dict(
                    at=NOW,
                    uid=UID,
                    incident="incident",
                    evidence_expired=True,
                    state="complete",
                    scope="east",
                    controller="ctrl",
                    actor="private",
                    summary=[dict(category="전원", confidence="보통", next="현장", raw="private")],
                ),
            )
        self.write({**self.action(state="working"), "reason": "private", "assignee": "private"})
        result = self.read(False, view="diagnostics")
        self.assertEqual(result["coverage"][0]["role"], "WLC_VERIFIED")
        self.assertEqual(self.read(False, view="diagnostics", controller="another")["jobs"], [])
        row = self.read(False, filter="queue")["rows"][0]
        detail = self.read(False, view="detail", ref=row["ref"])
        self.assertEqual(detail["causes"][0]["category"], "전원")
        for token in ("private", "192.0.2.8", "02:00:00"):
            self.assertNotIn(token, json.dumps([result, row, detail]))

    def test_offline_reader_and_expired_sample_are_non_mutating(self):
        from awqm.local_diagnostics import _ReadStore

        root = self.root / "empty"
        read_only = _ReadStore(root).stability
        result = api.query(read_only, {"view": "settings"}, admin=True, now=NOW)
        self.assertFalse(result["settings"]["enabled"])
        self.assertFalse(root.exists())
        with self.s.write() as tx:
            tx.put("watermarks", UID, {**tx.get("watermarks", UID), "state": "DOWN", "deadline": NOW})
        at_deadline = self.read(filter="DOWN")
        self.assertEqual(at_deadline["total"], 8)
        after = api.query(self.s, {"filter": "UNKNOWN"}, admin=True, now=NOW + 1)
        self.assertEqual(after["total"], 1)
        self.assertEqual(after["rows"][0]["reason"], "STALE")
        with self.s.read() as tx:
            self.assertEqual(tx.get("watermarks", UID)["state"], "DOWN")
        code, _ = api.route(
            self.s,
            urlsplit(api.ROUTE),
            json.dumps(self.action(state="ack")),
            admin=True,
            actor="admin",
            now=NOW,
            writable=False,
            audit=lambda *a: None,
            controllers=("ctrl",),
        )
        self.assertEqual(code, 409)

    def test_tls_session_csrf_expiry_and_role_change(self):
        from http.client import HTTPSConnection
        from ipaddress import IPv4Network
        from types import SimpleNamespace
        from urllib.parse import urlencode
        import ssl
        import threading
        import time
        from awqm.audit import AuditLog
        from tools.fixtures.https.auth import Auth
        from tools.fixtures.https.diagnostic_web import COOKIE, RestrictedTLS, handler_for
        from awqm.diagnostic_view import DiagnosticView
        from tools.fixtures.https.web_config import tls_context
        from tools.https_validation import certificate

        audit = AuditLog(self.root / "audit.db")
        auth = Auth(
            {"op": "operator", "admin": "admin"},
            lambda u, p: p == "fixture",
            audit_sink=audit.auth_event,
        )
        cert, key = certificate(self.root)
        cfg = SimpleNamespace(
            bind="127.0.0.1",
            port=0,
            networks=(IPv4Network("127.0.0.1/32"),),
            expires_at=time.time() + 86400,
        )
        view = DiagnosticView(self.store, lambda: NOW)
        targets = (SimpleNamespace(id="ctrl", ip="192.0.2.1"),)
        server = RestrictedTLS(cfg, handler_for(view, auth, audit, cfg, service_targets=targets),
                               tls_context(cert, key))
        cfg.authority = f"127.0.0.1:{server.server_port}"
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        trust = ssl.create_default_context(cafile=str(cert))

        def call(token, grant, csrf=None, body=None):
            conn = HTTPSConnection("127.0.0.1", server.server_port, context=trust, timeout=5)
            try:
                headers = {
                    "Cookie": COOKIE + "=" + token,
                    "Content-Type": "application/x-www-form-urlencoded",
                    "Origin": "https://" + cfg.authority,
                }
                if grant:
                    headers["X-AWQM-View"] = grant
                form = urlencode({"csrf": csrf, "payload": json.dumps(body)}) if body else None
                conn.request("POST" if body else "GET", api.ROUTE, body=form, headers=headers)
                response = conn.getresponse()
                response.read()
                return response.status
            finally:
                conn.close()

        operator = auth.login("op", "fixture")
        admin = auth.login("admin", "fixture")
        session = auth.session(admin)
        op = auth.session(operator)
        self.assertEqual(call("", None), 401)
        self.assertEqual(call(admin, None), 403)
        self.assertEqual(call(admin, op.view_id), 401)
        self.assertEqual(call(operator, op.view_id), 200)
        body = {
            "action": "settings",
            "request_id": "q" * 32,
            "version": 1,
            "reason": "longer",
            "changes": {"history_days": 101},
        }
        self.assertEqual(call(admin, session.view_id, "wrong", body), 403)
        self.assertEqual(call(operator, op.view_id, op.csrf, body), 403)
        self.assertEqual(call(admin, session.view_id, session.csrf, body), 200)
        self.assertEqual(
            call(admin, session.view_id, session.csrf, {**body, "request_id": "r" * 32}), 409
        )
        invalid = {**self.action(state="working"), "action": "snooze", "hours": 0}
        self.assertEqual(call(operator, op.view_id, op.csrf, invalid), 400)
        auth.set_roles({"op": "operator", "admin": "operator"})
        self.assertEqual(call(admin, session.view_id), 401)

    def test_desktop_rejects_legacy_monitor_activation_and_preserves_stored_settings(self):
        from types import SimpleNamespace
        from awqm.device_profiles import Profiles
        from awqm.device_web import DeviceWeb

        web = DeviceWeb(Profiles(self.root / "desktop"))
        self.addCleanup(web.close)
        web.dispatch(
            dict(
                action="configure",
                username="fixture",
                password="fixture",
                remember=False,
                hosts=["192.0.2.110"],
            )
        )
        ops = web.operations
        diag = ops.diagnostics
        diag._usage = lambda _: SimpleNamespace(total=500 * 2**30, free=100 * 2**30)
        profile = web.profiles.list()[0]

        def read():
            code, info = ops.dispatch({"source": api.ROUTE + "?view=settings"})
            self.assertEqual(code, 200)
            return info

        body = dict(
            action="settings",
            version=0,
            request_id="t" * 32,
            reason="test",
            changes={
                "scopes": [
                    dict(
                        controllers=[profile.id],
                        site="lab",
                        scope="lab",
                        skew=15,
                        uptime_verified=False,
                    )
                ],
                "history_days": 111,
                "auto": True,
                "deep": True,
            },
        )
        call = {"source": api.ROUTE, "fields": {"payload": json.dumps(body)}}
        self.assertFalse(read()["writable"])
        self.assertEqual(ops.dispatch(call)[0], 409)
        diag.open_writer(profile)
        try:
            self.assertTrue(read()["writable"])
            ledger = diag._runtime.engine.store.stability
            ledger.configure(dict(enabled=True, history_days=111), version=0, now=NOW,
                             actor="fixture", reason="legacy installation")
            self.assertFalse(ledger.enabled)
            self.assertTrue(read()["settings"]["enabled"])
            self.assertEqual(ops.dispatch(call), (403, {"error":"regular_collection_only"}))
            for action in ("settings", "quick_settings", "preview"):
                payload = json.dumps(dict(body, action=action, version=1))
                self.assertEqual(ops.dispatch({"source":api.ROUTE, "fields":{"payload":payload}})[0],403)
            self.assertFalse(read()["settings"]["auto"])
        finally:
            diag.close_writer()
        self.assertFalse(read()["writable"])
        self.assertEqual(read()["settings"]["history_days"], 111)
        web.handoff_pending = True
        self.assertEqual(ops.dispatch(call)[0], 503)

    def test_manual_diagnostic_scope_and_replay(self):
        config = dict(
            deep=True,
            scopes=[
                dict(site="site", scope="east", controllers=["ctrl"], skew=30, uptime_verified=False)
            ],
        )
        self.s.configure(config, version=1, actor="admin", reason="scope", now=NOW)
        with self.s.write() as tx:
            tx.put(
                "watermarks",
                UID,
                dict(tx.get("watermarks", UID), site="site", name="Test-01", deadline=NOW + 600),
            )
        action = self.action()
        action["action"] = "diagnose"
        with self.assertRaises(PermissionError):
            self.write(action, False)
        with self.assertRaises(RuntimeError):
            api.mutate(self.s, action, admin=True, actor="admin", now=NOW, controllers=("other",))
        self.assertEqual(self.write(action), self.write(action))
        with self.s.read() as tx:
            self.assertEqual(len(tx.rows("jobs")), 1)
        self.s.configure({"scopes": []}, version=2, actor="admin", reason="removed", now=NOW + 1)
        with self.assertRaises(RuntimeError):
            self.write({**self.action(), "action": "diagnose", "request_id": "g" * 32})

    def test_selected_owner_precedes_limits_and_operator_scope_is_masked(self):
        scope = "East-192.0.2.9"
        with self.s.write() as tx:
            tx.put("watermarks", UID, dict(tx.get("watermarks", UID), scope=scope))
            for i in range(82):
                owner = "other" if i else "ctrl"
                for table in ("coverage", "jobs", "notifications"):
                    tx.add(
                        table,
                        str(i),
                        {
                            "at": NOW - 82 + i,
                            "scope": scope,
                            "uid": "other" if i else UID,
                            "controller": owner,
                            "text": owner,
                            "state": "sent",
                        },
                    )
        self.assertEqual(self.read(view="overview", controller="ctrl")["alert"]["text"], "ctrl")
        self.assertNotIn("alert", self.read(view="overview", controller="missing"))
        diag = self.read(False, view="diagnostics", controller="ctrl")
        self.assertEqual([len(diag[k]) for k in ("coverage", "jobs")], [1, 1])
        rows = self.read(False, filter="repeat")
        detail = self.read(False, view="detail", ref=rows["rows"][0]["ref"])
        output = self.read(False, format="csv", snapshot=rows["snapshot"])
        self.assertNotIn("192.0.2.9", json.dumps([diag, rows, detail, output]))
        self.assertIn(scope, self.read(format="csv", snapshot=rows["snapshot"])["content"])

    def test_focus_requires_current_site_and_owner(self):
        from awqm.diagnostic_view import DiagnosticView

        view = DiagnosticView(self.store, lambda: NOW)
        view.rows = [{"id": "radio", "controller": "ctrl", "freshness": "observed"}]
        view.ap_index = {"radio": UID.replace("site:", "other:")}
        ref = self.read(filter="repeat")["rows"][0]["ref"]

        def shortcut():
            status, result = api.route(
                self.s,
                urlsplit(api.ROUTE + "?view=detail&ref=" + ref),
                None,
                admin=True,
                actor="admin",
                now=NOW,
                audit=lambda *a: None,
                controllers=("ctrl",),
                rf_view=view,
            )
            self.assertEqual(status, 200)
            return result["item"].get("ap_token")

        self.assertIsNone(shortcut())
        for row in view.rows:
            view.ap_index[row["id"]] = UID
            row["controller"] = "other"
        self.assertIsNone(shortcut())
        for row in view.rows:
            row["controller"] = "ctrl"
        self.assertEqual(shortcut(), view.token("obs-ap\0" + UID))
        for row in view.rows:
            row["freshness"] = "stale_or_unconfirmed"
        self.assertIsNone(shortcut())

    def test_t11_does_not_promote_owner_mismatch_or_conflicting_switch_port(self):
        from types import SimpleNamespace
        refs = [f"lab:02:00:00:00:00:{i:02x}" for i in range(1, 5)]
        sources, events, cases = {}, {}, {}
        for i, uid in enumerate(refs):
            case, event = f"case-{i}", f"event-{i}"
            owner = "WLC-A" if i < 2 else "WLC-B"
            sources[uid] = {"key":event, "incident":case, "segment":"initial"}
            cases[case] = {"uid":uid, "controller":owner, "started_at":NOW-50, "at":NOW-50}
            events[event] = {"uid":uid,"incident":case,"kind":"STATE_DOWN","segment":"initial",
                "site":"lab","scope":"synthetic","controller":owner,"chassis":"private-id",
                "port":f"1/1/{i+1}","at":NOW-20,"lldp_at":NOW-30}
        tables = {"events":events,"incidents":cases}
        access = SimpleNamespace(tx=SimpleNamespace(get=lambda table,key,default:tables[table].get(key,default)),
                                 allows=lambda owner, at: owner in ("WLC-A","WLC-B") and at<=NOW,windows=None)
        group = {"members":refs,"sources":sources,"site":"lab","scope":"synthetic","anchor":NOW-20}
        self.assertEqual(api._common_topology(access,group)["mapped_aps"],4)
        events["event-0"]["controller"] = "WLC-B"
        events["event-1"]["port"] = events["event-2"]["port"]
        topology = api._common_topology(access,group)
        self.assertEqual(topology["mapped_aps"],1)
        self.assertTrue(topology["partial"])
        self.assertFalse(topology["switches"][0]["shared"])
        self.assertFalse(topology["cause_confirmed"])
