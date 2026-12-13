"""Exercise the service delegation using synthetic loopback TLS and isolated records."""
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
from types import SimpleNamespace
import secrets
import os
import ssl
import time
import unittest
from unittest.mock import Mock,patch

from awqm.device_web import DeviceWeb
from awqm.hang_local_api import _principal, dispatch, make_server
from awqm.hang_local_client import _send, LocalServiceUnavailable
from awqm.service_config import HangPolicy
from awqm.web_config import tls_context
from tools.fixtures.loopback_certificate import certificate


class LocalDelegation(unittest.TestCase):
    @unittest.skipUnless(os.name == "nt","Windows ACL")
    def test_only_mapped_reader_receives_read_access_on_isolated_descriptor(self):
        import win32security as w
        from awqm.hang_local_api import _set_reader
        from awqm.windows_security import current_sid
        reader="S-1-5-21-123456-24680-13579-7777"
        with TemporaryDirectory() as temp:
            path=Path(temp)/"synthetic"
            path.touch()
            owner=current_sid()
            _set_reader(path,owner,reader)
            sd=w.GetNamedSecurityInfo(str(path),w.SE_FILE_OBJECT,w.DACL_SECURITY_INFORMATION)
            self.assertTrue(sd.GetSecurityDescriptorControl()[0] & w.SE_DACL_PROTECTED)
            acl=sd.GetSecurityDescriptorDacl()
            entries={w.ConvertSidToStringSid(acl.GetAce(i)[2]):acl.GetAce(i)[1]
                     for i in range(acl.GetAceCount())}
            self.assertEqual(set(entries),{owner,"S-1-5-18","S-1-5-32-544",reader})
            self.assertEqual(entries[reader],0x120089)

    def test_absent_grant_creates_no_endpoint(self):
        with TemporaryDirectory() as root:
            cfg=SimpleNamespace(root=Path(root))
            self.assertIsNone(_principal(cfg,None))

    def test_real_tls_endpoint_authenticates_request_and_pins_before_sending(self):
        with TemporaryDirectory() as temp, ExitStack() as cleanup:
            root=Path(temp)
            cert,key=certificate(root)
            calls=[]
            def process(method,path,data):
                calls.append((method,path,data))
                return 200,{"ok":True}
            token=secrets.token_urlsafe(32)
            server=make_server(tls_context(cert,key),token,process)
            cleanup.callback(server.server_close)
            thread=Thread(target=server.serve_forever,daemon=True)
            thread.start()
            cleanup.callback(thread.join)
            cleanup.callback(server.shutdown)
            self.assertEqual(server.server_address[0],"127.0.0.1")
            d=dict(version=1,port=server.server_port,hostname="127.0.0.1",token=token,
                   cert=cert.read_text(),expires=int(time.time())+600)
            self.assertEqual(_send(d,"GET","/api/hang/summary",{},2),(200,{"ok":True}))
            self.assertEqual(_send(dict(d,token=secrets.token_urlsafe(32)),"GET","/api/hang/summary",{},2)[0],403)
            # An unexpected certificate must fail before the token or action reaches the handler.
            other,_=certificate(root)
            with self.assertRaises(ssl.SSLError):
                _send(dict(d,cert=other.read_text()),"POST","/api/hang/action",{"note":"fixture"},2)
            self.assertEqual(len(calls),1)

    def test_only_registered_target_and_explicit_principal(self):
        w=Mock()
        w.role_gate=object()
        w.request_connection_probe.return_value={"connection":"queued"}
        addr="192.0.2.22"
        cfg=SimpleNamespace(targets=(SimpleNamespace(id="WLC-1",ip=addr),))
        audit=Mock()
        actors=("S-1-test","fixture","admin")
        def call(path,form,role=actors):
            return dispatch(cfg,None,{"WLC-1":w},audit,role,"POST",path,form,Event())
        valid={"targets":[{"id":"WLC-1","ip":addr}]}
        self.assertEqual(call("/api/hang/probe",valid)[0],200)
        self.assertEqual(call("/api/hang/probe",valid,(*actors[:2],"operator"))[0],403)
        self.assertEqual(call("/api/hang/probe",{"targets":[{"id":"WLC-1","ip":"192.0.2.99"}]})[0],409)
        self.assertEqual(call("/api/hang/probe",dict(valid,password="fixture"))[0],404)
        self.assertEqual(call("/api/arbitrary",{})[0],404)
        w.request_connection_probe.assert_called_once()
        audit.record.assert_called_once_with("fixture","hang_connection_probe")

    def test_desktop_does_not_use_local_ssh_after_loopback_failure(self):
        from threading import RLock
        dev=object.__new__(DeviceWeb)
        dev.lock=RLock()
        dev.closed=False
        dev._paused_targets=()
        dev.profiles=SimpleNamespace()
        dev.service_status=lambda:"running"
        dev._saved=lambda:{"WLC-1": SimpleNamespace(id="WLC-1",host="192.0.2.1")}
        dev._begin_sequence=Mock(side_effect=AssertionError("local fallback"))
        with patch("awqm.hang_local_client.service_request",side_effect=LocalServiceUnavailable()) as request:
            with self.assertRaises(LocalServiceUnavailable):
                dev.dispatch({"action":"test_one","id":"WLC-1"})
            self.assertEqual(request.call_count,1)
            dev._paused_targets=(dev._saved()["WLC-1"],)
            with self.assertRaisesRegex(ValueError,"재개"):
                dev.dispatch({"action":"test_one","id":"WLC-1"})
            self.assertEqual(request.call_count,1)
            dev._paused_targets=()
            dev.profiles.paused_hosts=lambda:{"192.0.2.1"}
            with self.assertRaisesRegex(ValueError,"재개"):
                dev.dispatch({"action":"test_one","id":"WLC-1"})
            self.assertEqual(request.call_count,1)
        dev._begin_sequence.assert_not_called()
