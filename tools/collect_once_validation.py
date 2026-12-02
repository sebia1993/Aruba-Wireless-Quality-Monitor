"""Exercise the installed console collector against a pinned loopback SSH fixture."""
import argparse
from pathlib import Path
import tempfile
import time

import paramiko
from winpty import PtyProcess

from tools.device_settings_validation import controller, READ_ONLY_COMMANDS
from tools.ssh_validation import PASSWORD, USER


def await_prompt(proc, prompt):
    deadline = time.monotonic() + 45
    tail = ""
    while prompt not in tail:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise RuntimeError("Packaged collection console prompt timed out")
        proc.fileobj.settimeout(remaining)
        tail = (tail + proc.read())[-2048:]


def verify(executable):
    host = "127.0.0.27"
    key = paramiko.RSAKey.generate(2048)
    with tempfile.TemporaryDirectory() as temp, controller(host, "allowed", key=key) as (sessions, _, _):
        root = Path(temp)
        known = root / "known_hosts"
        known.write_text(f"{host} {key.get_name()} {key.get_base64()}\n", encoding="ascii")
        argv = [str(executable.resolve()), "--collect-once", "--authorized", "--host", host,
                "--known-hosts", str(known), "--data-dir", str(root / "data")]
        proc = PtyProcess.spawn(argv)
        try:
            await_prompt(proc, "Approved controller username:")
            proc.write(USER + "\r")
            await_prompt(proc, "Controller password (not stored):")
            proc.write(PASSWORD + "\r")
            deadline = time.monotonic() + 90
            while proc.isalive() and time.monotonic() < deadline:
                time.sleep(0.1)
            if proc.isalive() or proc.exitstatus != 0:
                raise RuntimeError("Packaged collection did not complete with radio observations")
        finally:
            proc.close(force=True)
        if len(sessions) != 1 or sessions[0].commands != ["no paging", *READ_ONLY_COMMANDS]:
            raise RuntimeError("Packaged collection did not run the expected read-only command sequence")
    print("Frozen --collect-once passed with one loopback controller and all read-only tables.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("executable", type=Path)
    verify(parser.parse_args().executable)
