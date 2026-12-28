"""Exercise the shipped desktop installer on a disposable hosted Windows VM."""
from contextlib import closing, contextmanager
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys

from tools.installed_app_validation import validate


def require_hosted():
    if (sys.platform != "win32" or os.environ.get("GITHUB_ACTIONS") != "true"
            or os.environ.get("RUNNER_ENVIRONMENT") != "github-hosted"
            or os.environ.get("GITHUB_JOB") != "service-lifecycle"):
        raise RuntimeError("Only the disposable GitHub-hosted transition job is allowed")


def run(*args, expected=0):
    proc = subprocess.run(args, capture_output=True, timeout=120)
    if proc.returncode != expected:
        raise RuntimeError(f"Expected {expected}, got {proc.returncode} from {Path(args[0]).name}")
    return proc.stdout


def snapshot(root):
    return {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in root.rglob("*") if p.is_file()}


@contextmanager
def retired_policy():
    import winreg
    path = r"SOFTWARE\Policies\AWQM"
    key = winreg.CreateKeyEx(winreg.HKEY_LOCAL_MACHINE, path, 0, winreg.KEY_READ | winreg.KEY_WRITE)
    try:
        with key:
            address = "https://unused.invalid/"
            winreg.SetValueEx(key, "DashboardUrl", 0, winreg.REG_SZ, address)
            yield
            if winreg.QueryValueEx(key, "DashboardUrl") != (address, winreg.REG_SZ):
                raise RuntimeError("The desktop app changed the legacy dashboard policy")
    finally:
        winreg.DeleteKey(winreg.HKEY_LOCAL_MACHINE, path)


def verify(installer):
    require_hosted()
    import winreg
    local = Path(os.environ["LOCALAPPDATA"])
    app = local / "Programs" / "AWQM" / "AWQM.exe"
    machine = Path(os.environ["ProgramFiles"]) / "AWQM"
    legacy = Path(os.environ["ProgramData"]) / "AWQM"
    sc = Path(os.environ["SystemRoot"]) / "System32" / "sc.exe"
    silent = ("/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART")
    if any(path.exists() for path in (machine, legacy, app.parent, local / "AWQM")):
        raise RuntimeError("Existing AWQM installation on the disposable runner")
    for key in (r"SOFTWARE\Policies\AWQM", r"SYSTEM\CurrentControlSet\Services\AWQM"):
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, key):
                raise RuntimeError("Existing AWQM policy or registration")
        except FileNotFoundError:
            pass
    run(sc, "query", "AWQM", expected=1060)
    run(installer, *silent, "/ALLUSERS", expected=1)
    if machine.exists() or app.exists():
        raise RuntimeError("The installer accepted machine setup")

    # Deliberately higher version number, with an inert, non-executable stub.
    # A surviving all-users folder must never win over the personal install.
    (machine / "_internal").mkdir(parents=True)
    (machine / "AWQM.exe").write_bytes(b"legacy fixture")
    (machine / "VERSION.txt").write_text("99.0.0", encoding="ascii")
    (legacy / "data").mkdir(parents=True)
    history = legacy / "data" / "radio_20261101.db"
    with closing(sqlite3.connect(history)) as db, db:
        db.execute("CREATE TABLE radio_raw(radio_id TEXT, observed_at INTEGER, payload TEXT)")
        db.execute("INSERT INTO radio_raw VALUES ('machine-only', 1793491200, '{}')")
    before = snapshot(machine), snapshot(legacy)

    # The fixture is disabled and never started. Never change a pre-existing
    # registration. Only delete the disposable one after successful creation.
    run(sc, "create", "AWQM", "binPath=", f'"{machine / "AWQM.exe"}"', "start=", "disabled")
    try:
        status = run(sc, "query", "AWQM")
        config = run(sc, "qc", "AWQM")
        run(installer, *silent, "/CURRENTUSER", expected=1)
        if app.exists() or status != run(sc, "query", "AWQM") or config != run(sc, "qc", "AWQM"):
            raise RuntimeError("Installation proceeded or changed the stopped registration")
    finally:
        run(sc, "delete", "AWQM")
    run(sc, "query", "AWQM", expected=1060)

    # Once deregistered, existing Program Files and machine history are inert.
    run(installer, *silent, "/CURRENTUSER")
    if not app.is_file() or run(app, "--version").decode().strip() != Path("VERSION.txt").read_text().strip():
        raise RuntimeError("Personal installation did not select the candidate")
    for option in ("--service", "--manager", "--stage-package", "--internal-service-uninstall-review",
                   "--preflight"):
        run(app, option, expected=2)
    if any((app.parent / name).exists() for name in
           ("AWQM_Service.exe", "AWQM_Manager.exe", "docs/WINDOWS_SERVICE.md")):
        raise RuntimeError("A retired service artifact was installed")
    # A policy alone must not redirect the dashboard. validate() opens the
    # installed program, observes the actual loopback URL and checks its state.
    with retired_policy():
        validate(app, app)
    if (snapshot(machine), snapshot(legacy)) != before:
        raise RuntimeError("Machine installation or service data changed")
    if any((local / "AWQM").rglob(history.name)):
        raise RuntimeError("Legacy history was migrated into the personal profile")
    run(sc, "query", "AWQM", expected=1060)
    return {
        "installer_sha256": hashlib.sha256(installer.read_bytes()).hexdigest(),
        "commit": os.environ["GITHUB_SHA"],
        "registered_service_blocked": True,
        "machine_install_unchanged": True,
        "legacy_data_unchanged": True,
        "policy_unchanged_local_dashboard": True,
        "retired_commands_rejected": True,
        "service_absent": True,
    }


if __name__ == "__main__":
    receipt = verify(Path(sys.argv[1]).resolve(strict=True))
    Path(sys.argv[2]).write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
