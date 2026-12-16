"""Actual Desktop HTTP scope and read-only persisted Radio evidence."""
from dataclasses import replace
from unittest.mock import patch
from http.client import HTTPConnection
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest

from awqm.diagnostic_view import DiagnosticView
from awqm.model import Radio
from awqm.offline_analysis_package import decode_package
from awqm.storage import Store
from tools.desktop_http_fixture import server


class OfflineProducerHTTPTests(unittest.TestCase):
    def test_registered_session_token_and_epoch_are_required(self):
        with TemporaryDirectory() as tmp, server(Path(tmp)/"desktop") as (url, key, devices):
            devices.profiles.configure_shared("fixture","fixture-login-not-used",False,["192.0.2.1"])
            stamp=int(time.time())-10
            physical="fixture:02:00:00:00:00:29"
            raw=Radio(physical+":0",physical,"private fixture AP","WLC-1","5GHz",44,
                      stamp,20,2,-90,0,source="aos8-cli-unvalidated",epoch="current-fixture")
            with Store(Path(tmp)/"data",mode="diagnostic") as store:
                store.save_batch([replace(raw,observed_at=stamp-1,epoch="past-fixture",utilization=99),raw])
                view=DiagnosticView(store,time.time)
                view.publish({}, current=[(raw.radio_id,stamp)])
                devices.operations.diagnostics._view=view
                token=view.token(raw.radio_id)
                from urllib.parse import urlsplit
                addr=urlsplit(url)
                def request(*,preview=False,receipt=None, **overrides):
                    fields={"tokens":[token],"start":stamp-2,"end":stamp+1,"encrypt":True,
                            "mask_addresses":True,**overrides}
                    if not preview:
                        fields.update(receipt=receipt or "a"*48,password="fixture-package-password")
                    conn=HTTPConnection(addr.hostname,addr.port,timeout=4)
                    try:
                        conn.request("POST","/api/desktop/offline-observations"+("/preview" if preview else ""),
                                     json.dumps(fields),headers={
                            "Content-Type":"application/json","Origin":url.rstrip("/"),"X-AWQM-Settings":key})
                        reply=conn.getresponse()
                        return reply.status,reply.read(),reply.getheader("Content-Disposition")
                    finally:
                        conn.close()
                sizes={}
                def confirm(**overrides):
                    with patch("awqm.offline_analysis_package._aead",side_effect=AssertionError("preview ran encryption")):
                        code,body,attachment=request(preview=True,**overrides)
                    self.assertEqual(code,200,body)
                    self.assertIsNone(attachment)
                    summary=json.loads(body)
                    self.assertEqual(summary["items"]["radio"]["count"],1)
                    self.assertEqual((summary["wlc_count"],summary["ap_count"]),(1,1))
                    self.assertNotEqual(summary["requested_start"],summary["actual_start"])
                    self.assertNotIn(physical,str(summary))
                    self.assertNotIn("fixture-package-password",str(summary))
                    sizes[summary["receipt"]]=summary["package_bytes"]
                    return summary["receipt"]
                self.assertEqual(request()[0],409)
                self.assertEqual(request(preview=True,password="never-on-preview")[0],400)
                chosen=confirm()
                code,body,attachment=request(receipt=chosen)
                self.assertEqual(code,200,body)
                self.assertEqual(len(body),sizes[chosen])
                self.assertEqual(attachment,'attachment; filename="AWQM-observations.awqmdata"')
                exported=decode_package(body,password="fixture-package-password")
                self.assertEqual([r["utilization"] for r in exported["sections"]["radio"]],[20])
                self.assertEqual(exported["sections"]["client_totals"][0]["count"],0)
                self.assertNotIn(physical,str(exported))
                self.assertEqual(request(receipt=chosen)[0],409)
                chosen=confirm()
                self.assertEqual(request(receipt=chosen,start=stamp-1)[0],409)
                self.assertEqual(request(receipt=chosen)[0],409)
                self.assertEqual(request(preview=True,tokens=["a"*32])[0],403)
                self.assertEqual(request(preview=True,tokens=[raw.radio_id])[0],400)
                chosen=confirm()
                from awqm.storage import day_for
                with store._db(store.root/f"radio_{day_for(stamp)}.db") as db:
                    db.execute("UPDATE radio_raw SET payload=json_set(payload,'$.utilization',21) WHERE observed_at=?",(stamp,))
                self.assertEqual(request(receipt=chosen)[0],409)
                from awqm import desktop_operations, offline_analysis_package
                chosen=confirm()
                encode=offline_analysis_package.encode_package
                def mutate_while_encoding(*args,**kwargs):
                    data=encode(*args,**kwargs)
                    with store._db(store.root/f"radio_{day_for(stamp)}.db") as db:
                        db.execute("UPDATE radio_raw SET payload=json_set(payload,'$.utilization',22) WHERE observed_at=?",(stamp,))
                    return data
                with patch.object(offline_analysis_package,"encode_package",mutate_while_encoding):
                    self.assertEqual(request(receipt=chosen)[0],409)
                chosen=confirm()
                with patch.object(desktop_operations,"monotonic",return_value=time.monotonic()+100):
                    self.assertEqual(request(receipt=chosen)[0],409)
                self.assertEqual(request(receipt=chosen)[0],409)
                with patch.object(offline_analysis_package,"MAX_PACKAGE_BYTES",100):
                    self.assertEqual(request(preview=True)[0],400)
                chosen=confirm()
                with patch.object(offline_analysis_package,"encode_package",return_value=b"wrong-length"):
                    self.assertEqual(request(receipt=chosen)[0],409)
                def same_length_corrupt(*args,**kwargs):
                    data=encode(*args,**kwargs)
                    return data[:-1]+bytes([data[-1]^1])
                def valid_but_different(manifest,sections,**kwargs):
                    rows=[dict(row,utilization=88) for row in sections["radio"]]
                    return encode(manifest,dict(sections,radio=rows),**kwargs)
                for divergent_encoder in (same_length_corrupt,valid_but_different):
                    chosen=confirm()
                    with patch.object(offline_analysis_package,"encode_package",divergent_encoder):
                        code,body,attachment=request(receipt=chosen)
                    self.assertEqual(code,409)
                    self.assertEqual(json.loads(body),{"error":"offline_preview_changed"})
                    self.assertIsNone(attachment)
                    self.assertEqual(request(receipt=chosen)[0],409)
                chosen=confirm()
                code,body,attachment=request(receipt=chosen)
                self.assertEqual(code,200)
                self.assertEqual(len(body),sizes[chosen])
                self.assertIsNotNone(attachment)
                self.assertEqual(decode_package(body,password="fixture-package-password")["sections"]["radio"][0]["utilization"],22)
                chosen=confirm()
                slot=devices.profiles.list()[0]
                devices.profiles.set_device_role(slot,"mm")
                self.assertEqual(request(receipt=chosen)[0],403)
                self.assertFalse(devices.monitor.requests)
