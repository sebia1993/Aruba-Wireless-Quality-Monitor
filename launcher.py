import argparse
import sys
from pathlib import Path

from awqm import __version__
from awqm.fs_safe import configure_utf8_output


COMMAND_HELP = """Commands with their own --help
  --validate-cli    Parse saved controller output offline
  --preflight       Inspect local field-approval and service config manifests
  --stage-package   Verify and stage an offline folder-package ZIP
  --manager         Windows service management
  --collect-once    Perform one authorized controller collection

Standalone commands
  --service --smoke-test  Check Windows service imports
  --dpapi-smoke-test  Test DPAPI under the current Windows user
  --desktop-smoke-test  Check Windows controls and a local dashboard
  --show-log          Open the Windows desktop live log
  --version           Print the AWQM version
  --runtime-info      Print the loaded Python, SQLite and OpenSSL versions as JSON"""


def portable_runtime():
    """Distinguish PyInstaller onefile from the legacy installed onedir layout."""
    if not getattr(sys,"frozen",False):return False
    exe_dir=Path(sys.executable).resolve().parent
    unpacked=Path(sys._MEIPASS).resolve()
    return unpacked not in (exe_dir,(exe_dir/"_internal").resolve())

def main():
    configure_utf8_output(sys.stdout, sys.stderr)
    if sys.argv[1:] == ["--internal-uninstall-review"]:
        # No caller-supplied choice, path, or identity. An independently
        # verified live native uninstaller chain owns the actual selector.
        from awqm.windows_uninstall_selector import run_native_uninstall_selection
        raise SystemExit(run_native_uninstall_selection())
    if sys.argv[1:] == ["--internal-service-uninstall-review"]:
        # Exact argument-free machine uninstall selector; live elevated
        # Inno parent/clone/image and explicit local confirmations required.
        from awqm.windows_uninstall_selector import run_native_service_uninstall_selection
        raise SystemExit(run_native_service_uninstall_selection())
    if sys.argv[1:] == ["--internal-uninstall-attestation"]:
        # No data operations or command-supplied paths: only the registered
        # exact native helper's real parent chain may reserve its own clone.
        from awqm.windows_uninstall_transport import probe_current_uninstall_lifetime
        raise SystemExit(probe_current_uninstall_lifetime())
    if sys.argv[1:] == ["--version"]:
        print(__version__)
        return
    if sys.argv[1:] == ["--runtime-info"]:
        import json
        import sqlite3
        import ssl
        from cryptography.hazmat.backends.openssl.backend import backend

        print(json.dumps({
            "python": ".".join(map(str, sys.version_info[:3])),
            "sqlite": sqlite3.sqlite_version,
            "openssl": ssl.OPENSSL_VERSION,
            "cryptography_openssl": backend.openssl_version_text(),
        }))
        return
    portable = portable_runtime()
    name = Path(sys.executable).name.lower() if getattr(sys,"frozen",False) else ""
    service_entry=name=="awqm_service.exe" or sys.argv[1:2]==["--service"]
    manager_entry=name=="awqm_manager.exe" or sys.argv[1:2]==["--manager"]
    if service_entry:
        if sys.argv[1:2]==["--service"]:sys.argv.pop(1)
        if portable and sys.argv[1:]!=["--smoke-test"]:
            raise SystemExit("Use the machine-wide AWQM installation to host a Windows service.")
        from awqm.winservice import main as service_main
        service_main();return
    if manager_entry:
        if sys.argv[1:2]==["--manager"]:sys.argv.pop(1)
        if portable and sys.argv[1:] not in (["smoke-test"],["--help"],["-h"]):
            raise SystemExit("Use the machine-wide AWQM installation for service management.")
        from awqm.manager import main as manager_main
        manager_main();return
    if sys.argv[1:] == ["--desktop-smoke-test"]:
        import json
        from awqm.desktop_app import desktop_smoke
        print(json.dumps(desktop_smoke()))
        return
    if sys.argv[1:] in ([], ["--start-in-tray"], ["--show-log"]) and sys.platform == "win32":
        from awqm.desktop_app import run_desktop
        if len(sys.argv) == 1:
            run_desktop(portable=portable)
        else:
            run_desktop(portable=portable, start_in_tray=sys.argv[1]=="--start-in-tray", show_log=sys.argv[1]=="--show-log")
        return
    if len(sys.argv)>1 and sys.argv[1]=="--stage-package":
        sys.argv.pop(1)
        from awqm.package_stage import main as stage_main
        stage_main();return
    if len(sys.argv)>1 and sys.argv[1]=="--validate-cli":
        sys.argv.pop(1)
        from awqm.probe import main as probe_main
        probe_main()
        return
    if len(sys.argv)>1 and sys.argv[1]=="--preflight":
        sys.argv.pop(1)
        from awqm.preflight import main as preflight_main
        preflight_main()
        return
    if sys.argv[1:]==["--dpapi-smoke-test"]:
        from awqm.dpapi import smoke as dpapi_smoke
        dpapi_smoke()
        return
    if len(sys.argv)>1 and sys.argv[1]=="--collect-once":
        sys.argv.pop(1)
        from awqm.diagnostic import main as diagnostic_main
        diagnostic_main()
        return
    parser = argparse.ArgumentParser(
        description="Aruba Wireless Quality Monitor",
        epilog=COMMAND_HELP, formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    if sys.argv[1:] in (["--help"], ["-h"]):
        parser.print_help()
        return
    parser.error("Unknown command. Use --help for available operations.")


if __name__=="__main__":
    if sys.platform == "win32":
        from multiprocessing import freeze_support
        freeze_support()
    main()
