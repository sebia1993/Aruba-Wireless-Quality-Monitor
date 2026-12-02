"""Exercise the installed console collector against a pinned loopback SSH fixture."""
import argparse
from contextlib import closing
import json
from pathlib import Path
import re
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
            latest = db.execute("SELECT radio_id,observed_at,payload,state FROM latest ORDER BY radio_id").fetchall()
            latest_times = _check_radio_rows((row[:3] for row in latest), "latest")
        historical = []
        for partition in data_dir.glob("radio_" + "[0-9]" * 8 + ".db"):
            with read_only(partition) as db:
                historical.extend(db.execute("SELECT radio_id,observed_at,payload FROM radio_raw"))
        if _check_radio_rows(historical, "historical") != latest_times:
            raise RuntimeError("Stored observation times differ between the fixture's latest and historical rows")
        return latest, sorted(historical)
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


def run_console(argv, expected_exit):
    from winpty import PtyProcess
    from tools.ssh_validation import PASSWORD, USER

    proc = PtyProcess.spawn(argv, dimensions=(1000, 250))
    try:
        await_prompt(proc, "Approved controller username:")
        proc.write(USER + "\r")
        await_prompt(proc, "Controller password (not stored):")
        proc.write(PASSWORD + "\r")
        deadline = time.monotonic() + 90
        output = ""
        while len(output) <= 256 * 1024:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise RuntimeError("Packaged collection report timed out")
            proc.fileobj.settimeout(remaining)
            try:
                output += proc.read(16384)
            except EOFError:
                break
        else:
            raise RuntimeError("Packaged collection report exceeded the fixture limit")
        if proc.isalive() or proc.exitstatus != expected_exit:
            raise RuntimeError(f"Packaged collection expected exit {expected_exit}, got {proc.exitstatus}")
        text = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", output)
        try:
            return json.JSONDecoder().raw_decode(text[text.index("{"):])[0]
        except ValueError:
            raise RuntimeError("Packaged collection returned no readable JSON report") from None
    finally:
        proc.close(force=True)


def field_repeated_replies(replies):
    """Construct five complete two-block replies with the field-reported legend types."""
    from tools.fixtures.fixture_session import fixtures

    notes = {
        "show ap radio-summary": (
            'AP followed by "^" indicates that spctrum monitoring is enable on the radio in AP mode',
            'AP followed by "?" indicates that spctrum monitoring is enable on a radio that does not support it',
        ),
        "show ap active details": ("Flags: 1 = 802.1x authenticated AP; 2 = Using IKE version 2;",
                                   "       A = Enet1 in active/standby mode; B = Battery Boost On;"),
        "show ap database long": ("Flags: 2 = Using IKE version 2", "       4 = WiFi Uplink"),
        "show ap association": ("The phy column shows client's operational capabilities for current association",),
        "show ap bss-table": ('Channel followed by "*" indicates channel selected due to unsupported configured channel.',),
    }
    _, peer = fixtures(3)
    result = {}
    for command, legend in notes.items():
        title, underline, header, rule, *rows, total = replies[command].splitlines()
        if len(rows) == 1:
            # The inventory and active fixtures normally have a single AP.
            rows.append(peer[command].splitlines()[4])
            total = total.rsplit(":", 1)[0] + ":2"
        middle = len(rows) // 2
        second_block = [header, rule, *rows[middle:]]
        if command == "show ap radio-summary":
            # The controller sizes each printed block separately, even with the same columns.
            next_column = list(re.finditer(r"-+", rule))[1].start()
            second_block = [line[:next_column] + "      " + line[next_column:] for line in second_block]
        result[command] = "\n".join((title, underline, header, rule, *rows[:middle], *legend, *second_block, total))
    return result


def verify(executable):
    import paramiko
    from tools.device_settings_validation import controller, READ_ONLY_COMMANDS, RADIO_COMMAND
    from tools.fixtures.fixture_session import table

    host = "127.0.0.27"
    key = paramiko.RSAKey.generate(2048)
    with tempfile.TemporaryDirectory() as temp, controller(host, "allowed", key=key) as (sessions, _, state):
        root = Path(temp)
        known = root / "known_hosts"
        known.write_text(f"{host} {key.get_name()} {key.get_base64()}\n", encoding="ascii")
        argv = [str(executable.resolve()), "--collect-once", "--authorized", "--host", host,
                "--known-hosts", str(known), "--data-dir", str(root / "data")]
        replies = state["replies"]
        baseline_responses = replies.copy()
        inventory_conflict = table("AP Database", ["Name", "IP Address", "Status", "Wired MAC Address"],
            [["DEMO-AP-002", "192.0.2.12", "Up", "02:00:00:00:00:02"],
             ["DEMO-AP-002", "192.0.2.22", "Down", "-"]], "Total APs:2")
        repeated = field_repeated_replies(replies)
        # Change an RF measurement too: a mistaken write must be visible even in the same second.
        mismatch = repeated[RADIO_COMMAND].replace("Total Radios:2", "Total Radios:3").replace("-96/ 24/ 2", "-96/ 87/ 2")
        partial_radio = replies[RADIO_COMMAND].replace("-96/ 24/ 2", "bad/ 24/ 2")
        baseline = None
        for index, (override, radio_status, radio_scope, writes, unresolved) in enumerate((
                (repeated, "parsed", "complete", 2, 0),
                ({RADIO_COMMAND: mismatch}, "parse_error", "unavailable", 0, 0),
                ({RADIO_COMMAND: partial_radio}, "partial", "unavailable", 0, 0),
                ({RADIO_COMMAND: "% Permission denied"}, "permission_denied", "unavailable", 0, 0),
                ({"show ap database long": inventory_conflict}, "parsed", "partial", 0, 2)), 1):
            replies.update(baseline_responses)
            replies.update(override)
            result = run_console(argv, expected_exit=0 if writes else 2)
            if len(sessions) != index or sessions[-1].commands != ["no paging", *READ_ONLY_COMMANDS]:
                raise RuntimeError("Packaged collection did not run the expected read-only command sequence")
            source, = result["controllers"]
            reports = {entry["command"]: entry for entry in source["commands"]}
            radio = reports[RADIO_COMMAND]
            if (result["merged_radios"] != writes or result["written"] != writes
                    or result["unresolved_radios"] != unresolved or radio["status"] != radio_status
                    or result["scopes"]["radio"]["status"] != radio_scope
                    or result["merged_clients"] != 8 or source["association_rows"] != 8 or source["bss_rows"] != 4):
                raise RuntimeError(f"Packaged collection returned the wrong observations in fixture round {index}")
            retained = verify_stored_observations(root / "data")
            if radio_status == "parse_error":
                diag = radio["diagnostics"]
                if (radio.get("reason_code"), diag["received_row_count"], diag["declared_row_count"],
                        diag["structure"]["trace"]["stored_rows"]) != ("TABLE_ROW_COUNT_MISMATCH", 2, 3, 0):
                    raise RuntimeError("Mismatched Total Radios did not report the compared counts and zero writes")
            if baseline is None:
                expected_rows = {"show ap radio-summary": 2, "show ap active details": 2,
                                 "show ap database long": 2, "show ap association": 8, "show ap bss-table": 4}
                if sessions[-1].page_advances != 0:
                    raise RuntimeError("The zero-pager fixture received an unexpected page advance")
                for command, count in expected_rows.items():
                    entry = reports[command]
                    report = entry["diagnostics"]
                    if (entry["status"], entry["rows"], report["declared_row_count"], report["page_transition_count"],
                            report["repeated_headers_accepted"]) != ("parsed", count, count, 0, 1):
                        raise RuntimeError(f"Packaged collection misreported repeated header in {command}")
                baseline = retained
            elif retained != baseline:
                raise RuntimeError(f"Packaged collection changed previous SQLite rows in fixture round {index}")
        # A peer can contradict an owner even when its own radio command is denied.
        peer_host = "127.0.0.28"
        replies.update(baseline_responses)
        with controller(peer_host, "allowed", key=key) as (peer_sessions, _, peer_state):
            with known.open("a", encoding="ascii") as keys:
                keys.write(f"{peer_host} {key.get_name()} {key.get_base64()}\n")
            peer_state["replies"].update({RADIO_COMMAND: "% Permission denied",
                                          "show ap active details": "% Permission denied",
                                          "show ap database long": inventory_conflict})
            result = run_console([*argv, "--host", peer_host], expected_exit=2)
            if (len(peer_sessions) != 1 or peer_sessions[0].commands != ["no paging", *READ_ONLY_COMMANDS]
                    or result["coherent_controllers"] != 1 or result["unresolved_radios"] != 2
                    or result["merged_radios"] != 0 or result["written"] != 0 or result["merged_clients"] != 8
                    or verify_stored_observations(root / "data") != baseline):
                raise RuntimeError("Incomplete peer's observed identity conflict did not protect existing SQLite rows")
    print("All five table commands retained the rows following their field legend and repeated header.")
    print("Unpaged repeated radio header accepted; zero page advances and two stored radio observations.")
    print("Frozen --collect-once verified two radios in SQLite latest and history, including RF units.")
    print("Frozen independently sized radio blocks matched Total Radios; both rows reached SQLite latest and history.")
    print("Mismatched Total Radios preserved prior SQLite latest and history with zero new radio samples.")
    print("Partial, denied and ambiguous radio rounds preserved both rows and independently reported 8 clients and 4 BSS rows.")
    print("A second loopback controller with a denied radio command vetoed conflicting writes from the first.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("executable", type=Path)
    verify(parser.parse_args().executable)
