"""Native append-only raw retirement evidence; no production writer or clear entry.

The coordinator must already own the exact stopped Desktop raw lease and
backup proof. This candidate records only phases and deliberately cannot
remove the startup fence or invoke a SQL mutation.
"""
from contextlib import ExitStack, contextmanager
from pathlib import Path
import sys

from .manual_history_plan import PlanRejected, _canonical_root, _stamp
from .manual_history_raw_candidate import (
    _CHAIN, _FENCE, _CLOSEOUT, _LIMIT, RawIntent, decode_raw_phase, encode_raw_phase,
    require_raw_candidate_startup_clear,
)
from .windows_manual_history_lease import _handle_acl, _handle_id, _pin
from .windows_security import current_sid


def _checked_chain_states(payloads):
    if not 1 <= len(payloads) <= 4:
        raise PlanRejected("native raw phase chain incomplete")
    intent = previous = terminal = None
    for payload in payloads:
        current, phase = decode_raw_phase(payload)
        if previous is None:
            if phase != "prepared":
                raise PlanRejected("native raw initial phase missing")
            intent = current
        elif current != intent or phase not in _CHAIN.get(previous, ()):
            raise PlanRejected("native raw phase chain changed")
        previous = phase
        if phase in ("committed","rolled_back"):
            terminal = phase
    return intent, previous, terminal


def _checked_chain(payloads):
    intent, phase, _ = _checked_chain_states(payloads)
    return intent, phase


def _checked_terminal_outcome(payloads, expected):
    intent, phase, terminal = _checked_chain_states(payloads)
    if intent != expected or phase != "modes_restored" or terminal not in ("committed","rolled_back"):
        raise PlanRejected("native raw terminal chain incomplete")
    return terminal


def _checked_archived_receipt(payloads, receipt, expected):
    outcome=_checked_terminal_outcome(payloads,expected)
    if decode_raw_phase(receipt)!=(expected,outcome):
        raise PlanRejected("native raw archived outcome disagrees with closeout")
    return outcome


def _raw_fixed_rename_packet(parent,intent,prefix):
    import struct
    encode_raw_phase(intent,"prepared")
    if type(parent) is not int or not 0<parent<2**64-1:
        raise PlanRejected("native raw archive parent invalid")
    if prefix not in (".awqm-raw-retirement-receipt-",".awqm-raw-retirement-closed-"):
        raise PlanRejected("invalid raw receipt boundary")
    leaf=prefix+intent.operation
    raw=leaf.encode("utf-16-le")
    # Win64 FILE_RENAME_INFORMATION, zero replacement flags, exact one leaf.
    return leaf,struct.pack("<I4xQI",0,parent,len(raw))+raw+b"\0"*4


def _raw_archive_packet(parent,intent):
    return _raw_fixed_rename_packet(parent,intent,".awqm-raw-retirement-receipt-")


def _raw_closed_guard_packet(parent,intent):
    return _raw_fixed_rename_packet(parent,intent,".awqm-raw-retirement-closed-")


@contextmanager
def _bounded_closeout_stage(stage):
    # Native wrapper exceptions can carry private paths. Report only a
    # fixed stage and numeric Win32 result. Existing PlanRejected reasons
    # are fixed by the exact candidate implementation and stay intact.
    try:
        yield
    except PlanRejected:
        raise
    except Exception as exc:
        code=getattr(exc,"winerror",None)
        if type(code) is int and 0<=code<=0xffffffff:
            raise PlanRejected(f"native raw closeout {stage[0]} rejected (Win32 {code})") from None
        if isinstance(exc,(OSError,ValueError,TypeError)):
            raise PlanRejected(f"native raw closeout {stage[0]} rejected") from None
        raise


def _private_acl(handle, sid):
    import win32security as sec
    _handle_acl(handle, sid)
    sd = sec.GetSecurityInfo(handle, sec.SE_FILE_OBJECT,
                            sec.OWNER_SECURITY_INFORMATION | sec.DACL_SECURITY_INFORMATION)
    if (sec.ConvertSidToStringSid(sd.GetSecurityDescriptorOwner()) != sid
            or not sd.GetSecurityDescriptorControl()[0] & sec.SE_DACL_PROTECTED):
        raise PlanRejected("raw phase object must have protected owner ACL")


def _security(sid):
    import pywintypes
    import win32security as sec
    attrs = pywintypes.SECURITY_ATTRIBUTES()
    attrs.bInheritHandle = False
    attrs.SECURITY_DESCRIPTOR = sec.ConvertStringSecurityDescriptorToSecurityDescriptor(
        f"O:{sid}D:P(A;;FA;;;{sid})(A;;FA;;;SY)(A;;FA;;;BA)", sec.SDDL_REVISION_1)
    return attrs


class WindowsRawPhaseCandidateStore:
    """Private current-SID evidence on fixed NTFS, append-only and never adopted blindly."""

    def __init__(self, state, *, expected_sid, owner_tag, active):
        if (sys.platform != "win32" or not callable(active) or active() is not True
                or type(expected_sid) is not str or current_sid() != expected_sid
                or type(owner_tag) is not str):
            raise PlanRejected("native raw phase scope unavailable")
        self.root, self.identity = _canonical_root(Path(state))
        self.collection, self.collection_identity = _canonical_root(self.root / "data")
        self.folder = self.root / _FENCE
        self.closeout = self.root / _CLOSEOUT
        self.sid, self.owner_tag, self.active = expected_sid, owner_tag, active
        self.folder_identity = None

    def _check(self, intent=None):
        if (self.active() is not True or current_sid() != self.sid
                or _canonical_root(self.root) != (self.root, self.identity)
                or _canonical_root(self.collection) != (self.collection, self.collection_identity)):
            raise PlanRejected("native raw phase owner changed")
        if intent is not None:
            if (type(intent) is not RawIntent or intent.owner_tag != self.owner_tag
                    or intent.root_id != self.collection_identity):
                raise PlanRejected("native raw phase intent changed")
            encode_raw_phase(intent, "prepared")

    @contextmanager
    def _owner_root(self, *, include_handle=False):
        import win32api, win32con, win32file
        self._check()
        if win32file.GetDriveType(self.root.anchor) != win32con.DRIVE_FIXED:
            raise PlanRejected("native raw phase requires fixed NTFS")
        volume = win32api.GetVolumeInformation(self.root.anchor)
        if len(volume) != 5 or volume[4] != "NTFS":
            raise PlanRejected("native raw phase requires fixed NTFS")
        serial = volume[1] & 0xffffffff
        with ExitStack() as stack:
            records = []
            for path in (*reversed(self.root.parents), self.root):
                before = _stamp(path, directory=True)
                if before is None:
                    raise PlanRejected("native raw phase root disappeared")
                handle, identity = stack.enter_context(_pin(
                    path, directory=True, volume=serial,
                    owner=self.sid if path == self.root else None))
                if identity[1] != before[1] or _stamp(path, directory=True) != before:
                    raise PlanRejected("native raw phase root changed")
                records.append((path, handle, identity, before[:2]))

            def still():
                self._check()
                if any(_handle_id(handle, directory=True, volume=serial) != identity
                       or _stamp(path, directory=True)[:2] != stamp
                       for path, handle, identity, stamp in records):
                    raise PlanRejected("native raw phase root changed")
            still()
            if include_handle:
                yield serial,still,records[-1][1]
            else:
                yield serial,still

    @contextmanager
    def _phase_dir(self, volume, still):
        still()
        before = _stamp(self.folder, directory=True)
        if before is None:
            raise PlanRejected("native raw phase fence absent")
        with _pin(self.folder, directory=True, volume=volume, owner=self.sid) as (handle, identity):
            _private_acl(handle, self.sid)
            if identity[1] != before[1] or (self.folder_identity is not None and self.folder_identity != identity):
                raise PlanRejected("native raw phase fence changed")
            self.folder_identity = identity

            def verify():
                still()
                _private_acl(handle, self.sid)
                if (_handle_id(handle, directory=True, volume=volume) != identity
                        or _stamp(self.folder, directory=True)[:2] != before[:2]):
                    raise PlanRejected("native raw phase fence changed")
            verify()
            yield verify

    def _read(self, volume, verify, *, terminal_for=None, folder=None, fingerprint=False, receipt=None):
        import win32file
        folder=self.folder if folder is None else folder
        verify()
        names = tuple(sorted(p.name for p in folder.iterdir()))
        if not 1 <= len(names) <= 4 or names != tuple(f"{i:02d}.json" for i in range(len(names))):
            raise PlanRejected("native raw phase files changed")
        payloads, records, identities = [], [], set()
        with ExitStack() as pinned:
            for name in names:
                path = folder / name
                before = _stamp(path)
                if before is None or not 0 < before[2] <= _LIMIT:
                    raise PlanRejected("native raw phase size invalid")
                handle, identity = pinned.enter_context(_pin(
                    path, directory=False, volume=volume, owner=self.sid, share_write=False))
                _private_acl(handle, self.sid)
                if identity in identities or identity[1] != before[1]:
                    raise PlanRejected("native raw phase object changed")
                identities.add(identity)
                status, data = win32file.ReadFile(handle, before[2])
                if status or type(data) is not bytes or len(data) != before[2] or _stamp(path) != before:
                    raise PlanRejected("native raw phase read incomplete")
                records.append((path,handle,identity,before))
                payloads.append(data)
            verify()
            if (tuple(sorted(p.name for p in folder.iterdir())) != names
                    or any(_stamp(path)!=before or _handle_id(handle,directory=False,volume=volume)!=identity
                           for path,handle,identity,before in records)):
                raise PlanRejected("native raw phase membership changed")
            result = _checked_chain(payloads)
            self._check(result[0])
            if terminal_for is not None:
                result=(_checked_terminal_outcome(payloads,terminal_for) if receipt is None else
                        _checked_archived_receipt(payloads,receipt,terminal_for)),len(names)
                if fingerprint:
                    return result,tuple((identity,data) for (_,_,identity,_),data in zip(records,payloads,strict=True))
                return result
            return result, len(names)

    def _append(self, intent, phase, index, volume, verify):
        self._write_new(self.folder / f"{index:02d}.json", encode_raw_phase(intent, phase), volume, verify)

    def _write_new(self, path, payload, volume, verify):
        import win32con, win32file
        verify()
        handle = win32file.CreateFile(
            str(path), win32con.GENERIC_READ | win32con.GENERIC_WRITE | win32con.READ_CONTROL,
            0, _security(self.sid), win32con.CREATE_NEW,
            win32con.FILE_ATTRIBUTE_NORMAL | win32con.FILE_FLAG_WRITE_THROUGH |
            win32file.FILE_FLAG_OPEN_REPARSE_POINT, None)
        try:
            _private_acl(handle, self.sid)
            native = _handle_id(handle, directory=False, volume=volume)
            status, written = win32file.WriteFile(handle, payload)
            if status or written != len(payload):
                raise PlanRejected("native raw phase write incomplete")
            win32file.FlushFileBuffers(handle)
            win32file.SetFilePointer(handle, 0, win32con.FILE_BEGIN)
            status, readback = win32file.ReadFile(handle, len(payload))
            if status or readback != payload or _handle_id(handle, directory=False, volume=volume) != native:
                raise PlanRejected("native raw phase readback changed")
        finally:
            handle.Close()
        verify()

    def begin(self, intent):
        from .storage_locations import _mkdir_storage_stage
        self._check(intent)
        with self._owner_root() as (volume, still):
            # Exclusive creation only. Even an empty or malformed fence stops
            # future startup; there is no cleanup on failure.
            require_raw_candidate_startup_clear(self.root)
            _mkdir_storage_stage(self.folder, desktop_private=True)
            with self._phase_dir(volume, still) as verify:
                self._append(intent, "prepared", 0, volume, verify)
                if self._read(volume, verify) != ((intent, "prepared"), 1):
                    raise PlanRejected("native raw phase not durable")

    def read(self):
        with self._owner_root() as (volume, still), self._phase_dir(volume, still) as verify:
            return self._read(volume, verify)[0]

    def advance(self, intent, phase):
        self._check(intent)
        with self._owner_root() as (volume, still), self._phase_dir(volume, still) as verify:
            (known, prior), index = self._read(volume, verify)
            if known != intent or phase not in _CHAIN.get(prior, ()) or index >= 4:
                raise PlanRejected("native raw phase transition rejected")
            self._append(intent, phase, index, volume, verify)
            if self._read(volume, verify) != ((intent, phase), index + 1):
                raise PlanRejected("native raw phase transition unverified")

    def terminal_outcome(self, intent):
        self._check(intent)
        with self._owner_root() as (volume, still), self._phase_dir(volume, still) as verify:
            return self._read(volume, verify, terminal_for=intent)[0]

    def prepare_closeout(self, intent):
        """Create an independent protected fence before any terminal rename.

        This candidate is never called by the production reset or retention
        routes. Both fences remain; neither object can be replaced or cleared
        here. A separate, qualified terminal archive operation must verify
        the saved point, actual restored modes and data before release.
        """
        from .storage_locations import _mkdir_storage_stage
        self._check(intent)
        with self._owner_root() as (volume, still), self._phase_dir(volume, still) as verify:
            outcome, _ = self._read(volume, verify, terminal_for=intent)
            payload = encode_raw_phase(intent, outcome)
            archive=self.root/(".awqm-raw-retirement-receipt-"+intent.operation)
            if _stamp(archive, directory=True) is not None or archive.is_symlink():
                raise PlanRejected("raw terminal receipt already exists")
            if _stamp(self.closeout, directory=True) is not None:
                raise PlanRejected("native raw closeout already exists")
            _mkdir_storage_stage(self.closeout, desktop_private=True)
            before=_stamp(self.closeout,directory=True)
            with _pin(self.closeout,directory=True,volume=volume,owner=self.sid) as (handle,identity):
                _private_acl(handle,self.sid)
                if before is None or identity[1]!=before[1]:
                    raise PlanRejected("native raw closeout changed")
                def guard():
                    verify()
                    _private_acl(handle,self.sid)
                    if (_handle_id(handle,directory=True,volume=volume)!=identity
                            or _stamp(self.closeout,directory=True)[:2]!=before[:2]):
                        raise PlanRejected("native raw closeout changed")
                path=self.closeout/"00.json"
                self._write_new(path,payload,volume,guard)
                if tuple(p.name for p in self.closeout.iterdir())!=("00.json",):
                    raise PlanRejected("native raw closeout membership changed")
                if self._read(volume,verify,terminal_for=intent)[0]!=outcome:
                    raise PlanRejected("native raw terminal outcome changed")
                guard()
                return outcome

    def archive_terminal(self,intent):
        """Move the terminal journal to its exact private receipt leaf.

        This candidate deliberately keeps the independent closeout fence,
        including on successful archive. Neither this procedure nor failure
        recovery grants collection startup, deletion or a new raw writer.
        """
        import win32con as c
        import win32file as f
        from ntsecuritycon import DELETE, FILE_LIST_DIRECTORY, FILE_READ_ATTRIBUTES
        from .desktop_backup_delete import _nt_relative_rename_status
        self._check(intent)
        with self._owner_root(include_handle=True) as (volume,still,parent),ExitStack() as held:
            leaf,request=_raw_archive_packet(int(parent),intent)
            archive=self.root/leaf
            if _stamp(archive,directory=True) is not None:
                raise PlanRejected("native raw archive already exists")
            guard_stamp=_stamp(self.closeout,directory=True)
            if guard_stamp is None:
                raise PlanRejected("native raw closeout fence absent")
            guard,guard_id=held.enter_context(_pin(self.closeout,directory=True,volume=volume,owner=self.sid,
                                                   share_write=False))
            _private_acl(guard,self.sid)
            if guard_id[1]!=guard_stamp[1] or tuple(p.name for p in self.closeout.iterdir())!=("00.json",):
                raise PlanRejected("native raw closeout changed")
            receipt=self.closeout/"00.json"
            stamp=_stamp(receipt)
            if stamp is None or not 0<stamp[2]<=_LIMIT:
                raise PlanRejected("native raw closeout receipt absent")
            receipt_handle,rid=held.enter_context(_pin(receipt,directory=False,volume=volume,owner=self.sid,
                                                      share_write=False))
            _private_acl(receipt_handle,self.sid)
            status,payload=f.ReadFile(receipt_handle,stamp[2])
            if status or len(payload)!=stamp[2] or rid[1]!=stamp[1] or _stamp(receipt)!=stamp:
                raise PlanRejected("native raw closeout receipt changed")
            known,outcome=decode_raw_phase(payload)
            if known!=intent or outcome not in ("committed","rolled_back"):
                raise PlanRejected("native raw closeout receipt invalid")
            def guard_check():
                still()
                _private_acl(guard,self.sid)
                _private_acl(receipt_handle,self.sid)
                if (_handle_id(guard,directory=True,volume=volume)!=guard_id
                        or _stamp(self.closeout,directory=True)!=guard_stamp
                        or tuple(p.name for p in self.closeout.iterdir())!=("00.json",)
                        or _handle_id(receipt_handle,directory=False,volume=volume)!=rid
                        or _stamp(receipt)!=stamp):
                    raise PlanRejected("native raw closeout changed")
            guard_check()
            before=_stamp(self.folder,directory=True)
            if before is None:
                raise PlanRejected("native raw phase fence absent")
            source=f.CreateFile(str(self.folder),DELETE|c.READ_CONTROL|FILE_LIST_DIRECTORY|FILE_READ_ATTRIBUTES,
                                c.FILE_SHARE_READ,None,c.OPEN_EXISTING,
                                f.FILE_FLAG_OPEN_REPARSE_POINT|c.FILE_FLAG_BACKUP_SEMANTICS,None)
            try:
                _private_acl(source,self.sid)
                source_id=_handle_id(source,directory=True,volume=volume)
                if source_id[1]!=before[1] or (self.folder_identity is not None and source_id!=self.folder_identity):
                    raise PlanRejected("native raw phase fence changed")
                def phase_check(path):
                    guard_check()
                    _private_acl(source,self.sid)
                    if (_handle_id(source,directory=True,volume=volume)!=source_id
                            or _stamp(path,directory=True)!=before):
                        raise PlanRejected("native raw phase object changed")
                result,fingerprint=self._read(volume,lambda:phase_check(self.folder),terminal_for=intent,
                                              fingerprint=True)
                if result[0]!=outcome:
                    raise PlanRejected("native raw archive outcome changed")
                phase_check(self.folder)
                if _stamp(archive,directory=True) is not None:
                    raise PlanRejected("native raw archive already exists")
                status=_nt_relative_rename_status(source,request)
                if status!=0:
                    raise PlanRejected("native raw archive rename unconfirmed")
                if _stamp(self.folder,directory=True) is not None:
                    raise PlanRejected("native raw phase source still present")
                phase_check(archive)
                if self._read(volume,lambda:phase_check(archive),terminal_for=intent,
                              folder=archive,fingerprint=True)!=(result,fingerprint):
                    raise PlanRejected("native raw archive evidence changed")
                guard_check()
                return outcome
            finally:
                source.Close()

    def verify_archived_terminal(self, intent, backup):
        """Re-attest archived terminal evidence against actual live DBs and saved point.

        Native read-only candidate, also usable after a process restart. It
        deliberately keeps the independent closeout startup fence. All selected
        database and saved-point members are pinned against writes/deletes.
        A separate exact native coordinator and closeout release are required.
        """
        return self._attest_archived_terminal(intent,backup,retire_guard=False)

    def closeout_terminal_candidate(self,intent,backup):
        """Candidate-only atomic closeout commit, retaining all evidence.

        No SQL mutation or production coordinator calls this method. A
        verified native caller must hold the approved stopped owner lease.
        """
        return self._attest_archived_terminal(intent,backup,retire_guard=True)

    def _attest_archived_terminal(self,intent,backup,*,retire_guard):
        import win32con as c
        import win32file as f
        from ntsecuritycon import DELETE,FILE_LIST_DIRECTORY,FILE_READ_ATTRIBUTES
        from .desktop_backup_delete import _nt_relative_rename_status
        from .manual_history_raw_candidate import _member_paths, _verify_restored_terminal
        from .windows_manual_history_proof import _pin_existing_proof, pin_reviewed_windows_raw_backup
        self._check(intent)
        active=lambda: self.active() is True and current_sid()==self.sid
        archive=self.root/(".awqm-raw-retirement-receipt-"+intent.operation)
        stage=["selected_members"]
        with pin_reviewed_windows_raw_backup(self.root,backup,intent,self.sid,allowed=active) as saved, _bounded_closeout_stage(stage):
            members=_member_paths(self.collection,intent)
            stage[0]="owner_root"
            with self._owner_root(include_handle=True) as (volume,still,parent),ExitStack() as held:
                stage[0]="archived_paths"
                if self.folder.exists() or self.folder.is_symlink():
                    raise PlanRejected("native raw phase archive incomplete")
                guard_stamp=_stamp(self.closeout,directory=True)
                archive_stamp=_stamp(archive,directory=True)
                if guard_stamp is None or archive_stamp is None:
                    raise PlanRejected("native raw archived evidence absent")
                guard_path=self.closeout
                closed_leaf,closed_packet=_raw_closed_guard_packet(int(parent),intent)
                closed=self.root/closed_leaf
                if _stamp(closed,directory=True) is not None:
                    raise PlanRejected("native raw closeout already archived")
                stage[0]="guard_handle"
                if retire_guard:
                    guard=f.CreateFile(str(guard_path),DELETE|c.READ_CONTROL|FILE_LIST_DIRECTORY|FILE_READ_ATTRIBUTES,
                                c.FILE_SHARE_READ,None,c.OPEN_EXISTING,
                                f.FILE_FLAG_OPEN_REPARSE_POINT|c.FILE_FLAG_BACKUP_SEMANTICS,None)
                    held.callback(guard.Close)
                    guard_id=_handle_id(guard,directory=True,volume=volume)
                else:
                    guard,guard_id=held.enter_context(_pin(guard_path,directory=True,volume=volume,
                            owner=self.sid,share_write=False))
                stage[0]="archive_handle"
                arc,arc_id=held.enter_context(_pin(archive,directory=True,volume=volume,
                        owner=self.sid,share_write=False))
                _private_acl(guard,self.sid);_private_acl(arc,self.sid)
                if (guard_id[1]!=guard_stamp[1] or arc_id[1]!=archive_stamp[1]
                        or guard_id==arc_id or
                        (self.folder_identity is not None and arc_id!=self.folder_identity)):
                    raise PlanRejected("native raw archived evidence changed")
                stage[0]="receipt_handle"
                receipt=self.closeout/"00.json"
                stamp=_stamp(receipt)
                if stamp is None or not 0<stamp[2]<=_LIMIT:
                    raise PlanRejected("native raw closeout receipt absent")
                rh,rid=held.enter_context(_pin(receipt,directory=False,volume=volume,owner=self.sid,
                                               share_write=False))
                _private_acl(rh,self.sid)
                code,payload=f.ReadFile(rh,stamp[2])
                if code or len(payload)!=stamp[2] or rid[1]!=stamp[1]:
                    raise PlanRejected("native raw closeout receipt unreadable")
                def verify():
                    still()
                    for h in (guard,arc,rh):
                        _private_acl(h,self.sid)
                    if (saved() is not True or self.folder.exists() or self.folder.is_symlink()
                            or _handle_id(guard,directory=True,volume=volume)!=guard_id
                            or _handle_id(arc,directory=True,volume=volume)!=arc_id
                            or _handle_id(rh,directory=False,volume=volume)!=rid
                            or _stamp(self.closeout,directory=True)!=guard_stamp
                            or _stamp(archive,directory=True)!=archive_stamp
                            or _stamp(receipt)!=stamp
                            or tuple(p.name for p in self.closeout.iterdir())!=("00.json",)):
                        raise PlanRejected("native raw archived evidence changed")
                stage[0]="receipt_verification"
                verify()
                names=tuple(sorted(p.name for p in archive.iterdir()))
                if names not in (("00.json","01.json","02.json"),("00.json","01.json","02.json","03.json")):
                    raise PlanRejected("native raw archived phase membership changed")
                # Retain read-only native pins on every phase and live DB
                # across the complete before/after data re-attestation.
                # Permit insertion only into the exact outer state root
                # for the fixed native rename; all data/receipt pins stay
                # independently read-only throughout qualification.
                stage[0]="live_archive_pins"
                pinned=held.enter_context(_pin_existing_proof((self.root,self.collection,archive),
                        (*members,*(archive/n for n in names)),allowed=saved,sid=self.sid,
                        phase_parent=self.root if retire_guard else None))
                def allowed():
                    if not pinned():
                        return False
                    try:
                        verify()
                        return True
                    except (PlanRejected,OSError,ValueError):
                        return False
                stage[0]="actual_terminal"
                result=self._read(volume,verify,terminal_for=intent,folder=archive,
                                  fingerprint=True,receipt=payload)
                outcome=result[0][0]
                _verify_restored_terminal(self.collection,backup,intent,outcome,allowed)
                if (not allowed() or self._read(volume,verify,terminal_for=intent,folder=archive,
                                               fingerprint=True,receipt=payload)!=result):
                    raise PlanRejected("native raw archived terminal changed")
                if retire_guard:
                    # Final atomic commit: only the verified native
                    # closeout directory may move, to the exact absent fixed
                    # leaf, while all actual data and receipts are held.
                    if (not allowed() or _stamp(closed,directory=True) is not None):
                        raise PlanRejected("native raw closeout consent changed")
                    stage[0]="guard_rename"
                    status=_nt_relative_rename_status(guard,closed_packet)
                    if status!=0:
                        raise PlanRejected(f"native raw closeout rename unconfirmed (NTSTATUS 0x{status:08x})")
                    stage[0]="guard_readback"
                    if (_stamp(self.closeout,directory=True) is not None
                            or _stamp(closed,directory=True)!=guard_stamp
                            or _handle_id(guard,directory=True,volume=volume)!=guard_id
                            or _stamp(closed/"00.json")!=stamp
                            or tuple(p.name for p in closed.iterdir())!=("00.json",)
                            or _handle_id(rh,directory=False,volume=volume)!=rid):
                        raise PlanRejected("native raw completed closeout evidence changed")
                    _private_acl(guard,self.sid)
                    _private_acl(rh,self.sid)
                return outcome

    def finish(self, intent):
        # A separately-qualified protected terminal rename and re-attestation
        # is needed before releasing startup. Never clear it in this slice.
        raise PlanRejected("native raw terminal release is not qualified")
