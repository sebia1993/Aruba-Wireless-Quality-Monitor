"""Qualification-only inherited Service DACL / NTFS handle move experiment.

Never used from the product. The unique fixture uses no operating Service
or equipment, and does not change existing parent/file ACLs. An exact ACL
mismatch is reported as an explicit native qualification failure.
"""
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path
import json
import os
import secrets
from tempfile import TemporaryDirectory

from awqm.data_reset_fence import RecoveryRequired
from awqm.service_reset_custody import _acl_proof
from awqm.windows_security import (_hold_approved_reset_root,_hold_reset_handle,
    _hold_reset_move_endpoint,_read_reset_content_receipt,rename_held_reset_object,
    _reset_handle_metadata)
from tools.hosted_scm_validation import require_hosted


@dataclass(frozen=True,slots=True)
class AclObservation:
    identity: tuple
    control: int
    inherited_count: int
    explicit_count: int
    acl_digest: str


def require_equivalent_parents(source,stage):
    """Require distinct same-volume directories with byte-identical proof."""
    if (type(source) is not AclObservation or type(stage) is not AclObservation
            or source.identity==stage.identity or source.identity[0]!=stage.identity[0]
            or source.inherited_count<1 or stage.inherited_count<1
            or source.explicit_count!=stage.explicit_count
            or source.control!=stage.control or source.inherited_count!=stage.inherited_count
            or source.acl_digest!=stage.acl_digest):
        raise RecoveryRequired()


def _observe(path,obj,sid,*,directory):
    import win32security as sec
    sd=sec.GetNamedSecurityInfo(str(path),sec.SE_FILE_OBJECT,
                              sec.OWNER_SECURITY_INFORMATION|sec.DACL_SECURITY_INFORMATION)
    acl=sd.GetSecurityDescriptorDacl()
    control=sd.GetSecurityDescriptorControl()[0]
    if acl is None or control&sec.SE_DACL_PROTECTED:
        raise RecoveryRequired()
    inherited=sum(bool(acl.GetAce(i)[0][1]&0x10) for i in range(acl.GetAceCount()))
    if not inherited:
        raise RecoveryRequired()
    result=AclObservation(obj.identity,control,inherited,acl.GetAceCount()-inherited,
                          _acl_proof(path,sid).hex())
    if _reset_handle_metadata(obj.handle,directory=directory,volume=obj.identity[0]).identity!=obj.identity:
        raise RecoveryRequired()
    return result


def qualify_inherited_fixture(service_sid,*,protect_fixture_root,set_fixture_owner):
    """Run the hosted-only ACL experiment; raise on exact mismatch.

    Reopen after dropping all original move handles to simulate restart.
    No production transaction or ACL migration is enabled by success.
    """
    require_hosted()
    if os.name!="nt":raise RecoveryRequired()
    from awqm.windows_reset_prepare import _private_security
    import win32file
    suffix=secrets.token_hex(16)
    with TemporaryDirectory(prefix="AWQMInheritedAcl-"+suffix+"-") as temporary:
        root=Path(temporary).resolve()/"Fixture"
        root.mkdir()
        protect_fixture_root(root,service_sid,container=True)
        live=root/"live";stage=root/"stage"
        live.mkdir();stage.mkdir()
        source=live/"devices.sqlite3"; source.write_bytes(b"AWQM synthetic inherited ACL original")
        candidate=stage/"00002.sqlite"; candidate.write_bytes(b"AWQM synthetic inherited ACL candidate")
        # Owner setup only on newly created disposable synthetic objects.
        # Never set or protect the inherited DACL itself.
        set_fixture_owner(root)
        with _hold_approved_reset_root(root) as (_,base),ExitStack() as stack:
            volume=base.identity[0];root_id=base.identity
            p=stack.enter_context(_hold_reset_handle(live,directory=True,volume=volume,acl_owner=None))
            q=stack.enter_context(_hold_reset_handle(stage,directory=True,volume=volume,acl_owner=None))
            parents=(_observe(live,p,service_sid,directory=True),_observe(stage,q,service_sid,directory=True))
            require_equivalent_parents(*parents)
            with _hold_reset_handle(source,directory=False,volume=volume,acl_owner=None,read_content=True) as obj:
                original_acl=_observe(source,obj,service_sid,directory=False)
                original_receipt=_read_reset_content_receipt(obj,volume=volume)
            with _hold_reset_handle(candidate,directory=False,volume=volume,acl_owner=None,read_content=True) as obj:
                replacement_acl=_observe(candidate,obj,service_sid,directory=False)
                replacement_receipt=_read_reset_content_receipt(obj,volume=volume)
            if (original_acl.acl_digest!=replacement_acl.acl_digest or
                original_acl.control!=replacement_acl.control or
                original_acl.inherited_count!=replacement_acl.inherited_count or
                original_acl.explicit_count!=replacement_acl.explicit_count):
                raise RecoveryRequired()
        # Private fixture evidence, no product startup marker. Must roundtrip
        # after closing all native move handles; no source ACL rewrites.
        journal=root/"fixture-receipt.json"
        def encode():
            return json.dumps({"root":root_id,"parents":[(row.identity,row.control,row.inherited_count,row.explicit_count,row.acl_digest)
                for row in parents],
                "original":(original_receipt[0],original_receipt[1],original_receipt[2].isoformat(),original_receipt[3],original_acl.acl_digest),
                "replacement":(replacement_receipt[0],replacement_receipt[1],replacement_receipt[2].isoformat(),replacement_receipt[3],replacement_acl.acl_digest)},
                sort_keys=True,separators=(",",":")).encode("ascii")
        from awqm.windows_security import current_sid
        from awqm.windows_reset_backup import _copy_new
        stamp=encode()
        _copy_new(journal,owner=current_sid(),dest_volume=volume,size=len(stamp),
                  read=lambda count:(0,stamp[:count]),authorized=lambda:True)
        def move(source_path,target_parent,target_leaf,expected_source,expected_parents):
            with _hold_approved_reset_root(root) as (_,base),ExitStack() as stack:
                if base.identity!=root_id:raise RecoveryRequired()
                dirs=[]
                for path,expected in zip((live,stage),expected_parents,strict=True):
                    obj=stack.enter_context(_hold_reset_handle(path,directory=True,volume=volume,acl_owner=None,
                        **({"move":"destination"} if path==target_parent else {})))
                    if _observe(path,obj,service_sid,directory=True)!=expected:raise RecoveryRequired()
                    dirs.append(obj)
                target=dirs[0 if target_parent==live else 1]
                with _hold_reset_move_endpoint(source_path,expected_identity=expected_source[0],directory=False,owner_sid=None) as obj:
                    if (_observe(source_path,obj,service_sid,directory=False).acl_digest!=original_acl.acl_digest
                            or _read_reset_content_receipt(obj,volume=volume)!=expected_source
                            or (target_parent/target_leaf).exists()):
                        raise RecoveryRequired()
                    rename_held_reset_object(obj,target,target_leaf)
        move(source,stage,"00001.original",original_receipt,parents)
        # Simulated restart: reconstruct independent native observation from
        # protected persisted fixture evidence, not from open original handles.
        if journal.read_bytes()!=stamp:raise RecoveryRequired()
        if source.exists():raise RecoveryRequired()
        held_path=stage/"00001.original"
        with _hold_approved_reset_root(root) as (_,base),ExitStack() as stack:
            if base.identity!=root_id:raise RecoveryRequired()
            for folder,expected in zip((live,stage),parents,strict=True):
                obj=stack.enter_context(_hold_reset_handle(folder,directory=True,volume=volume,acl_owner=None))
                if _observe(folder,obj,service_sid,directory=True)!=expected:raise RecoveryRequired()
            with _hold_reset_handle(held_path,directory=False,volume=volume,acl_owner=None,read_content=True) as obj:
                if (_observe(held_path,obj,service_sid,directory=False)!=original_acl
                        or _read_reset_content_receipt(obj,volume=volume)!=original_receipt):
                    raise RecoveryRequired()
        move(held_path,live,"devices.sqlite3",original_receipt,parents)
        with _hold_approved_reset_root(root) as (_,base),ExitStack() as stack:
            if base.identity!=root_id or held_path.exists():raise RecoveryRequired()
            for folder,expected in zip((live,stage),parents,strict=True):
                obj=stack.enter_context(_hold_reset_handle(folder,directory=True,volume=volume,acl_owner=None))
                if _observe(folder,obj,service_sid,directory=True)!=expected:raise RecoveryRequired()
            for path,expected,acl in ((source,original_receipt,original_acl),(candidate,replacement_receipt,replacement_acl)):
                obj=stack.enter_context(_hold_reset_handle(path,directory=False,volume=volume,acl_owner=None,read_content=True))
                if (_observe(path,obj,service_sid,directory=False)!=acl
                        or _read_reset_content_receipt(obj,volume=volume)!=expected):raise RecoveryRequired()
        # Production staging directories are administrator-private, not the
        # equivalent inherited sibling above. Prove the *actual* restrictive
        # parent transition separately; equivalence alone cannot authorize it.
        private=root/"admin-private"
        win32file.CreateDirectory(str(private),_private_security(current_sid(),descendants=True))
        with _hold_approved_reset_root(root) as (_,base),_hold_reset_handle(private,directory=True,
            volume=volume,acl_owner=current_sid()) as directory:
            private_id=directory.identity
        def move_private(source_path,target_parent,target_leaf,expected,expected_acl):
            with _hold_approved_reset_root(root) as (_,base),ExitStack() as stack:
                if base.identity!=root_id:raise RecoveryRequired()
                dirs={}
                for path,original in zip((live,stage),parents,strict=True):
                    obj=stack.enter_context(_hold_reset_handle(path,directory=True,volume=volume,acl_owner=None,
                        **({"move":"destination"} if path==target_parent else {})))
                    if _observe(path,obj,service_sid,directory=True)!=original:raise RecoveryRequired()
                    dirs[path]=obj
                obj=stack.enter_context(_hold_reset_handle(private,directory=True,volume=volume,acl_owner=current_sid(),
                        **({"move":"destination"} if private==target_parent else {})))
                if obj.identity!=private_id:raise RecoveryRequired()
                dirs[private]=obj
                with _hold_reset_move_endpoint(source_path,expected_identity=expected[0],directory=False,owner_sid=None) as obj:
                    if (_observe(source_path,obj,service_sid,directory=False)!=expected_acl
                            or _read_reset_content_receipt(obj,volume=volume)!=expected
                            or (target_parent/target_leaf).exists()):raise RecoveryRequired()
                    rename_held_reset_object(obj,dirs[target_parent],target_leaf)
            with _hold_approved_reset_root(root) as (_,base),_hold_reset_handle(target_parent/target_leaf,
                    directory=False,volume=volume,acl_owner=None,read_content=True) as moved:
                if (base.identity!=root_id or _observe(target_parent/target_leaf,moved,service_sid,directory=False)!=expected_acl
                        or _read_reset_content_receipt(moved,volume=volume)!=expected):raise RecoveryRequired()
        # Actual inherited original -> private hold, separate inherited
        # replacement -> private stage -> live, then reverse both. Native
        # same-volume moves must preserve all flags/ACE digests exactly.
        move_private(source,private,"00001.original",original_receipt,original_acl)
        move_private(candidate,private,"00002.sqlite",replacement_receipt,replacement_acl)
        move_private(private/"00002.sqlite",live,"devices.sqlite3",replacement_receipt,replacement_acl)
        move_private(source,private,"00002.sqlite",replacement_receipt,replacement_acl)
        move_private(private/"00002.sqlite",stage,"00002.sqlite",replacement_receipt,replacement_acl)
        move_private(private/"00001.original",live,"devices.sqlite3",original_receipt,original_acl)
        if any(private.iterdir()) or journal.read_bytes()!=stamp:raise RecoveryRequired()
        print("Inherited Service DACL fixture: equivalent parents, private staging, exact original/replacement ACL and rollback, reopened receipt exact; product gate unchanged",flush=True)
