import tempfile
import unittest
import sys
import hashlib
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from tools.installed_app_validation import verified_uninstaller


class UpgradeExitChecks(unittest.TestCase):
    def setUp(self):
        self.setup = Mock(pid=2121)
        self.setup.poll.return_value = None
        self.user = Mock()
        self.user.FindWindowW.return_value = 300
        self.user.GetDlgItem.side_effect = lambda hwnd, key: hwnd + key
        self.owner = {300: 2121, 306: 2121, 307: 2121}
        self.default = 0x534B0007

        def owner(hwnd, pid):
            pid._obj.value = self.owner[hwnd]
            return 1

        def kind(hwnd, out, _size):
            out.value = "#32770" if hwnd == 300 else "Button"
            return len(out.value)

        def default(hwnd, message, _wparam, _lparam, _flags, _timeout, out):
            self.assertEqual((hwnd, message), (300, 0x0400))
            out._obj.value = self.default
            return 1

        self.user.GetWindowThreadProcessId.side_effect = owner
        self.user.GetClassNameW.side_effect = kind
        self.user.SendMessageTimeoutW.side_effect = default

    def test_clicks_only_the_verified_installer_and_exact_native_button(self):
        from tools.installed_app_validation import _answer_hung_update
        for approve, expected in ((False, 307), (True, 306)):
            with self.subTest(approve=approve):
                intact = Mock()
                _answer_hung_update(self.user, self.setup, intact, approve=approve)
                intact.assert_called_once_with()
                self.user.FindWindowW.assert_called_with("#32770", "AWQM 업데이트 · 강제 종료 확인")
                self.user.PostMessageW.assert_called_once_with(expected, 0x00F5, 0, 0)
                self.user.PostMessageW.reset_mock()

    def test_wrong_owner_default_or_changed_dialog_never_clicks(self):
        from tools.installed_app_validation import _answer_hung_update
        for invalid_owner in self.owner:
            self.owner[invalid_owner] = 999
            with self.assertRaises(RuntimeError):
                _answer_hung_update(self.user, self.setup, Mock(), approve=True)
            self.owner[invalid_owner] = self.setup.pid
        with self.assertRaises(RuntimeError):
            _answer_hung_update(self.user, self.setup, lambda: self.owner.update({306: 777}), approve=True)
        self.owner[306] = self.setup.pid
        self.default = 0x534B0006
        with self.assertRaisesRegex(RuntimeError, "default to No"):
            _answer_hung_update(self.user, self.setup, Mock(), approve=True)
        self.user.PostMessageW.assert_not_called()

    def test_silent_abort_never_answers_a_dialog_or_accepts_a_success_code(self):
        from tools.installed_app_validation import _check_update_refusal
        with patch("tools.installed_app_validation.subprocess.Popen", return_value=self.setup) as launch, \
                patch("tools.installed_app_validation.time.monotonic", side_effect=[0, 6, 8]):
            self.setup.wait.return_value = 1
            self.setup.poll.return_value = 1
            checked = Mock()
            _check_update_refusal("installer.exe", self.user, checked, silent=True)
            checked.assert_called_once_with()
            launch.assert_called_once_with(["installer.exe", "/VERYSILENT", "/SUPPRESSMSGBOXES"])
            self.setup.wait.return_value = 0
            with self.assertRaises(RuntimeError):
                _check_update_refusal("installer.exe", self.user, checked, silent=True)
        self.user.PostMessageW.assert_not_called()

    def test_writer_lock_must_be_released_and_check_keeps_history_unchanged(self):
        import sqlite3
        from contextlib import closing
        from tools.installed_app_validation import _check_released_databases
        with tempfile.TemporaryDirectory() as tmp:
            history = Path(tmp) / "history.sqlite"
            with closing(sqlite3.connect(history)) as db:
                db.execute("CREATE TABLE history(id PRIMARY KEY)")
                before = history.read_bytes()
                db.execute("BEGIN IMMEDIATE")
                with self.assertRaises(sqlite3.OperationalError):
                    _check_released_databases(history)
            _check_released_databases(history)
            self.assertEqual(before, history.read_bytes())


class ImmediatePriorUpgradeTests(unittest.TestCase):
    def test_prior_upgrade_timeout_phase_distinguishes_seed_action_without_payload(self):
        from tools.installed_app_validation import verify_previous_rc_upgrade
        previous=SimpleNamespace(read_bytes=lambda:b"fixture")
        phases=[]
        calls=[]
        def fake_validate(*args,**kwargs):
            kwargs["progress"]("local dashboard document requested")
            kwargs["progress"]("local dashboard document verified")
            kwargs["check_dashboard"](None,"unused","test-secret-token",kwargs["expected_profile"])
        def fake_api(body):
            calls.append(body["action"])
            if body["action"]=="read":
                return {"collector_version":"1.0.50","slots":[],
                        "account":{"remember":False,"has_password":False}}
            if body["action"]=="interval":raise TimeoutError("timed out")
            return {"ok":True}
        with tempfile.TemporaryDirectory() as tmp, patch(
                "tools.installed_app_validation.hashlib.sha256",return_value=SimpleNamespace(
                    hexdigest=lambda:"2e20342a72072d7f8cec26308787fb103fc228c300c62e8217dd288af29d09a6")), patch(
                "tools.installed_app_validation.validate",side_effect=fake_validate), patch(
                "tools.installed_app_validation.desktop_api",return_value=fake_api):
            root=Path(tmp)
            with self.assertRaisesRegex(TimeoutError,"timed out"):
                verify_previous_rc_upgrade(previous,root/"new.exe",root/"app.exe",root/"core.db",
                                           "1.0.67",phases.append,root,unresponsive=True)
        self.assertEqual(calls,["read","configure","interval"])
        self.assertEqual(phases[-1],"prior 1.0.50 settings interval requested")
        self.assertIn("prior 1.0.50: local dashboard document requested",phases)
        self.assertNotIn("test-secret-token"," ".join(phases))
        self.assertNotIn("192.0.2.5"," ".join(phases))
        self.assertNotIn("fixture-rc-upgrade"," ".join(phases))

    def test_pinned_ui3_upgrader_diagnostic_distinguishes_seed_timeout_without_payload(self):
        from tools.installed_app_validation import verify_previous_rc_upgrade
        previous=SimpleNamespace(read_bytes=lambda:b"fixture")
        phases=[];calls=[]
        def fake_validate(*args,**kwargs):
            kwargs["progress"]("browser dashboard response verified; checking installed callback")
            kwargs["check_dashboard"](None,"unused","test-secret-token",kwargs["expected_profile"])
        def fake_api(body):
            calls.append(body["action"])
            if body["action"]=="set_display_groups":raise TimeoutError("timed out")
            if body["action"]=="display_groups":return {"revision":"fixture"}
            return {}
        with tempfile.TemporaryDirectory() as tmp,patch(
                "tools.installed_app_validation.hashlib.sha256",return_value=SimpleNamespace(
                    hexdigest=lambda:"c5fc85b2761035e2b57d11d25637a474af6b8ff04a214665ab4b06a43c1790cb")),patch(
                "tools.installed_app_validation.validate",side_effect=fake_validate),patch(
                "tools.installed_app_validation.desktop_api",return_value=fake_api):
            root=Path(tmp)
            with self.assertRaisesRegex(TimeoutError,"timed out"):
                verify_previous_rc_upgrade(previous,root/"new.exe",root/"app.exe",root/"core.db",
                                           "1.0.66",phases.append,root)
        self.assertEqual(calls,["configure","interval","alerts","display_groups","set_display_groups"])
        self.assertEqual(phases[-1],"prior 1.0.29 settings set_display_groups requested")
        self.assertIn("prior 1.0.29: browser dashboard response verified; checking installed callback",phases)
        for sensitive in ("test-secret-token","192.0.2.5","fixture-rc-upgrade","Preview HA"):
            self.assertNotIn(sensitive," ".join(phases))

    def test_live_prior_uses_one_readiness_read_before_single_seed_and_reports_timeout(self):
        from tools.installed_app_validation import verify_previous_rc_upgrade
        previous=SimpleNamespace(read_bytes=lambda:b"fixture")
        phases=[];calls=[]
        def fake_validate(*args,**kwargs):
            kwargs["check_dashboard"](None,"unused","test-secret-token",kwargs["expected_profile"])
        def fake_api(body):
            calls.append(body["action"])
            if body["action"]=="read":
                return {"collector_version":"1.0.50","slots":[],
                        "account":{"remember":False,"has_password":False}}
            raise TimeoutError("timed out")
        with tempfile.TemporaryDirectory() as tmp, patch(
                "tools.installed_app_validation.hashlib.sha256",return_value=SimpleNamespace(
                    hexdigest=lambda:"2e20342a72072d7f8cec26308787fb103fc228c300c62e8217dd288af29d09a6")),patch(
                "tools.installed_app_validation.validate",side_effect=fake_validate),patch(
                "tools.installed_app_validation.desktop_api",return_value=fake_api):
            root=Path(tmp)
            with self.assertRaisesRegex(TimeoutError,"timed out"):
                verify_previous_rc_upgrade(previous,root/"new.exe",root/"app.exe",root/"devices.sqlite3",
                                           "1.0.66",phases.append,root)
        self.assertEqual(calls,["read","configure"])
        self.assertIn("prior 1.0.50 settings read received",phases)
        self.assertIn("prior 1.0.50 settings configure requested",phases)
        self.assertIn("waiting_headers"," ".join(phases))
        self.assertIn("db_missing"," ".join(phases))
        for sensitive in ("test-secret-token","192.0.2.5","fixture-rc-upgrade"):
            self.assertNotIn(sensitive," ".join(phases))

    def test_old_seed_only_has_bounded_transport_and_requires_acknowledgment(self):
        import io
        import json
        from contextlib import contextmanager
        from urllib.error import HTTPError
        from tools.installed_app_validation import verify_previous_rc_upgrade
        versions={
            "1.0.50":"2e20342a72072d7f8cec26308787fb103fc228c300c62e8217dd288af29d09a6",
            "1.0.52":"49d3f00085406e3bc1f23ffc3e731e3ed41c07c82e539deb4ad46a26a4e07bec",
            "1.0.62":"5ccd3688f575e797979d60a9578fcdb51789341134ffaaa0e9fb2938893721a5",
            "1.0.63":"aa723e027924192907fe374626fb7674a4b9acee7a24aef7a61f1c9cc2520d91",
            "1.0.70":"4afab1b0944a615bac593538bbc150e81e2f73b0af306aeb49a093569eb772d1",
            "1.0.74":"8b8f967a81a36c160591c0813dcd1f2580290f015ba1c8236faf11a3752704ba",
            "1.0.75":"a0036bab50a3d2e982cf6e2bf3aeed2234169763b188b763a6aae495cc422d75",
            "1.0.76":"59eeb76a24ec57d1fda4f75c8b1feee7adc7dda1efdbd72d8a1a1f27c1f7315e",
            "1.0.29":"c5fc85b2761035e2b57d11d25637a474af6b8ff04a214665ab4b06a43c1790cb",
        }
        for version,digest in versions.items():
            for mode in ("slow_success","timeout","http503","not_acknowledged"):
                if version=="1.0.29" and mode!="slow_success":continue
                with self.subTest(version=version,mode=mode), tempfile.TemporaryDirectory() as tmp:
                    calls=[]; phases=[]; clock=[0.0]; saved=[False]
                    @contextmanager
                    def open_response(request,timeout):
                        data=json.loads(request.data);action=data["action"]
                        calls.append((action,timeout))
                        if action=="configure":
                            delay=5.25 if mode!="timeout" else 16.0
                            clock[0]+=min(delay,timeout)
                            if delay>timeout:raise TimeoutError("timed out")
                            if mode=="http503":raise HTTPError(request.full_url,503,"fixture",{},None)
                            value={"ok":mode!="not_acknowledged"};saved[0]=value["ok"]
                        elif action=="read":
                            value={"collector_version":version,"interval":137,"alerts_enabled":True,
                                "account":{"username":"fixture-rc-upgrade" if saved[0] else "",
                                           "remember":saved[0],"has_password":saved[0]},
                                "slots":[{"profile":{"host":"192.0.2.5"},"running":False}] if saved[0] else []}
                        else:value={"ok":True}
                        yield io.BytesIO(json.dumps(value).encode())
                    def fake_validate(*args,**kwargs):
                        return kwargs["check_dashboard"](SimpleNamespace(open=open_response),
                            "http://127.0.0.1:12345","test-secret-token",kwargs["expected_profile"])
                    root=Path(tmp);prev=SimpleNamespace(read_bytes=lambda:b"fixture")
                    with patch("tools.installed_app_validation.hashlib.sha256",return_value=SimpleNamespace(hexdigest=lambda:digest)), \
                         patch("tools.installed_app_validation.time.monotonic",side_effect=lambda:clock[0]), \
                         patch("tools.installed_app_validation.validate",side_effect=fake_validate):
                        def trial():
                            return verify_previous_rc_upgrade(prev,root/"new.exe",root/"app.exe",root/"devices.sqlite3",
                                "1.0.77",phases.append,root)
                        if version=="1.0.29" or mode=="timeout":
                            with self.assertRaises(TimeoutError):trial()
                        elif mode=="http503":
                            with self.assertRaises(HTTPError) as error:trial()
                            self.assertEqual(error.exception.code,503)
                        elif mode=="not_acknowledged":
                            with self.assertRaisesRegex(RuntimeError,"was not acknowledged"):trial()
                        else:trial()
                    if version=="1.0.29":self.assertEqual(calls,[("configure",5)])
                    elif mode=="slow_success":
                        self.assertEqual(calls,[("read",5),("configure",15),("interval",5),("alerts",5),("read",5)])
                        self.assertIn(f"prior {version} settings configure slow prior seed elapsed_ms=5250",phases)
                    else:
                        self.assertEqual(calls,[("read",5),("configure",15)])
                        self.assertNotIn(f"prior {version} settings configure received",phases)
                    for sensitive in ("test-secret-token","192.0.2.5","fixture-rc-upgrade"):
                        self.assertNotIn(sensitive," ".join(phases))

    def test_seed_diagnostic_is_readonly_and_never_reports_values(self):
        import sqlite3
        from contextlib import closing
        from tools.installed_app_validation import _prior_seed_storage_state
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"fixture.sqlite3"
            self.assertEqual(_prior_seed_storage_state(path),"db_missing")
            with closing(sqlite3.connect(path)) as db, db:
                db.execute("CREATE TABLE profiles (host TEXT)")
                db.execute("CREATE TABLE shared_account (credential BLOB)")
                db.execute("INSERT INTO profiles VALUES ('synthetic-private-host')")
                db.execute("INSERT INTO shared_account VALUES (x'abcdef')")
            before=path.read_bytes()
            self.assertEqual(_prior_seed_storage_state(path),"db_present profiles=one shared=credential_present")
            self.assertEqual(path.read_bytes(),before)
            with closing(sqlite3.connect(path)) as db:
                db.execute("BEGIN EXCLUSIVE")
                self.assertEqual(_prior_seed_storage_state(path),"db_locked")
                db.rollback()
            self.assertEqual(path.read_bytes(),before)

    def test_desktop_api_distinguishes_headers_body_timeout_without_retry(self):
        from contextlib import contextmanager
        from tools.installed_app_validation import desktop_api
        for boundary in ("waiting_headers","waiting_body"):
            stages=[];requests=[]
            class Response:
                def read(self):raise TimeoutError("timed out")
            @contextmanager
            def open_response(request,timeout):
                requests.append(timeout)
                if boundary=="waiting_headers":raise TimeoutError("timed out")
                yield Response()
            opener=SimpleNamespace(open=open_response)
            api=desktop_api(opener,"http://127.0.0.1:12345","synthetic",stage=stages.append)
            with self.assertRaisesRegex(TimeoutError,"timed out"):
                api({"action":"configure"})
            self.assertEqual(requests,[5])
            self.assertEqual(stages[-1],boundary)

    def test_live_prior_nonempty_readiness_does_not_send_configure(self):
        from tools.installed_app_validation import verify_previous_rc_upgrade
        previous=SimpleNamespace(read_bytes=lambda:b"fixture")
        calls=[]
        def fake_validate(*args,**kwargs):
            kwargs["check_dashboard"](None,"unused","fixture-token",kwargs["expected_profile"])
        def fake_api(body):
            calls.append(body["action"])
            return {"collector_version":"1.0.50","slots":[{"profile":{},"running":False}],
                    "account":{"remember":False,"has_password":False}}
        with tempfile.TemporaryDirectory() as tmp, patch(
                "tools.installed_app_validation.hashlib.sha256",return_value=SimpleNamespace(
                    hexdigest=lambda:"2e20342a72072d7f8cec26308787fb103fc228c300c62e8217dd288af29d09a6")),patch(
                "tools.installed_app_validation.validate",side_effect=fake_validate),patch(
                "tools.installed_app_validation.desktop_api",return_value=fake_api):
            root=Path(tmp)
            with self.assertRaisesRegex(RuntimeError,"fresh settings readiness differs"):
                verify_previous_rc_upgrade(previous,root/"new.exe",root/"app.exe",root/"devices.sqlite3",
                                           "1.0.66",lambda _:None,root)
        self.assertEqual(calls,["read"])

    def test_v076_pinned_live_upgrade_preserves_required_receipt(self):
        from tools.installed_app_validation import verify_previous_rc_upgrade
        digest="59eeb76a24ec57d1fda4f75c8b1feee7adc7dda1efdbd72d8a1a1f27c1f7315e"
        previous=SimpleNamespace(read_bytes=lambda:b"fixture")
        proof=object()
        with tempfile.TemporaryDirectory() as tmp, patch(
                "tools.installed_app_validation.hashlib.sha256",return_value=SimpleNamespace(
                    hexdigest=lambda:digest)), patch(
                "tools.installed_app_validation.validate",return_value=proof) as validate:
            root=Path(tmp)
            for version in ("1.0.75","1.0.76"):
                with self.assertRaisesRegex(RuntimeError,"must be newer"):
                    verify_previous_rc_upgrade(previous,root/"new.exe",root/"app.exe",root/"core.db",
                                               version,lambda _:None,root)
            validate.assert_not_called()
            self.assertIs(verify_previous_rc_upgrade(previous,root/"new.exe",root/"app.exe",root/"core.db",
                                                    "1.0.77",lambda _:None,root),proof)
            validate.assert_called_once()
            self.assertIs(validate.call_args.args[0],previous)
            self.assertTrue(callable(validate.call_args.kwargs["while_running"]))

    def test_v075_pinned_live_upgrade_preserves_required_receipt(self):
        from tools.installed_app_validation import verify_previous_rc_upgrade
        digest="a0036bab50a3d2e982cf6e2bf3aeed2234169763b188b763a6aae495cc422d75"
        previous=SimpleNamespace(read_bytes=lambda:b"fixture")
        proof=object()
        with tempfile.TemporaryDirectory() as tmp, patch(
                "tools.installed_app_validation.hashlib.sha256",return_value=SimpleNamespace(
                    hexdigest=lambda:digest)), patch(
                "tools.installed_app_validation.validate",return_value=proof) as validate:
            root=Path(tmp)
            for version in ("1.0.74","1.0.75"):
                with self.assertRaisesRegex(RuntimeError,"must be newer"):
                    verify_previous_rc_upgrade(previous,root/"new.exe",root/"app.exe",root/"core.db",
                                               version,lambda _:None,root)
            validate.assert_not_called()
            self.assertIs(verify_previous_rc_upgrade(previous,root/"new.exe",root/"app.exe",root/"core.db",
                                                    "1.0.76",lambda _:None,root),proof)
            validate.assert_called_once()
            self.assertIs(validate.call_args.args[0],previous)
            self.assertTrue(callable(validate.call_args.kwargs["while_running"]))

    def test_v074_pinned_live_upgrade_preserves_required_receipt(self):
        from tools.installed_app_validation import verify_previous_rc_upgrade
        digest="8b8f967a81a36c160591c0813dcd1f2580290f015ba1c8236faf11a3752704ba"
        previous=SimpleNamespace(read_bytes=lambda:b"fixture")
        proof=object()
        with tempfile.TemporaryDirectory() as tmp, patch(
                "tools.installed_app_validation.hashlib.sha256",return_value=SimpleNamespace(
                    hexdigest=lambda:digest)), patch(
                "tools.installed_app_validation.validate",return_value=proof) as validate:
            root=Path(tmp)
            for version in ("1.0.73","1.0.74"):
                with self.assertRaisesRegex(RuntimeError,"must be newer"):
                    verify_previous_rc_upgrade(previous,root/"new.exe",root/"app.exe",root/"core.db",
                                               version,lambda _:None,root)
            validate.assert_not_called()
            self.assertIs(verify_previous_rc_upgrade(previous,root/"new.exe",root/"app.exe",root/"core.db",
                                                    "1.0.75",lambda _:None,root),proof)
            validate.assert_called_once()
            self.assertIs(validate.call_args.args[0],previous)
            self.assertTrue(callable(validate.call_args.kwargs["while_running"]))

    def test_v070_pinned_live_upgrade_preserves_required_receipt(self):
        from tools.installed_app_validation import verify_previous_rc_upgrade
        digest="4afab1b0944a615bac593538bbc150e81e2f73b0af306aeb49a093569eb772d1"
        previous=SimpleNamespace(read_bytes=lambda:b"fixture")
        proof=object()
        with tempfile.TemporaryDirectory() as tmp, patch(
                "tools.installed_app_validation.hashlib.sha256",return_value=SimpleNamespace(
                    hexdigest=lambda:digest)), patch(
                "tools.installed_app_validation.validate",return_value=proof) as validate:
            root=Path(tmp)
            for version in ("1.0.69","1.0.70"):
                with self.assertRaisesRegex(RuntimeError,"must be newer"):
                    verify_previous_rc_upgrade(previous,root/"new.exe",root/"app.exe",root/"core.db",
                                               version,lambda _:None,root)
            validate.assert_not_called()
            self.assertIs(verify_previous_rc_upgrade(previous,root/"new.exe",root/"app.exe",root/"core.db",
                                                    "1.0.71",lambda _:None,root),proof)
            validate.assert_called_once()
            self.assertIs(validate.call_args.args[0],previous)
            self.assertTrue(callable(validate.call_args.kwargs["while_running"]))

    def test_v063_pinned_live_upgrade_preserves_required_receipt(self):
        from tools.installed_app_validation import verify_previous_rc_upgrade
        digest="aa723e027924192907fe374626fb7674a4b9acee7a24aef7a61f1c9cc2520d91"
        previous=SimpleNamespace(read_bytes=lambda:b"fixture")
        proof=object()
        with tempfile.TemporaryDirectory() as tmp, patch(
                "tools.installed_app_validation.hashlib.sha256",return_value=SimpleNamespace(
                    hexdigest=lambda:digest)), patch(
                "tools.installed_app_validation.validate",return_value=proof) as validate:
            root=Path(tmp)
            for version in ("1.0.62","1.0.63"):
                with self.assertRaisesRegex(RuntimeError,"must be newer"):
                    verify_previous_rc_upgrade(previous,root/"new.exe",root/"app.exe",root/"core.db",
                                               version,lambda _:None,root)
            validate.assert_not_called()
            self.assertIs(verify_previous_rc_upgrade(previous,root/"new.exe",root/"app.exe",root/"core.db",
                                                    "1.0.64",lambda _:None,root),proof)
            validate.assert_called_once()
            self.assertIs(validate.call_args.args[0],previous)
            self.assertTrue(callable(validate.call_args.kwargs["while_running"]))

    def test_v062_uses_live_path_only_when_candidate_is_newer(self):
        from tools.installed_app_validation import verify_previous_rc_upgrade

        expected_digest = "5ccd3688f575e797979d60a9578fcdb51789341134ffaaa0e9fb2938893721a5"
        previous = SimpleNamespace(read_bytes=lambda: b"dummy payload; only the digest lookup is mocked")
        proof = object()
        with tempfile.TemporaryDirectory() as tmp, patch(
                "tools.installed_app_validation.hashlib.sha256", return_value=SimpleNamespace(
                    hexdigest=lambda: expected_digest)), patch(
                "tools.installed_app_validation.validate", return_value=proof) as validate:
            root = Path(tmp)
            for version in ("1.0.61", "1.0.62"):
                with self.subTest(version=version), self.assertRaisesRegex(RuntimeError, "must be newer"):
                    verify_previous_rc_upgrade(previous, root / "new.exe", root / "app.exe", root / "core.db",
                                               version, lambda _: None, root)
            validate.assert_not_called()
            self.assertIs(verify_previous_rc_upgrade(previous, root / "new.exe", root / "app.exe",
                                                     root / "core.db", "1.0.63", lambda _: None, root), proof)
            validate.assert_called_once()
            self.assertIs(validate.call_args.args[0], previous)
            self.assertTrue(callable(validate.call_args.kwargs["while_running"]))


class InstalledLoopbackTests(unittest.TestCase):
    def test_supplemental_commands_are_exact_and_do_not_expand_probe_or_collect_once(self):
        from awqm.collector import UNSUPPORTED
        from awqm.field_validation import version_identity
        from tools import device_settings_validation as fixture
        version = fixture.supplemental_reply("show version", {})
        self.assertEqual(version_identity(version), ("CI-Loopback", "8.10.0.1"))
        self.assertEqual(fixture.supplemental_reply("show version", {"version_reply":"override"}), "override")
        for name in ("show user-table", "show user-table standby", "show ap standby",
                     "show ap uac-database", "show datapath utilization", "show lc-cluster group-membership",
                     "show lc-cluster load distribution ap", "show lc-cluster load distribution client"):
            self.assertRegex(fixture.supplemental_reply(name, {}), UNSUPPORTED)
            self.assertNotIn(name, fixture.DESKTOP_MONITOR_COMMANDS)
        self.assertNotIn("show version", fixture.READ_ONLY_COMMANDS)
        for name in ("show version extra", "show running-config", "show user-table | include foo",
                     "show ap debug client-table ap-name OTHER", "configure terminal", ""):
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "^Unexpected device command$"):
                fixture.supplemental_reply(name, {})

    def test_packaged_core_requires_memory_after_cpu_and_radio_and_one_heavy_read(self):
        from tools import device_settings_validation as fixture
        from tools.ssh_validation import USER

        first_round = [
            "show cpuload", "show ap radio-summary", "show memory",
            "show ap active details", "show ap database long",
        ]
        commands = ["show hostname", *first_round]
        session = SimpleNamespace(expected_probe=["show hostname"], commands=commands,
                                  attempts=[USER], shell_requests=1)
        with patch.object(fixture, "wait_for", side_effect=lambda _description, probe, **_kwargs: (
            result if (result := probe()) else self.fail("Unexpected wire command requirement")
        )):
            self.assertIs(fixture.collected([session], 0, "missing collection"), session)
        leaked = SimpleNamespace(expected_probe=session.expected_probe,
                                 commands=commands + ["show ap bss-table"])
        with self.assertRaisesRegex(RuntimeError, "staggered"):
            fixture.check_initial_core_wire(leaked)
        rows = [(name, "조회 성공") for name in fixture.READ_ONLY_COMMANDS]
        rows.append(("show memory", "조회 성공"))
        fixture.check_core_command_rows(rows)
        rows[-1] = ("show memory", "사용자 설정으로 미수집")
        with self.assertRaisesRegex(RuntimeError, "memory"):
            fixture.check_core_command_rows(rows)

    def test_default_supplemental_reads_keep_the_pinned_loopback_session(self):
        import paramiko
        from awqm.collector import PinnedSSH, UNSUPPORTED
        from awqm.field_validation import version_identity
        from awqm.ssh_shell import ShellSession
        from tools.device_settings_validation import controller, collected
        from tools.ssh_validation import PASSWORD, USER, known_file
        key = paramiko.RSAKey.generate(2048)
        with tempfile.TemporaryDirectory() as tmp, controller(
                "127.0.0.1", "allowed", key=key, port=0) as (sessions, _, state):
            port = state["port"]
            ssh = PinnedSSH("127.0.0.1", str(known_file(Path(tmp), port, key)), port=port)
            try:
                ssh.connect(USER, PASSWORD)
                shell = ShellSession(ssh)
                shell.open()
                self.assertEqual(shell.run("show hostname"), "hostname is fixture-1")
                for name in ("show cpuload", "show ap radio-summary", "show memory",
                             "show ap active details", "show ap database long"):
                    self.assertTrue(shell.run(name))
                self.assertEqual(version_identity(shell.run("show version")), ("CI-Loopback", "8.10.0.1"))
                for name in ("show lc-cluster group-membership", "show user-table", "show datapath utilization",
                             "show ap standby", "show ap uac-database", "show user-table standby"):
                    self.assertRegex(shell.run(name), UNSUPPORTED)
                self.assertIn("idle", shell.run("show cpuload"))
                self.assertEqual(len(sessions), 1)
                self.assertIs(collected(sessions, 0, "missing base collection"), sessions[0])
            finally:
                ssh.close()


@unittest.skipUnless(sys.platform == "win32", "Windows shortcut verifier")
class DesktopShortcutTests(unittest.TestCase):
    def test_shell_resolves_only_the_explicit_matching_ico(self):
        from concurrent.futures import ThreadPoolExecutor
        import pythoncom

        def check():
            # CoInitialize is per-thread; importing pywin32 is not evidence
            # that the shared unittest thread still owns an apartment.
            pythoncom.CoInitializeEx(pythoncom.COINIT_APARTMENTTHREADED)
            try:
                self._check_shell_shortcut(pythoncom)
            finally:
                pythoncom.CoUninitialize()

        with ThreadPoolExecutor(max_workers=1) as worker:
            worker.submit(check).result()

    def _check_shell_shortcut(self, pythoncom):
        import shutil
        from win32com.shell import shell
        from tools.installed_app_validation import verify_desktop_shortcut

        icon = Path(__file__).resolve().parents[1] / "awqm/assets/app.ico"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "한글 📁"
            desktop = root / "redirected Desktop"
            desktop.mkdir(parents=True)
            app = root / "program" / "AWQM.exe"
            asset = app.parent / "_internal/awqm/assets/app.ico"
            asset.parent.mkdir(parents=True)
            app.touch()
            shutil.copyfile(icon, asset)
            link = desktop / "Aruba Wireless Quality Monitor.lnk"
            shell_link = pythoncom.CoCreateInstance(
                shell.CLSID_ShellLink, None, pythoncom.CLSCTX_INPROC_SERVER, shell.IID_IShellLink)
            shell_link.SetPath(str(app))
            shell_link.SetWorkingDirectory(str(app.parent))
            persist_file = None
            try:
                persist_file = shell_link.QueryInterface(pythoncom.IID_IPersistFile)
                persist_file.Save(str(link), 0)
                with self.assertRaisesRegex(RuntimeError, "icon location"):
                    verify_desktop_shortcut(desktop, app, icon)
                shell_link.SetIconLocation(str(asset), 1)
                persist_file.Save(str(link), 0)
                with self.assertRaisesRegex(RuntimeError, "icon location"):
                    verify_desktop_shortcut(desktop, app, icon)
                shell_link.SetIconLocation(str(asset), 0)
                persist_file.Save(str(link), 0)
                evidence = verify_desktop_shortcut(desktop, app, icon)
                self.assertEqual(evidence["icon_sha256"], hashlib.sha256(icon.read_bytes()).hexdigest())
                self.assertEqual(evidence["frame_sizes"], [16, 20, 24, 32, 48, 64, 128, 256])
                self.assertTrue(evidence["source_icon_verified"])
                shutil.copyfile(link, desktop / "Aruba Wireless Quality Monitor (2).lnk")
                with self.assertRaisesRegex(RuntimeError, "exactly one"):
                    verify_desktop_shortcut(desktop, app, icon)
            finally:
                # Release both native interfaces before unwinding the STA.
                persist_file = shell_link = None


class RegisteredUninstallerTests(unittest.TestCase):
    @unittest.skipUnless(sys.platform == "win32", "Windows 11 verifier")
    def test_v0507_digest_and_clean_profile_gates_precede_install(self):
        from tools import windows11_installer_validation as v
        self.assertEqual(v.V0507_SHA256, "9346451424593f500375c6639236c770b14c4bdf0f1b2771dd38426f4bae39fa")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            candidate = root / "AWQM.exe"
            candidate.write_bytes(b"synthetic candidate")
            baseline = root / "baseline.exe"
            baseline.write_bytes(b"synthetic baseline")
            digest = hashlib.sha256(candidate.read_bytes()).hexdigest()
            with (patch.object(v.sys, "getwindowsversion", return_value=SimpleNamespace(product_type=1, build=22000)),
                  patch.object(v.ctypes.windll.shell32, "IsUserAnAdmin", return_value=0),
                  patch.object(v.shell, "SHGetFolderPath", return_value=str(root)),
                  patch.object(v, "registration", return_value={"existing": True}),
                  patch.object(v, "run_on_desktop") as runner):
                with self.assertRaisesRegex(ValueError, "baseline installer digest"):
                    v.verify(candidate, digest, root/"evidence", upgrade_from_v0507=baseline)
                with patch.object(v, "V0507_SHA256", hashlib.sha256(baseline.read_bytes()).hexdigest()):
                    with self.assertRaisesRegex(RuntimeError, "clean AWQM user profile"):
                        v.verify(candidate, digest, root/"evidence", upgrade_from_v0507=baseline)
                runner.assert_not_called()
                self.assertFalse((root/"evidence").exists())

    def test_review_rejection_resolves_only_exact_clone_error_and_single_ok(self):
        from tools.installed_app_validation import _review_rejection_control
        text="데이터 삭제 범위를 검토하지 못했습니다. 삭제를 시작하지 않았으며 프로그램은 유지합니다. [AWQM review: 14]"
        evidence=[(1,200,"static",text),(2,1,"button","&OK")]
        self.assertEqual(_review_rejection_control(evidence),(14,2))
        self.assertEqual(_review_rejection_control([(1,200,"static",text+"\r\n"),(3,2,"button","확인")]),(14,3))
        for rows in (evidence+[(4,1,"button","OK")],
                     [(1,200,"static","other [AWQM review: 14]"),(2,1,"button","OK")],
                     [(1,200,"static",text),(2,1,"static","OK")],
                     [(1,200,"static",text),(2,6,"button","Yes")],
                     evidence+[(9,7,"button","No")]):
            with self.subTest(rows=rows):
                self.assertIsNone(_review_rejection_control(rows))

    def test_numbered_uninstaller_requires_existing_file_in_expected_directory(self):
        with tempfile.TemporaryDirectory() as directory:
            local = Path(directory)
            app = local / "Programs" / "AWQM" / "AWQM.exe"
            app.parent.mkdir(parents=True)
            app.touch()
            target = local / "Programs" / "AWQM Setup" / "Uninstall"
            target.mkdir(parents=True)
            for name in ("unins000.exe", "unins001.exe", "unins999.exe"):
                entry = target / name
                entry.touch()
                self.assertEqual(verified_uninstaller(app.parent, entry, app, local), entry)
            bad_name = target / "other.exe"
            bad_name.touch()
            wrong_directory = local / "unins001.exe"
            wrong_directory.touch()
            for entry in (target / "unins002.exe", bad_name, wrong_directory, Path("unins001.exe")):
                with self.subTest(entry=entry), self.assertRaises(RuntimeError):
                    verified_uninstaller(app.parent, entry, app, local)
            with self.assertRaises(RuntimeError):
                verified_uninstaller(target, target / "unins001.exe", app, local)

    def test_standard_user_close_rebinds_stale_handle_without_foreign_post(self):
        from tools.installed_app_validation import close_validated_desktop
        class InvalidWindow(OSError):
            winerror=1400
        handles=iter((101,102,103))
        owners={101:44,102:99,103:44}
        events=[]
        def post(handle):
            events.append(handle)
            return handle==103
        def wait(ms):
            return 0 if ms else 0x102
        close_validated_desktop(lambda:next(handles),owners.get,post,wait,owner=44,
                               callback_can_exit=False,window_error=InvalidWindow)
        self.assertEqual(events,[101,103])

    def test_standard_user_close_process_exit_only_allowed_if_callback_validates_it(self):
        from tools.installed_app_validation import close_validated_desktop
        def unexpected(*args):self.fail("already retired process received native window probe")
        for handling in (True,False):
            def close():
                close_validated_desktop(unexpected,unexpected,unexpected,lambda _:0,owner=44,
                                        callback_can_exit=handling,window_error=unexpected)
            if handling:close()
            else:
                with self.assertRaisesRegex(RuntimeError,"before the explicit close check"):close()

class PackagedResetExitEvidenceTests(unittest.TestCase):
    def test_pre_marker_full_guard_diagnostic_is_bounded(self):
        from tools.installed_app_validation import _reset_notice_code
        message = "이전 초기화의 완료를 확인할 수 없습니다. 수집을 시작하지 않았습니다."
        self.assertEqual(_reset_notice_code(message + "\n[AWQM reset: guard_acquire.stale_inventory]"),
                         "guard_acquire.stale_inventory")
        self.assertIsNone(_reset_notice_code(message + "\n[AWQM reset: guard_acquire.private_path]"))

    def test_timeout_evidence_keeps_only_exact_owned_categories(self):
        from tools.installed_app_validation import packaged_reset_exit_evidence

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / ".awqm-reset-pending.json").write_text("never inspect")
            (root / (".awqm-reset-full-purge-" + "e" * 32)).write_text("never inspect receipts")
            (root / (".awqm-reset-full-custody-" + "e" * 32 + ".bak")).write_text("not a proof")
            result = packaged_reset_exit_evidence(root, (
                (41, "AWQM.Desktop", ()),
                (99, "#32770", ("초기화 결과를 확인하지 못했습니다.",)),
                (41, "#32770", ("random private string", "이전 초기화의 완료를 확인할 수 없습니다. 수집을 시작하지 않았습니다.")),
            ), 41)
            self.assertEqual(result, {"main_window": True, "notices": ["recovery_required"],
                                     "pending": True, "proofs": ["full_purge"]})
            self.assertNotIn("random private string", repr(result))

    def test_timeout_unknown_dialog_distinct_from_no_window(self):
        from tools.installed_app_validation import packaged_reset_exit_evidence

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            self.assertEqual(packaged_reset_exit_evidence(root, ((42, "#32770", ("foreign",)),), 41)["notices"], [])
            self.assertEqual(packaged_reset_exit_evidence(root, ((41, "#32770", ("not allowlisted",)),),
                                                           41)["notices"], ["other_dialog"])

class ResetAclDiagnosticEvidenceTests(unittest.TestCase):
    def test_only_fixed_acl_categories_are_returned(self):
        from tools.installed_app_validation import _bounded_reset_acl_evidence
        valid = {"group": "control", "owner": "current", "principal": "builtin_users",
                 "origin": "inherited", "rights": "read_or_metadata"}
        result = _bounded_reset_acl_evidence([valid, valid])
        self.assertEqual(result, [valid])

    def test_raw_identifiers_and_unknown_fields_are_never_returned(self):
        from tools.installed_app_validation import _bounded_reset_acl_evidence
        valid = {"group": "control", "owner": "current", "principal": "authenticated_users",
                 "origin": "explicit", "rights": "write_or_control"}
        for key, value in (("principal", "S-1-5-21-private"), ("group", "private/path"),
                           ("owner", "secret"), ("rights", "0x1f01ff"), ("origin", "actual name")):
            with self.subTest(key=key):
                self.assertEqual(_bounded_reset_acl_evidence([{**valid, key: value}]), [])
        self.assertEqual(_bounded_reset_acl_evidence([{**valid, "path": "private"}]), [])
        self.assertEqual(_bounded_reset_acl_evidence([valid]*129), [])


class UninstallTransportEvidenceTests(unittest.TestCase):
    def test_reports_only_fixed_native_evidence_and_never_grants_permission(self):
        from tools.installed_app_validation import uninstall_transport_evidence

        result = uninstall_transport_evidence(
            original_registered=True, clone_parent=True, same_token=True, clone_temporary=True,
            clone_content_matches=True, desktop_fence_before=False, desktop_fence_during=False,
            desktop_fence_after=False, cancelled_without_removal=True)
        self.assertEqual(result["clone_chain"], "matched")
        self.assertEqual(result["desktop_fence"], "missing_during_confirmation")
        self.assertEqual(result["current_user_token"], "matched")
        self.assertEqual(result["b_c_activation"], "disabled")
        for key in ("clone_content_matches", "clone_parent", "clone_temporary", "same_token"):
            source = dict(original_registered=True, clone_parent=True, same_token=True,
                          clone_temporary=True, clone_content_matches=True, desktop_fence_before=False,
                          desktop_fence_during=True, desktop_fence_after=False, cancelled_without_removal=True)
            source[key] = False
            evidence = uninstall_transport_evidence(**source)
            self.assertEqual(evidence["b_c_activation"], "disabled")
            self.assertTrue(evidence["clone_chain"] != "matched"
                            or evidence["current_user_token"] != "matched")

    def test_full_pre_marker_diagnostic_only_exposes_allowlisted_category(self):
        from tools.installed_app_validation import _reset_notice_code
        prefix = "이전 초기화의 완료를 확인할 수 없습니다. 수집을 시작하지 않았습니다.\r\n"
        self.assertEqual(_reset_notice_code(prefix + "[AWQM reset: capture_file.access_denied]"),
                         "capture_file.access_denied")
        self.assertEqual(_reset_notice_code(prefix + "[AWQM reset: capture_file.acl_grant.control]"),
                         "capture_file.acl_grant.control")
        self.assertIsNone(_reset_notice_code(prefix + "[AWQM reset: capture_file.acl_grant.private_path]"))
        self.assertIsNone(_reset_notice_code(prefix + "[AWQM reset: capture_file.C:\\private]"))
        self.assertIsNone(_reset_notice_code(prefix + "[AWQM reset: capture_file.access_denied]\nextra"))

    def test_redacted_native_caption_identifies_untagged_admission_catch(self):
        from awqm.data_reset_fence import RecoveryRequired, require_startup_clear, reset_failure_dialog_title
        from tools.installed_app_validation import _reset_notice_code
        try:
            with patch("pathlib.Path.lstat", side_effect=PermissionError("fixture/private/path")):
                require_startup_clear(Path("/fixture"))
        except RecoveryRequired as exc:
            title = reset_failure_dialog_title(exc)
        else:
            self.fail("expected recovery failure")
        self.assertRegex(title, r"^AWQM 초기화 \[fence:[0-9]{1,4}\]$")
        self.assertRegex(_reset_notice_code(title), r"^support\.fence\.[0-9]{1,4}$")
        self.assertNotIn("fixture", title)
        self.assertIsNone(_reset_notice_code(title.replace("fence", "private")))

        self.assertEqual(_reset_notice_code("AWQM 초기화 [native:968:ntstatus-c0000022]"),
                         "support.native.968.ntstatus-c0000022")
        self.assertEqual(_reset_notice_code("AWQM 초기화 [native:968:sharing]"),
                         "support.native.968.sharing")
        self.assertIsNone(_reset_notice_code("AWQM 초기화 [native:968:private-path]"))
        self.assertEqual(_reset_notice_code("AWQM 초기화 [native:168:acl-owner_rights-08-existing-held_file]"),
                         "support.native.168.acl-owner_rights-08-existing-held_file")
        self.assertIsNone(_reset_notice_code("AWQM 초기화 [native:168:acl-S-1-5-21-08-existing-held_file]"))

class ResetReconfirmationFixtureTests(unittest.TestCase):
    def test_fixture_only_accepts_fixed_explicit_full_title_and_preview_message(self):
        from tools.installed_app_validation import _matches_reset_reconfirmation
        title="AWQM 초기화 범위 재확인"
        body=("수집 종료 후 초기화 대상이 변경되었습니다. 아직 삭제하지 않았습니다.\n"
              "현재 Windows 사용자 · 전체 초기화 · 백업 없이\n"
              "대상 파일: 3개 → 2개\n예정 용량: 1,024 → 512바이트\n"
              "공유 DB: 0개 → 0개\n미분류 보존: 1개\n\n변경된 범위로 초기화를 진행할까요?")
        self.assertTrue(_matches_reset_reconfirmation(title,body))
        for t,b in ((title+" (다른 창)",body),(title,body.replace("전체 초기화","수집 이력 초기화")),
                    (title,body.replace("아직 삭제하지 않았습니다.","이미 삭제했습니다.")),
                    (title,body+"\n추가 요청"),(title,"다른 확인")):
            self.assertFalse(_matches_reset_reconfirmation(t,b))

    def test_history_scope_reconfirmation_never_accepts_full(self):
        from tools.installed_app_validation import _matches_reset_reconfirmation
        title = "AWQM 초기화 범위 재확인"
        history = ("수집 종료 후 초기화 대상이 변경되었습니다. 아직 삭제하지 않았습니다.\n"
                   "현재 Windows 사용자 · 수집 이력 초기화 · 백업 없이\n"
                   "대상 파일: 3개 → 2개\n예정 용량: 1,024 → 512바이트\n"
                   "공유 DB: 0개 → 0개\n미분류 보존: 1개\n\n변경된 범위로 초기화를 진행할까요?")
        self.assertTrue(_matches_reset_reconfirmation(title, history, mode="history"))
        self.assertFalse(_matches_reset_reconfirmation(title, history, mode="full"))
        self.assertFalse(_matches_reset_reconfirmation(title, history.replace("수집 이력 초기화", "전체 초기화"), mode="history"))

    def test_expected_reset_route_matches_preserved_registration(self):
        from tools.installed_app_validation import _validated_reset_entry
        base = "http://127.0.0.1:9876"
        self.assertEqual(_validated_reset_entry(base + "/#settings=token", "history"), (base, "/", "token"))
        self.assertEqual(_validated_reset_entry(base + "/devices#settings=token", "full"), (base, "/devices", "token"))
        self.assertEqual(_validated_reset_entry(base + "/devices#settings=token&awqm_window=abcdef012345", "full"), (base, "/devices", "token"))
        self.assertEqual(_validated_reset_entry(base + "/#settings=token&awqm_window=abcdef012345", "history"), (base, "/", "token"))
        for address, mode in ((base + "/devices#settings=token", "history"),
                              (base + "/#settings=token", "full"),
                              ("http://example.test:9876/#settings=token", "history"),
                              (base + "/#settings=token&settings=duplicate", "history"),
                              (base + "/#settings=token&other=1", "history"),
                              (base + "/#settings=token&awqm_window=bad", "history"),
                              (base + "/#settings=token&awqm_window=abcdef012345&awqm_window=abcdef012346", "history")):
            with self.subTest(address=address, mode=mode), self.assertRaises(RuntimeError):
                _validated_reset_entry(address, mode)

    def test_real_desktop_browser_marks_both_reset_entries(self):
        from unittest.mock import patch
        from awqm.desktop_browser import DesktopBrowser
        from tools.installed_app_validation import _validated_reset_entry
        base = "http://127.0.0.1:9876"
        for mode,path in (("history","/"),("full","/devices")):
            browser=DesktopBrowser()
            with patch("awqm.desktop_browser.webbrowser.open",return_value=True) as open_url, patch("awqm.desktop_browser.sys.platform","linux"):
                self.assertTrue(browser.open(base+path+"#settings=token"))
            captured=open_url.call_args.args[0]
            self.assertTrue(captured.endswith("&awqm_window="+browser.marker))
            self.assertEqual(_validated_reset_entry(captured,mode),(base,path,"token"))

class DisposablePositiveUninstallProofTests(unittest.TestCase):
    def test_positive_proof_separates_B_and_C_and_rejects_external_or_unconfirmed(self):
        from tools.installed_app_validation import DisposableUninstallProof,verify_positive_uninstall_fixture
        for mode in ("A","B","C"):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as tmp:
                local=Path(tmp);root=local/"AWQM"/"desktop";(root/"config").mkdir(parents=True)
                external=local/"awqm-fixture-external-preserve.txt"
                unknown=root/"fixture-unclassified-preserve.txt";settings=root/"config/collection.json"
                for f in (external,unknown):f.write_bytes(b"keep")
                if mode in ("A","B"):settings.write_bytes(b"{}")
                history=root/"data/radio_20000101.db"
                if mode=="A":
                    history.parent.mkdir();history.write_bytes(b"keep")
                keep=hashlib.sha256(b"keep").hexdigest()
                proof=DisposableUninstallProof(root,external,hashlib.sha256(b"keep").hexdigest(),hashlib.sha256(b"{}").hexdigest(),keep,keep)
                result=verify_positive_uninstall_fixture(proof,mode,program_removed=True,registration_removed=True)
                self.assertEqual(result["settings_removed"],mode=="C")
                self.assertEqual(result["history_preserved"],mode=="A")
                self.assertEqual(result["history_removed"],mode!="A")
                if mode=="A":
                    history.write_bytes(b"changed")
                    with self.assertRaises(RuntimeError):
                        verify_positive_uninstall_fixture(proof,mode,program_removed=True,registration_removed=True)
                    history.write_bytes(b"keep")
                self.assertTrue(result["unknown_preserved"] and result["outside_preserved"])
                with self.assertRaises(RuntimeError):
                    verify_positive_uninstall_fixture(proof,mode,program_removed=True,registration_removed=False)
                external.write_bytes(b"changed")
                with self.assertRaises(RuntimeError):
                    verify_positive_uninstall_fixture(proof,mode,program_removed=True,registration_removed=True)

    def test_native_launcher_exit_alone_does_not_qualify_clone_or_helper(self):
        from tools.installed_app_validation import _native_uninstall_exit_ready
        self.assertTrue(_native_uninstall_exit_ready(True,0,0))
        for original,clone,helper in ((True,258,0),(True,0,258),(True,0xffffffff,0),(False,0,0)):
            self.assertFalse(_native_uninstall_exit_ready(original,clone,helper))

    def test_positive_lifecycle_requires_actual_confirmation_and_waits_for_real_fence_release(self):
        from tools.installed_app_validation import _verify_positive_lifecycle
        for state in (False,True,None):
            with self.subTest(state=state):
                observed=(True,True,True,True,True)
                checks=iter([state,False])
                _verify_positive_lifecycle(observed,False,{"data_preview_confirmed":"B","status":"relaunch_blocked_during_verified_helper"},"B",
                     lambda:next(checks),wait=lambda message,probe,timeout: probe() or probe())
        for observed,before,actual in (
            ((True,True,True,True,False),False,{"data_preview_confirmed":"B","status":"relaunch_blocked_during_verified_helper"}),
            ((True,True,True,True,True),True,{"data_preview_confirmed":"B","status":"relaunch_blocked_during_verified_helper"}),
            ((True,True,True,True,True),False,{"data_preview_confirmed":"C","status":"relaunch_blocked_during_verified_helper"})):
            with self.assertRaises(RuntimeError):
                _verify_positive_lifecycle(observed,before,actual,"B",lambda:False,
                                           wait=lambda *args,**kwargs: self.fail("bad initial proof"))
        with self.assertRaises(RuntimeError):
            _verify_positive_lifecycle((True,True,True,True,True),False,{"data_preview_confirmed":"B","status":"relaunch_blocked_during_verified_helper"},"B",
                     lambda:None,wait=lambda message,probe,timeout:probe())

class ReinstallScopeTests(unittest.TestCase):
    def test_persisted_fixture_snapshot_detects_credential_revision_or_missing_trust(self):
        from tools.installed_app_validation import _synthetic_registration_snapshot
        import sqlite3
        from contextlib import closing
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp).resolve(strict=True)
            with closing(sqlite3.connect(root/"devices.sqlite3")) as db,db:
                db.executescript("""CREATE TABLE profiles(id TEXT,host TEXT);
                    CREATE TABLE ssh_host_keys(host TEXT,port INTEGER,fingerprint TEXT);
                    CREATE TABLE shared_account(id INTEGER,revision BLOB,credential BLOB);
                    INSERT INTO profiles VALUES('WLC-1','192.0.2.11');
                    INSERT INTO shared_account VALUES(1,X'01',X'02');""")
            with self.assertRaises(sqlite3.ProgrammingError):db.execute("SELECT 1")
            before=_synthetic_registration_snapshot(root,seed_pin=True)
            self.assertEqual(before,_synthetic_registration_snapshot(root))
            with closing(sqlite3.connect(root/"devices.sqlite3")) as db,db:
                db.execute("UPDATE shared_account SET revision=X'03'")
            with self.assertRaises(sqlite3.ProgrammingError):db.execute("SELECT 1")
            self.assertNotEqual(before,_synthetic_registration_snapshot(root))
            with closing(sqlite3.connect(root/"devices.sqlite3")) as db,db:
                db.execute("DELETE FROM ssh_host_keys")
            with self.assertRaises(sqlite3.ProgrammingError):db.execute("SELECT 1")
            with self.assertRaises(RuntimeError): _synthetic_registration_snapshot(root)

    def test_reinstall_exact_b_retains_and_c_fresh_only(self):
        from tools.installed_app_validation import _reinstall_expected_profile
        profile={"id":"WLC-1","host":"192.0.2.11"}
        self.assertEqual(_reinstall_expected_profile("B",profile),profile)
        self.assertIsNot(_reinstall_expected_profile("B",profile),profile)
        self.assertIsNone(_reinstall_expected_profile("C",profile))
        self.assertEqual(_reinstall_expected_profile("A",profile),profile)
        for choice,fixture in (("D",profile),("B",{"id":"WLC-1","host":"192.0.2.12"}),
                               ("C",{"id":"unknown","host":"192.0.2.11"}),
                               ("C",{**profile,"other_device":"unexpected"})):
            with self.assertRaises(RuntimeError):_reinstall_expected_profile(choice,fixture)

class KnownSuccessCompletionTests(unittest.TestCase):
    def test_exact_success_dialog_sole_native_ok_controls_not_id_guess(self):
        from tools.installed_app_validation import _uninstall_success_control
        rows=[(1,0,"static","Aruba Wireless Quality Monitor was successfully removed from your computer."),
              (7,2,"button","OK")]
        self.assertEqual(_uninstall_success_control("Aruba Wireless Quality Monitor",rows),7)
        self.assertEqual(_uninstall_success_control("Aruba Wireless Quality Monitor",[
            (1,0,"static","Aruba Wireless Quality Monitor가 성공적으로 제거되었습니다."),
            (8,43,"button","확인")]),8)
        for title,controls in (
            ("Other",[(1,0,"static","Other was successfully removed"),(7,2,"button","OK")]),
            ("Aruba Wireless Quality Monitor",rows+[(8,6,"button","Yes")]),
            ("Aruba Wireless Quality Monitor",[(1,0,"static","Confirm deletion?"),(7,2,"button","OK")]),
            ("Aruba Wireless Quality Monitor",[(1,0,"static",rows[0][3]),(7,2,"static","OK")]),
            ("Aruba Wireless Quality Monitor",[(1,0,"static",rows[0][3]),(7,2,"button","Continue")]),
            ("Aruba Wireless Quality Monitor",[(1,0,"static",rows[0][3]),(7,2,"button","OK"),(8,0,"static","Restart now?")])):
            with self.subTest(title=title,controls=controls):
                self.assertIsNone(_uninstall_success_control(title,controls))
