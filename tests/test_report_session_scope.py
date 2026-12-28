"""Real TLS export routes with independent browser sessions and controlled expiry."""
from http.client import HTTPSConnection
from ipaddress import IPv4Network
import json
from pathlib import Path
import ssl
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from urllib.parse import urlencode

from awqm.audit import AuditLog
from tools.fixtures.https.auth import Auth
from tools.fixtures.https.diagnostic_web import COOKIE, RestrictedTLS, handler_for
from tools.https_validation import certificate
from awqm.report_jobs import ReportJobs
from tools.fixtures.https.web_config import tls_context


class ReportSessionScopeTests(unittest.TestCase):
    def test_cl02_direct_and_queued_downloads_require_current_role_session_and_lifetime(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        audit = AuditLog(root / "audit.db")
        clock = [100.]
        auth = Auth({"admin":"admin","peer":"admin","op":"operator"}, lambda u,p:p=="fixture",
                    clock=lambda:clock[0], idle=300, audit_sink=audit.auth_event)
        cert, key = certificate(root)
        cfg = SimpleNamespace(bind="127.0.0.1",port=0,networks=(IPv4Network("127.0.0.1/32"),),
                              expires_at=time.time()+3600)
        def history(start,end,page,size):
            return {"available":True,"disclosure_floor":start,"disclosure_days":30,
                    "disclosure_limited":False,"page":page,"size":size,"next_page":None,"rows":[]}
        view = SimpleNamespace(cluster_transition_history=history)
        server = RestrictedTLS(cfg,handler_for(view,auth,audit,cfg),tls_context(cert,key))
        server.report_jobs.close()
        server.report_jobs = ReportJobs(clock=lambda:clock[0],ttl=10)
        cfg.authority = f"127.0.0.1:{server.server_port}"
        thread = threading.Thread(target=server.serve_forever,daemon=True)
        thread.start()
        self.addCleanup(thread.join,5)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        trust = ssl.create_default_context(cafile=str(cert))
        def request(method,path,token,form=None):
            headers = {"Cookie":COOKIE+"="+token} if token else {}
            if form is not None:
                headers.update({"Content-Type":"application/x-www-form-urlencoded","Origin":"https://"+cfg.authority})
            conn = HTTPSConnection("127.0.0.1",server.server_port,context=trust,timeout=5)
            try:
                conn.request(method,path,body=urlencode(form) if form else None,headers=headers)
                response = conn.getresponse()
                return response.status,response.read()
            finally:
                conn.close()
        owner, same_account, peer, op = [auth.login(name,"fixture") for name in ("admin","admin","peer","op")]
        for fmt in ("csv","html"):
            path = "/api/admin/cl02-history."+fmt+"?start=1&end=2"
            for token, code in ((None,401),(op,403),(peer,200)):
                self.assertEqual(request("GET",path,token)[0],code)
            direct_code, expected = request("GET",path,owner)
            self.assertEqual(direct_code,200)
            form = {"source":path,"csrf":auth.session(owner).csrf}
            def submit():
                code, raw = request("POST","/api/report-jobs",owner,form)
                self.assertEqual(code,202)
                return json.loads(raw)["id"]
            job = submit()
            status = "/api/report-jobs/status?id="+job
            download = "/api/report-jobs/download?id="+job
            for token, code in ((None,401),(same_account,404),(peer,404),(op,404)):
                for route in (status,download):
                    self.assertEqual(request("GET",route,token)[0],code)
            for _ in range(40):
                if json.loads(request("GET",status,owner)[1])["state"]=="ready":break
                time.sleep(.025)
            self.assertEqual(request("GET",download,owner),(200,expected))
            self.assertEqual(request("GET",download,owner)[0],404)
            expiring = submit()
            clock[0] += 11
            self.assertEqual(request("GET","/api/report-jobs/download?id="+expiring,owner)[0],404)
        job = submit()
        auth.set_roles({"admin":"operator","peer":"admin","op":"operator"})
        self.assertEqual(request("GET",path,owner)[0],401)
        self.assertEqual(request("GET","/api/report-jobs/download?id="+job,owner)[0],401)
        self.assertEqual(request("GET","/api/report-jobs/download?id="+job,peer)[0],404)
