from pathlib import Path
from tempfile import TemporaryDirectory
from threading import RLock
from unittest import TestCase
from unittest.mock import Mock,patch
from types import SimpleNamespace
from awqm.desktop_operations import DesktopOperations
from awqm.desktop_reset_handoff import DesktopResetHandoff
from awqm.reset_storage_scope import default_reset_storage_scope,reset_clear_for_history,reset_storage_recovery_clear

class CombinedFences(TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(TemporaryDirectory())).resolve()/"AWQM"/"desktop"
        (self.root/"data").mkdir(parents=True)
        (self.root/"data/association.db").write_bytes(b"fixture")
        devices=Mock();devices.profiles.root=self.root;devices.lock=RLock()
        devices.closed=devices.handoff_pending=False
        devices.batch=devices._exception_probe=None
        devices._ownership=lambda:"idle";devices.service_status=lambda:"missing"
        self.ops=DesktopOperations(devices,Mock())
        self.ops.diagnostics.status.return_value={"writer_active":False}
    def ask(self,source,fields):
        return self.ops.dispatch({"source":source,"fields":fields},restore_owner="fixture",authorize_restore=lambda:None)
    def test_relocated_path_and_revision_refuse_reset_before_receipt(self):
        import awqm.storage_locations as locations
        for field,value in (("collection",self.root.parent/"AWQM-data"),
                            ("backup",self.root.parent/"AWQM-backup"),("revision",1)):
            kwargs=dict(state=self.root,collection=self.root/"data",backup=self.root/"backup",revision=0,backup_available=True)
            kwargs[field]=value
            with patch.object(locations,"inspect_runtime_storage_locations",return_value=SimpleNamespace(**kwargs)):
                self.assertFalse(default_reset_storage_scope(self.root))
                for mode in ("history","full"):
                    self.assertEqual(self.ask("/api/operations/data-reset-review",
                        dict(action="preview",mode=mode,backup=False)),(409,{"error":"reset_storage_scope_unavailable"}))
    def test_reset_scope_rejects_symlink_root_even_when_resolved_target_is_default(self):
        alias=self.root.parent/"alias"
        try:
            alias.symlink_to(self.root,target_is_directory=True)
        except OSError as exc:
            self.skipTest("test symlink unavailable: "+type(exc).__name__)
        selected=SimpleNamespace(state=self.root,collection=self.root/"data",
            backup=self.root/"backup",revision=0,backup_available=True)
        with patch("awqm.storage_locations.inspect_runtime_storage_locations",return_value=selected):
            self.assertTrue(default_reset_storage_scope(self.root))
            self.assertFalse(default_reset_storage_scope(alias))

    def test_raw_marker_blocks_both_reset_modes_and_a_marker_blocks_history(self):
        from awqm.manual_history_raw_candidate import _FENCE
        marker=self.root/_FENCE;marker.write_bytes(b"fixture")
        self.assertFalse(reset_storage_recovery_clear(self.root))
        for mode in ("history","full"):
            self.assertEqual(self.ask("/api/operations/data-reset-review",
                dict(action="preview",mode=mode,backup=False)),(409,{"error":"history_recovery_pending"}))
        self.assertEqual(marker.read_bytes(),b"fixture")
        marker.unlink()
        marker=self.root/".awqm-reset-pending.json";marker.write_bytes(b"fixture")
        self.assertFalse(reset_clear_for_history(self.root))
        with patch.object(self.ops._manual_history,"request") as writer:
            code,result=self.ask("/api/operations/manual-history-review",dict(payload='{"action":"inventory","first":"20261112","last":"20261112"}'))
            self.assertEqual((code,result),(409,{"state":"reset_recovery_pending"}));writer.assert_not_called()
        self.assertEqual(marker.read_bytes(),b"fixture")
    def test_live_reset_ticket_blocks_history_without_native_mutation(self):
        from awqm.data_reset import preview,Mode
        self.ops.reset_handoff=DesktopResetHandoff()
        with patch("awqm.desktop_reset_handoff.current_sid",return_value="fixture"):
            self.assertTrue(self.ops.reset_handoff.queue(preview(self.root,"desktop",Mode.FULL),session="fixture",receipt="a"*32))
        with patch.object(self.ops._manual_history,"request") as writer:
            self.assertEqual(self.ask("/api/operations/manual-history-review",dict(payload='{"action":"inventory","first":"20261112","last":"20261112"}')),
                             (409,{"state":"reset_recovery_pending"}))
            writer.assert_not_called()
    def test_modern_native_gate_rechecks_reset_and_raw_markers_while_held(self):
        from contextlib import nullcontext
        import awqm.windows_manual_history_lease as native
        from awqm.manual_history_plan import PlanRejected
        from awqm.manual_history_raw_candidate import _FENCE
        markers=(self.root/".awqm-reset-pending.json",self.root/_FENCE)
        state=self.root.resolve(); collection=(self.root/"data").resolve()
        held=Mock()
        def demonstrate_pin(root,files,allowed,**kwargs):
            # The callback is called before any actual native file acquisition.
            if not allowed():
                raise PlanRejected("conflicting reset or raw history recovery")
            held.callback=allowed
            return nullcontext(held)
        with (patch.object(native.sys,"platform","win32"),
              patch.object(native,"current_sid",return_value="fixture"),
              patch.object(native,"_native_desktop_state",return_value=state),
              patch.object(native,"local_collection_lease",return_value=nullcontext()),
              patch.object(native,"settings_restore_guard",return_value=nullcontext()),
              patch.object(native,"resolve_runtime_storage_locations",
                           return_value=SimpleNamespace(revision=0,collection=collection)),
              patch("awqm.desktop_app.service_state",return_value="stopped"),
              patch.object(native,"_pin_native_members",side_effect=demonstrate_pin)):
            for marker in markers:
                marker.write_bytes(b"fixture")
                with self.assertRaises(PlanRejected):
                    with native.windows_desktop_modern_rf_lease(state,collection,"fixture",
                            authorized=lambda:True,quiescent=lambda:True):
                        self.fail("native writer granted despite pending recovery")
                marker.unlink()
            with native.windows_desktop_modern_rf_lease(state,collection,"fixture",
                         authorized=lambda:True,quiescent=lambda:True):
                self.assertTrue(held.callback())
                for marker in markers:
                    marker.write_bytes(b"fixture")
                    self.assertFalse(held.callback())
                    marker.unlink()

    def test_reverse_storage_preview_fences_and_memory_only_cancel(self):
        import json
        from awqm.desktop_observation_restore import ROUTE as restore_route
        from awqm.desktop_operations import BACKUP_DELETE_ROUTE
        from awqm.desktop_reset_handoff import DesktopResetHandoff
        from awqm.data_reset import preview,Mode
        def payload(**fields):return dict(payload=json.dumps(fields))
        self.ops.reset_handoff=DesktopResetHandoff()
        with patch("awqm.desktop_reset_handoff.current_sid",return_value="fixture"):
            self.assertTrue(self.ops.reset_handoff.queue(preview(self.root,"desktop",Mode.HISTORY),session="fixture",receipt="a"*32))
        with (patch.object(self.ops._backup_location,"preview") as backup,
              patch.object(self.ops._collection_location,"preview") as collection,
              patch.object(self.ops._observation_restore,"preview_rollback") as restore,
              patch.object(self.ops._backup_delete,"request") as delete):
            for route in ("/api/operations/backup-location","/api/operations/collection-location"):
                self.assertEqual(self.ask(route,payload(action="preview",target="D:/fixture")),(409,{"state":"reset_recovery_pending"}))
            self.assertEqual(self.ask(restore_route,payload(action="rollback_preview")),(409,{"state":"reset_recovery_pending"}))
            self.assertEqual(self.ask(BACKUP_DELETE_ROUTE,payload(action="list")),(409,{"state":"reset_recovery_pending"}))
            for fn in (backup,collection,restore,delete):fn.assert_not_called()
        offer=(SimpleNamespace(owner="fixture"),None,None,None,"a"*48,0)
        self.ops._backup_delete._offer=offer
        self.assertEqual(self.ask(BACKUP_DELETE_ROUTE,payload(action="cancel",receipt="a"*48)),(200,{"state":"cancelled"}))
        self.assertIsNone(self.ops._backup_delete._offer)
        self.assertEqual((self.root/"data/association.db").read_bytes(),b"fixture")

    def test_pending_reset_native_location_guard_admission_and_recheck(self):
        import sys
        if sys.platform!="win32":self.skipTest("real native Windows guard")
        from awqm.desktop_backup_location import _native_guard,LocationRejected
        from awqm.storage_locations import _mkdir_storage_stage
        from uuid import uuid4
        root=Path(self.enterContext(TemporaryDirectory())).resolve()/"desktop"
        _mkdir_storage_stage(root,desktop_private=True)
        marker=root/".awqm-reset-pending.json"
        with (patch("awqm.windows_manual_history_lease._native_desktop_state",return_value=root),
              patch("awqm.collection_owner.NAME",r"Global\AWQM-reset-location-test-"+uuid4().hex),
              patch("awqm.desktop_app.service_state",return_value="stopped")):
            for owns in (False,True):
                marker.write_bytes(b"malformed")
                with self.assertRaises(LocationRejected):
                    with _native_guard(root,lambda:True,lambda:True,owns_control_fence=owns):
                        self.fail("reset fence admitted")
                marker.unlink()
                with _native_guard(root,lambda:True,lambda:True,owns_control_fence=owns) as (active,_):
                    self.assertTrue(active())
                    marker.write_bytes(b"new unresolved fence")
                    self.assertFalse(active())
                marker.unlink()

class ActualHttpRecoveryBoundary(TestCase):
    def test_marker_and_late_marker_refuse_controller_admission(self):
        import json
        from urllib.request import Request,urlopen
        from urllib.error import HTTPError
        from tools.desktop_http_fixture import server
        with TemporaryDirectory() as td:
            root=Path(td).resolve()/'AWQM'/'desktop';root.mkdir(parents=True)
            with server(root) as (url,token,devices):
                origin=url.rstrip('/')
                def ask():
                    req=Request(origin+'/api/desktop/analysis',method='POST',
                        data=json.dumps({'source':'/api/operations/manual-history-review',
                            'fields':{'payload':json.dumps({'action':'inventory','first':'20261111','last':'20261112'})}}).encode(),
                        headers={'Origin':origin,'X-AWQM-Settings':token,'Content-Type':'application/json'})
                    try:
                        with urlopen(req,timeout=8) as response:return response.status,json.load(response)
                    except HTTPError as exc:
                        with exc:return exc.code,json.load(exc)
                ops=devices.operations;marker=root/'.awqm-reset-pending.json'
                callbacks=[]
                def sentinel(*args,**kwargs):
                    callbacks.append(kwargs['quiescent'])
                    return 200,{'boundary':'called'}
                with (patch.object(ops._manual_history,'request',side_effect=sentinel) as backend,
                      patch.object(ops.devices,'_ownership',return_value='idle'),
                      patch.object(ops.diagnostics,'status',return_value={'writer_active':False})):
                    self.assertEqual(ask(),(200,{'boundary':'called'}))
                    self.assertTrue(callbacks[0]())
                    marker.write_bytes(b'pending synthetic')
                    self.assertEqual(ask(),(409,{'state':'reset_recovery_pending'}))
                    backend.assert_called_once()
                    self.assertFalse(callbacks[0]())
                    self.assertEqual(marker.read_bytes(),b'pending synthetic')
                    marker.unlink()
                    self.assertEqual(ask(),(200,{'boundary':'called'}))
