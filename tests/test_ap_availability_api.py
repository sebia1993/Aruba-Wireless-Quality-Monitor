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
            tx.put("incidents", "incident", dict(at=NOW, uid=UID, incident="incident", state="open"))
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
        from awqm.auth import Auth
        from awqm.diagnostic_web import COOKIE, RestrictedTLS, handler_for
        from awqm.diagnostic_view import DiagnosticView
        from awqm.web_config import tls_context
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
        server = RestrictedTLS(cfg, handler_for(view, auth, audit, cfg), tls_context(cert, key))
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

    def test_desktop_active_writer_policy_and_restart(self):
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
            self.assertEqual(ops.dispatch(call)[0], 200)
            self.assertTrue(read()["settings"]["auto"])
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
