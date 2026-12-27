"""Scoped desktop maintenance and the RF notification-only projection."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import unittest

from awqm.device_profiles import Profiles
from awqm.device_web import DeviceWeb
from awqm.diagnostic_exports import ExportDenied
from awqm.operations_overview import operator_notification_snapshot


class WlcPlannedMaintenanceRoutes(unittest.TestCase):
    def test_desktop_mutation_and_connection_alerts_are_isolated(self):
        with TemporaryDirectory() as root:
            profiles = Profiles(Path(root))
            profiles.configure_shared("fixture", "fixture", False, ["192.0.2.1", "192.0.2.2"])
            first, second = profiles.list()
            device = DeviceWeb(profiles)
            self.addCleanup(device.close)
            api = device.operations
            route = "/api/controller-planned-maintenance"
            fields = {"id": first.id, "mode": "1h"}
            mutate = lambda f:api.dispatch({"source":route, "fields":f})
            self.assertEqual(mutate({"id":"unsupported-slot","mode":"off"}), (404, {"error":"unknown_controller"}))
            with self.assertRaises(ValueError):
                mutate({**fields,"mode":"all"})
            with patch.object(api, "record", side_effect=OSError):
                with self.assertRaises(OSError):
                    mutate(fields)
                self.assertEqual(device.monitor.planned_maintenance_remaining(first),0)
            self.assertEqual(mutate(fields),(200,{"remaining_seconds":3600}))
            self.assertEqual(api.dispatch({"source":"/api/operations/settings-audit"}), (200, {
                "events":[{"at":api.audit_log().recent_settings()[0]["at"],"event":"wlc_planned_maintenance_1h"}]
            }))
            with self.assertRaises(ExportDenied):
                api.dispatch({"source":"/api/admin/settings-audit"})
            with self.assertRaises(ValueError):
                api.dispatch({"source":"/api/operations/settings-audit?kind=all"})
            self.assertEqual(api.dispatch({"source":route+"?id="+second.id}), (200,{"remaining_seconds":0}))
            first_state = {"status":"SSH 연결 실패","profile":first}
            second_state = {"status":"SSH 연결 실패","profile":second}
            device.monitored.update((first.id, second.id))
            device.alerts_enabled = True
            with patch.object(device.monitor, "state", side_effect={first.id:first_state,second.id:second_state}.get):
                self.assertEqual([r["id"] for r in device.poll_alerts()], [second.id])
                self.assertEqual(mutate({**fields,"mode":"off"}),(200,{"remaining_seconds":0}))
                self.assertEqual(device.poll_alerts(), []) # no replay of an old transition
                first_state["status"] = "인증 실패"
                self.assertEqual([r["id"] for r in device.poll_alerts()], [first.id])
            device.handoff_pending = True
            with self.assertRaises(ExportDenied):
                mutate(fields)
            self.assertEqual(device.monitor.planned_maintenance_remaining(first),0)

    def test_desktop_undo_is_bound_to_same_registered_trust_and_original_deadline(self):
        with TemporaryDirectory() as root:
            profiles=Profiles(Path(root))
            profiles.configure_shared("fixture","fixture",False,["192.0.2.1"])
            with profiles._database() as db:
                db.execute("INSERT INTO ssh_host_keys(host,port,fingerprint) VALUES(?,22,?)",
                           ("192.0.2.1","initial-key"))
            device=DeviceWeb(profiles)
            self.addCleanup(device.close)
            api=device.operations
            route="/api/controller-planned-maintenance"
            def post(**fields):
                return api.dispatch({"source":route,"fields":{"id":"WLC-1",**fields}})
            with patch("awqm.device_monitor.time.monotonic",return_value=100):
                self.assertEqual(post(mode="1h")[0],200)
            with patch("awqm.device_monitor.time.monotonic",return_value=200):
                status,body=post(mode="off",offer_undo="1")
                self.assertEqual(status,200)
                receipt=body["undo_receipt"]
                self.assertEqual(body["remaining_seconds"],0)
            with patch("awqm.device_monitor.time.monotonic",return_value=202):
                self.assertEqual(post(undo=receipt),(200,{"remaining_seconds":3498}))
                self.assertEqual(post(undo=receipt)[0],409)
                status,body=post(mode="off",offer_undo="1")
            with profiles._database() as db:
                db.execute("UPDATE ssh_host_keys SET fingerprint='new-key' WHERE host='192.0.2.1'")
            with patch("awqm.device_monitor.time.monotonic",return_value=203):
                self.assertEqual(post(undo=body["undo_receipt"])[0],409)
            self.assertEqual([r["event"] for r in api.audit_log().recent_settings()],[
                "wlc_planned_maintenance_off","wlc_planned_maintenance_undo",
                "wlc_planned_maintenance_off","wlc_planned_maintenance_1h"])

    def test_muted_stale_scope_does_not_block_another_controllers_alert(self):
        from hashlib import sha256
        class View:
            ap_index = {"R1":"P1","R2":"P2"}
            def token(self,name):
                return sha256(name.encode()).hexdigest()[:32]
        v = View()
        rows = [
            (dict(id="R1", controller="WLC1", observed_at=1, freshness="stale"), None, {}),
            (dict(id="R2", controller="WLC2", observed_at=103, freshness="observed"), None,
             {"status":"danger","complete_metrics":True}),
        ]
        states = {"WLC2":dict(strict_fresh=True, connected=True, observation_status="observed",
                             last_radio_success_at=103,last_db_commit_at=103,sample_radio_interval=15)}
        def snapshot(muted):
            return operator_notification_snapshot(v, rows, {"WLC1","WLC2"}, states, now=105,
                    available=True, publication_status="ok", muted=muted)
        self.assertIsNone(snapshot({"unknown"}))
        self.assertEqual(snapshot({"WLC1"}),{"samples":[[v.token("operator-notice-wlc\0WLC2"),103]],
                                           "danger":[v.token("obs-ap\0P2")]})
        self.assertIsNone(snapshot({"WLC1","WLC2"}))

    def test_service_write_requires_admin_scope_and_records_audit_before_setting(self):
        from http.client import HTTPSConnection
        from ipaddress import IPv4Network
        import json
        import ssl
        import threading
        import time
        from types import SimpleNamespace
        from urllib.parse import urlencode
        from awqm.audit import AuditLog
        from tools.fixtures.https.auth import Auth
        from awqm.diagnostic_view import DiagnosticView
        from tools.fixtures.https.diagnostic_web import RestrictedTLS, handler_for
        from awqm.storage import Store
        from tools.fixtures.https.web_config import WebConfig, cert_expiry, tls_context
        from awqm.worker import ControllerWorker
        from test_diagnostic_web import certificate

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            cert, key = certificate(root)
            config = SimpleNamespace(**vars(WebConfig(
                "127.0.0.1", "127.0.0.1:0", 0, (IPv4Network("127.0.0.1/32"),),
                "w1", cert, key, {}, cert_expiry(cert, "127.0.0.1"))))
            store = Store(root/"data", mode="diagnostic")
            view = DiagnosticView(store, time.time)
            audit = AuditLog(root/"audit.db")
            auth = Auth({"operator":"operator","admin":"admin"}, lambda _u,_p:True)
            workers = {name:ControllerWorker(name, lambda:None, clock=lambda:100) for name in ("w1","w2","other")}
            configs = [SimpleNamespace(id=name, ip="192.0.2."+str(i)) for i,name in enumerate(("w1","w2"),1)]
            with RestrictedTLS(config,handler_for(view,auth,audit,config,
                    workers=workers,service_targets=configs),tls_context(cert,key)) as server:
                config.authority = "127.0.0.1:"+str(server.server_port)
                thread = threading.Thread(target=server.serve_forever,daemon=True)
                thread.start()
                try:
                    context = ssl.create_default_context(cafile=str(cert))
                    tokens = {u:auth.login(u,"fixture") for u in ("operator","admin")}
                    def recent(user=None):
                        conn=HTTPSConnection("127.0.0.1",server.server_port,context=context,timeout=5)
                        try:
                            headers={"Cookie":"__Host-awqm_session="+tokens[user]} if user else {}
                            conn.request("GET","/api/admin/settings-audit",headers=headers)
                            response=conn.getresponse()
                            return response.status,response.getheader("Cache-Control"),response.read()
                        finally:
                            conn.close()
                    self.assertEqual(recent()[0],401)
                    self.assertEqual(recent("operator")[0],403)
                    probe_audit=AuditLog(root/"probe.db")
                    probe_audit.record("PRIVATE_TEST_USER","wlc_pause_requested","PRIVATE_TEST_TARGET")
                    with patch.object(audit,"recent_settings",probe_audit.recent_settings):
                        status,cache,body=recent("admin")
                    self.assertEqual(status,200)
                    self.assertIn("no-store",cache)
                    records=json.loads(body)["events"]
                    self.assertEqual(len(records),1)
                    self.assertEqual(set(records[0]),{"event","at"})
                    self.assertEqual(records[0]["event"],"wlc_pause_requested")
                    self.assertNotIn(b"PRIVATE_TEST",body)
                    def change(user="admin", id="w1", mode="4h", csrf=None, origin=None, *, undo=None, offer=False, token=None):
                        token = token or tokens[user]
                        fields={"id":id,"csrf":auth.session(token).csrf if csrf is None else csrf}
                        if undo is not None:fields["undo"]=undo
                        else:
                            fields["mode"]=mode
                            if offer:fields["offer_undo"]="1"
                        data = urlencode(fields)
                        conn = HTTPSConnection("127.0.0.1",server.server_port,context=context,timeout=5)
                        try:
                            conn.request("POST","/api/admin/controller-planned-maintenance",data,headers={
                                "Content-Type":"application/x-www-form-urlencoded",
                                "Origin":origin if origin is not None else "https://"+config.authority,
                                "Cookie":"__Host-awqm_session="+token})
                            response = conn.getresponse()
                            return response.status, response.read()
                        finally:
                            conn.close()
                    self.assertEqual(change(user="operator")[0],403)
                    self.assertEqual(change(csrf="not-authorized")[0],401)
                    self.assertEqual(change(origin="null")[0],403)
                    self.assertEqual(change(id="other")[0],404)
                    self.assertEqual(change(mode="always")[0],400)
                    with patch.object(audit,"record",side_effect=OSError):
                        self.assertEqual(change()[0],503)
                    self.assertEqual(workers["w1"].planned_maintenance_remaining(),0)
                    status, body = change()
                    self.assertEqual((status,json.loads(body)),(200,{"remaining_seconds":14400}))
                    self.assertEqual(workers["w2"].planned_maintenance_remaining(),0)
                    self.assertEqual(change(mode="off")[0],200)
                    self.assertEqual(workers["w1"].planned_maintenance_remaining(),0)
                    with audit._db() as db:
                        self.assertEqual(db.execute("SELECT event,target FROM audit ORDER BY id").fetchall(),
                                         [("wlc_planned_maintenance_4h","w1"),("wlc_planned_maintenance_off","w1")])
                    status,body=change(mode="1h",offer=True)
                    self.assertEqual(status,200)
                    self.assertRegex(json.loads(body)["undo_receipt"],r"^[a-f0-9]{32}$")
                    status,body=change(mode="off",offer=True)
                    self.assertEqual(status,200)
                    receipt=json.loads(body)["undo_receipt"]
                    self.assertEqual(change(user="operator",undo=receipt)[0],403)
                    self.assertEqual(change(undo=receipt,csrf="wrong")[0],401)
                    self.assertEqual(change(undo=receipt,id="w2")[0],409)
                    self.assertEqual(change(undo=receipt,token=auth.login("admin","fixture"))[0],409)
                    with patch.object(audit,"record",side_effect=OSError):
                        self.assertEqual(change(undo=receipt)[0],503)
                    self.assertEqual(workers["w1"].planned_maintenance_remaining(),0)
                    status,body=change(undo=receipt)
                    self.assertEqual((status,json.loads(body)),(200,{"remaining_seconds":3600}))
                    self.assertEqual(change(undo=receipt)[0],409)
                    self.assertEqual(audit.recent_settings()[0]["event"],"wlc_planned_maintenance_undo")
                finally:
                    server.shutdown()
                    thread.join(3)
                    store.close()
