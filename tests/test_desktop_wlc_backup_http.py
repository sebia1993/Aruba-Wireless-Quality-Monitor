"""Desktop loopback roundtrip on synthetic transport and isolated profiles."""
import http.client
import json
import tempfile
import threading
import unittest
from unittest.mock import patch

from awqm import dpapi, portable_wlc_backup, portable_wlc_groups
from awqm.desktop_web import desktop_server
from awqm.device_profiles import DeviceProfile, Profiles
from awqm.device_web import DeviceWeb
import test_wlc_backup_observation as fixture


PATH = "/api/desktop/wlc-metadata-backup"


def preview_failure_category(body):
    """No arbitrary HTTP body, receipt, account or address in CI logs."""
    known = {
        "현재 수집에서 확인된 WLC가 없습니다. 장비 상태를 확인하세요.": "live_wlc_proof_unavailable",
        "WLC 메타 백업 요청을 확인하세요.": "invalid_wlc_backup_request",
        "장비 또는 백업 선택이 변경되었습니다. 다시 미리보기를 확인하세요.": "stale_wlc_backup_receipt",
        "장비 설정 요청을 확인하세요.": "generic_settings_error",
        "요청 형식과 크기를 확인하세요.": "invalid_http_body",
    }
    error = body.get("error") if type(body) is dict else None
    return known.get(error, "unclassified") if type(error) is str else "unclassified"


class DesktopWlcBackupHttpTests(unittest.TestCase):
    def test_preview_failure_evidence_is_allowlisted(self):
        self.assertEqual(preview_failure_category({"error": "현재 수집에서 확인된 WLC가 없습니다. 장비 상태를 확인하세요.", "receipt": "secret"}), "live_wlc_proof_unavailable")
        self.assertEqual(preview_failure_category({"error": "private path, account, IP"}), "unclassified")
        self.assertEqual(preview_failure_category({"error": {"receipt": "secret"}}), "unclassified")

    def test_loopback_token_exact_preview_and_no_mutation_until_apply(self):
        # Borrow a live synthetic collector, not a production SSH connection.
        self.key = fixture.WlcBackupObservationTests.key
        monitor, device, _ = fixture.WlcBackupObservationTests.start(self, "192.0.2.1")
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(dpapi, "protect", side_effect=lambda value: b"x"+value))
        self.enterContext(patch.object(dpapi, "unprotect", side_effect=lambda value: value[1:]))
        store = Profiles(tmp)
        store.save(DeviceProfile(device.id, device.host, device.username, self.key), "synthetic", False)
        with store._database() as db:
            db.execute("INSERT INTO ssh_host_keys VALUES (?,22,?)", (device.host, self.key))
        store.set_wan_slow_link(device, True)
        web = DeviceWeb(profiles=store, monitor=monitor, core_only=True)
        server = self.enterContext(desktop_server(0, settings_token="test-grant", devices=web))
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        self.addCleanup(worker.join, 5)
        self.addCleanup(server.shutdown)
        port = server.server_port
        def post(data, *, token="test-grant", origin=None, path=PATH):
            connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            with self.subTest(operation=data.get("action")):
                try:
                    connection.request("POST", path, body=json.dumps(data).encode(),
                                       headers={"Content-Type":"application/json", "X-AWQM-Settings":token,
                                                "Origin":origin or f"http://127.0.0.1:{port}"})
                    response = connection.getresponse()
                    self.assertEqual(response.getheader("Cache-Control"), "no-store")
                    return response.status, json.loads(response.read())
                finally:
                    connection.close()
        export = {"action":"export", "kind":"links"}
        self.assertEqual(post(export, token="bad")[0], 403)
        self.assertEqual(post(export, origin="http://example.invalid")[0], 403)
        self.assertEqual(post(export, path="/api/desktop/devices")[0], 400)
        self.assertEqual(post({**export, "host":device.host})[0], 400)
        status, body = post(export)
        self.assertEqual(status, 200, body)
        self.assertNotIn(device.host, json.dumps(body))
        self.assertNotIn(self.key, json.dumps(body))
        self.assertNotIn("synthetic", json.dumps(body))
        self.assertEqual(list(portable_wlc_backup.decode_wlc_backup(body["file"].encode()).values()),
                         [{"wanSlowLink":True}])
        status, groups = post({**export, "kind":"groups"})
        self.assertEqual(status, 200)
        self.assertEqual(portable_wlc_groups.decode_groups(groups["file"].encode()), [])
        store.set_wlc_sites({device.id:"시험 동관"},store.wlc_sites()["revision"])
        status, sites = post({**export,"kind":"sites"})
        self.assertEqual(status, 200, sites)
        self.assertEqual(list(portable_wlc_groups.decode_sites(sites["file"].encode()).values()), ["시험 동관"])
        store.set_wlc_sites({},store.wlc_sites()["revision"])
        site_req = {"action":"preview","kind":"sites","file":sites["file"],"mode":"merge"}
        status, preview_site = post(site_req)
        self.assertEqual(status, 200, preview_site)
        self.assertEqual(preview_site["changes"],[{"before":None,"after":"시험 동관"}])
        self.assertEqual(store.wlc_sites()["group_names"],{})
        status, applied_site = post({**site_req,"action":"apply","receipt":preview_site["receipt"]})
        self.assertEqual(status, 200, applied_site)
        self.assertEqual(applied_site["changed"],1)
        self.assertEqual(store.wlc_sites()["group_names"],{device.id:"시험 동관"})
        store.set_wan_slow_link(device, False)
        req = {"action":"preview", "kind":"links", "file":body["file"], "mode":"replace"}
        status, preview = post(req)
        self.assertEqual(status, 200, preview)
        self.assertEqual(preview["enabled"], 1)
        self.assertFalse(store.wan_slow_link(device))
        apply = {**req, "action":"apply", "receipt":preview["receipt"]}
        self.assertEqual(post({**apply, "file":body["file"]+" "})[0], 400)
        self.assertEqual(post({**apply, "mode":"merge"})[0], 400)
        self.assertFalse(store.wan_slow_link(device))
        status, applied_links = post(apply)
        self.assertEqual(status, 200, applied_links)
        self.assertEqual(applied_links["changed"], 1)
        self.assertTrue(store.wan_slow_link(device))
        self.assertEqual(post(apply)[0], 400)
        self.assertEqual([event["event"] for event in web.operations.audit_log().recent_settings()],
                         ["desktop_wlc_metadata_restored"]*2)
        with patch("awqm.device_web._backup_clock", return_value=10):
            status, preview = post(req)
            self.assertEqual(status, 200, preview_failure_category(preview))
        with patch("awqm.device_web._backup_clock", return_value=311):
            self.assertEqual(post({**apply, "receipt":preview["receipt"]})[0], 400)
        self.assertTrue(store.wan_slow_link(device))
        status, preview = post(req)
        self.assertEqual(status, 200, preview_failure_category(preview))
        monitor.stop(device.id)
        self.assertEqual(post({**apply, "receipt":preview["receipt"]})[0], 400)
        self.assertTrue(store.wan_slow_link(device))
