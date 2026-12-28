"""Selection receipts, retries and scope changes on a real loopback Desktop API."""
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from urllib.parse import urlsplit

from awqm.storage import DatabaseCheckTimeout
from tests.test_desktop_start_503_hardening import _post_devices
from tests.test_startup_recovery import until
from tools.desktop_http_fixture import server


class SelectedRecoveryTests(TestCase):
    def setUp(self):
        tmp = self.enterContext(TemporaryDirectory())
        url, self.token, self.web = self.enterContext(server(Path(tmp) / "desktop"))
        self.port = urlsplit(url).port
        self.web.profiles.configure_shared("fixture", "fixture-only-password", False,
                                           [f"192.0.2.{i}" for i in range(1, 11)])
        self.request = dict(action="start_selected", ids=["WLC-1","WLC-2","WLC-3"],
                            revision=self.web.observation_scope_revision, request_id="a"*32)

    def post(self, **data):
        return _post_devices(self.port, self.token, data)

    def blocked(self):
        with patch.object(self.web.monitor, "start", side_effect=DatabaseCheckTimeout("fixture")):
            status, result = self.post(**self.request)
            self.assertEqual(status, 200, result)
            until(lambda: not self.web.startup.pending())
        attempt = self.web.startup.status()["startup"]
        self.assertTrue(attempt["selected"])
        self.assertEqual(attempt["reason"], "storage_check_timeout")
        return attempt["id"]

    def test_exact_receipt_survives_reply_loss_and_does_not_start_again(self):
        key = self.request["request_id"]
        lookup = dict(action="selected_start_status", request_id=key)
        self.assertEqual(self.post(**lookup)[1]["start_state"], "unknown")
        with patch.object(self.web.monitor, "start", wraps=self.web.monitor.start) as start:
            status, first = self.post(**self.request)
            self.assertEqual(status, 200, first)
            status, replay = self.post(**self.request)
            self.assertEqual(status, 200, replay)
            self.assertEqual(replay["attempt_id"], first["startup"]["id"])
            until(lambda: not self.web.startup.pending())
            self.assertEqual(self.post(**lookup)[1], replay)
            self.assertEqual(self.post(**self.request)[1], replay)
            self.assertEqual(start.call_count, 3)
        self.assertNotIn("fixture-only", repr(replay))
        self.assertNotIn("192.0.2.", repr(replay))
        self.assertNotEqual(self.post(**{**self.request, "ids":["WLC-4"]})[0], 200)
        self.assertNotEqual(self.post(**{**self.request, "revision":999})[0], 200)
        self.assertEqual(self.web.dispatch(lookup, owner="different-session")["start_state"], "unknown")
        other = self.post(**{**self.request, "ids":["WLC-4"], "request_id":"b"*32})[1]
        self.assertNotEqual(other["startup"]["id"], replay["attempt_id"])
        self.assertEqual(self.post(**lookup)[1], replay)
        until(lambda: not self.web.startup.pending())

    def test_retry_is_restricted_to_eligible_original_devices_even_if_paused_after_preview(self):
        previous = self.blocked()
        preview = dict(action="selected_start_preview", retry_of=previous)
        self.assertEqual(self.post(**preview)[1]["ids"], self.request["ids"])
        self.assertEqual(self.post(action="pause_wlc", id="WLC-2")[0], 200)
        retry = {**self.request, "request_id":"d"*32, "retry_of":previous}
        self.assertNotEqual(self.post(**retry)[0], 200)
        status, ready = self.post(**preview)
        self.assertEqual(status, 200, ready)
        self.assertEqual(ready["ids"], ["WLC-1","WLC-3"])
        retry.update(revision=ready["revision"])
        for ids in (["WLC-4"],["WLC-3"],["WLC-1","WLC-4"]):
            self.assertNotEqual(self.post(**{**retry, "ids":ids})[0], 200)
        self.assertFalse(self.web.monitor.requests)
        status, result = self.post(**{**retry,"ids":ready["ids"]})
        self.assertEqual(status, 200, result)
        until(lambda: not self.web.startup.pending())
        self.assertEqual(self.web.monitor.requests, [("WLC-1",False),("WLC-3",False)])
        self.assertNotEqual(self.post(**preview)[0], 200)

    def _selection_token(self):
        status, state = self.post(action="read", id=None, table="AP", page=0)
        self.assertEqual(status, 200)
        return state["selection_token"]

    def test_receipt_is_bound_to_original_roster_token_before_session_password(self):
        self.web.profiles.forget_session()
        token = self._selection_token()
        request = {**self.request, "mode":"selected", "selection_token":token,
                   "password":"fixture-only-password"}
        status, first = self.post(**request)
        self.assertEqual(status, 200, first)
        until(lambda: not self.web.startup.pending())
        self.assertNotEqual(self._selection_token(), token)
        self.assertEqual(self.post(**request)[1]["attempt_id"], first["startup"]["id"])
        for changed in ({"mode":"resume"}, {"selection_token":self._selection_token()}):
            self.assertEqual(self.post(**{**request,**changed})[0], 400)
        self.assertEqual(self.web.monitor.requests, [(i,False) for i in request["ids"]])

    def test_resume_recovery_keeps_only_original_paused_subset_and_rechecks_token(self):
        status, first = self.post(**self.request)
        self.assertEqual(status, 200, first)
        until(lambda: not self.web.startup.pending())
        self.web.toggle_collection_pause()
        self.request.update(ids=["WLC-1", "WLC-3"], mode="resume", request_id="b"*32,
                            selection_token=self._selection_token())
        previous = self.blocked()
        self.web.profiles.append_shared_devices(["192.0.2.80"])
        status, ready = self.post(action="selected_start_preview", retry_of=previous)
        self.assertEqual(status, 200, ready)
        self.assertEqual(ready["ids"], ["WLC-1", "WLC-3"])
        self.assertEqual(ready["mode"], "resume")
        self.assertEqual(ready["selection_token"], self._selection_token())
        retry = {**self.request, "request_id":"c"*32, "retry_of":previous}
        self.assertEqual(self.post(**retry)[0], 400)  # Token from before the new registration.
        retry.update(selection_token=ready["selection_token"])
        for ids in (["WLC-2"], ["WLC-1","WLC-3","WLC-11"]):
            self.assertEqual(self.post(**{**retry, "ids":ids})[0], 400)
        self.assertEqual(self.post(**retry)[0], 200)
        until(lambda: not self.web.startup.pending())
        self.assertEqual(self.web.monitor.requests,
                         [(i,False) for i in ("WLC-1","WLC-2","WLC-3","WLC-1","WLC-3")])

    def test_recovery_rejects_replaced_profile_even_when_address_was_reused(self):
        previous = self.blocked()
        hosts = [f"192.0.2.{n}" for n in range(1,11)]
        self.web.profiles.configure_shared("fixture","fixture-only-password",False,hosts[1:])
        self.web.profiles.configure_shared("fixture","fixture-only-password",False,hosts)
        self.assertEqual(self.post(action="selected_start_preview", retry_of=previous)[0], 400)
        self.assertFalse(self.web.monitor.requests)

    def test_large_existing_roster_retry_cannot_silently_add_another_controller(self):
        self.web.profiles.append_shared_devices([f"192.0.2.{n}" for n in range(11,22)])
        self.request.update(ids=[f"WLC-{n}" for n in range(1,22)], mode="existing",
                            selection_token=self._selection_token())
        previous = self.blocked()
        status, ready = self.post(action="selected_start_preview", retry_of=previous)
        self.assertEqual(status, 200, ready)
        self.assertEqual(ready["ids"], self.request["ids"])
        self.assertEqual(ready["mode"], "existing")
        retry = {**self.request, "request_id":"d"*32, "retry_of":previous,
                 "selection_token":ready["selection_token"]}
        self.assertEqual(self.post(**{**retry,"mode":"selected"})[0], 400)
        self.assertEqual(self.post(**{**retry,"ids":retry["ids"]+["WLC-22"]})[0], 400)
        self.assertFalse(self.web.monitor.requests)
        self.assertEqual(self.post(**retry)[0], 200)
        until(lambda: not self.web.startup.pending())
        self.assertEqual(self.web.monitor.requests, [(i,False) for i in ready["ids"]])

    def test_two_simultaneous_requests_have_one_attempt_and_one_connection_per_device(self):
        barrier = Barrier(2)
        def send():
            barrier.wait(timeout=5)
            return self.post(**self.request)
        with ThreadPoolExecutor(max_workers=2) as pool:
            replies = [job.result(timeout=10) for job in [pool.submit(send), pool.submit(send)]]
        self.assertEqual([code for code,_ in replies], [200, 200])
        results = {reply["start_state"]:reply for _,reply in replies}
        self.assertEqual(results["starting"]["startup"]["id"], results["accepted"]["attempt_id"])
        until(lambda: not self.web.startup.pending())
        self.assertEqual(self.web.monitor.requests, [(i,False) for i in self.request["ids"]])

    def test_expired_key_cannot_be_reused_as_a_new_command(self):
        with patch.object(self.web.startup, "RECEIPT_LIMIT", 1):
            self.blocked()
            first = dict(self.request)
            self.request["request_id"] = "b"*32
            self.blocked()
        lookup = dict(action="selected_start_status", request_id=first["request_id"])
        self.assertEqual(self.post(**lookup)[1]["start_state"], "unknown")
        self.assertEqual(self.post(**first)[0], 400)
        self.assertFalse(self.web.monitor.requests)

    def test_malformed_keys_unknown_receipts_and_unrelated_sessions(self):
        for key in ("", None, 2, "Z"*32, [], "0"*33):
            self.assertNotEqual(self.post(**{**self.request, "request_id":key})[0], 200)
            self.assertNotEqual(self.post(action="selected_start_status", request_id=key)[0], 200)
        previous = self.blocked()
        with self.assertRaises(ValueError):
            self.web.dispatch(dict(action="selected_start_preview",retry_of=previous),owner="other")
        self.assertNotEqual(self.post(action="selected_start_preview",retry_of="0"*32)[0], 200)
        self.web.monitor.login_blocked = True
        self.assertEqual(self.post(action="selected_start_preview",retry_of=previous)[1]["ids"], [])
        self.web.monitor.login_blocked = False
        self.web.profiles.configure_shared("fixture","fixture-only-password",False,["192.0.2.99"])
        self.assertNotEqual(self.post(action="selected_start_preview",retry_of=previous)[0], 200)
        self.assertFalse(self.web.monitor.requests)
