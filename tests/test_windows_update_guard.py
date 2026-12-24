"""Mocked SCM preflight, no actual service operations."""
import sys,tempfile,unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from awqm.windows_security import account_sid
from awqm.windows_update import scm_stopped

class SCMGuardTests(unittest.TestCase):
    def test_scm_local_account_resolves_to_machine_sid(self):
        local = "S-1-5-21-1-2-3-1001"
        domain = "S-1-5-21-4-5-6-1001"
        accounts = {r"HOST\service": local, r"DOMAIN\service": domain}

        def lookup(system, name):
            self.assertIsNone(system)
            self.assertIn(name, accounts)
            return accounts[name], name.split("\\")[0], 1

        api = SimpleNamespace(GetComputerName=lambda: "HOST")
        security = SimpleNamespace(LookupAccountName=lookup, ConvertSidToStringSid=str)
        with patch.dict(sys.modules, {"win32api": api, "win32security": security}):
            self.assertEqual(account_sid(r".\service"), local)
            self.assertEqual(account_sid(r"HOST\service"), local)
            self.assertEqual(account_sid(r"DOMAIN\service"), domain)

    def test_stopped_disabled_identity_and_path(self):
        with tempfile.TemporaryDirectory() as root:
            installed=Path(root)/"AWQM"
            cfg=SimpleNamespace(account="DOMAIN\\service")
            state=[1];start=[4];binary=['"'+str(installed/"AWQM_Service.exe")+'"'];account=[cfg.account]
            closed=[]
            def config(_):return (16,start[0],1,binary[0],None,0,[],account[0],"AWQM")
            fake=SimpleNamespace(SC_MANAGER_CONNECT=1,SERVICE_QUERY_CONFIG=1,SERVICE_QUERY_STATUS=4,
                SERVICE_STOPPED=1,SERVICE_WIN32_OWN_PROCESS=16,SERVICE_AUTO_START=2,SERVICE_DEMAND_START=3,SERVICE_DISABLED=4,
                OpenSCManager=lambda *a:"scm",OpenService=lambda *a:"service",
                QueryServiceStatus=lambda *a:(16,state[0],0,0,0,0,0),QueryServiceConfig=config,
                CloseServiceHandle=lambda h:closed.append(h))
            with patch.dict(sys.modules,{"win32service":fake}),patch("awqm.windows_update.account_sid",side_effect=lambda x:x):
                with scm_stopped(cfg,installed,require_disabled=True) as guard:
                    guard()
                    state[0]=4
                    with self.assertRaises(RuntimeError):guard()
                    state[0]=1;start[0]=2
                    with self.assertRaises(RuntimeError):guard()
                    start[0]=4;account[0]="different"
                    with self.assertRaises(ValueError):guard()
                    account[0]=cfg.account;binary[0]=str(installed/"other.exe")
                    with self.assertRaises(ValueError):guard()
                self.assertEqual(closed,["service","scm"])

    def test_unified_binding_is_exact_recoverable_and_restores_legacy_binary(self):
        with tempfile.TemporaryDirectory() as root:
            installed = Path(root) / "Program Files" / "AWQM"
            installed.mkdir(parents=True)
            (installed / "AWQM.exe").touch()
            (installed / "_internal").mkdir()
            (installed / "VERSION.txt").write_text("0.45.0", encoding="utf-8")
            legacy = f'"{installed / "AWQM_Service.exe"}"'
            unified = f'"{installed / "AWQM.exe"}" --service'
            cfg = SimpleNamespace(account="fixture")
            current = [legacy]
            fake = SimpleNamespace(SC_MANAGER_CONNECT=1, SERVICE_QUERY_CONFIG=1, SERVICE_CHANGE_CONFIG=2,
                SERVICE_QUERY_STATUS=4, SERVICE_STOPPED=1, SERVICE_WIN32_OWN_PROCESS=16,
                SERVICE_AUTO_START=2, SERVICE_DEMAND_START=3, SERVICE_DISABLED=4, SERVICE_NO_CHANGE=0xffffffff,
                OpenSCManager=Mock(), OpenService=Mock(), CloseServiceHandle=Mock(),
                QueryServiceStatus=lambda *_: (16,1),
                QueryServiceConfig=lambda *_:(16,4,1,current[0],None,0,[],cfg.account,"AWQM"),
                ChangeServiceConfig=Mock())
            with patch.dict(sys.modules, {"win32service": fake}), patch("awqm.windows_update.account_sid", side_effect=str):
                with scm_stopped(cfg, installed, require_disabled=True, update_command=True) as guard:
                    with self.assertRaisesRegex(RuntimeError, "readback"):
                        guard(sync_command=True)
                    def apply(service, kind, start, error, command, group, tag, deps, user, password, name):
                        self.assertEqual((kind, start, error), (fake.SERVICE_NO_CHANGE,)*3)
                        self.assertEqual((group, tag, deps, user, password, name), (None,0,None,None,None,None))
                        current[0] = command
                    fake.ChangeServiceConfig.side_effect = apply
                    guard(sync_command=True)
                    self.assertEqual(current[0], unified)
                    guard(sync_command=True)
                    self.assertEqual(fake.ChangeServiceConfig.call_count, 2)
                    for malformed in (unified+" extra", unified.upper(), unified.replace('"','')):
                        current[0] = malformed
                        with self.assertRaises(ValueError):
                            guard()
                    current[0] = unified
                    (installed / "VERSION.txt").write_text("0.44.0", encoding="utf-8")
                    (installed / "AWQM_Service.exe").touch()
                    with self.assertRaises(ValueError):
                        guard(sync_command=True)
                    (installed / "AWQM_Manager.exe").touch()
                    guard(sync_command=True)
                    self.assertEqual(current[0], legacy)
                    current[0] = str(installed / "AWQM_Service.exe")
                    guard(sync_command=True)
                    self.assertEqual(current[0], legacy)
                self.assertTrue(fake.OpenService.call_args.args[2] & fake.SERVICE_CHANGE_CONFIG)

    def test_storage_manager_guard_rechecks_exact_unified_registration(self):
        with tempfile.TemporaryDirectory() as td:
            installed=Path(td)/"AWQM"
            installed.mkdir()
            (installed/"AWQM.exe").touch()
            (installed/"_internal").mkdir()
            (installed/"VERSION.txt").write_text("1.0.63",encoding="utf-8")
            cfg=SimpleNamespace(account="fixture")
            command=[f'"{installed/"AWQM.exe"}" --service']
            account=[cfg.account]
            current=[1,4]
            fake=SimpleNamespace(SC_MANAGER_CONNECT=1,SERVICE_QUERY_CONFIG=1,SERVICE_QUERY_STATUS=4,
                SERVICE_STOPPED=1,SERVICE_WIN32_OWN_PROCESS=16,SERVICE_AUTO_START=2,SERVICE_DEMAND_START=3,
                SERVICE_DISABLED=4, OpenSCManager=Mock(),OpenService=Mock(),CloseServiceHandle=Mock(),
                QueryServiceStatus=lambda *_:(16,current[0]),
                QueryServiceConfig=lambda *_:(16,current[1],1,command[0],None,0,[],account[0],"AWQM"),
                ChangeServiceConfig=Mock())
            with patch.dict(sys.modules,{"win32service":fake}),patch("awqm.windows_update.account_sid",side_effect=str), \
                 patch("awqm.manager.verify_recovery") as recovery:
                with scm_stopped(cfg,installed,require_disabled=True,require_exact_command=True) as prove:
                    prove()
                    command[0]=f'"{installed/"AWQM_Service.exe"}"'
                    with self.assertRaises(ValueError):prove()
                    command[0]=f'"{installed/"AWQM.exe"}" --service'
                    current[1]=3
                    with self.assertRaises(RuntimeError):prove()
                    current[1]=4;account[0]="not-current"
                    with self.assertRaises(ValueError):prove()
                    account[0]=cfg.account;current[0]=7
                    with self.assertRaises(RuntimeError):prove()
                self.assertGreaterEqual(recovery.call_count,2)
                fake.ChangeServiceConfig.assert_not_called()

    def test_legacy_update_refuses_selected_storage_or_restore_receipt_before_file_changes(self):
        from awqm.windows_update import manage_update
        with tempfile.TemporaryDirectory() as td:
            root=Path(td)/"AWQM"
            config=root/"config"
            config.mkdir(parents=True)
            cfg=SimpleNamespace(root=root,account="fixture")
            for name in ("storage-locations.json","observation-restore-pointer.json"):
                marker=config/name
                marker.write_text("{}")
                for action in ("prepare-update","switch-program","reverse-program","rollback-data","switch-status"):
                    with patch("awqm.windows_update.require_admin"),patch("awqm.windows_update.check_layout",side_effect=AssertionError("legacy update reached layout with selected storage")) as layout,patch("awqm.windows_update.bundle_path") as bundle:
                        with self.assertRaisesRegex(ValueError,"selected storage"):
                            manage_update(cfg,SimpleNamespace(action=action))
                        layout.assert_not_called()
                        bundle.assert_not_called()
                    self.assertEqual(marker.read_text(),"{}")
                marker.unlink()

    def test_default_storage_admitted_and_late_pointer_never_ignored(self):
        from awqm.windows_update import require_fixed_update_storage
        with tempfile.TemporaryDirectory() as td:
            root=Path(td)/"AWQM"
            config=root/"config"
            config.mkdir(parents=True)
            require_fixed_update_storage(root)
            pointer=config/"observation-restore-pointer.json"
            pointer.write_text("corrupt")
            with self.assertRaisesRegex(ValueError,"selected storage"):
                require_fixed_update_storage(root)
            self.assertEqual(pointer.read_text(),"corrupt")
            pointer.unlink()
            require_fixed_update_storage(root)
