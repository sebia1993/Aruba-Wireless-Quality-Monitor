import json
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from threading import Thread
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from awqm.ap_detail_cycle import DetailCycle, Packet, PollPolicy
from awqm.ap_detail_evidence import AP, Sample
from awqm.ap_detail_host import LocalAPDetailHost, Target
from awqm.desktop_web import desktop_server
from awqm.device_profiles import Profiles
from awqm.device_web import DeviceWeb
from awqm.operations_queries import READ_PATHS

ID="a"*32
RADIO="b"*32
UNKNOWN="c"*32
SECRET="TEST-LOOPBACK-GRANT"
AP_SCOPE=AP("cluster-key","physical-key")
READ="/api/ap-detail-evidence?id="+ID+"&window=60"
START="/api/ap-detail-evidence/designate"
STOP="/api/ap-detail-evidence/cancel"


class HostTests(unittest.TestCase):
    def setUp(self):
        self.now=100
        self.calls=[]
        self.allowed=True
        self.bound=True

    def make_host(self):
        def provider(ap,controller):
            self.calls.append((ap,controller,self.now))
            return Packet(self.now,(Sample(ap,RADIO,"bss-key","device","session-key","source-key",
                    self.now,(self.now-100)*2,0,True,"personal","account-key"),),None,(),False,frozenset(),(0,0))
        def resolve(token):
            return Target(AP_SCOPE,"wlc-key",frozenset({RADIO})) if token==ID and self.bound else None
        grant=lambda ap,wlc: self.allowed and self.bound and ap==AP_SCOPE and wlc=="wlc-key"
        c=DetailCycle(PollPolicy(1,4,60,75,180,10,3,75),provider,lambda:self.now,permitted=grant)
        return LocalAPDetailHost(resolve,c)

    @contextmanager
    def local(self,host):
        with tempfile.TemporaryDirectory() as tmp:
            dev=DeviceWeb(Profiles(Path(tmp)),ap_detail=host)
            try:
                with desktop_server(0,settings_token=SECRET,devices=dev) as server:
                    thread=Thread(target=server.serve_forever,daemon=True);thread.start()
                    base=f"http://127.0.0.1:{server.server_port}"
                    try:
                        yield dev,base
                    finally:
                        server.shutdown();thread.join()
            finally:
                dev.close()

    def request(self,base,source,fields=None,token=SECRET,origin=True):
        body={"source":source}
        if fields is not None:
            body["fields"]=fields
        headers={"Content-Type":"application/json","X-AWQM-Settings":token}
        if origin:
            headers["Origin"]=base
        req=Request(base+"/api/desktop/analysis",json.dumps(body).encode(),headers)
        try:
            stream=urlopen(req,timeout=4)
        except HTTPError as e:
            stream=e
        with stream:
            return stream.status,json.load(stream)

    def test_default_disabled_and_not_exported_to_remote_service(self):
        self.assertNotIn("/api/ap-detail-evidence",READ_PATHS)
        with self.local(None) as (_,base):
            self.assertEqual(self.request(base,READ),(200,{"phase":"field_approval_required","enabled":False}))
            self.assertEqual(self.request(base,START,{"id":ID})[0],403)

    def test_focus_http_shares_dual_band_and_does_not_fabricate_provider(self):
        from awqm.diagnostic_view import DiagnosticView
        from awqm.model import Radio
        from awqm.storage import Store
        with self.local(None) as (dev,base):
            with Store(dev.profiles.root/"focus-fixtures") as store:
                identity="campus:02:00:00:00:00:11"
                samples=[Radio(radio_id=identity+":"+str(i),ap_id=identity,ap_name="FOCUS-TEST",controller="WLC-1",
                               band=band,channel=44 if i==0 else 6,utilization=30,interference=5,noise=-93,
                               observed_at=100,source="aos8-cli-unvalidated") for i,band in enumerate(("5GHz","2.4GHz"))]
                store.save_batch(samples)
                view=DiagnosticView(store,lambda:100)
                view.publish({},current=[(r.radio_id,100) for r in samples])
                dev.operations.diagnostics.view=lambda:view
                url="/api/ap-focus"
                anchors=[view.token(r.radio_id) for r in samples]
                self.assertEqual(self.request(base,url+"/start",{"anchor":anchors[0]},token="bad")[0],403)
                status,start=self.request(base,url+"/start",{"anchor":anchors[0]})
                self.assertEqual(status,201)
                self.assertEqual(start["measurement"],"not_available")
                eid=str(start["id"])
                repeat=self.request(base,url+"/start",{"anchor":anchors[1]})[1]
                self.assertEqual(repeat["id"],start["id"])
                self.assertTrue(repeat["already_active"])
                self.assertEqual(self.request(base,url+"/status?anchor="+anchors[1])[1],{"id":start["id"]})
                self.assertEqual(self.request(base,url+"/location",{"anchor":anchors[0],"location":"2층 회의실"})[0],200)
                location=self.request(base,url+"/location?anchor="+anchors[1])[1]
                self.assertEqual(location["location"],"2층 회의실")
                matches=self.request(base,"/api/radios?q=%ED%9A%8C%EC%9D%98%EC%8B%A4&page=1&sort=name")[1]
                self.assertEqual(len(matches["rows"]),2)
                self.assertTrue(all(r["location"]=="2층 회의실" for r in matches["rows"]))
                self.assertEqual(self.request(base,url+"/note",{"id":eid,"text":"known symptom","impact":"affected"})[0],200)
                self.assertEqual(self.request(base,url+"/end",{"id":eid})[0],200)
                self.assertEqual(self.request(base,url+"/end",{"id":eid})[0],409)
                detail=self.request(base,url+"/detail?id="+eid)[1]
                self.assertIsNone(detail["final_down"])
                self.assertNotIn("fingerprint",detail)
                self.assertEqual(self.request(base,url+"?state=ended&q=symptom&impact=affected")[1]["rows"][0]["id"],start["id"])
                self.assertEqual(self.calls,[])

    def test_loopback_grant_scope_and_read_does_not_collect(self):
        host=self.make_host()
        with self.local(host) as (dev,base):
            self.assertEqual(self.request(base,START,{"id":ID},token="bad")[0],403)
            self.assertEqual(self.request(base,START,{"id":ID},origin=False)[0],403)
            self.assertEqual(self.request(base,START,{"id":ID,"command":"x"})[0],400)
            self.assertEqual(self.request(base,READ+"&radio="+UNKNOWN)[0],404)
            self.assertEqual(self.request(base,READ)[1]["phase"],"before_detail")
            first=self.request(base,START,{"id":ID})[1]["generation"]
            self.assertEqual(self.calls,[])
            self.assertEqual(self.request(base,READ)[1]["phase"],"waiting")
            self.assertEqual(self.calls,[])
            dev.poll_ap_detail()
            self.assertEqual(self.request(base,READ)[1]["phase"],"first_sample")
            self.now=160
            dev.poll_ap_detail()
            out=self.request(base,READ+"&radio="+RADIO)[1]
            self.assertEqual(out["traffic"]["total_bytes"],120)
            self.assertEqual(out["ap_total"]["at"],160)
            self.assertEqual(out["ap_total"]["down"],0.000016)
            self.assertEqual(out["ap_total"]["up"],0)
            self.assertEqual(out["ap_total"]["ranks"][0]["down"],out["ap_total"]["down"])
            self.assertNotIn("physical-key",json.dumps(out))
            self.assertNotIn("cluster-key",json.dumps(out))
            self.assertNotIn("source-key",json.dumps(out))
            self.assertEqual(self.request(base,STOP,{"id":ID,"generation":str(first+1)})[0],409)
            self.assertEqual(self.request(base,STOP,{"id":ID,"generation":str(first)})[0],200)
            self.assertEqual(len(self.calls),2)
            self.assertEqual(self.request(base,READ)[1]["phase"],"before_detail")

    def test_grant_and_current_binding_are_checked_at_read_and_before_poll(self):
        host=self.make_host()
        with self.local(host) as (dev,base):
            self.request(base,START,{"id":ID})
            self.allowed=False
            dev.poll_ap_detail()
            self.assertEqual(self.calls,[])
            self.assertEqual(self.request(base,READ)[0],403)
            self.allowed=True
            self.bound=False
            self.assertEqual(self.request(base,READ)[0],404)
