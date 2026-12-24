"""Synthetic contract around the hosted-only singleton observation."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from tools import uninstall_singleton_observation as fixture


class UninstallSingletonObservation(unittest.TestCase):
    def setUp(self):
        self.local=Path(self.enterContext(TemporaryDirectory())).resolve()
        self.app=self.local/"Programs"/"AWQM"/"AWQM.exe"
        self.app.parent.mkdir(parents=True)
        self.app.write_bytes(b"synthetic fixture")
        self.username="AwqmDesk1234abcd"
        self.sid="S-1-5-21-1001"
        self.gui=SimpleNamespace(FindWindowW=Mock(return_value=0))
        self.native=SimpleNamespace(CreateMutexW=Mock(return_value=123),CloseHandle=Mock(return_value=True))
        def name(buf,_size):
            buf.value=self.username
            return True
        self.security=SimpleNamespace(GetUserNameW=Mock(side_effect=name))
        dlls={"advapi32":self.security,"kernel32":self.native,"user32":self.gui}
        self.enterContext(patch.object(fixture,"sys",SimpleNamespace(platform="win32")))
        self.enterContext(patch.object(fixture.ctypes,"WinDLL",side_effect=lambda lib,**kwargs:dlls[lib],create=True))
        self.enterContext(patch.object(fixture.ctypes,"set_last_error",create=True))
        self.error=self.enterContext(patch.object(fixture.ctypes,"get_last_error",return_value=0,create=True))
        self.enterContext(patch.dict(fixture.os.environ,{"LOCALAPPDATA":str(self.local)}))
        self.process=Mock()
        self.process.wait.return_value=0
        self.launch=self.enterContext(patch.object(fixture.subprocess,"Popen",return_value=self.process))

    def observe(self,**kwargs):
        fields=dict(sid=self.sid,username=self.username,still_reviewing=lambda:True)
        return fixture.observe_singleton_relaunch(self.app,self.local,**{**fields,**kwargs})

    def test_harmless_exact_application_observed_before_releasing_fixture_mutex(self):
        def wait(*,timeout):
            self.assertEqual(timeout,12)
            self.native.CloseHandle.assert_not_called()
            return 0
        self.process.wait.side_effect=wait
        self.assertEqual(self.observe(),{"owner":"fixture_only","state":"fixture_mutex_held",
                                        "relaunch":"exited_without_desktop","b_c_activation":"disabled"})
        self.native.CreateMutexW.assert_called_once_with(None,False,"Local\\AWQM.Desktop."+self.sid)
        self.native.CloseHandle.assert_called_once_with(123)
        self.assertEqual(self.launch.call_args.args,([str(self.app),"--start-in-tray"],))
        self.process.kill.assert_not_called()

    def test_preexisting_fence_is_not_adopted_or_credited(self):
        self.error.return_value=183
        self.assertEqual(self.observe()["state"],"preexisting_mutex_not_adopted")
        self.launch.assert_not_called()
        self.native.CloseHandle.assert_called_once_with(123)

    def test_changed_review_or_real_username_mismatch_never_launches(self):
        changed=Mock(side_effect=(True,False))
        self.assertEqual(self.observe(still_reviewing=changed)["state"],"review_or_desktop_changed")
        self.launch.assert_not_called()
        self.native.CreateMutexW.reset_mock()
        self.assertEqual(self.observe(username="AwqmDesk9876abcd")["state"],"disposable_profile_unverified")
        self.native.CreateMutexW.assert_not_called()

    def test_timeout_only_terminates_own_child_and_is_not_success(self):
        self.process.wait.side_effect=[fixture.subprocess.TimeoutExpired("fixture",12),-1]
        self.assertEqual(self.observe()["relaunch"],"did_not_exit")
        self.process.kill.assert_called_once()
        self.native.CloseHandle.assert_called_once_with(123)
