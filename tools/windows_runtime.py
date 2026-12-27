"""Prepare a private Windows build interpreter and verify the frozen runtime."""

import argparse
import hashlib
import io
import json
from pathlib import Path
import shutil
import struct
import subprocess
import sys
from urllib.request import urlopen
from zipfile import ZipFile


SQLITE_URL = "https://www.sqlite.org/2026/sqlite-dll-win-x64-3540100.zip"
SQLITE_ARCHIVE_DIGEST = "c2d09c8babb9399277055c057c97a53f1ffd7c5f11d0c1f2118ffdfa39f2daa4"
SQLITE_DLL_SHA256 = "4b59d3cded9dc1608544160f3b4b10ac974c6ac0d6ffc23064e5f4c8dbd05aea"
EXPECTED = {
    "python": "3.14.10",
    "sqlite": "3.54.1",
    "openssl": "OpenSSL 3.5.9 29 Sep 2026",
    "cryptography_openssl": "OpenSSL 4.0.3 29 Sep 2026",
}

# Only these operator resources belong in the desktop payload.
WEB_ASSETS = {
    "devices.html", "devices.css", "devices.js", "observation-filters.js", "style.css", "cli-structure.js", "capture-editor.js", "local-capture.js", "offline-analysis.js",
    "diagnostic.html", "diagnostic.css", "ap-investigation.css", "diagnostic-dom.js", "diagnostic-charts.js", "diagnostic-panels.js", "diagnostic.js", "portable-backup.js",
    "hang-panel.js", "v15-panels.js", "ap-availability.js", "login-detail.js", "unified.css", "unified.js",
    "tab-good.svg", "tab-warn.svg", "tab-bad.svg",
}
TRAY_ASSETS = {
    "idle.ico", "info.ico", "ok.ico", "warning.ico", "error.ico",
}
OPERATOR_DOCUMENTS = {"DIAGNOSTIC.md"}


def sqlite_dll(data):
    if hashlib.sha3_256(data).hexdigest() != SQLITE_ARCHIVE_DIGEST:
        raise ValueError("SQLite vendor archive digest mismatch")
    with ZipFile(io.BytesIO(data)) as archive:
        return archive.read("sqlite3.dll")


def prepare(destination):
    if sys.platform != "win32" or struct.calcsize("P") != 8 or sys.version.split()[0] != EXPECTED["python"]:
        raise ValueError("Run preparation with Windows x64 CPython " + EXPECTED["python"])
    source = Path(sys.base_prefix).resolve()
    destination = destination.resolve()
    if destination.exists() or destination.is_relative_to(source):
        raise ValueError("Choose a new private directory outside the Python installation")
    installed = source / "DLLs" / "sqlite3.dll"
    if not installed.is_file():
        raise ValueError("Missing Windows CPython SQLite DLL")
    with urlopen(SQLITE_URL, timeout=45) as response:
        dll = sqlite_dll(response.read(2 * 1024 * 1024))
    shutil.copytree(source, destination)
    (destination / installed.relative_to(source)).write_bytes(dll)
    observed = subprocess.check_output(
        [destination / "python.exe", "-I", "-c", "import sqlite3; print(sqlite3.sqlite_version)"],
        text=True,
    ).strip()
    if observed != EXPECTED["sqlite"]:
        raise ValueError("Private interpreter loaded an unexpected SQLite version: " + observed)


def verify_report(report):
    for name, expected in EXPECTED.items():
        if report.get(name) != expected:
            raise ValueError(f"Unexpected {name}: {report.get(name)!r}, expected {expected!r}")


def verify_live_inventory(modules, resources):
    forbidden = {
        "awqm.demo", "awqm.web", "awqm.engine_demo", "awqm.secure_preview", "awqm.parser",
        "awqm.client_history", "awqm.winservice", "awqm.manager", "awqm.windows_update",
        "awqm.package_stage", "awqm.diagnostic_web", "awqm.windows_service_reset_dialog",
        "awqm.auth", "awqm.notifications", "awqm.web_config", "awqm.hang_local_api", "awqm.hang_local_client",
        "awqm.data_rollback", "awqm.program_switch", "awqm.update_snapshot",
        "awqm.fixture_session", "awqm.scale_validation", "awqm.ssh_validation",
        "awqm.https_validation", "awqm.retained_validation", "awqm.lifecycle_validation", "awqm.cadence_validation",
    }
    # Desktop still uses the shared target records and wireless AP roles.
    shared = {"awqm.service_config", "awqm.service_ap_scope"}
    unexpected = {
        name for name in modules
        if name in forbidden or (name.startswith("awqm.service_") and name not in shared)
        or name.partition(".")[0] in {"tools", "tests"}
    }
    missing = {"awqm.desktop_web", "awqm.diagnostic_runtime"}.difference(modules)
    if unexpected or missing:
        raise ValueError(f"Unexpected frozen module inventory: extra={sorted(unexpected)}, missing={sorted(missing)}")
    expected = (
        {"awqm/static/" + name for name in WEB_ASSETS}
        | {"awqm/assets/tray/" + name for name in TRAY_ASSETS}
        | {"awqm/assets/app.ico"}
    )
    packaged = {name for name in resources if name.startswith("awqm/")}
    if packaged != expected:
        raise ValueError(f"Unexpected frozen application resources: {sorted(packaged ^ expected)}")
    for name in resources:
        if name.lower().endswith((".db", ".sqlite", ".sqlite3", "-wal", "-shm")):
            raise ValueError(f"Database in release payload: {name}")


def verify_live_payload(executable, onefile):
    from PyInstaller.archive.readers import CArchiveReader

    archive = CArchiveReader(str(executable))
    modules = archive.open_embedded_archive("PYZ.pyz").toc
    if onefile:
        resources = {name.replace("\\", "/") for name in archive.toc}
    else:
        runtime = executable.parent / "_internal"
        resources = {p.relative_to(runtime).as_posix() for p in runtime.rglob("*") if p.is_file()}
    verify_live_inventory(modules, resources)


def stage_operator_documents(payload):
    expected = {"AWQM.exe", "VERSION.txt", "README.md", "native-runtime.json", "BUILD-DEPENDENCIES.txt", "_internal"}
    actual = {path.name for path in payload.iterdir()}
    if actual != expected:
        raise ValueError(f"Unexpected release folder contents: {sorted(actual ^ expected)}")
    docs = payload / "docs"
    docs.mkdir()
    source = Path(__file__).resolve().parents[1] / "docs"
    shutil.copyfile(source.parent / "OPERATIONS_GUIDE.md", payload / "OPERATIONS_GUIDE.md")
    for name in sorted(OPERATOR_DOCUMENTS):
        shutil.copyfile(source / name, docs / name)

def embedded_sqlite_digest(executable):
    from PyInstaller.archive.readers import CArchiveReader

    archive = CArchiveReader(str(executable))
    matches = [name for name in archive.toc if name.replace("\\", "/").rsplit("/", 1)[-1].lower() == "sqlite3.dll"]
    if len(matches) != 1:
        raise ValueError("Expected one embedded SQLite DLL")
    digest = hashlib.sha256(archive.extract(matches[0])).hexdigest()
    if digest != SQLITE_DLL_SHA256:
        raise ValueError("Embedded SQLite DLL differs from the verified vendor build")
    return digest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("prepare").add_argument("destination", type=Path)
    actions.add_parser("stage-docs").add_argument("payload", type=Path)
    verify = actions.add_parser("verify")
    verify.add_argument("executable", type=Path)
    verify.add_argument("report", type=Path)
    verify.add_argument("--onefile", action="store_true", help="Verify the SQLite DLL embedded in the portable EXE")
    args = parser.parse_args()
    if args.action == "prepare":
        prepare(args.destination)
        return
    if args.action == "stage-docs":
        stage_operator_documents(args.payload)
        return
    payload = subprocess.check_output([args.executable.resolve(), "--runtime-info"], text=True, timeout=90)
    report = json.loads(payload)
    verify_report(report)
    verify_live_payload(args.executable, args.onefile)
    if args.onefile:
        report["embedded_sqlite3_sha256"] = embedded_sqlite_digest(args.executable)
    args.report.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
