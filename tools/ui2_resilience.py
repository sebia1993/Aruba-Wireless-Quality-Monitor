"""Windows acceptance of the user diagnostic store with a disposable synthetic device only.

Run python -m tools.ui2_resilience. The native collection guard uses a per-run test
name so this can run alongside the user's real collector without touching its SCM.
"""
import argparse
from contextlib import closing, contextmanager
from dataclasses import replace
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from awqm.collection_owner import CollectionBusy, _windows_lease
from awqm.device_monitor import DeviceMonitor
from awqm.device_profiles import DeviceProfile, Profiles
from awqm.local_diagnostics import LocalDiagnostics, _LocalStore
from awqm.maintenance import restore_new, verified_backup, verify
from awqm.model import Radio
from awqm.storage import DAY, MONTH, Store, day_for
from tools.fixtures.fixture_session import FixtureSession


def require(value, message):
    if not value:
        raise RuntimeError(message)


def wait_for(condition, seconds=20):
    deadline = time.monotonic() + seconds
    while not condition():
        if time.monotonic() >= deadline:
            raise TimeoutError("synthetic acceptance step timed out")
        time.sleep(.02)


def query(path, statement):
    with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro",uri=True)) as db:
        return db.execute(statement).fetchall()


def test_monitor(directory, mutex, factory):
    profiles = Profiles(directory / "desktop")
    slot = DeviceProfile("WLC-1","192.0.2.1","fixture-reader")
    profiles.save(slot,"",remember=False)
    diag = LocalDiagnostics(profiles.root / "data",profiles=profiles.list)
    monitor = DeviceMonitor(factory,diagnostics=diag,owner_factory=lambda:_windows_lease(mutex))
    return slot, monitor, diag


@contextmanager
def deny_create(directory):
    """Deny FILE_ADD_FILE on this empty disposable NTFS directory, restore on exit."""
    import ntsecuritycon
    import win32api
    import win32con
    import win32security as sec

    target = str(directory)
    flags = sec.DACL_SECURITY_INFORMATION
    original = sec.GetNamedSecurityInfo(target,sec.SE_FILE_OBJECT,flags)
    with closing_handle(sec.OpenProcessToken(win32api.GetCurrentProcess(),win32con.TOKEN_QUERY)) as token:
        user = sec.GetTokenInformation(token,sec.TokenUser)[0]
    dacl = sec.ACL()
    dacl.AddAccessDeniedAce(sec.ACL_REVISION,ntsecuritycon.FILE_ADD_FILE,user)
    dacl.AddAccessAllowedAce(sec.ACL_REVISION,ntsecuritycon.FILE_ALL_ACCESS,user)
    sec.SetNamedSecurityInfo(target,sec.SE_FILE_OBJECT,flags|sec.PROTECTED_DACL_SECURITY_INFORMATION,None,None,dacl,None)
    try:
        yield
    finally:
        original_control = original.GetSecurityDescriptorControl()[0]
        inheritance = (sec.PROTECTED_DACL_SECURITY_INFORMATION if original_control & sec.SE_DACL_PROTECTED
                       else sec.UNPROTECTED_DACL_SECURITY_INFORMATION)
        sec.SetNamedSecurityInfo(target,sec.SE_FILE_OBJECT,flags|inheritance,None,None,original.GetSecurityDescriptorDacl(),None)


@contextmanager
def closing_handle(handle):
    try:
        yield handle
    finally:
        handle.Close()


def fail_ssh(*args, **kwargs):
    raise AssertionError("SSH attempted despite an unavailable writer")


def causes(error):
    while error:
        yield error
        error = error.__cause__


def permission_and_lock_case(directory,mutex):
    slot, monitor, diag = test_monitor(directory,mutex,fail_ssh)
    data = diag.root
    data.mkdir()
    try:
        with deny_create(data):
            try:
                monitor.start(slot,"fixture",once=True)
            except RuntimeError as error:
                require(any(isinstance(exc,(sqlite3.OperationalError,PermissionError)) for exc in causes(error)),
                        "native create denial missing")
            else:
                raise AssertionError("read-only profile accepted a writer")
            require(not (data/"core.db").exists() and monitor.ownership_state()=="idle","partial writer after ACL denial")
    finally:
        monitor.close()
    slot, monitor, diag = test_monitor(directory,mutex,lambda *args,**kwargs: FixtureSession(1))
    try:
        monitor.start(slot,"fixture",once=True)
        wait_for(lambda: monitor.ownership_state() == "idle")
        require(diag.view().page()["total"]==2,"restored permission did not permit collection")
    finally:
        monitor.close()

    before = query(data/"core.db","SELECT radio_id, observed_at FROM latest ORDER BY 1")
    slot, monitor, diag = test_monitor(directory,mutex,fail_ssh)
    try:
        with closing(sqlite3.connect(data/"core.db")) as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                monitor.start(slot,"fixture",once=True)
            except RuntimeError as error:
                code = next((getattr(e,"sqlite_errorname",None) for e in causes(error)
                             if isinstance(e,sqlite3.Error)),None)
                require(code == "SQLITE_BUSY","expected native SQLITE_BUSY")
            else:
                raise AssertionError("competing SQLite writer was accepted")
            require(monitor.ownership_state()=="idle" and not diag.status()["writer_active"],"busy writer did not drain")
            db.rollback()
        require(query(data/"core.db","SELECT radio_id, observed_at FROM latest ORDER BY 1")==before,
                "existing committed observations changed during denial")
        require(diag.view().page()["total"]==len(before),"read-only history unavailable")
    finally:
        monitor.close()
    return {"ntfs_create_denied_before_ssh":True,"reopened_after_acl_restore":True,
            "sqlite_busy_before_ssh":True,"preserved_committed_radios":len(before)}


def protection_case(directory,mutex):
    service_data = Path(os.environ["ProgramData"])/"AWQM"/"data"
    try:
        LocalDiagnostics(service_data,profiles=lambda:())
    except ValueError:
        pass
    else:
        raise AssertionError("user reader accepted the protected service root")

    directory.mkdir()
    data = directory/"desktop"/"data"
    profile = DeviceProfile("WLC-1","192.0.2.1","fixture")
    lowering = threading.Event()
    def space(path):
        return SimpleNamespace(total=100_000_000_000,free=1_000 if lowering.is_set() else 90_000_000_000)
    diag = LocalDiagnostics(data,profiles=lambda:[profile],usage=space)
    class Shell(FixtureSession):
        def __init__(self):
            super().__init__(1)
            self.attempts = 0
        def run(self,name,**kwargs):
            self.attempts += 1
            if name.startswith("show lc-cluster"):
                return "Invalid input"
            return super().run(name,**kwargs)
    shell = Shell()
    def session(*args, **kwargs):
        shell.open()
        return shell
    monitor = DeviceMonitor(session,interval=.25,diagnostics=diag,owner_factory=lambda:_windows_lease(mutex))
    try:
        monitor.start(profile,"fixture")
        wait_for(lambda:monitor.state(profile.id).get("observed_at") is not None)
        calls = shell.attempts
        lowering.set()
        wait_for(lambda:monitor.ownership_state()=="idle")
        require(diag.status()["disk_level"]=="critical" and diag.status()["storage_error"]=="disk_protection",
                "space protection state missing")
        require(shell.attempts==calls and shell.closed,"new SSH command dispatched despite critical space")
        require(monitor.state(profile.id)["stale"] and "저장" in monitor.state(profile.id)["status"],
                "storage failure lost previous observation status")
        require(diag.view().page()["total"]==2,"space protection removed retained history")
        lowering.clear()
        monitor.start(profile,"fixture",once=True)
        wait_for(lambda:monitor.ownership_state()=="idle")
        require(diag.status()["storage_error"] is None and diag.view().page()["total"]==2,
                "explicit recovery failed")
    finally:
        monitor.close()
    return {"service_root_rejected":True, "simulated_critical_space_stopped_further_cli":True,
            "explicit_restart_after_space_recovery":True}


def interrupt_child(directory,mutex):
    if not (directory/"fixture-owner").is_file():
        raise ValueError("missing fixture owner marker")
    slot, monitor, diag = test_monitor(directory,mutex,lambda *args,**kwargs:FixtureSession(1))
    original = _LocalStore._db

    @contextmanager
    def pause_at_raw_write(store,path,**kwargs):
        if DAY.fullmatch(path.name):
            pending = query(store.root/"core.db","SELECT COUNT(*) FROM pending")[0][0]
            if pending:
                (directory/"pending-count").write_text(str(pending),encoding="ascii")
                threading.Event().wait(60)
                raise TimeoutError("parent did not terminate fixture child")
        with original(store,path,**kwargs) as db:
            yield db

    with patch.object(_LocalStore,"_db",pause_at_raw_write):
        monitor.start(slot,"fixture",once=True)
        wait_for(lambda:monitor.ownership_state()=="idle",70)
        monitor.close()
    return 2


def interrupted_case(directory,mutex):
    directory.mkdir()
    (directory/"fixture-owner").touch(exist_ok=False)
    child = subprocess.Popen([sys.executable,"-m","tools.ui2_resilience","--owner",
                              str(directory),mutex],creationflags=subprocess.CREATE_NO_WINDOW)
    try:
        ready = directory/"pending-count"
        wait_for(lambda: (ready.is_file() and ready.stat().st_size>0) or child.poll() is not None)
        require(child.poll() is None and ready.exists(),"fixture child did not stage a cycle")
        count = int(ready.read_text(encoding="ascii"))
        require(count==2,"two staged synthetic Radio samples required")
        slot, other, other_diag = test_monitor(directory/"contender",mutex,fail_ssh)
        try:
            try:
                other.start(slot,"fixture",once=True)
            except CollectionBusy as error:
                require(error.reason=="owner_active","unexpected kernel guard result")
            else:
                raise AssertionError("second process acquired an active owner's guard")
            require(not other_diag.root.exists(),"contender opened a writable store")
        finally:
            other.close()
        data = directory/"desktop"/"data"
        expected = query(data/"core.db","SELECT radio_id,observed_at FROM pending ORDER BY 1")
    finally:
        if child.poll() is None:
            child.kill()
        child.wait(10)
    require(query(data/"core.db","SELECT radio_id,observed_at FROM pending ORDER BY 1")==expected,
            "force termination lost committed staging")
    # Check replay before the first new SSH login, preventing fresh samples from disguising lost history.
    acquired = []
    def fresh_session(*args,**kwargs):
        require(query(data/"core.db","SELECT COUNT(*) FROM pending")==[(0,)],"unreplayed durable stage")
        require(query(data/"core.db","SELECT radio_id,observed_at FROM latest ORDER BY 1")==expected,
                "recovered latest differs from the exact committed stage")
        acquired.append(True)
        return FixtureSession(1)
    slot, monitor, diag = test_monitor(directory,mutex,fresh_session)
    try:
        monitor.start(slot,"fixture",once=True)
        wait_for(lambda:monitor.ownership_state()=="idle")
        require(acquired==[True],"lost or duplicate new SSH owner")
    finally:
        monitor.close()
    day = day_for(expected[0][1])
    with closing(sqlite3.connect((data/f"radio_{day}.db").resolve().as_uri()+"?mode=ro",uri=True)) as db:
        for key in expected:
            require(db.execute("SELECT COUNT(*) FROM radio_raw WHERE radio_id=? AND observed_at=?",key).fetchone()==(1,),
                    "missing or duplicated replayed data")
    return data,{"native_contender_rejected":True,"process_terminated_during_staged_cycle":True,
                 "kernel_lease_reacquired":True,"replayed_before_ssh":count,"duplicate_replayed_samples":0}


def archive_case(directory,data,mutex):
    with _windows_lease(mutex):
        store = Store(data)
        radios = [Radio(**json.loads(row[0])) for row in query(data/"core.db","SELECT payload FROM latest")]
        previous_time = int(time.time())-2*86400
        store.save_batch([replace(r,observed_at=previous_time) for r in radios])
        store.aggregate_day(day_for(previous_time),int(time.time()))
        archive = verified_backup(store,directory/"backup",include_raw=True,include_aggregates=True)
        manifest = verify(archive)
        expected = {p.name for p in data.glob("*.db") if p.name=="core.db" or DAY.fullmatch(p.name) or MONTH.fullmatch(p.name)}
        require(set(manifest["files"])==expected and len(expected)==5,"raw/core/monthly archive family incomplete")
        target = restore_new(archive,directory/"restored"/"data")
        readonly = LocalDiagnostics(target,profiles=lambda:())
        require(not readonly.status()["writer_active"] and readonly.view().page()["total"]==len(radios),"restored current ledger missing")
        for name in expected:
            if DAY.fullmatch(name):
                statement = "SELECT radio_id,observed_at,payload FROM radio_raw ORDER BY 1,2"
            elif MONTH.fullmatch(name):
                statement = "SELECT * FROM radio_aggregate ORDER BY 1,2"
            else:
                statement = "SELECT radio_id, observed_at, payload FROM latest ORDER BY 1"
            require(query(data/name,statement)==query(target/name,statement),"restored partition contents differ")
        try:
            restore_new(archive,target)
        except ValueError:
            pass
        else:
            raise AssertionError("existing data directory was overwritten")
    return {"verified_files":len(expected),"core_files":1,"raw_daily_files":2,"monthly_aggregate_files":2,
            "restored_queries_equal":True,"existing_restore_target_rejected":True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--owner",nargs=2,help=argparse.SUPPRESS)
    args = parser.parse_args()
    if sys.platform != "win32":
        parser.error("Windows NTFS and native kernel objects are required")
    if args.owner:
        return interrupt_child(Path(args.owner[0]),args.owner[1])
    with tempfile.TemporaryDirectory(prefix="AWQM-ui2-resilience-") as temp:
        directory = Path(temp)
        mutex = "Global\\AWQM.UI2.Resilience."+uuid4().hex
        result = permission_and_lock_case(directory/"access",mutex)
        result.update(protection_case(directory/"protection",mutex))
        data, recovery = interrupted_case(directory/"crash",mutex)
        result.update(recovery)
        result.update(archive_case(directory,data,mutex))
        print(json.dumps(result,sort_keys=True))
    return 0


if __name__=="__main__":
    raise SystemExit(main())
