"""Drive the standard-user installed qualification from the isolated GitHub-hosted parent."""
import argparse
import base64
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time

import paramiko

from awqm.field_validation import CHECKS, CONTRACT
from tools.device_settings_validation import controller
from tools.fixtures.fixture_session import fixtures


@contextmanager
def fixture(directory):
    key = paramiko.RSAKey.generate(2048)
    pin = "SHA256:" + base64.b64encode(hashlib.sha256(key.asbytes()).digest()).decode().rstrip("=")
    now = int(time.time())
    host = "127.0.0.22"
    record = {"controller":"WLC-1", "ip":host, "model":"CI-Loopback", "firmware":"8.10.0.1",
              "host_key":pin, "approved_at":now-1, "valid_until":now+3600,
              "reviewed_by":"offline loopback fixture", "checks":dict.fromkeys(CHECKS, True)}
    manifest = Path(directory) / "synthetic-radio-validation.json"
    manifest.write_text(json.dumps({"version":1, "enabled":True, "site":"desktop", "contract":CONTRACT,
                                   "controllers":[record]}), encoding="utf8")
    with controller(host, "allowed", key=key) as (sessions, _, state):
        state["replies"].update(fixtures(1)[1])
        state["version_reply"] = "ArubaOS (MODEL: CI-Loopback), Version 8.10.0.1"
        yield manifest, sessions
    if len(sessions) != 1 or not sessions[0].disconnected.is_set() or sessions[0].shell_requests != 1:
        raise RuntimeError("Expected one persistent collection session, no restart or navigation login")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("installer", type=Path)
    parser.add_argument("previous", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    if os.environ.get("RUNNER_ENVIRONMENT") != "github-hosted":
        parser.error("The standard-user provisioning trial requires a disposable hosted runner")
    script = Path(__file__).with_name("hosted_standard_user_validation.ps1")
    with tempfile.TemporaryDirectory() as directory, fixture(directory) as (manifest, sessions):
        subprocess.run(["pwsh", "-NoProfile", "-File", str(script), "-Installer", str(args.installer),
                        "-Previous", str(args.previous), "-PreviousVersion", "1.0.18", "-FieldRC",
                        "-OperationsManifest", str(manifest), "-Output", str(args.output)], check=True)
    evidence = json.loads(args.output.read_text(encoding="utf-8-sig"))
    evidence["synthetic_ssh_sessions"] = len(sessions)
    evidence["synthetic_ssh_commands"] = len(sessions[0].commands)
    args.output.write_text(json.dumps(evidence, indent=2), encoding="utf8")


if __name__ == "__main__":
    main()
