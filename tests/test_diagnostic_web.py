import tempfile,unittest,time,threading,ssl,json,csv,io
from pathlib import Path
from datetime import datetime,timedelta,timezone
from ipaddress import IPv4Address,IPv4Network
from http.client import HTTPSConnection
from urllib.parse import urlencode
from types import SimpleNamespace
from unittest.mock import patch
from cryptography import x509
from cryptography.hazmat.primitives import serialization,hashes
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from tools.fixtures.https.auth import Auth,AuthBusy
from awqm.audit import AuditLog
from awqm.storage import Store
from awqm.model import Radio
from awqm.diagnostic_view import DiagnosticView
from tools.fixtures.https.diagnostic_web import RestrictedTLS,handler_for,CoordinatedVerifier
from tools.fixtures.https.web_config import WebConfig,cert_expiry,load_web_config, tls_context
from awqm.scheduler import Protection
from awqm.manual_jobs import ManualReservations
from test_manual_jobs import Worker

def certificate(root,hostname="127.0.0.1"):
    key=rsa.generate_private_key(public_exponent=65537,key_size=2048)
    name=x509.Name([x509.NameAttribute(NameOID.COMMON_NAME,"AWQM fixture")])
    now=datetime.now(timezone.utc)
    cert=(x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
          .serial_number(x509.random_serial_number()).not_valid_before(now-timedelta(minutes=5))
          .not_valid_after(now+timedelta(days=1))
          .add_extension(x509.SubjectAlternativeName([x509.IPAddress(IPv4Address(hostname))]),False)
          .sign(key,hashes.SHA256()))
    p=root/"cert.pem";k=root/"key.pem"
    p.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    k.write_bytes(key.private_bytes(serialization.Encoding.PEM,serialization.PrivateFormat.PKCS8,serialization.NoEncryption()))
    return p,k

def radio(t):
    return Radio("site:02:00:00:00:00:01:0","site:02:00:00:00:00:01","DEMO-AP","w1","5GHz",44,t,90,5,-94,
                 source="aos8-cli-unvalidated")

class DiagnosticViewTests(unittest.TestCase):
    def test_masking_and_stale(self):
        with tempfile.TemporaryDirectory() as root:
            s=Store(root,mode="diagnostic");r=radio(100);s.save(r);t=[100]
            view=DiagnosticView(s,lambda:t[0],key=b"fixture")
            view.publish({"coherent_controllers":1,"expected_controllers":1},[(r.radio_id,100)])
            page=view.page()
            self.assertEqual(page["rows"][0]["freshness"],"observed")
            self.assertNotIn(r.radio_id,json.dumps(page))
            self.assertEqual(page["rows"][0]["quality"],"unvalidated")
            token=page["rows"][0]["id"]
            report=view.history(token,0,101)
            self.assertNotIn("02:00:00:00:00:01",json.dumps(report))
            self.assertEqual(report["count"],1)
            self.assertEqual(report["mode"],"diagnostic")
            t[0]=121
            self.assertIsNone(view.page()["coherent_controllers"])
            self.assertEqual(view.page()["rows"][0]["freshness"],"stale_or_unconfirmed")
            t[0]=99
            self.assertFalse(view.page()["available"])
    def test_shared_auth_gate(self):
        p=Protection();p.cpu(20,1)
        w=SimpleNamespace(lock=threading.Lock(),schedule=SimpleNamespace(protection=p,paused=False),clock=lambda:1,session=object(),blocked=None)
        gate=SimpleNamespace(lock=threading.Lock())
        stop=threading.Event()
        calls=[]
        v=CoordinatedVerifier(w,gate,lambda u,p:calls.append(u) or True,stop)
        with w.lock:
            with self.assertRaises(AuthBusy):v("op","fixture")
        self.assertEqual(calls,[])
        self.assertTrue(v("op","fixture"))
        p.cpu(85,1)
        with self.assertRaises(AuthBusy):v("op","fixture")
        self.assertEqual(calls,["op"])
        p.cpu(20,2);p.cpu(20,3);p.cpu(20,4)
        w.clock=lambda:4
        p.account(-130,4)
        with self.assertRaises(AuthBusy):v("op","fixture")
        self.assertEqual(calls,["op"])

class WebConfigTests(unittest.TestCase):
    def test_explicit_config(self):
        with tempfile.TemporaryDirectory() as root:
            p=Path(root);(p/"config").mkdir();(p/"secrets").mkdir()
            c,k=certificate(p/"secrets")
            cfg=SimpleNamespace(root=p,targets=[SimpleNamespace(id="w1",username="collector")])
            f=p/"config/web.json"
            self.assertIsNone(load_web_config(cfg))
            d={"version":1,"enabled":True,"authorized":True,"bind":"127.0.0.1","hostname":"127.0.0.1",
               "port":8443,"allowed_cidrs":["127.0.0.1/32"],"auth_controller":"w1",
               "cert":"secrets/cert.pem","key":"secrets/key.pem","roles":{"op":"operator"}}
            f.write_text(json.dumps(d))
            self.assertEqual(load_web_config(cfg).authority,"127.0.0.1:8443")
            for update in ({"bind":"0.0.0.0"},{"hostname":"wrong.example"},{"allowed_cidrs":["0.0.0.0/0"]},
                           {"roles":{"collector":"admin"}},{"auth_controller":"other"},{"authorized":False}):
                f.write_text(json.dumps({**d,**update}))
                with self.assertRaises(ValueError):load_web_config(cfg)

class DiagnosticHTTPTests(unittest.TestCase):
    def test_authenticated_read_and_export(self):
        with tempfile.TemporaryDirectory() as root:
            p=Path(root);c,k=certificate(p);t=int(time.time())
            from awqm.quality_ledger import QualityLedger
            from awqm.aos8 import ControllerSnapshot
            s=Store(p/"data",mode="diagnostic");ledger=QualityLedger(s)
            from dataclasses import replace
            for at in (t-1440,t-1260,t-1080,t-900,t-720,t-540):
                prior_radio=replace(radio(at),utilization=90 if at<=t-1080 else 20)
                s.save(prior_radio)
                prior_snap=ControllerSnapshot("w1",at,[],[],[],field_tag="test-attestation",
                    field_until=t+3600,field_connection="test-session",field_profile="safe")
                prior_quality=ledger.evaluate([prior_radio],[prior_snap],at,{prior_radio.radio_id:at})
            for at in (t-360,t-180,t):
                r=radio(at);s.save(r)
                snap=ControllerSnapshot("w1",at,[],[],[],field_tag="test-attestation",
                    field_until=t+3600,field_connection="test-session",field_profile="safe")
                quality=ledger.evaluate([r],[snap],at,{r.radio_id:at})
            # Keep observation age deterministic across a long sequence of HTTPS requests.
            view=DiagnosticView(s,lambda:t,incidents=ledger.incidents)
            view.publish({"coherent_controllers":1},[(r.radio_id,t)],quality=quality)
            audit=AuditLog(p/"audit.db")
            auth_time=[1000.0]
            auth=Auth({"op":"operator","admin":"admin"},lambda u,p:p=="fixture",
                      clock=lambda:auth_time[0],audit_sink=audit.auth_event)
            cfg=WebConfig("127.0.0.1","127.0.0.1:0",0,(IPv4Network("127.0.0.1/32"),),"w1",c,k,{},cert_expiry(c,"127.0.0.1"))
            from dataclasses import replace
            # Handler uses a separate mutable config proxy for the ephemeral test port.
            proxy=SimpleNamespace(**vars(cfg))
            worker=Worker(lambda:t)
            from awqm.live_clients import ClientApproval
            from awqm.field_validation import Approval
            worker.field_approval=Approval("w1","192.0.2.1","model","8.10.0.24","key",t-1000,t+3600,"tag")
            worker.client_approval=ClientApproval("tag",t-1000,t+3600,False)
            manual=ManualReservations(view,{"w1":worker},audit,threading.Event(),lambda:t)
            from tools.fixtures.https.operations import Operations
            operations=Operations(p/"ops.db",("w1",),"fixture")
            server=RestrictedTLS(proxy,handler_for(view,auth,audit,proxy,manual,operations,
                maintenance_status=lambda:{"available":True,"retention_enabled":False,"policy_editable":False}),tls_context(c,k))
            proxy.authority=f"127.0.0.1:{server.server_port}"
            self.assertFalse(server.verify_request(None,("192.0.2.10",1234)))
            thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
            trust=ssl.create_default_context(cafile=str(c));origin="https://"+proxy.authority
            def req(method,path,body=None,headers=None):
                con=HTTPSConnection("127.0.0.1",server.server_port,context=trust,timeout=5)
                try:
                    con.request(method,path,body=body,headers=headers or {})
                    resp=con.getresponse();return resp.status,dict(resp.getheaders()),resp.read()
                finally:con.close()
            try:
                login_status,login_headers,_=req("GET","/")
                self.assertEqual(login_status,200)
                self.assertEqual(login_headers["Referrer-Policy"],"same-origin")
                api_status,api_headers,_=req("GET","/api/radios?q=&page=1")
                self.assertEqual(api_status,401)
                preset_path="/api/manual-jobs/preset?preset=ap_diagnose&id="
                self.assertEqual(req("GET",preset_path+"a"*32)[0],401)
                self.assertEqual(req("GET","/api/ap-radios?id="+"a"*32+"&page=1")[0],401)
                self.assertEqual(api_headers["Referrer-Policy"],"no-referrer")
                iq=urlencode({"page":1,"status":"all","start":t-86400,"end":t+1})
                cutoff_path="/api/incidents/as-of?"+urlencode({"at":t-1000,"status":"open","page":1})
                self.assertEqual(req("GET",cutoff_path)[0],401)
                self.assertEqual(req("GET","/api/incidents?"+iq)[0],401)
                self.assertEqual(req("GET","/",headers={"Host":"invalid.example"})[0],403)
                body=urlencode({"username":"op","password":"fixture"})
                form={"Content-Type":"application/x-www-form-urlencoded","Origin":origin}
                self.assertEqual(req("POST","/auth/login",body,{"Content-Type":form["Content-Type"]})[0],403)
                for foreign in ("null","https://untrusted.example"):
                    self.assertEqual(req("POST","/auth/login",body,{**form,"Origin":foreign})[0],403)
                self.assertEqual(len(auth.sessions),0)
                status,headers,_=req("POST","/auth/login",body,form)
                self.assertEqual(status,303)
                cookie=headers["Set-Cookie"].split(";",1)[0]
                self.assertIn("Secure",headers["Set-Cookie"])
                h={"Cookie":cookie}
                # Authenticated shared-service sessions never resolve local desktop capture routes.
                self.assertEqual(req("GET","/local-capture.js",headers=h)[0],404)
                self.assertEqual(req("GET","/api/desktop/local-capture",headers=h)[0],404)
                self.assertEqual(req("POST","/api/desktop/local-capture","{}",{**h,"Origin":origin,
                    "Content-Type":"application/json","X-AWQM-Settings":"fixture"})[0],404)
                code,_,as_of=req("GET",cutoff_path,headers=h)
                self.assertEqual(code,200)
                past=json.loads(as_of)
                self.assertEqual(past["as_of"],t-1000)
                self.assertEqual(len(past["rows"]),1)
                self.assertEqual(past["rows"][0]["state"],"PERSISTENT")
                self.assertIsNone(past["rows"][0]["ended_at"])
                self.assertLessEqual(past["rows"][0]["last_at"],t-1000)
                self.assertNotIn(r.radio_id,as_of.decode())
                for when in (t+1000,t-366*86400):
                    self.assertEqual(req("GET","/api/incidents/as-of?"+urlencode({"at":when,"page":1,"status":"all"}),headers=h)[0],400)
                with patch.object(audit,"record",side_effect=OSError):
                    self.assertEqual(req("GET",cutoff_path,headers=h)[0],503)
                page_status,page_headers,page_body=req("GET","/",headers=h)
                self.assertEqual(page_status,200)
                self.assertEqual(page_headers["Referrer-Policy"],"same-origin")
                self.assertIn("form-action 'self'",page_headers["Content-Security-Policy"])
                self.assertIn('id="theme-toggle"',page_body.decode())
                self.assertIn('id="ws-status"',page_body.decode())
                css_status,_,css_body=req("GET","/diagnostic.css",headers=h)
                self.assertEqual(css_status,200)
                self.assertIn(':root[data-theme="dark"]',css_body.decode())
                self.assertIn(':root[data-theme="light"]',css_body.decode())
                status,_,data=req("GET","/api/radios?q=&page=1",headers=h)
                self.assertEqual(status,200)
                self.assertNotIn(r.radio_id,data.decode())
                row=json.loads(data)["rows"][0]
                code,preset_headers,preset_raw=req("GET",preset_path+row["id"],headers=h)
                self.assertEqual(code,200)
                self.assertEqual(preset_headers["Cache-Control"],"no-store")
                preset=json.loads(preset_raw)
                self.assertEqual((preset["preset"],preset["tier"],preset["read_only"]),("ap_diagnose","static",True))
                self.assertNotIn(r.radio_id,preset_raw.decode())
                self.assertEqual(req("GET",preset_path+row["id"]+"&command=show+version",headers=h)[0],400)
                self.assertEqual(manual.list("op")["total"],0)
                with patch.object(audit,"record",side_effect=OSError):
                    self.assertEqual(req("GET",preset_path+row["id"],headers=h)[0],503)
                for kind,base in (("radios","q=DEMO&page=1"),("clients","q=DEMO&page=1"),("incidents",iq)):
                    path="/api/"+kind+"?"+base
                    self.assertEqual(req("GET",path+"&controller=w1&band=5GHz")[0],401)
                    status,_,raw=req("GET",path+"&controller=w1&band=5GHz",headers=h)
                    self.assertEqual(status,200)
                    result=json.loads(raw)
                    if kind=="radios":self.assertEqual(result["total"],1)
                    if kind=="incidents":self.assertGreaterEqual(result["total"],1)
                    status,_,raw=req("GET",path+"&controller=w10&band=5GHz",headers=h)
                    self.assertEqual(status,200)
                    self.assertEqual(json.loads(raw)["total"],0)
                    for invalid in ("&controller=w1&controller=w10","&band=bad","&controller="+("a"*65)):
                        self.assertEqual(req("GET",path+invalid,headers=h)[0],400)
                radio_filter="/api/radios?q=DEMO&page=1&controller=w1&band=5GHz&freshness="
                self.assertEqual(req("GET",radio_filter+"observed")[0],401)
                for freshness,total in (("observed",1),("stale_or_unconfirmed",0)):
                    status,_,raw=req("GET",radio_filter+freshness,headers=h)
                    self.assertEqual(status,200)
                    self.assertEqual(json.loads(raw)["total"],total)
                for invalid in ("down","normal","observed&freshness=observed"):
                    self.assertEqual(req("GET",radio_filter+invalid,headers=h)[0],400)
                self.assertEqual(req("GET","/api/clients?q=DEMO&page=1&freshness=observed",headers=h)[0],400)
                policy="/api/radios?q=DEMO&page=1&controller=w1&band=5GHz&risk_status="
                self.assertEqual(req("GET",policy+"PERSISTENT")[0],401)
                for state,total in (("PERSISTENT",1),("UNKNOWN",0),("NORMAL",0)):
                    status,_,raw=req("GET",policy+state,headers=h)
                    self.assertEqual(status,200)
                    result=json.loads(raw)
                    self.assertEqual(result["total"],total)
                    self.assertTrue(all(x["risk_status"]==state for x in result["rows"]))
                for invalid in ("down","normal","PERSISTENT&risk_status=UNKNOWN"):
                    self.assertEqual(req("GET",policy+invalid,headers=h)[0],400)
                self.assertEqual(req("GET","/api/clients?q=DEMO&page=1&risk_status=UNKNOWN",headers=h)[0],400)
                for lifecycle in ("open","closed"):
                    status,_,raw=req("GET","/api/incidents?"+iq.replace("status=all","status="+lifecycle)+"&controller=w1&band=5GHz",headers=h)
                    self.assertEqual(status,200)
                    result=json.loads(raw)
                    self.assertGreaterEqual(result["total"],1)
                    self.assertTrue(all((x["ended_at"] is None)==(lifecycle=="open") for x in result["rows"]))
                ap_query=urlencode({"id":row["id"],"page":1})
                status,_,raw=req("GET","/api/ap-radios?"+ap_query,headers=h)
                self.assertEqual(status,200)
                group=json.loads(raw)
                self.assertTrue(group["identity_available"])
                self.assertRegex(group["group_id"],r"^[0-9a-f]{32}$")
                self.assertNotEqual(group["group_id"],row["id"])
                self.assertEqual([x["id"] for x in group["rows"]],[row["id"]])
                self.assertNotIn(r.ap_id,raw.decode())
                self.assertEqual(req("GET","/api/ap-radios?"+urlencode({"id":r.radio_id,"page":1}),headers=h)[0],400)
                self.assertEqual(req("GET","/api/ap-radios?"+ap_query+"&extra=1",headers=h)[0],400)
                self.assertEqual(req("GET","/api/ap-radios?id="+"a"*32+"&page=0",headers=h)[0],400)
                q=urlencode({"id":row["id"],"start":t-10,"end":t+1})
                status,_,data=req("GET","/api/history.csv?"+q,headers=h)
                self.assertEqual(status,200)
                self.assertIn("diagnostic",data.decode("utf-8-sig"))
                report_url="/api/history.csv?"+q
                csrf=auth.session(cookie.split("=",1)[1],touch=False).csrf
                def queue_export(source,proof=csrf):
                    return req("POST","/api/report-jobs",urlencode({"source":source,"csrf":proof}),{**h,**form})
                self.assertEqual(queue_export(report_url,"invalid")[0],403)
                self.assertEqual(queue_export("https://outside.invalid"+report_url)[0],400)
                self.assertEqual(queue_export("/api/admin/cl02-history.csv?start=1&end=2")[0],403)
                job_status,_,job_body=queue_export(report_url)
                self.assertEqual(job_status,202)
                receipt=json.loads(job_body)["id"]
                poll_path="/api/report-jobs/status?id="+receipt
                file_path="/api/report-jobs/download?id="+receipt
                self.assertEqual(req("GET",poll_path)[0],401)
                for _ in range(50):
                    if json.loads(req("GET",poll_path,headers=h)[2])["state"]=="ready":break
                    time.sleep(.03)
                self.assertEqual(json.loads(req("GET",poll_path,headers=h)[2])["state"],"ready")
                with patch.object(audit,"record",side_effect=OSError):
                    self.assertEqual(req("GET",file_path,headers=h)[0],503)
                file_status,file_headers,file_body=req("GET",file_path,headers=h)
                self.assertEqual((file_status,file_body),(200,data))
                self.assertIn('filename="awqm-diagnostic-history.csv"',file_headers["Content-Disposition"])
                self.assertEqual(req("GET",file_path,headers=h)[0],404)
                self.assertNotIn("02:00:00:00:00:01",data.decode("utf-8-sig"))
                exported=list(csv.DictReader(io.StringIO(data.decode("utf-8-sig"))))
                self.assertTrue(exported)
                self.assertTrue(all(x["record_type"]=="observation" and
                                    x["query_radio_token"]==row["id"] and
                                    x["coverage_scope"]=="returned_rows_only" for x in exported))
                empty_q=urlencode({"id":row["id"],"start":t+100,"end":t+101})
                status,_,data=req("GET","/api/history.csv?"+empty_q,headers=h)
                self.assertEqual(status,200)
                empty_rows=list(csv.DictReader(io.StringIO(data.decode("utf-8-sig"))))
                self.assertEqual(len(empty_rows),1)
                self.assertEqual(empty_rows[0]["record_type"],"query_metadata")
                self.assertEqual(empty_rows[0]["returned_rows"],"0")
                self.assertEqual(empty_rows[0]["observed_at"],"")
                self.assertEqual(empty_rows[0]["service_impact"],"unverified")
                self.assertEqual(req("GET","/api/admin/status",headers=h)[0],403)
                self.assertEqual(req("GET","/api/admin/collection",headers=h)[0],403)
                self.assertEqual(req("GET","/api/admin/collection")[0],401)
                history_query = urlencode({"controller":"w1","command":"D07","start":t-10,"end":t+1})
                history_path = "/api/admin/selected-history?" + history_query
                self.assertEqual(req("GET",history_path)[0],401)
                self.assertEqual(req("GET",history_path,headers=h)[0],403)
                admin_token=auth.login("admin","fixture")
                admin_h={"Cookie":"__Host-awqm_session="+admin_token}
                association_path="/api/association-history/search"
                search_form={"id":"","page":"1","q":"DEMO","ssid":"private-network-filter",
                             "controller":"w1","band":"5GHz","start":"","end":"","csrf":auth.session(admin_token).csrf}
                for request_headers,expected in ((form,401),({**form,**h},403),({**form,**admin_h},200)):
                    code,_,response=req("POST",association_path,urlencode(search_form),request_headers)
                    self.assertEqual(code,expected)
                    self.assertNotIn(b"private-network-filter",response)
                    synthetic_mac = "02:00:00:10:20:30"
                    code,_,response=req("POST",association_path,urlencode(search_form|{"id":synthetic_mac}),request_headers)
                    self.assertEqual(code,expected)
                    self.assertNotIn(synthetic_mac.encode(),response)
                self.assertEqual(req("POST",association_path,urlencode(search_form|{"csrf":"bad"}),{**form,**admin_h})[0],401)
                with audit._db() as db:
                    self.assertEqual(db.execute("SELECT DISTINCT target FROM audit WHERE event='association_history'").fetchall(),[(None,)])
                inventory_path="/api/admin/radio-inventory/search"
                inventory_form={"csrf":auth.session(admin_token).csrf,"q":"","page":"1","size":"8","controller":"",
                                "band":"","freshness":"","risk_status":"","ip":"192.0.2.15","group":"private-ap-group"}
                for request_headers,expected in ((form,401),({**form,**h},403),({**form,**admin_h},200)):
                    code,_,response=req("POST",inventory_path,urlencode(inventory_form),request_headers)
                    self.assertEqual(code,expected)
                    self.assertNotIn(b"private-ap-group",response)
                    self.assertNotIn(b"192.0.2.15",response)
                self.assertEqual(req("POST",inventory_path,urlencode(inventory_form|{"csrf":"bad"}),{**form,**admin_h})[0],401)
                with audit._db() as db:
                    self.assertEqual(db.execute("SELECT target FROM audit WHERE event='ap_inventory_search'").fetchall(),[(None,)])
                status,_,raw=req("GET",history_path,headers=admin_h)
                self.assertEqual(status,200)
                self.assertEqual(json.loads(raw),{"enabled":False,"rows":[],"next_cursor":None})
                cl02_path="/api/admin/cl02-history?"+urlencode({"start":t-10,"end":t+1})
                self.assertEqual(req("GET",cl02_path)[0],401)
                self.assertEqual(req("GET",cl02_path,headers=h)[0],403)
                status,headers,raw=req("GET",cl02_path,headers=admin_h)
                self.assertEqual(status,200)
                self.assertEqual(headers["Cache-Control"],"no-store")
                self.assertFalse(json.loads(raw)["available"])
                for fmt in ("csv","html"):
                    export_path=cl02_path.replace("-history?","-history."+fmt+"?")
                    self.assertEqual(req("GET",export_path)[0],401)
                    self.assertEqual(req("GET",export_path,headers=h)[0],403)
                    self.assertEqual(req("GET",export_path,headers=admin_h)[0],503)
                from awqm.cluster_transition_archive import ClusterTransitionArchive
                cl02=ClusterTransitionArchive(s)
                empty={"normal_to_normal":0,"normal_to_risk":0,"risk_to_normal":0,"risk_to_risk":0}
                comparison={"code":"CL02","status":"comparison_observation",
                    "verified":False,"cause_assessment":"withheld_epoch_change","service_impact":"unverified",
                    "prior_start":t-2,"prior_end":t-2,"current_start":t-1,"current_end":t-1,
                    "valid_until":t+60,"comparison_coverage":{"scope":"accepted_radio_records_only",
                    **{name:0 for name in ("prior_accepted_radio_count","current_accepted_radio_count",
                    "prior_only_radio_count","current_only_radio_count","incompatible_radio_count",
                    "ambiguous_radio_count","comparable_radio_count")}},
                    "comparison_outcomes":{"aac_changed":empty,"aac_unchanged":empty},
                    "private_extension":"PRIVATE-CL02"}
                with patch("awqm.cluster_transition_archive.shutil.disk_usage",
                           return_value=SimpleNamespace(free=100*10**9,total=200*10**9)):
                    self.assertEqual(cl02.record(comparison,t),"recorded")
                status,_,raw=req("GET",cl02_path,headers=admin_h)
                self.assertEqual(status,200)
                self.assertEqual(len(json.loads(raw)["rows"]),1)
                self.assertNotIn("PRIVATE-CL02",raw.decode())
                csv_path=cl02_path.replace("-history?","-history.csv?")
                html_path=cl02_path.replace("-history?","-history.html?")
                status,headers,raw=req("GET",csv_path,headers=admin_h)
                self.assertEqual(status,200)
                self.assertEqual(headers["Cache-Control"],"no-store")
                self.assertIn("awqm-cl02-history-page.csv",headers["Content-Disposition"])
                self.assertNotIn(b"PRIVATE-CL02",raw)
                exported=list(csv.DictReader(io.StringIO(raw.decode("utf-8-sig"))))
                self.assertEqual([r["record_type"] for r in exported],["page_metadata","receipt"])
                self.assertEqual(exported[0]["page_rows"],"1")
                self.assertEqual(exported[1]["snapshot"],"False")
                self.assertEqual(exported[1]["service_impact"],"unverified")
                self.assertEqual(exported[1]["aac_changed_normal_to_risk"],"0")
                self.assertEqual(exported[1]["comparable_radio_count"],"0")
                status,headers,raw=req("GET",html_path,headers=admin_h)
                self.assertEqual(status,200)
                self.assertIn("awqm-cl02-history-page.html",headers["Content-Disposition"])
                self.assertNotIn(b"PRIVATE-CL02",raw)
                self.assertIn(b"withheld_epoch_change",raw)
                self.assertIn(b"comparable_radio_count",raw)
                status,_,raw=req("GET",csv_path+"&page=2",headers=admin_h)
                self.assertEqual(status,200)
                exported=list(csv.DictReader(io.StringIO(raw.decode("utf-8-sig"))))
                self.assertEqual(len(exported),1)
                self.assertEqual(exported[0]["record_type"],"page_metadata")
                self.assertEqual(exported[0]["page_rows"],"0")
                self.assertEqual(req("GET",csv_path+"&size=21",headers=admin_h)[0],400)
                with patch.object(audit,"record",side_effect=RuntimeError("fixture audit failure")):
                    self.assertEqual(req("GET",csv_path,headers=admin_h)[0],503)
                self.assertEqual(req("GET",cl02_path+"&size=21",headers=admin_h)[0],400)
                self.assertEqual(req("GET",cl02_path+"&start=0",headers=admin_h)[0],400)
                with audit._db() as db:
                    self.assertEqual(db.execute("SELECT DISTINCT target FROM audit WHERE event='cl02_history'").fetchall(),[(None,)])
                    self.assertEqual(db.execute("SELECT DISTINCT event,target FROM audit WHERE event IN ('cl02_csv','cl02_html') ORDER BY event").fetchall(),
                                     [("cl02_csv",None),("cl02_html",None)])
                status,_,raw=req("GET","/api/admin/status",headers=admin_h)
                self.assertEqual(status,200)
                self.assertEqual(json.loads(raw)["selected_history_capacity"],{"enabled":False,"available":False})
                self.assertEqual(json.loads(raw)["configured_role_counts"],{"admin":1,"operator":1})
                for days,level in ((31,"normal"),(30.5,"normal"),(30,"warning"),(8,"warning"),
                                   (7.5,"warning"),(7,"urgent"),(1,"urgent"),(0,"expired")):
                    with self.subTest(expiry_days=days), patch("tools.fixtures.https.diagnostic_web.time.time",return_value=t):
                        proxy.expires_at=t+days*86400
                        if days==0:
                            from tools.fixtures.https.diagnostic_web import certificate_status
                            self.assertEqual(certificate_status(proxy.expires_at,t)["certificate_warning_level"],"expired")
                            self.assertFalse(server.verify_request(None,("127.0.0.1",1234)))
                            continue
                        code,_,response=req("GET","/api/admin/status",headers=admin_h)
                        self.assertEqual(code,200)
                        status_info=json.loads(response)
                        self.assertEqual(status_info["certificate_warning"],days<=30)
                        self.assertEqual(status_info["certificate_warning_level"],level)
                proxy.expires_at=cfg.expires_at
                from awqm.selected_history import SelectedHistory, Receipt, PORT, ARM
                archive=SelectedHistory(s)
                view.selected_history=archive
                view.selected_controllers=frozenset(("w1",))
                private_binding="a"*64
                payload={"schema":1,"controller":"w1","command":PORT,"received_at":t,
                         "source":"selected-cli-unvalidated","ap_binding":private_binding,
                         "measurement_start":None,"measurement_end":None,"counter_epoch":None,
                         "connection":"PRIVATE-CONNECTION","observation":{
                             "ap_name":"PRIVATE-AP","received_at":t,"field_validated":False,
                             "sample_time_verified":False,"row_count_verified":False,
                             "physical_uplink_verified":False,"ports":[
                                 {"port":0,"admin":"enabled","oper":"up","speed_mbps":2500,
                                  "duplex":"full","tx_packets":"0","tx_bytes":"18446744073709551615",
                                  "rx_packets":None,"rx_bytes":"300","stp":"PRIVATE-STP"}]}}
                # Preserve the first legacy receipt and exercise a current
                # explicit boundary hint through the authenticated paged API.
                archive.save(Receipt("1"*32,"w1",PORT,t,json.dumps(payload)))
                explicit_payload={**payload,"observation":{**payload["observation"],
                    "ports":[{**payload["observation"]["ports"][0],
                              "counter_boundary_hint":"reported_decrease"}]}}
                archive.save(Receipt("2"*32,"w1",PORT,t,json.dumps(explicit_payload)))
                old_at=t-31*86400
                old_payload={**payload,"received_at":old_at,
                             "observation":{**payload["observation"],"received_at":old_at}}
                archive.save(Receipt("4"*32,"w1",PORT,old_at,json.dumps(old_payload)))
                old_path="/api/admin/selected-history?"+urlencode(
                    {"controller":"w1","command":"D07","start":old_at,"end":old_at+1})
                status,headers,raw=req("GET",old_path,headers=admin_h)
                self.assertEqual(status,200)
                self.assertEqual(headers["Cache-Control"],"no-store")
                old_page=json.loads(raw)
                self.assertEqual(old_page["rows"],[])
                self.assertTrue(old_page["disclosure_limited"])
                self.assertIsNone(old_page["next_cursor"])
                self.assertNotIn("ap_token",raw.decode())
                self.assertEqual(len(archive.query("w1",PORT,old_at,old_at+1)[0]),1)
                self.assertEqual(old_page["disclosure_days"],30)
                short_at=t-8*86400
                short_payload={**payload,"received_at":short_at,
                    "observation":{**payload["observation"],"received_at":short_at}}
                archive.save(Receipt("5"*32,"w1",PORT,short_at,json.dumps(short_payload)))
                short_path="/api/admin/selected-history?"+urlencode(
                    {"controller":"w1","command":"D07","start":short_at,"end":short_at+1})
                self.assertEqual(len(json.loads(req("GET",short_path,headers=admin_h)[2])["rows"]),1)
                view.selected_disclosure_days=7
                status,headers,raw=req("GET",short_path,headers=admin_h)
                self.assertEqual(status,200)
                self.assertEqual(headers["Cache-Control"],"no-store")
                restricted=json.loads(raw)
                self.assertEqual(restricted["disclosure_days"],7)
                self.assertEqual(restricted["rows"],[])
                self.assertTrue(restricted["disclosure_limited"])
                self.assertEqual(len(archive.query("w1",PORT,short_at,short_at+1)[0]),1)
                self.assertEqual(req("GET",short_path,headers=h)[0],403)
                self.assertEqual(req("GET",short_path+"&disclosure_days=30",headers=admin_h)[0],400)
                view.selected_disclosure_days=30
                status,headers,raw=req("GET",history_path+"&limit=1",headers=admin_h)
                self.assertEqual(status,200)
                self.assertEqual(headers["Cache-Control"],"no-store")
                page=json.loads(raw)
                self.assertEqual(page["rows"][0]["summary"],{"retained_port_rows":1})
                self.assertEqual(page["rows"][0]["port_detail"], [
                    {"port":0,"admin":"enabled","oper":"up","speed_mbps":2500,
                     "duplex":"full","tx_packets":"0","tx_bytes":"18446744073709551615",
                     "rx_packets":None,"rx_bytes":"300",
                     "counter_boundary_hint":"not_assessed"}])
                self.assertNotIn(private_binding,raw.decode())
                self.assertNotIn("PRIVATE-",raw.decode())
                self.assertNotIn("observation",raw.decode())
                self.assertEqual(req("GET",history_path+"&after_time="+str(t),headers=admin_h)[0],400)
                self.assertEqual(req("GET",history_path+"&limit=21",headers=admin_h)[0],400)
                self.assertEqual(req("GET",history_path+"&command=D03",headers=admin_h)[0],400)
                self.assertEqual(req("GET",history_path.replace("controller=w1","controller=w2"),headers=admin_h)[0],400)
                cursor=page["next_cursor"]
                tail=history_path+"&limit=1&"+urlencode({"after_time":cursor["received_at"],"after_id":cursor["receipt_id"]})
                status,_,raw=req("GET",tail,headers=admin_h)
                self.assertEqual(status,200)
                next_page=json.loads(raw)
                self.assertIsNone(next_page["next_cursor"])
                self.assertEqual(next_page["rows"][0]["port_detail"], [
                    {**page["rows"][0]["port_detail"][0],
                     "counter_boundary_hint":"reported_decrease"}])
                self.assertIsNone(next_page["rows"][0]["counter_epoch"])
                self.assertFalse(next_page["rows"][0]["sample_time_verified"])
                self.assertNotIn(private_binding,raw.decode())
                self.assertNotIn("PRIVATE-",raw.decode())
                arm_payload={**payload,"command":ARM,"observation":{
                    "ap_name":"PRIVATE-ARM","received_at":t,"field_validated":False,
                    "sample_time_verified":False,"target_verified":False,
                    "radio_binding_verified":False,"completeness_verified":False,
                    "event_time_verified":False,"interface_count":1,"event_count":1,"truncated":False,
                    "interfaces":[{"interface":"wifi0","phy_type":"5GHz","table_present":True,
                        "event_count":1,"events":[{"reason_code":"P-","old_channel":"36+",
                            "new_channel":"36+","old_power":"18","new_power":"0",
                            "reported_age_seconds":0,"private":"PRIVATE-ARM-EVENT"}]}]}}
                archive.save(Receipt("3"*32,"w1",ARM,t,json.dumps(arm_payload)))
                arm_path=history_path.replace("command=D07","command=D08")
                self.assertEqual(req("GET",arm_path)[0],401)
                self.assertEqual(req("GET",arm_path,headers=h)[0],403)
                status,headers,raw=req("GET",arm_path,headers=admin_h)
                self.assertEqual(status,200)
                self.assertEqual(headers["Cache-Control"],"no-store")
                self.assertEqual(json.loads(raw)["rows"][0]["arm_detail"], [
                    {"interface":"wifi0","phy_type":"5GHz","table_present":True,
                     "reported_event_rows":1,"events":[{"reason_code":"P-","old_channel":"36+",
                         "new_channel":"36+","old_power":"18","new_power":"0","reported_age_seconds":0}]}])
                self.assertNotIn("PRIVATE-",raw.decode())
                with patch.object(audit,"record",side_effect=OSError):
                    status,_,raw=req("GET",history_path,headers=admin_h)
                    self.assertEqual(status,503)
                    self.assertNotIn("ap_token",raw.decode())
                with audit._db() as db:
                    events=db.execute("SELECT username,target FROM audit WHERE event='selected_history'").fetchall()
                self.assertTrue(events)
                self.assertTrue(all(event==("admin",None) for event in events))
                self.assertEqual(req("GET",history_path,headers=h)[0],403)
                status,_,raw=req("GET","/api/admin/status",headers=admin_h)
                self.assertEqual(status,200)
                self.assertEqual(json.loads(raw)["maintenance"],{"available":True,"retention_enabled":False,"policy_editable":False})
                capacity=json.loads(raw)["selected_history_capacity"]
                self.assertTrue(capacity["available"])
                self.assertEqual(capacity["archive_rows"],5)
                self.assertEqual(capacity["restricted_archive_rows"],1)
                self.assertEqual(capacity["durable_pending_rows"],0)
                self.assertEqual(capacity["archive_capacity"],"within_limits")
                self.assertNotIn("PRIVATE-",raw.decode())
                self.assertNotIn(private_binding,raw.decode())
                with patch.object(audit,"record",side_effect=OSError):
                    self.assertEqual(req("GET","/api/admin/status",headers=admin_h)[0],503)
                status,_,raw=req("GET","/api/admin/collection",headers=admin_h)
                self.assertEqual(status,200);self.assertEqual(json.loads(raw)["desired"]["revision"],0)
                op_form={"csrf":auth.session(admin_token).csrf,"target":"all","action":"pause","revision":"0"}
                def op(path,fields,headers=admin_h):
                    return req("POST","/api/admin/collection"+path,urlencode(fields),{**form,**headers})
                self.assertEqual(req("POST","/api/admin/collection",urlencode(op_form),{**form,**h})[0],403)
                self.assertEqual(req("POST","/api/admin/collection",urlencode({**op_form,"csrf":"bad"}),{**form,**admin_h})[0],401)
                self.assertEqual(op("",op_form)[0],403)
                challenge={**op_form,"password":"fixture"}
                self.assertEqual(op("/reauth",challenge,h)[0],403)
                self.assertEqual(op("/reauth",{**challenge,"csrf":"bad"})[0],401)
                self.assertEqual(op("/reauth",{**challenge,"target":"unknown"})[0],409)
                self.assertEqual(op("/reauth",{**challenge,"revision":"10"})[0],409)
                self.assertEqual(req("POST","/api/admin/collection/reauth",urlencode(challenge),
                                     {**form,**admin_h,"Origin":"null"})[0],403)
                denied,_,error=op("/reauth",{**challenge,"password":"rejected-fixture"})
                self.assertEqual(denied,403)
                self.assertEqual(json.loads(error),{"error":"collection_reauthentication_required"})
                self.assertEqual(operations.recent(),[])
                code,_,grant=op("/reauth",challenge)
                self.assertEqual(code,200);proof=json.loads(grant)["proof"]
                self.assertFalse(operations.paused("w1"))
                status,_,raw=op("",{**op_form,"proof":proof})
                self.assertEqual(status,200);self.assertTrue(json.loads(raw)["accepted"])
                self.assertTrue(operations.paused("w1"))
                self.assertEqual(op("",{**op_form,"proof":proof})[0],403)
                self.assertEqual(op("/reauth",{**challenge,"action":"resume"})[0],409)
                resume={**op_form,"action":"resume","revision":"1"}
                self.assertEqual(op("/reauth",{**resume,"password":"fixture"})[0],429)
                self.assertTrue(operations.paused("w1"))
                auth_time[0]+=auth.window
                code,_,grant=op("/reauth",{**resume,"password":"fixture"})
                self.assertEqual(code,200)
                self.assertEqual(op("",{**resume,"proof":json.loads(grant)["proof"]})[0],200)
                self.assertFalse(operations.paused("w1"))
                self.assertEqual(len(operations.recent()),2)
                self.assertEqual(req("GET","/api/association-history?id=&page=1",headers=h)[0],403)
                self.assertEqual(req("GET","/api/association-history?id=&page=1")[0],401)
                self.assertEqual(req("GET","/api/history.html?"+q,headers=h)[0],200)
                status,_,raw=req("GET","/api/history?"+q+"&resolution=5m",headers=h)
                self.assertEqual(status,200);self.assertEqual(json.loads(raw)["resolution"],"5m")
                self.assertEqual(req("GET","/api/history?"+q+"&resolution=bad",headers=h)[0],400)
                self.assertEqual(req("GET","/api/history?"+q+"&resolution=5m&resolution=raw",headers=h)[0],400)
                self.assertEqual(req("POST","/api/demo/jobs","",form)[0],404)
                token=cookie.split("=",1)[1]
                csrf=auth.session(token).csrf
                self.assertEqual(req("GET","/api/manual-jobs")[0],401)
                status,_,raw=req("GET","/api/manual-jobs",headers=h)
                self.assertEqual(status,200)
                reserve={"csrf":csrf,"epoch":json.loads(raw)["epoch"],"request_id":"manual-http-00001","id":row["id"]}
                self.assertEqual(req("POST","/api/manual-jobs/reserve",urlencode(reserve),form)[0],401)
                self.assertEqual(req("POST","/api/manual-jobs/reserve",urlencode({**reserve,"csrf":"bad"}),{**form,**h})[0],401)
                status,_,raw=req("POST","/api/manual-jobs/reserve",urlencode(reserve),{**form,**h})
                self.assertEqual(status,200,raw);receipt=json.loads(raw)
                self.assertEqual(receipt["status"],"queued")
                self.assertEqual(json.loads(req("POST","/api/manual-jobs/reserve",urlencode(reserve),{**form,**h})[2])["receipt_id"],receipt["receipt_id"])
                cancel={"csrf":csrf,"epoch":reserve["epoch"],"receipt_id":receipt["receipt_id"]}
                self.assertEqual(json.loads(req("POST","/api/manual-jobs/cancel",urlencode(cancel),{**form,**h})[2])["status"],"cancelled")
                status,_,raw=req("GET","/api/incidents?"+iq,headers=h)
                self.assertEqual(status,200)
                incident=json.loads(raw)["rows"][0]
                self.assertEqual(incident["display_state"],"PERSISTENT")
                self.assertEqual(incident["incident_id"],row["incident_id"])
                self.assertNotIn(r.radio_id,raw.decode())
                ident=incident["incident_id"]
                status,_,raw=req("GET","/api/incident?"+urlencode({"id":ident}),headers=h)
                self.assertEqual(status,200)
                detail=json.loads(raw)
                self.assertEqual(detail["service_impact"],"unverified")
                self.assertEqual(detail["prior_observation_window_days"],30)
                prior=detail["prior_resolved_observation"]
                self.assertEqual(prior["ended_at"],t-540)
                self.assertEqual(prior["gap_seconds"],180)
                self.assertNotEqual(prior["incident_id"],ident)
                self.assertEqual(prior["service_impact"],"unverified")
                self.assertNotIn("test-session",raw.decode())
                self.assertNotIn(r.radio_id,raw.decode())
                self.assertEqual(req("GET","/api/incident?"+urlencode({"id":prior["incident_id"]}))[0],401)
                rid_query=urlencode({"id":ident})
                self.assertEqual(req("GET","/api/incident/summary?"+rid_query)[0],401)
                status,_,raw=req("GET","/api/incident/summary?"+rid_query,headers=h)
                self.assertEqual(status,200);self.assertIn("□",json.loads(raw)["text"])
                self.assertEqual(req("GET","/api/incident/report.csv?"+rid_query,headers=h)[0],200)
                self.assertEqual(req("GET","/api/incident/report.html?"+rid_query,headers=h)[0],200)
                review={"csrf":csrf,"id":ident,"revision":incident["revision"],"request_id":"test-req",
                        "verdict":"supported","reason":"radio_evidence","candidate":"RF04"}
                self.assertEqual(req("POST","/api/incident/review",urlencode(review),form)[0],401)
                self.assertEqual(req("POST","/api/incident/review",urlencode({**review,"csrf":"bad"}),{**form,**h})[0],401)
                self.assertEqual(req("POST","/api/incident/review",urlencode(review),{**form,**h})[0],200)
                self.assertTrue(json.loads(req("POST","/api/incident/review",urlencode(review),{**form,**h})[2])["duplicate"])
                self.assertEqual(req("POST","/api/incident/review",urlencode({**review,"request_id":"different","revision":999}),{**form,**h})[0],409)
                self.assertEqual(req("POST","/auth/logout",urlencode({"csrf":csrf}),{**form,**h})[0],303)
                self.assertEqual(req("GET","/api/radios?q=&page=1",headers=h)[0],401)
                self.assertGreaterEqual(audit.summary()["events"],4)
            finally:server.shutdown();server.server_close();thread.join()


class FixtureBindingTests(unittest.TestCase):
    def test_listener_rejects_every_non_loopback_bind_before_opening_a_socket(self):
        for host in ("0.0.0.0", "::", "192.0.2.1", "2001:db8::1"):
            with self.subTest(host=host), self.assertRaisesRegex(ValueError, "loopback"):
                RestrictedTLS(SimpleNamespace(bind=host), None, None)
