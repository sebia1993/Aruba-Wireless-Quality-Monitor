"""Uninstaller transport proof, entirely synthetic and non-mutating."""
from dataclasses import replace
from pathlib import PureWindowsPath
from unittest import TestCase

class UninstallTransportTests(TestCase):
    def fixture(self):
        from awqm.windows_uninstall_transport import ProcessSnapshot, TransportSnapshot
        local=PureWindowsPath(r"C:\Users\fixture\AppData\Local")
        original=local/"Programs"/"AWQM Setup"/"Uninstall"/"unins000.exe"
        clone=local/"Temp"/"is-TEST.tmp"/"unins000.tmp"
        helper=local/"Programs"/"AWQM"/"AWQM.exe"
        token=("S-1-5-21-11",3,False)
        return TransportSnapshot(local, original,
            ProcessSnapshot(31,5,100,original,token),
            ProcessSnapshot(32,31,200,clone,token),
            ProcessSnapshot(33,32,300,helper,token))

    def test_registered_member_accepts_only_exact_quoted_current_user_uninstaller(self):
        from awqm.windows_uninstall_transport import registered_member
        fixture=self.fixture()
        install=fixture.local/"Programs"/"AWQM"
        command='"'+str(fixture.registered)+'"'
        self.assertEqual(registered_member(fixture.local,str(install),command),fixture.registered)
        for location,uninstall in ((str(install),command+" /silent"),
                (str(install),str(fixture.registered)),(str(install),'"'+str(fixture.clone.image)+'"'),
                (str(install.parent),command),(str(install),'"'+str(fixture.registered)+'.bak"'),
                (str(install),'"'+str(fixture.registered).replace("unins000.exe","..\\unins000.exe")+'"')):
            with self.assertRaises(ValueError):
                registered_member(fixture.local,location,uninstall)

    def test_exact_registered_clone_chain_same_non_elevated_user_only(self):
        from awqm.windows_uninstall_transport import matches_uninstall_transport
        first=self.fixture()
        self.assertTrue(matches_uninstall_transport(first))
        for replacement in (
            replace(first,original=replace(first.original,parent_pid=first.helper.pid)),
            replace(first,clone=replace(first.clone,parent_pid=6)),
            replace(first,helper=replace(first.helper,parent_pid=31)),
            replace(first,clone=replace(first.clone,created=100)),
            replace(first,helper=replace(first.helper,token=("S-1-5-21-11",4,False))),
            replace(first,clone=replace(first.clone,token=("S-1-5-21-11",3,True))),
            replace(first,helper=replace(first.helper,token=("S-1-5-21-12",3,False))),
            replace(first,original=replace(first.original,token=("S-1-5-21-11",0,False))),
            replace(first,clone=replace(first.clone,image=first.original.image)),
            replace(first,clone=replace(first.clone,image=first.local/"Roaming"/"foreign.exe")),
            replace(first,helper=replace(first.helper,image=first.local/"Programs"/"other"/"AWQM.exe")),
            replace(first,registered=first.local/"Programs"/"AWQM Setup"/"Uninstall"/"unins000.exe.bak"),
        ):
            with self.subTest(replacement=replacement):
                self.assertFalse(matches_uninstall_transport(replacement))

    def test_fixed_rejection_categories_do_not_expose_process_or_token_values(self):
        from awqm.windows_uninstall_transport import _transport_rejection_code,matches_uninstall_transport
        f=self.fixture()
        samples=((f,0),(replace(f,original=replace(f.original,image=f.helper.image)),38),
                 (replace(f,clone=replace(f.clone,image=f.local/"Roaming"/"foreign.exe")),39),
                 (replace(f,helper=replace(f.helper,image=f.local/"Programs"/"other"/"AWQM.exe")),40),
                 (replace(f,clone=replace(f.clone,created=100)),41),
                 (replace(f,clone=replace(f.clone,token=("fixture private",3,False))),36))
        for candidate,expected in samples:
            self.assertEqual(_transport_rejection_code(candidate),expected)
            self.assertEqual(matches_uninstall_transport(candidate),expected==0)

    def test_transport_link_requires_same_bytes_two_live_checks_and_held_paths(self):
        from awqm.windows_uninstall_transport import verify_held_uninstall_transport
        first=self.fixture()
        observed=[first,first,first]
        live=[True]
        def read():return observed.pop(0)
        self.assertTrue(verify_held_uninstall_transport(read,lambda first:("a"*64,"a"*64),
                                                        lambda:live[0]))
        for second,hashes,allowed in (
            (replace(first,clone=replace(first.clone,created=201)),("a"*64,"a"*64),True),
            (first,("a"*64,"b"*64),True),(first,("private","private"),True),
            (first,("a"*64,"a"*64),False),
        ):
            snapshots=[first,second,second]
            self.assertFalse(verify_held_uninstall_transport(lambda:snapshots.pop(0),
                    lambda _:hashes,lambda:allowed))

    def test_pyinstaller_onefile_bootstrap_is_exact_held_process_not_a_free_parent(self):
        from awqm.windows_uninstall_transport import matches_uninstall_transport
        first=self.fixture()
        bootstrap=replace(first.helper,pid=34,created=250)
        nested=replace(first,helper=replace(first.helper,parent_pid=bootstrap.pid),
                       bootstrap=bootstrap)
        self.assertTrue(matches_uninstall_transport(nested))
        for wrong in (replace(bootstrap,image=first.clone.image),
                      replace(bootstrap,parent_pid=first.original.pid),
                      replace(bootstrap,created=first.helper.created),
                      replace(bootstrap,token=("S-1-5-21-12",3,False)),
                      replace(bootstrap,pid=first.helper.pid)):
            self.assertFalse(matches_uninstall_transport(replace(nested,bootstrap=wrong)))

    def test_native_transport_unavailable_on_non_windows_without_reading_registration(self):
        import sys
        from unittest.mock import patch
        from awqm.windows_uninstall_transport import hold_native_uninstall_transport
        if sys.platform=="win32":
            self.skipTest("portable denial")
        with patch("awqm.windows_uninstall_transport.read_registered_member") as read:
            with self.assertRaises(ValueError):
                with hold_native_uninstall_transport():
                    self.fail("portable process cannot attest an installed Windows chain")
            read.assert_not_called()

    def test_real_native_process_snapshot_reads_only_current_process_and_parent_id(self):
        import os,sys
        if sys.platform!="win32":
            self.skipTest("native Windows process metadata")
        from awqm.windows_uninstall_transport import _native_process_api
        from awqm.windows_security import current_sid
        kernel,parents,read=_native_process_api()
        pid=os.getpid()
        handle=kernel.OpenProcess(0x101000,False,pid)
        self.assertTrue(handle)
        try:
            first=read(handle,pid,parents())
            self.assertEqual(first.pid,pid)
            self.assertEqual(first.token[0],current_sid())
            self.assertGreater(first.created,0)
            self.assertEqual(first,read(handle,pid,parents()))
            with self.assertRaises(ValueError):
                read(handle,pid,{})
        finally:
            kernel.CloseHandle(handle)

    def test_real_native_held_digest_uses_single_link_disposable_fixture(self):
        import sys
        if sys.platform!="win32":
            self.skipTest("native Windows held file")
        from tempfile import TemporaryDirectory
        from pathlib import Path
        from hashlib import sha256
        import win32api
        from awqm.windows_security import _hold_reset_handle
        from awqm.windows_uninstall_transport import _read_held_digest
        with TemporaryDirectory() as directory:
            path=Path(directory)/"disposable-unins.exe"
            content=b"synthetic verifier bytes"*100000
            path.write_bytes(content)
            volume=win32api.GetVolumeInformation(path.anchor)[1]&0xffffffff
            with _hold_reset_handle(path,directory=False,volume=volume,acl_owner=None,read_content=True) as obj:
                self.assertEqual(_read_held_digest(obj),sha256(content).hexdigest())
                with self.assertRaises(OSError):
                    path.write_bytes(b"replacement")
            self.assertEqual(path.read_bytes(),content)

    def test_pyhandle_without_context_protocol_is_explicitly_closed_on_success_and_denial(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from awqm.windows_uninstall_transport import _query_process_token
        class NativeHandle:
            closed=False
            def Close(self): self.closed=True
        for fail in (False,True):
            handle=NativeHandle()
            def info(token,code):
                self.assertIs(token,handle)
                if fail and code==12:raise OSError("synthetic token read failure")
                return {1:("fixture SID",0),12:3,20:0}[code]
            sec=SimpleNamespace(OpenProcessToken=lambda process,access:handle,
                                GetTokenInformation=info,
                                TokenUser=1,TokenSessionId=12,TokenElevation=20,
                                ConvertSidToStringSid=lambda _: "S-1-5-21-11")
            with patch.dict("sys.modules",{"win32security":sec}):
                if fail:
                    with self.assertRaises(OSError):_query_process_token(1)
                else:
                    self.assertEqual(_query_process_token(1),("S-1-5-21-11",3,False))
                self.assertTrue(handle.closed)

    def test_readonly_probe_only_success_after_held_chain_and_lifetime_confirmation(self):
        from contextlib import contextmanager
        from unittest.mock import patch
        from awqm.windows_uninstall_transport import probe_current_uninstall_lifetime
        for chain,transfer,expected in ((True,True,0),(True,False,25),(False,True,24)):
            @contextmanager
            def hold():
                def checked():return chain
                checked.reserve_desktop_for_clone=lambda:transfer
                yield checked
            with patch("awqm.windows_uninstall_transport.hold_native_uninstall_transport",hold):
                self.assertEqual(probe_current_uninstall_lifetime(),expected)
