"""Actual TLS proves Service host administration is distinct from remote web rights."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from threading import Thread
from types import SimpleNamespace
from http.client import HTTPSConnection
from ipaddress import IPv4Network
from urllib.parse import urlencode
import ssl,json,time

from test_diagnostic_web import certificate
from awqm.auth import Auth
from awqm.audit import AuditLog
from awqm.storage import Store
from awqm.diagnostic_view import DiagnosticView
from awqm.diagnostic_web import RestrictedTLS,handler_for
from awqm.web_config import WebConfig,cert_expiry,tls_context


class ServiceResetHttpAdmission(TestCase):
    def test_only_bound_web_admin_can_review_host_only_reset_scope(self):
        with TemporaryDirectory() as folder:
            root=Path(folder)
            c,k=certificate(root)
            store=Store(root/"data",mode="diagnostic")
            view=DiagnosticView(store,time.time)
            audit=AuditLog(root/"audit.db")
            auth=Auth({"admin":"admin","operator":"operator"},lambda u,p:p=="fixture",audit_sink=audit.auth_event)
            cfg=WebConfig("127.0.0.1","127.0.0.1:0",0,(IPv4Network("127.0.0.1/32"),),"fixture",c,k,{},cert_expiry(c,"127.0.0.1"))
            proxy=SimpleNamespace(**vars(cfg))
            service=SimpleNamespace(root=root,targets=())
            server=RestrictedTLS(proxy,handler_for(view,auth,audit,proxy,service_config=service),tls_context(c,k))
            proxy.authority=f"127.0.0.1:{server.server_port}"
            origin="https://"+proxy.authority
            thread=Thread(target=server.serve_forever,daemon=True);thread.start()
            trust=ssl.create_default_context(cafile=str(c))
            def req(method,path,headers=None,body=None):
                conn=HTTPSConnection("127.0.0.1",server.server_port,context=trust,timeout=5)
                try:
                    conn.request(method,path,body=body,headers=headers or {})
                    res=conn.getresponse();return res.status,dict(res.getheaders()),res.read()
                finally:conn.close()
            path="/api/admin/service-data-reset"
            def login(user):
                code,headers,_=req("POST","/auth/login",{"Origin":origin,"Content-Type":"application/x-www-form-urlencoded"},
                                   body=urlencode({"username":user,"password":"fixture"}))
                self.assertEqual(code,303)
                cookie=headers["Set-Cookie"].split(";",1)[0]
                session=auth.session(cookie.split("=",1)[1],touch=False)
                return {"Cookie":cookie,"X-AWQM-View":session.view_id}
            try:
                self.assertEqual(req("GET",path)[0],401)
                self.assertEqual(req("GET",path,login("operator"))[0],403)
                admin=login("admin")
                self.assertEqual(req("GET",path,{"Cookie":admin["Cookie"]})[0],403)
                self.assertEqual(req("GET",path+"?root=foreign",admin)[0],400)
                code,_,body=req("GET",path,admin)
                self.assertEqual(code,200)
                data=json.loads(body)
                self.assertEqual(data,{"scope":"service","shared":True,"host_admin_required":True,
                    "service_stop_required":True,"remote_execute":False,"available":False,
                    "modes":["history","full"]})
                self.assertNotIn(str(root),body.decode())
                self.assertEqual(req("POST",path,{**admin,"Origin":origin,"Content-Type":"application/x-www-form-urlencoded"},
                    body="scope=service&mode=full")[0],403)
                self.assertTrue((root/"data").exists())
            finally:
                server.shutdown();server.server_close();thread.join(5)
