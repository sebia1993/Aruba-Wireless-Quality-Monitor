"""Service removal transport rejects Desktop impersonation and ambiguous registry scope."""
from dataclasses import replace
from pathlib import PureWindowsPath
from unittest import TestCase
from awqm import windows_uninstall_transport as transport


class ServiceRemovalTransport(TestCase):
    def fixture(self):
        local=PureWindowsPath(r"C:\Users\fixture\AppData\Local")
        program=PureWindowsPath(r"C:\Program Files")
        original=program/"AWQM Setup"/"Uninstall"/"unins000.exe"
        clone=local/"Temp"/"is-TEST.tmp"/"unins000.tmp"
        helper=program/"AWQM"/"AWQM.exe"
        token=("S-1-5-21-11",3,True)
        return transport.TransportSnapshot(local,original,
            transport.ProcessSnapshot(31,5,100,original,token),
            transport.ProcessSnapshot(32,31,200,clone,token),
            transport.ProcessSnapshot(33,32,300,helper,token),
            program=program)

    def test_machine_registration_requires_exact_program_files_member(self):
        f=self.fixture()
        self.assertEqual(transport.registered_service_member(f.program,str(f.program/"AWQM"),
            '"'+str(f.registered)+'"'),f.registered)
        for base,location,command in (
            (f.program,str(f.local/"Programs"/"AWQM"),'"'+str(f.registered)+'"'),
            (f.program,str(f.program/"AWQM"),'"'+str(f.local/"Programs"/"AWQM Setup"/"Uninstall"/"unins000.exe")+'"'),
            (f.program,str(f.program/"AWQM"),'"'+str(f.registered)+'" /silent'),
            (PureWindowsPath(r"\\remote\share"),str(f.program/"AWQM"),'"'+str(f.registered)+'"'),
        ):
            with self.assertRaises(ValueError):
                transport.registered_service_member(base,location,command)

    def test_elevated_chain_never_matches_desktop_scope_or_other_user(self):
        f=self.fixture()
        self.assertTrue(transport.matches_uninstall_transport(f,service=True))
        self.assertFalse(transport.matches_uninstall_transport(f))
        for wrong in (
            replace(f,program=None),
            replace(f,clone=replace(f.clone,token=("S-1-5-21-11",3,False))),
            replace(f,helper=replace(f.helper,token=("S-1-5-21-12",3,True))),
            replace(f,helper=replace(f.helper,image=f.local/"Programs"/"AWQM"/"AWQM.exe")),
            replace(f,original=replace(f.original,image=f.clone.image)),
            replace(f,registered=f.local/"Programs"/"AWQM Setup"/"Uninstall"/"unins000.exe"),
        ):
            self.assertFalse(transport.matches_uninstall_transport(wrong,service=True))
        self.assertFalse(transport.verify_held_uninstall_transport(lambda:f,lambda _:
            ("a"*64,"a"*64),lambda:True))
        self.assertTrue(transport.verify_held_uninstall_transport(lambda:f,lambda _:
            ("a"*64,"a"*64),lambda:True,service=True))

    def test_elevated_chain_rechecks_live_scope_and_digest(self):
        f=self.fixture()
        changed=replace(f,helper=replace(f.helper,created=400))
        samples=[f,changed]
        self.assertFalse(transport.verify_held_uninstall_transport(lambda:samples.pop(0),
            lambda _:("a"*64,"a"*64),lambda:True,service=True))
        self.assertFalse(transport.verify_held_uninstall_transport(lambda:f,
            lambda _:("a"*64,"b"*64),lambda:True,service=True))

    def test_portable_process_never_reads_machine_registration(self):
        import sys
        from unittest.mock import patch
        if sys.platform=="win32":
            self.skipTest("portable denial")
        with patch.object(transport,"read_registered_service_member") as read:
            with self.assertRaises(ValueError):
                with transport.hold_native_uninstall_transport(service=True):
                    self.fail("portable current process cannot attest Service removal")
            read.assert_not_called()
