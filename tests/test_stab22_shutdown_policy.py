"""05-A/B: synthetic real Dashboard HTTP save vs explicit/session shutdown."""
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch
from urllib.parse import urlsplit
import unittest

from awqm.desktop_app import Dashboard, _ShutdownCoordinator
from awqm.device_profiles import Profiles
from awqm.rf_quality_policy import load_rf_quality_policy
from awqm import v15_api


def request(url, token, source, fields=None, *, lifecycle=False):
    address=urlsplit(url)
    client=HTTPConnection(address.hostname,address.port,timeout=8)
    try:
        body={} if lifecycle else {"source":source}
        if fields is not None: body["fields"]={"payload":json.dumps(fields)}
        client.request("POST","/api/desktop/lifecycle" if lifecycle else "/api/desktop/analysis",json.dumps(body),headers={
            "Content-Type":"application/json","Origin":url.rstrip("/"),"X-AWQM-Settings":token})
        res=client.getresponse()
        return res.status,json.loads(res.read())
    finally:
        client.close()

class ShutdownPolicyRaceTests(unittest.TestCase):
    def case(self,mode,boundary):
        with TemporaryDirectory() as tmp:
            root=Path(tmp); dashboard=Dashboard()
            dashboard._profiles=Profiles(root)
            url=dashboard.select(None)
            self.assertTrue(url,dashboard.local_web_error)
            token=dashboard.settings_token
            status,data=request(url,token,"/api/v15/rf-policy")
            self.assertEqual(status,200)
            payload={"expected_revision":data["revision"],"threshold_changes":{"util_watch":55}}
            entered,release=Event(),Event()
            calls=[]
            original=v15_api.save_rf_quality_policy
            def blocked(*args,**kw):
                calls.append(boundary)
                if boundary=="after": result=original(*args,**kw)
                entered.set()
                if not release.wait(8): raise RuntimeError("fixture release missing")
                if boundary=="before": result=original(*args,**kw)
                return result
            if boundary=="readback":
                status,data=request(url,token,"/api/v15/rf-policy",payload)
                self.assertEqual(status,200)
                self.assertEqual(load_rf_quality_policy(root).util_watch,55)
                svc=dashboard.devices.operations.v15
                read=svc.rf_policy_snapshot
                def blocked_read():
                    calls.append(boundary)
                    entered.set()
                    if not release.wait(8): raise RuntimeError("fixture release missing")
                    return read()
                barrier=patch.object(svc,"rf_policy_snapshot",side_effect=blocked_read)
                submitted=None
            else:
                barrier=patch.object(v15_api,"save_rf_quality_policy",side_effect=blocked)
                submitted=payload
            with ThreadPoolExecutor(max_workers=1) as executor,barrier:
                future=executor.submit(request,url,token,"/api/v15/rf-policy",submitted)
                try:
                    self.assertTrue(entered.wait(3))
                    if mode=="explicit": dashboard.request_shutdown()
                    coord=_ShutdownCoordinator(dashboard,join_timeout=.25)
                    coord.start_async()
                    early=coord.complete_end_session()
                    if mode=="explicit" and not early:
                        self.assertEqual(request(url,token,"",lifecycle=True),(200,{"state":"shutdown_requested"}))
                        self.assertEqual(request(url,"wrong-token","",lifecycle=True)[0],403)
                        denied=request(url,token,"/api/v15/rf-policy",payload)
                        self.assertEqual((denied[0],denied[1].get("reason")),(503,"desktop_shutdown"))
                    self.assertFalse(coord.complete_end_session() if not early else False)
                    self.assertIs(coord.start_async(),coord.thread)
                    print("SHUTDOWN-RACE",mode,boundary,"early",early,"lifecycle",dashboard.lifecycle(),"saved",load_rf_quality_policy(root).util_watch,flush=True)
                finally:
                    release.set()
                try:
                    response=future.result(timeout=5)
                except OSError as exc:
                    response=("connection_closed",str(exc))
                coord.thread.join(5)
                print("SHUTDOWN-RACE",mode,boundary,"final",coord.completed,"response",response[0],"saved",load_rf_quality_policy(root).util_watch,flush=True)
                self.assertFalse(early,"shutdown completed while an admitted policy write/response was pending")
                self.assertTrue(coord.completed)
                self.assertEqual(calls,[boundary])
                if response[0]==200 and response[1].get("ok",True):
                    self.assertEqual(load_rf_quality_policy(root).util_watch,55)
            dashboard.close()

    def test_policy_race(self):
        for mode in ("explicit","session"):
            for boundary in ("before","after","readback"):
                with self.subTest(mode=mode,boundary=boundary): self.case(mode,boundary)
