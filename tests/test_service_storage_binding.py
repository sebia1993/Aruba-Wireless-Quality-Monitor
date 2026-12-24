from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from awqm.service_storage_binding import stopped_service_storage_owner
from awqm.storage_locations import LocationSelectionStore


class StoppedServiceStorageBinding(TestCase):
    def test_admin_attests_intended_service_sid_not_caller(self):
        with TemporaryDirectory() as td:
            root = Path(td)/"AWQM"
            root.mkdir()
            caller = "S-1-5-21-1000"
            service = "S-1-5-21-1001"
            cfg = SimpleNamespace(root=root,account=r".\awqm-service")
            held = {"active":False, "stopped":True}

            @contextmanager
            def scm_scope(config, installed, require_disabled=False):
                self.assertIs(config,cfg)
                self.assertIs(require_disabled,True)
                held["active"]=True
                def verify():
                    if not held["active"] or not held["stopped"]:
                        raise RuntimeError("SCM not stopped/disabled")
                try:
                    yield verify
                finally:
                    held["active"]=False

            with patch("awqm.service_storage_binding._scope",return_value=(cfg,root,scm_scope,
                lambda:caller,lambda name:service,lambda:None)):
                with stopped_service_storage_owner(root) as evidence:
                    service_binding = evidence.binding()
                    self.assertEqual(service_binding,
                        ("service",service,LocationSelectionStore(root,owner="service").identity))
                    self.assertNotEqual(service_binding[1],caller)
                    held["stopped"]=False
                    with self.assertRaises(RuntimeError):
                        evidence.binding()
                    held["stopped"]=True
                with self.assertRaises(PermissionError):
                    evidence.binding()

    def test_rejects_owner_bound_to_current_admin_or_replaced_state(self):
        with TemporaryDirectory() as td:
            root = Path(td)/"AWQM"
            root.mkdir()
            service = "S-1-5-21-1001"
            cfg = SimpleNamespace(root=root,account=r".\awqm-service")
            @contextmanager
            def scm_scope(*args,**kwargs):
                yield lambda:None
            with patch("awqm.service_storage_binding._scope",return_value=(cfg,root,scm_scope,
                    lambda:service,lambda name:service,lambda:None)):
                with self.assertRaises(PermissionError):
                    with stopped_service_storage_owner(root):
                        self.fail("same administrator token must never attest dedicated account")
            with patch("awqm.service_storage_binding._scope",return_value=(cfg,root,scm_scope,
                    lambda:"S-1-5-21-1000",lambda name:service,lambda:None)):
                with stopped_service_storage_owner(root) as evidence:
                    root.rename(root.with_name("prior"))
                    root.mkdir()
                    with self.assertRaises(PermissionError):
                        evidence.binding()
