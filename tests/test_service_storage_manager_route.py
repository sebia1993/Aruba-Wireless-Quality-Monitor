"""Manager routing/consent test; no real SCM or Windows program execution."""
from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock,patch

class ServiceStorageManagerRoute(TestCase):
    def call_main(self,args,*,cfg,backend,qualified=False):
        from awqm import manager
        out=StringIO()
        with (patch.object(manager.sys,"platform","win32"),
              patch.object(manager.sys,"argv",["AWQM.exe",*args]),
              patch.object(manager,"default_root",return_value=cfg.root),
              patch.object(manager,"load_config",return_value=cfg),
              patch("awqm.windows_update.require_admin"),
              patch("awqm.windows_security.current_sid",return_value="S-1-5-21-100"),
              patch("awqm.service_storage_topology.StoppedServiceStorage",return_value=backend),
              patch("awqm.service_storage_topology.SERVICE_STORAGE_SELECTION_ENABLED",qualified),
              redirect_stdout(out)):
            manager.main()
        return json.loads(out.getvalue())

    def test_actual_manager_parser_preview_never_applies_and_only_returns_summary(self):
        cfg=SimpleNamespace(root=Path("fixture-root"))
        backend=Mock()
        loc=SimpleNamespace(kind="collection",source=Path("old"),target=Path("new"),copy_bytes=77,
                            target_free=100,after_copy_free=23)
        backend.preview.return_value=SimpleNamespace(manifest=SimpleNamespace(location=loc),
                                                        binding=("private-sid",),owner="private-owner")
        result=self.call_main(["storage-review","--kind","collection","--target","new"],cfg=cfg,backend=backend)
        self.assertEqual(result,{"status":"review_only","kind":"collection","source":"old","destination_parent":"new",
                                 "bytes_to_copy":77,"target_free_bytes":100,"after_copy_free_bytes":23,
                                 "original_retained":True,"can_apply":False,
                                 "legacy_update_rollback_available":False,
                                 "legacy_update_warning":"외부 저장 위치를 선택하면 기존 고정 경로 업데이트·프로그램 롤백은 사용할 수 없습니다. 원본은 보존됩니다."})
        backend.preview.assert_called_once()
        self.assertEqual(backend.preview.call_args.args,(Path("new"),"collection"))
        self.assertTrue(backend.preview.call_args.kwargs["authorized"]())
        backend.apply.assert_not_called()

    def test_unqualified_confirm_refuses_before_apply(self):
        cfg=SimpleNamespace(root=Path("fixture-root"))
        backend=Mock()
        with self.assertRaises(SystemExit) as refused:
            self.call_main(["storage-review","--kind","collection","--target","new","--confirm"],cfg=cfg,backend=backend)
        self.assertEqual(refused.exception.code,2)
        backend.apply.assert_not_called()

    def test_exact_interactive_phrase_only_and_no_noninteractive_apply(self):
        from awqm.manager import service_storage_review
        cfg=SimpleNamespace(root=Path("fixture-root"))
        args=SimpleNamespace(kind="collection",target=Path("new"),at=None,confirm=True)
        backend=Mock()
        loc=SimpleNamespace(kind="collection",source=Path("old"),target=Path("new"),copy_bytes=77,
                            target_free=100,after_copy_free=23)
        offer=SimpleNamespace(manifest=SimpleNamespace(location=loc))
        backend.preview.return_value=offer
        backend.apply.return_value=SimpleNamespace(revision=1)
        with (patch("awqm.windows_update.require_admin"),
              patch("awqm.windows_security.current_sid",return_value="S-1-5-21-100"),
              patch("awqm.service_storage_topology.StoppedServiceStorage",return_value=backend),
              patch("awqm.service_storage_topology.SERVICE_STORAGE_SELECTION_ENABLED",True),
              patch("awqm.manager.sys.stdin") as tty,patch("builtins.input") as answer,
              redirect_stdout(StringIO())):
            tty.isatty.return_value=False
            with self.assertRaises(PermissionError):
                service_storage_review(cfg,args)
            backend.preview.assert_not_called()
            tty.isatty.return_value=True
            for value in ("yes","서비스 관측 복원",""):
                answer.return_value=value
                service_storage_review(cfg,args)
            backend.apply.assert_not_called()
            answer.return_value="서비스 저장 위치 전환"
            service_storage_review(cfg,args)
            backend.apply.assert_called_once()
            self.assertIs(backend.apply.call_args.args[0],offer)
            self.assertTrue(backend.apply.call_args.kwargs["approved"])

    def test_operator_change_during_confirmation_refuses_apply(self):
        from awqm.manager import service_storage_review
        cfg=SimpleNamespace(root=Path("fixture-root"))
        args=SimpleNamespace(kind="collection",target=Path("new"),at=None,confirm=True)
        backend=Mock()
        backend.preview.return_value=SimpleNamespace(manifest=SimpleNamespace(location=SimpleNamespace(
            kind="collection",source=Path("old"),target=Path("new"),copy_bytes=77,target_free=100,after_copy_free=23)))
        sid=["S-1-5-21-100"]
        def response(*_):
            sid[0]="S-1-5-21-200"
            return "서비스 저장 위치 전환"
        with (patch("awqm.windows_update.require_admin"),
              patch("awqm.windows_security.current_sid",side_effect=lambda:sid[0]),
              patch("awqm.service_storage_topology.StoppedServiceStorage",return_value=backend),
              patch("awqm.service_storage_topology.SERVICE_STORAGE_SELECTION_ENABLED",True),
              patch("awqm.manager.sys.stdin") as tty,patch("builtins.input",side_effect=response),
              redirect_stdout(StringIO())):
            tty.isatty.return_value=True
            with self.assertRaises(PermissionError):
                service_storage_review(cfg,args)
        backend.apply.assert_not_called()

    def test_relocation_qualification_does_not_enable_point_restore(self):
        cfg=SimpleNamespace(root=Path("fixture-root"))
        backend=Mock()
        with patch("awqm.service_storage_topology.SERVICE_STORAGE_RESTORE_ENABLED",False), \
                self.assertRaises(SystemExit) as refused:
            self.call_main(["storage-review","--kind","restore","--target","new","--at","1780000000","--confirm"],
                           cfg=cfg,backend=backend,qualified=True)
        self.assertEqual(refused.exception.code,2)
        backend.apply.assert_not_called()

    def test_service_restore_preview_discloses_bound_point_without_live_authority(self):
        from awqm.manager import service_storage_review
        cfg=SimpleNamespace(root=Path("fixture-root"))
        args=SimpleNamespace(kind="restore",target=Path("new"),at=1780000001,confirm=False)
        backend=Mock()
        backend.preview.return_value=SimpleNamespace(manifest=SimpleNamespace(location=SimpleNamespace(
            kind="collection",source=Path("old"),target=Path("new"),copy_bytes=77,target_free=100,after_copy_free=23)),
            disclosure=(1780000000,"projection_v1",1,2,True,False))
        out=StringIO()
        with (patch("awqm.windows_update.require_admin"),
              patch("awqm.windows_security.current_sid",return_value="S-1-5-21-100"),
              patch("awqm.service_storage_topology.StoppedServicePointRestore",return_value=backend),
              patch("awqm.service_storage_topology.SERVICE_STORAGE_SELECTION_ENABLED",True),
              patch("awqm.service_storage_topology.SERVICE_STORAGE_RESTORE_ENABLED",False),
              redirect_stdout(out)):
            service_storage_review(cfg,args)
        result=json.loads(out.getvalue())
        self.assertFalse(result["can_apply"])
        self.assertEqual(result["restore_at_utc"],1780000000)
        self.assertTrue(result["modern_rf_included"])
        self.assertEqual(result["historical_investigation"],{"scope":"projection_v1","incidents":1,
            "terminal_jobs":2,"current_authority_retained":True,"read_only":True})
        backend.apply.assert_not_called()

    def test_service_original_reactivation_requires_its_own_gate_and_exact_interactive_phrase(self):
        from awqm.manager import service_storage_review
        cfg=SimpleNamespace(root=Path("fixture-root"))
        args=SimpleNamespace(kind="restore-rollback",target=None,at=None,confirm=True)
        backend=Mock()
        backend.preview.return_value=SimpleNamespace(retained=SimpleNamespace(
            current=SimpleNamespace(collection=Path("restored")),original=Path("retained")))
        backend.apply.return_value=SimpleNamespace(revision=4)
        with (patch("awqm.windows_update.require_admin"),
              patch("awqm.windows_security.current_sid",return_value="S-1-5-21-100"),
              patch("awqm.service_storage_topology.StoppedServiceOriginalRestore",return_value=backend),
              patch("awqm.service_storage_topology.SERVICE_STORAGE_SELECTION_ENABLED",True),
              patch("awqm.service_storage_topology.SERVICE_STORAGE_RESTORE_ENABLED",True),
              patch("awqm.manager.sys.stdin") as tty,patch("builtins.input") as answer,
              redirect_stdout(StringIO())):
            tty.isatty.return_value=True
            with patch("awqm.service_storage_topology.SERVICE_STORAGE_ROLLBACK_ENABLED",False),self.assertRaises(PermissionError):
                service_storage_review(cfg,args)
            backend.preview.assert_not_called()
            with patch("awqm.service_storage_topology.SERVICE_STORAGE_ROLLBACK_ENABLED",True):
                answer.return_value="서비스 관측 복원"
                service_storage_review(cfg,args)
                backend.apply.assert_not_called()
                answer.return_value="서비스 이전 원본 복귀"
                service_storage_review(cfg,args)
                backend.apply.assert_called_once()


    def test_qualified_product_defaults_still_refuse_noninteractive_restore_and_rollback(self):
        from awqm import service_storage_topology as topology
        from awqm.manager import service_storage_review
        self.assertEqual((topology.SERVICE_STORAGE_SELECTION_ENABLED,
                          topology.SERVICE_STORAGE_RESTORE_ENABLED,
                          topology.SERVICE_STORAGE_ROLLBACK_ENABLED,
                          topology.SERVICE_STORAGE_FIXED_RESTORE_ENABLED),(True,True,True,True))
        cfg=SimpleNamespace(root=Path("fixture-root"))
        with (patch("awqm.windows_update.require_admin"),
              patch("awqm.windows_security.current_sid",return_value="S-1-5-21-100"),
              patch("awqm.service_storage_topology.StoppedServicePointRestore") as point,
              patch("awqm.service_storage_topology.StoppedServiceOriginalRestore") as original,
              patch("awqm.manager.sys.stdin") as tty):
            tty.isatty.return_value=False
            for kind,target,at in (("restore",Path("new"),1780000000),
                                   ("restore-rollback",None,None)):
                with self.subTest(kind=kind),self.assertRaises(PermissionError):
                    service_storage_review(cfg,SimpleNamespace(kind=kind,target=target,at=at,confirm=True))
            point.assert_not_called()
            original.assert_not_called()
