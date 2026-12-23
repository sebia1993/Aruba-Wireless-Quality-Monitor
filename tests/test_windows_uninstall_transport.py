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
