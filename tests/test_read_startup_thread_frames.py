"""Failure-only fixture stacks must not acquire the obstructed data lock."""
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
from unittest import TestCase
from urllib.request import Request, urlopen
import json
import time
from tools.desktop_http_fixture import server
from tools.read_startup_thread_frames import startup_thread_frames


class ReadStartupThreadFramesTests(TestCase):
    def test_actual_http_handler_waiting_for_device_lock_is_identified(self):
        with TemporaryDirectory() as temp, server(Path(temp).resolve()/"desktop") as (url, token, devices):
            entered=Event(); results=[]
            original=devices.dispatch
            def tracked(data):
                entered.set()
                return original(data)
            devices.dispatch=tracked
            def request():
                req=Request(url.rstrip('/')+'/api/desktop/devices',method='POST',
                            data=json.dumps({'action':'read','id':'WLC-1','table':'AP','page':0}).encode(),
                            headers={'Origin':url.rstrip('/'),'X-AWQM-Settings':token,'Content-Type':'application/json'})
                with urlopen(req, timeout=5) as response:results.append(response.status)
            with devices.lock:
                worker=Thread(target=request);worker.start()
                self.assertTrue(entered.wait(2))
                deadline=time.monotonic()+2
                while time.monotonic()<deadline:
                    frames=startup_thread_frames()
                    if any(f[:2]==('awqm/device_web.py','dispatch') for stack in frames for f in stack):break
                    time.sleep(.01)
                else:self.fail('blocked real handler not recorded')
                self.assertFalse(results)
                self.assertLessEqual(len(frames),32)
                self.assertTrue(all(len(stack)<=20 for stack in frames))
                self.assertNotIn(token,str(frames));self.assertNotIn(temp,str(frames))
            worker.join(5)
            self.assertEqual(results,[200])
