import json
from collections import deque
from contextlib import ExitStack
from concurrent.futures import Future
from http.client import HTTPConnection
from tempfile import TemporaryDirectory
from unittest.mock import patch
import threading
from time import monotonic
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
        self.captures = CaptureStore()

    def state(self, owner):
        return self.states.get(owner, {})

    def start(self, profile, password, *, once=False, probe=False, capture=None, detail=None):
        self.calls.append((profile.id, once, probe, bool(capture), detail))
        sources = []
        recent = None
        if capture is None and not probe:
            recent = self.captures.begin_recent(
                profile.id, self.captures.identity_epoch(profile.id), "fixture-token",
                mode="once" if once else "routine",
            )
        sink = capture if capture is not None else recent
        for command, status, receive in ((RADIO, "partial", "timeout"), ("show cpuload", "parsed", "complete")):
            src = {"command": command, "label": "Radio" if command == RADIO else "CPU", "status": status}
            if sink is not None:
                sink.receive(command, raw=(MARKER+"\r\n\x1b[2C<script>alert(1)</script>").encode(),
                             normalized=MARKER, status=receive, prompt_seen=receive=="complete", page_transitions=1)
                sink.finish(command, MARKER, {"blocks":[{"columns":["Channel"],"rows":[[MARKER]]}]},
                            {"command_key": command}, status=status)
                src.update(run_id=sink.run_id, raw=MARKER)
            sources.append(src)
        if recent is not None:
            self.captures.publish_recent(recent)
        self.states[profile.id] = {"profile":profile, "running": not once and not probe,
                                   "sources":sources, "tables":{"AP":(("AP 이름",),[("AP-1",)])}}
        done = Future()
        done.set_result("success")
        return done

    def stop(self, owner):
        if owner in self.states:
            self.states[owner]["running"] = False

    def stop_all(self):
        for owner in self.states:
            self.stop(owner)

    def forget(self, owner):
        self.states.pop(owner, None)

    def close(self):
        self.captures.close()

    def reset_login_block(self):
        pass


class LocalCaptureHTTPTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.monitor = FixtureMonitor()
        profiles = Profiles(tmp.name)
        profiles.configure_shared("fixture", "fixture-password", False, ["192.0.2.1", "192.0.2.2"])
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

    def test_removed_actions_are_rejected_before_collection_or_grant_creation(self):
        common = {"id": "WLC-1", "view": KEY}
        requests = [
            {"action": "start", **common, "detail": None, "target": None},
            {"action": "start", **common, "view": None, "detail": None, "target": None},
            {"action": "start", **common, "detail": "show ap arm neighbors", "target": "AP-1"},
            {"action": "targets", "id": "WLC-1"},
            {"action": "check", **common, "run_id": "1" * 32},
            {"action": "view", **common, "run_id": "1" * 32, "command": RADIO},
        ]
        with patch.object(self.devices.captures, "start", side_effect=AssertionError("legacy lease")), \
                patch.object(self.devices.captures, "open_recent", side_effect=AssertionError("new grant")), \
                patch.object(self.devices, "_begin_sequence", side_effect=AssertionError("collection")), \
                patch("awqm.device_profiles.open_session", side_effect=AssertionError("SSH")):
            for request in requests:
                with self.subTest(action=request["action"]):
                    self.assertEqual(self.request(request)[0], 400)
        self.assertEqual(self.monitor.calls, [])
        self.assertFalse(self.devices.captures._views)
        self.assertFalse(self.devices.captures._grants)
        self.assertIsNone(self.devices.captures.recent_metadata("WLC-1", RADIO))
        self.assertEqual(self.request({}, method="GET")[0], 404)

    def test_recent_open_view_check_close_trigger_no_collection_and_enforce_owner_epoch_isolation(self):
        # Routine start_all collects without precision mode.
        code, _, _ = self.request({"action": "start_all"}, path="/api/desktop/devices")
        self.assertEqual(code, 200)
        # Wait briefly for sequence thread to finish both slots.
        deadline = threading.Event()
        for _ in range(100):
            if "WLC-1" in self.monitor.states and "WLC-2" in self.monitor.states and self.devices.batch is None:
                break
            deadline.wait(.01)
        code, cache, snap_body = self.request({"action": "read", "id": "WLC-1", "table": "명령 결과", "page": 0},
                                              path="/api/desktop/devices")
        self.assertEqual((code, cache), (200, "no-store"))
        self.assertNotIn(MARKER, snap_body)
        snap = json.loads(snap_body)
        wlc1 = next(s for s in snap["slots"] if s["id"] == "WLC-1")
        radio_src = next(s for s in wlc1["sources"] if s["command"] == RADIO)
        sidecar = radio_src["capture"]
        self.assertEqual((sidecar["availability"], sidecar["relation"], sidecar["mode"]),
                         ("available", "same_attempt", "routine"))
        snap_id = sidecar["snapshot_id"]
        run_id = sidecar["run_id"]
        self.assertTrue(snap_id and run_id)

        # Monitor start / _begin_sequence / open_session must NEVER be called by open/view/check/close.
        with patch.object(self.monitor, "start", side_effect=AssertionError("unexpected monitor.start")), \
             patch.object(self.devices, "_begin_sequence", side_effect=AssertionError("unexpected _begin_sequence")), \
             patch("awqm.device_profiles.open_session", side_effect=AssertionError("unexpected SSH")):
            # Cross-device open for WLC-1's snapshot_id using WLC-2 is denied.
            code, _, wrong_owner = self.request({"action": "open", "id": "WLC-2", "snapshot_id": snap_id, "view": "1" * 64})
            self.assertEqual(code, 200)
            self.assertFalse(json.loads(wrong_owner)["granted"])

            # Valid open for WLC-1 creates a grant with no-store and no raw marker.
            gkey = "2" * 64
            open_request = {"action": "open", "id": "WLC-1", "snapshot_id": snap_id, "view": gkey}
            check_request = open_request | {"action": "check", "run_id": run_id}
            view_request = check_request | {"action": "view", "command": RADIO}
            close_request = {"action": "close", "view": gkey}
            code, cache, opened_body = self.request({"action": "open", "id": "WLC-1", "snapshot_id": snap_id, "view": gkey})
            self.assertEqual((code, cache), (200, "no-store"))
            self.assertNotIn(MARKER, opened_body)
            opened = json.loads(opened_body)
            self.assertTrue(opened["granted"])
            self.assertEqual((opened["snapshot_id"], opened["run_id"], opened["command"]), (snap_id, run_id, RADIO))

            for wrong in ({"Origin": "https://outside.invalid"}, {"Host": "outside.invalid"},
                          {"X-AWQM-Settings": "wrong"}):
                for request in (open_request, check_request, view_request, close_request):
                    with self.subTest(request=request["action"], header=next(iter(wrong))):
                        code, _, body = self.request(request, headers=wrong)
                        self.assertEqual(code, 403)
                        self.assertNotIn(MARKER, body)

            # Check grant without reading raw.
            with patch.object(self.devices.captures, "read_recent", side_effect=AssertionError("raw access")):
                chk = {"action": "check", "id": "WLC-1", "view": gkey, "run_id": run_id, "snapshot_id": snap_id}
                code, cache, checked = self.request(chk)
                self.assertEqual((code, cache, json.loads(checked)), (200, "no-store", {"active": True}))
                self.assertEqual(json.loads(self.request(chk | {"id": "WLC-2"})[2]), {"active": False})
                self.assertEqual(json.loads(self.request(chk | {"view": "3" * 64})[2]), {"active": False})

            # View succeeds ONLY with exact owner + grant key + snapshot_id + run_id + command.
            vreq = {"action": "view", "id": "WLC-1", "view": gkey, "command": RADIO, "run_id": run_id, "snapshot_id": snap_id}
            for bad in ({"id": "WLC-2"}, {"view": "4" * 64}, {"command": "show cpuload"}, {"run_id": "0" * 32}):
                self.assertEqual(json.loads(self.request(vreq | bad)[2]), {"capture": None})
            code, cache, viewed_body = self.request(vreq)
            self.assertEqual((code, cache), (200, "no-store"))
            self.assertIn(MARKER, viewed_body)
            self.assertEqual(json.loads(viewed_body)["capture"]["snapshot_id"], snap_id)

            # Close releases grant ONLY; recent snapshot remains reopenable with a new key!
            self.assertEqual(self.request(close_request)[:2], (200, "no-store"))
            self.assertEqual(json.loads(self.request(vreq)[2]), {"capture": None})
            gkey2 = "5" * 64
            reopened = json.loads(self.request({"action": "open", "id": "WLC-1", "snapshot_id": snap_id, "view": gkey2})[2])
            self.assertTrue(reopened["granted"])
            self.assertIn(MARKER, self.request(vreq | {"view": gkey2})[2])
            self.assertEqual(self.request({"action": "close", "view": gkey2})[0], 200)

    def test_recent_survives_normal_stop_but_is_revoked_by_remove_account_key_change_handoff_and_close(self):
        # Populate WLC-1 and WLC-2 via start_all.
        self.assertEqual(self.request({"action": "start_all"}, path="/api/desktop/devices")[0], 200)
        for _ in range(100):
            if "WLC-1" in self.monitor.states and "WLC-2" in self.monitor.states and self.devices.batch is None:
                break
            threading.Event().wait(.01)

        snap1 = self.devices.captures.recent_metadata("WLC-1", RADIO).snapshot_id
        snap2 = self.devices.captures.recent_metadata("WLC-2", RADIO).snapshot_id

        # 1) Normal stop preserves WLC-1 recent snapshot for reopen!
        self.assertEqual(self.request({"action": "stop", "id": "WLC-1"}, path="/api/desktop/devices")[0], 200)
        res = json.loads(self.request({"action": "open", "id": "WLC-1", "snapshot_id": snap1, "view": "a" * 63 + "1"})[2])
        self.assertTrue(res["granted"])

        # 2) key_changed revokes WLC-1 only; WLC-2 remains openable.
        self.devices._save_identity("WLC-1", "key_changed")
        res_after_key = json.loads(self.request({"action": "open", "id": "WLC-1", "snapshot_id": snap1, "view": "a" * 63 + "2"})[2])
        self.assertFalse(res_after_key["granted"])
        res_wlc2 = json.loads(self.request({"action": "open", "id": "WLC-2", "snapshot_id": snap2, "view": "a" * 63 + "3"})[2])
        self.assertTrue(res_wlc2["granted"])
        self.request({"action": "close", "view": "a" * 63 + "3"})

        # 3) Remove revokes WLC-2.
        self.assertEqual(self.request({"action": "remove", "id": "WLC-2"}, path="/api/desktop/devices")[0], 200)
        self.assertEqual(self.request({"action": "open", "id": "WLC-2", "snapshot_id": snap2, "view": "a" * 63 + "4"})[0], 400)

        # Re-populate WLC-1 and verify account change revokes it.
        self.assertEqual(self.request({"action": "start_all"}, path="/api/desktop/devices")[0], 200)
        for _ in range(100):
            if self.devices.captures.recent_metadata("WLC-1", RADIO) and self.devices.batch is None:
                break
            threading.Event().wait(.01)
        snap1_b = self.devices.captures.recent_metadata("WLC-1", RADIO).snapshot_id
        # If the original three-second HTTP deadline trips, locate the
        # boundary without dumping request contents or changing the deadline.
        stages = deque(maxlen=16)
        clock = monotonic()
        stage_lock = threading.Lock()

        def record(label, phase):
            with stage_lock:
                stages.append((label, phase, round(monotonic() - clock, 3)))

        def traced(method, label):
            def run(*args, **kwargs):
                record(label, "entered")
                try:
                    return method(*args, **kwargs)
                finally:
                    record(label, "exited")
            return run

        with ExitStack() as trace:
            for obj, name, label in (
                (self.devices, "dispatch", "dispatch"),
                (self.devices, "_configure", "configure"),
                (self.devices.profiles, "configure_shared", "profile_transaction"),
                (self.devices, "_record_intervention", "record_intervention"),
                (self.devices.captures, "clear", "clear_captures"),
                (self.monitor, "stop", "stop_fixture"),
            ):
                trace.enter_context(patch.object(obj, name, traced(getattr(obj, name), label)))
            try:
                status = self.request({
                    "action": "configure", "username": "fixture", "password": "new-password",
                    "remember": False, "hosts": ["192.0.2.1"],
                }, path="/api/desktop/devices")[0]
            except TimeoutError:
                with stage_lock:
                    progress = tuple(stages)
                self.fail(f"configure HTTP deadline exceeded; elapsed={monotonic() - clock:.3f}s "
                          f"stage trace={progress}")
        self.assertEqual(status, 200)
        res_acct = json.loads(self.request({"action": "open", "id": "WLC-1", "snapshot_id": snap1_b, "view": "a" * 63 + "5"})[2])
        self.assertFalse(res_acct["granted"])

        # Re-populate and verify prepare_handoff revokes and blocks capture requests (409).
        self.assertEqual(self.request({"action": "start_all"}, path="/api/desktop/devices")[0], 200)
        for _ in range(100):
            if self.devices.captures.recent_metadata("WLC-1", RADIO) and self.devices.batch is None:
                break
            threading.Event().wait(.01)
        snap1_c = self.devices.captures.recent_metadata("WLC-1", RADIO).snapshot_id
        self.assertEqual(self.request({"action": "prepare_handoff"}, path="/api/desktop/devices")[0], 200)
        self.assertEqual(self.request({"action": "open", "id": "WLC-1", "snapshot_id": snap1_c, "view": "a" * 63 + "6"})[0], 409)
        self.assertIsNone(self.devices.captures.recent_metadata("WLC-1", RADIO))

        # App close revokes and returns 503.
        self.devices.close()
        self.assertEqual(self.request({"action": "open", "id": "WLC-1", "snapshot_id": snap1_c, "view": "a" * 63 + "7"})[0], 503)

    def test_unexpected_capture_exception_text_never_reaches_the_browser(self):
        with patch.object(self.devices,"capture_request",side_effect=ValueError(MARKER)):
            code, _, body = self.request({"action":"view"})
        self.assertEqual(code,400)
        self.assertNotIn(MARKER,body)
