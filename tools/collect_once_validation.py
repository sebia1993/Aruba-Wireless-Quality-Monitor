"""Exercise the installed console collector against a pinned loopback SSH fixture."""
import argparse
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import tempfile
import time

# Independently transcribed from the two radio rows and active AP client counts
# served by the packaged loopback fixture (controller() uses fixture index 2).
FIXTURE_AP_ID = "local-trial:02:00:00:00:00:02"
RADIO_FIELDS = ("band", "channel", "utilization", "interference", "noise", "clients")
EXPECTED_RADIOS = {
    FIXTURE_AP_ID + ":0": ("5GHz", 44, 24, 5, -94, 4),
    FIXTURE_AP_ID + ":1": ("2.4GHz", 6, 24, 2, -96, 4),
}


def _check_radio_rows(rows, table):
    times = {}
    for radio_id, observed_at, encoded in rows:
        radio = json.loads(encoded)
        if (radio_id not in EXPECTED_RADIOS or radio_id in times or not isinstance(radio, dict)
                or type(observed_at) is not int or observed_at <= 0 or radio.get("observed_at") != observed_at
                or radio.get("radio_id") != radio_id or radio.get("ap_id") != FIXTURE_AP_ID
                or radio.get("ap_name") != "DEMO-AP-002" or radio.get("controller") != "WLC-1"
                or radio.get("source") != "aos8-cli-unvalidated" or radio.get("complete") is not True
                or type(radio.get("channel")) is not int or type(radio.get("clients")) is not int
                or tuple(radio.get(field) for field in RADIO_FIELDS) != EXPECTED_RADIOS[radio_id]):
            raise RuntimeError(f"Stored {table} radio values or units differ from the loopback fixture")
        times[radio_id] = observed_at
    if times.keys() != EXPECTED_RADIOS.keys():
        raise RuntimeError(f"Stored {table} radio inventory differs from the loopback fixture")
    return times


def verify_stored_observations(data_dir):
    def read_only(path):
        return closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True))

    try:
        with read_only(data_dir / "core.db") as db:
            if db.execute("SELECT value FROM metadata WHERE key='mode'").fetchone() != ("diagnostic",):
                raise RuntimeError("Frozen collection used an unexpected storage mode")
            if db.execute("SELECT count(*) FROM pending").fetchone() != (0,):
                raise RuntimeError("Frozen collection left pending radio observations")
            latest = _check_radio_rows(db.execute("SELECT radio_id,observed_at,payload FROM latest"), "latest")
        historical = []
        for partition in data_dir.glob("radio_" + "[0-9]" * 8 + ".db"):
            with read_only(partition) as db:
                historical.extend(db.execute("SELECT radio_id,observed_at,payload FROM radio_raw"))
        if _check_radio_rows(historical, "historical") != latest:
            raise RuntimeError("Stored observation times differ between the fixture's latest and historical rows")
    except (sqlite3.Error, ValueError, TypeError):
        raise RuntimeError("Frozen collection SQLite fixture data could not be verified") from None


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
    import paramiko
    from winpty import PtyProcess
    from tools.device_settings_validation import controller, READ_ONLY_COMMANDS
    from tools.ssh_validation import PASSWORD, USER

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
        verify_stored_observations(root / "data")
    print("Frozen --collect-once passed with one loopback controller and all read-only tables.")
    print("SQLite latest and historical observations matched both fixture radios: "
          "band, channel, utilization (%), interference (%), noise (dBm), and client count.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("executable", type=Path)
    verify(parser.parse_args().executable)
