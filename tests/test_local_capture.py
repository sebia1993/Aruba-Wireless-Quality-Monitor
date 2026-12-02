import json
from concurrent.futures import Future
from http.client import HTTPConnection
from tempfile import TemporaryDirectory
from unittest.mock import patch
import threading
import unittest

from awqm.local_capture import CaptureStore, RAW_LIMIT, TEXT_LIMIT
from awqm.desktop_web import desktop_server
from awqm.device_profiles import Profiles
from awqm.device_web import DeviceWeb


RADIO = "show ap radio-summary"
KEY = "a" * 64
MARKER = "LOCAL-FIXTURE"


class LocalCaptureTests(unittest.TestCase):
    def setUp(self):
        self.store = CaptureStore()
        self.addCleanup(self.store.close)
        self.run = self.store.start("WLC-1", KEY)

    def record(self):
        self.run.receive(RADIO, raw=b"LOCAL-FIXTURE\x1b[2C\r\n", normalized=MARKER, status="timeout",
                         page_transitions=2, prompt_seen=False)
        self.run.finish(RADIO, "", {"blocks": [{"columns": ["Name"], "rows": [[MARKER]]}]}, {},
                        status="transport_error")

    def read(self):
        return self.store.read("WLC-1", KEY, self.run.run_id, RADIO)

    def test_response_preserves_raw_normalized_and_cells_of_same_incomplete_run(self):
        self.record()
        report = self.read()
        self.assertEqual(report["run_id"], self.run.run_id)
        self.assertEqual(report["command"], RADIO)
        self.assertIn(MARKER, report["raw"])
        self.assertNotIn("\x1b", report["raw"])
        self.assertIn("\\x1b", report["raw"])
        self.assertEqual(report["normalized"], MARKER)
        self.assertEqual(report["table"]["blocks"][0]["rows"], [[MARKER]])
        self.assertEqual((report["transport"], report["page_transitions"], report["prompt_seen"]),
                         ("timeout", 2, False))
        self.assertTrue(report["incomplete"])

    def test_wrong_view_run_command_or_slot_cannot_read_and_closed_run_cannot_repopulate(self):
        self.record()
        for slot, key, run, command in (("WLC-2",KEY,self.run.run_id,RADIO),
                                        ("WLC-1","b"*64,self.run.run_id,RADIO),
                                        ("WLC-1",KEY,"b"*32,RADIO),("WLC-1",KEY,self.run.run_id,"show hostname")):
            self.assertIsNone(self.store.read(slot,key,run,command))
        self.store.discard(KEY)
        self.record()
        self.assertIsNone(self.read())

    def test_expiration_releases_memory_without_another_view_request(self):
        expired = threading.Event()
        class ObservedStore(CaptureStore):
            def discard(self, key):
                super().discard(key)
                expired.set()
        with_store = ObservedStore(ttl=.03)
        self.addCleanup(with_store.close)
        with_store.start("WLC-1", KEY)
        self.assertTrue(expired.wait(2))
        self.assertEqual(len(with_store._views), 0)

    def test_close_arriving_before_start_cannot_leave_capture_after_page_exit(self):
        fresh = "f" * 64
        self.store.discard(fresh)
        with self.assertRaises(ValueError):
            self.store.start("WLC-1", fresh)

    def test_in_flight_observers_release_on_close_and_cannot_register_afterward(self):
        pending, completed = threading.Event(), threading.Event()
        self.run.on_discard(pending.set)
        self.run.on_discard(completed.set)
        self.run.remove_discard_callback(completed.set)
        self.store.close()
        self.assertTrue(pending.is_set())
        self.assertFalse(completed.is_set())
        self.run.on_discard(completed.set)
        self.assertTrue(completed.is_set())

    def test_capture_size_is_bounded_and_unconfirmed_prompt_never_means_complete(self):
        self.run.receive(RADIO, raw=b"X"*(RAW_LIMIT+1), normalized="X"*(TEXT_LIMIT+1),
                         status="complete", page_transitions=0, prompt_seen=False)
        self.run.finish(RADIO, "", {"blocks": []}, {}, status="parsed")
        report = self.read()
        self.assertLessEqual(len(report["raw"]), RAW_LIMIT)
        self.assertLessEqual(len(report["normalized"]), TEXT_LIMIT)
        self.assertTrue(report["incomplete"])
        self.assertTrue(report["truncated"])

    def test_incomplete_receive_reports_both_timeout_and_transport_capture_clipping(self):
        self.run.receive(RADIO, raw=b"short", normalized="short", status="timeout",
                         page_transitions=0, prompt_seen=False, truncated=True)
        self.run.finish(RADIO, "", None, {}, status="transport_error")
        report = self.read()
        self.assertEqual(report["transport"], "timeout")
        self.assertTrue(report["truncated"])


class FixtureMonitor:
    def __init__(self):
        self.calls = []
        self.states = {}

    def state(self, owner):
        return self.states.get(owner, {})

    def start(self, profile, password, *, once=False, probe=False, capture=None, detail=None):
        self.calls.append((profile.id, once, probe, bool(capture), detail))
        sources = []
        for command, status, receive in ((RADIO, "partial", "timeout"), ("show cpuload", "parsed", "complete")):
            src = {"command": command, "label": "Radio" if command == RADIO else "CPU", "status": status}
            if capture:
                capture.receive(command, raw=(MARKER+"\r\n\x1b[2C<script>alert(1)</script>").encode(),
                                normalized=MARKER, status=receive, prompt_seen=receive=="complete", page_transitions=1)
                capture.finish(command, MARKER, {"blocks":[{"columns":["Channel"],"rows":[[MARKER]]}]},
                               {}, status=status)
                src.update(run_id=capture.run_id, raw=MARKER)
            sources.append(src)
        self.states[profile.id] = {"profile":profile, "sources":sources, "tables":{"AP":(("AP 이름",),[("AP-1",)])}}
        done = Future()
        done.set_result("success")
        return done

    def close(self):
        pass

    def reset_login_block(self):
        pass


class LocalCaptureHTTPTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.monitor = FixtureMonitor()
        profiles = Profiles(tmp.name)
        profiles.configure_shared("fixture", "fixture-password", False, ["192.0.2.1"])
        self.devices = DeviceWeb(profiles, self.monitor)
        self.addCleanup(self.devices.close)
        ctx = desktop_server(0, settings_token="desktop-fixture", devices=self.devices)
        self.server = ctx.__enter__()
        self.addCleanup(ctx.__exit__, None, None, None)
        thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval":.02}, daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.server.shutdown)
        self.path = "/api/desktop/local-capture"

    def request(self, body, *, path=None, method="POST", headers=None):
        port = self.server.server_port
        conn = HTTPConnection("127.0.0.1", port, timeout=3)
        try:
            base = {"Origin": f"http://127.0.0.1:{port}", "Content-Type":"application/json", "X-AWQM-Settings":"desktop-fixture"}
            conn.request(method, path or self.path, body=json.dumps(body) if method=="POST" else None,
                         headers=base | (headers or {}))
            reply = conn.getresponse()
            return reply.status, reply.getheader("Cache-Control"), reply.read().decode()
        finally:
            conn.close()

    def test_dedicated_post_is_authenticated_and_raw_never_enters_snapshot_or_unrelated_view(self):
        start = {"action":"start","id":"WLC-1","view":KEY,"detail":None,"target":None}
        for wrong in ({"Origin":"https://outside.invalid"},{"Host":"outside.invalid"},{"X-AWQM-Settings":"wrong"}):
            self.assertEqual(self.request(start,headers=wrong)[0],403)
        self.assertEqual(self.request({},method="GET")[0],404)
        self.assertEqual(self.monitor.calls, [])
        code, cache, raw = self.request(start)
        self.assertEqual((code,cache),(200,"no-store"))
        run = json.loads(raw)["run_id"]
        self.assertNotIn(MARKER,raw)
        before = self.monitor.calls.copy()
        ordinary = self.request({"action":"read","id":"WLC-1","table":"명령 결과","page":0},path="/api/desktop/devices")[2]
        self.assertNotIn(MARKER,ordinary)
        query = {"action":"view","id":"WLC-1","view":KEY,"command":RADIO,"run_id":run}
        self.assertEqual(json.loads(self.request(query | {"view":"d"*64})[2]), {"capture":None})
        code, cache, raw = self.request(query)
        self.assertEqual((code,cache),(200,"no-store"))
        self.assertEqual(json.loads(raw)["capture"]["run_id"],run)
        self.assertIn(MARKER,raw)
        self.assertEqual(self.request({"action":"close","view":KEY})[0],200)
        self.assertEqual(json.loads(self.request(query)[2]), {"capture":None})
        self.assertEqual(self.monitor.calls,before)

    def test_normal_run_allocates_no_capture_and_detail_requires_observed_target(self):
        start = {"action":"start","id":"WLC-1","view":None,"detail":None,"target":None}
        self.assertEqual(self.request(start)[0],200)
        self.assertFalse(self.monitor.calls[-1][3])
        self.assertFalse(self.devices.captures._views)
        self.assertEqual(json.loads(self.request({"action":"targets","id":"WLC-1"})[2])["targets"],["AP-1"])
        detail = start | {"view":KEY,"detail":"show ap debug client-table","target":"unknown"}
        self.assertEqual(self.request(detail)[0],400)
        self.assertEqual(self.request(detail | {"target":"AP-1"})[0],200)
        self.assertEqual(self.monitor.calls[-1],("WLC-1",True,False,True,("show ap debug client-table","AP-1")))

    def test_lease_check_returns_only_authorization_and_never_reads_capture(self):
        start = {"action":"start","id":"WLC-1","view":KEY,"detail":None,"target":None}
        run = json.loads(self.request(start)[2])["run_id"]
        check = {"action":"check", "id":"WLC-1", "view":KEY, "run_id":run}
        with patch.object(self.devices.captures, "read", side_effect=AssertionError("raw access")):
            self.assertEqual(json.loads(self.request(check)[2]), {"active":True})
            self.assertEqual(json.loads(self.request(check | {"run_id":"b"*32})[2]), {"active":False})
            self.devices.captures.discard_device("WLC-1")
            self.assertEqual(json.loads(self.request(check)[2]), {"active":False})

    def test_unexpected_capture_exception_text_never_reaches_the_browser(self):
        with patch.object(self.devices,"capture_request",side_effect=ValueError(MARKER)):
            code, _, body = self.request({"action":"view"})
        self.assertEqual(code,400)
        self.assertNotIn(MARKER,body)
