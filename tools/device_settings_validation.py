"""Exercise the packaged local web settings against six read-only loopback SSH fixtures."""
import argparse
import ctypes
import hashlib
import json
import os
from pathlib import Path
import secrets
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
from contextlib import ExitStack, closing, contextmanager
from urllib.parse import urlsplit, parse_qs
from urllib.request import ProxyHandler, Request, build_opener
from urllib.error import HTTPError

import paramiko
import win32con as wc
import win32gui as gui
import win32process

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from awqm.diagnostic import COMMANDS
from tools.fixtures.fixture_session import fixtures
from tools.ssh_validation import FixtureInterface, PASSWORD, USER
from tools.installed_app_validation import wait_for


HOSTS = [f"127.0.0.{index}" for index in range(1, 7)]
HOSTNAME_COMMAND = "show hostname"
RADIO_COMMAND = "show ap radio-summary"
READ_ONLY_COMMANDS = [name for name, _, _ in COMMANDS]


def send_paged_radio(channel, body, prompt):
    # The page boundary falls between the two radio rows, before the count footer.
    first, second, footer = body.rsplit("\r\n", 2)
    channel.sendall((RADIO_COMMAND + "\r\n" + first + "\r\n-- Mo").encode())
    channel.sendall(b"re --")
    channel.settimeout(6)
    try:
        advance = channel.recv(256)
    finally:
        channel.settimeout(.2)
    if not advance:
        raise EOFError()
    if advance != b" ":
        raise ValueError("Expected one pager space without a newline")
    channel.sendall(("\r\x1b[2K" + second + "\r\n" + footer + "\r\n" + prompt).encode())


@contextmanager
def controller(host, paging_mode, *, key=None):
    if key is None:
        key = paramiko.RSAKey.generate(2048)
    state = {"name": "fixture-" + host.rsplit(".", 1)[1], "deny_name": False, "deny_cli": False}
    prompt = "fixture-prompt>" if paging_mode == "user" else "fixture-prompt*#"

    class Interface(FixtureInterface):
        def __init__(self):
            super().__init__()
            self.expected_probe = ([HOSTNAME_COMMAND] if paging_mode == "user" else ["no paging", HOSTNAME_COMMAND])
            self.paging_disabled = False
            self.page_advances = 0

        def check_channel_shell_request(self, channel):
            if state["deny_cli"]:
                self.shell_requests += 1
                return False
            return super().check_channel_shell_request(channel)

    def change_key():
        nonlocal key
        key = paramiko.RSAKey.generate(2048)

    _, replies = fixtures(2)
    state["replies"] = replies
    stopped = threading.Event()
    sessions = []
    errors = []
    with socket.socket() as listener:
        listener.bind((host, 22))
        listener.listen()
        listener.settimeout(.2)
        def serve():
            while not stopped.is_set():
                try:
                    peer, _ = listener.accept()
                except TimeoutError:
                    continue
                interface = Interface()
                interface.disconnected = threading.Event()
                try:
                    with peer, paramiko.Transport(peer) as transport:
                        sessions.append(interface)
                        transport.add_server_key(key)
                        transport.start_server(server=interface)
                        channel = transport.accept(5)
                        if channel is None:
                            continue
                        with channel:
                            if not interface.shell_ready.wait(3):
                                continue
                            channel.settimeout(.2)
                            channel.sendall(prompt.encode())
                            buffer = b""
                            while not stopped.is_set():
                                try:
                                    chunk = channel.recv(256)
                                except TimeoutError:
                                    continue
                                if not chunk:
                                    break
                                buffer += chunk
                                while b"\n" in buffer:
                                    line, buffer = buffer.split(b"\n", 1)
                                    name = line.decode().strip()
                                    if name == "no paging":
                                        if interface.commands or paging_mode == "user":
                                            raise ValueError("Unexpected terminal setup command")
                                        interface.paging_disabled = paging_mode == "allowed"
                                        body = "" if interface.paging_disabled else "% Permission denied"
                                    elif name == HOSTNAME_COMMAND:
                                        body = "Permission denied" if state["deny_name"] else "hostname is " + state["name"]
                                    elif name in READ_ONLY_COMMANDS:
                                        if name == "show cpuload" and state.pop("drop_next_cpu", False):
                                            raise EOFError()
                                        body = replies[name].replace("\n", "\r\n")
                                    else:
                                        raise ValueError("Unexpected device command")
                                    interface.commands.append(name)
                                    if name == RADIO_COMMAND and not interface.paging_disabled:
                                        send_paged_radio(channel, body, prompt)
                                        interface.page_advances += 1
                                    else:
                                        channel.sendall((name + "\r\n" + body + "\r\n" + prompt).encode())
                except (EOFError, OSError, paramiko.SSHException):
                    # A failed key check or app cancellation intentionally closes the socket.
                    pass
                except Exception as exc:
                    errors.append(str(exc))
                finally:
                    interface.disconnected.set()
        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        try:
            yield sessions, change_key, state
        finally:
            stopped.set()
            thread.join(8)
            if thread.is_alive() or errors:
                raise RuntimeError(f"Loopback fixture teardown failed: {errors}")


def process_window(process, kind):
    hwnd = gui.FindWindow(kind, None)
    if hwnd and win32process.GetWindowThreadProcessId(hwnd)[1] == process.pid:
        return hwnd
    if process.poll() is not None:
        raise RuntimeError(f"Application exited before expected window ({process.returncode})")


@contextmanager
def running(entry, env):
    if entry.suffix == ".py":
        # Launch the interpreter itself so the HWND belongs to the process under test.
        # Windows venv python.exe may create a child interpreter with another PID.
        import site
        command = [sys._base_executable, str(entry)]
        search = [env.get("PYTHONPATH", ""), *site.getsitepackages()]
        env = dict(env, PYTHONPATH=os.pathsep.join(filter(None, search)))
    else:
        command = [str(entry)]
    proc = subprocess.Popen(command, env=env, creationflags=subprocess.CREATE_NO_WINDOW)
    try:
        hwnd = wait_for("Desktop did not open", lambda: process_window(proc, "AWQM.Desktop"))
        yield proc, hwnd
    finally:
        if proc.poll() is None:
            hwnd = process_window(proc, "AWQM.Desktop")
            if hwnd:
                gui.PostMessage(hwnd, wc.WM_COMMAND, 105, 0)  # explicit AWQM exit
            try:
                proc.wait(timeout=25)
            except subprocess.TimeoutExpired:
                proc.terminate()
                proc.wait(timeout=5)
                raise
        if proc.returncode:
            raise RuntimeError(f"Application exit code {proc.returncode}")


def collected(sessions, index, description):
    session = wait_for(description, lambda: sessions[index] if len(sessions) > index else None)
    expected = [*session.expected_probe, *READ_ONLY_COMMANDS]
    wait_for(description, lambda: session.commands[:len(expected)] == expected)
    if session.attempts != [USER] or session.shell_requests != 1:
        raise RuntimeError("Unexpected SSH authentication or shell count")
    return session


def probed(sessions, index):
    wait_for("SSH probe did not close", lambda: len(sessions) > index and sessions[index].disconnected.is_set())
    session = sessions[index]
    if session.attempts != [USER] or session.commands != session.expected_probe:
        raise RuntimeError("Connection test must authenticate without collecting inventory")


def browser_api(capture, *, endpoint="devices"):
    address = wait_for("Browser entry did not open", lambda: capture.read_text() if capture.exists() else None)
    url = urlsplit(address)
    if url.hostname != "127.0.0.1" or url.scheme != "http" or url.path not in ("/", "/devices"):
        raise RuntimeError("Unexpected local dashboard address")
    origin = f"http://127.0.0.1:{url.port}"
    token = parse_qs(url.fragment)["settings"][0]
    opener = build_opener(ProxyHandler({}))
    def call(data):
        req = Request(origin + "/api/desktop/" + endpoint, method="POST", data=json.dumps(data).encode(),
                      headers={"Origin": origin, "X-AWQM-Settings": token, "Content-Type":"application/json"})
        try:
            with opener.open(req, timeout=5) as response:
                raw = response.read().decode()
        except HTTPError as exc:
            # The API reason is a fixed category; do not print URL, request
            # body, credentials, token or untrusted error text in CI logs.
            with exc:
                try:
                    reason = json.loads(exc.read(8192)).get("reason")
                except (ValueError, AttributeError):
                    reason = None
            if reason not in ("owner_active", "owner_unavailable", "service_active",
                              "service_unknown", "close_unconfirmed"):
                reason = "unknown"
            raise RuntimeError(f"Browser API HTTP {exc.code}: {reason}") from None
        if PASSWORD in raw or token in raw:
            raise RuntimeError("A secret appeared in a browser API response")
        return json.loads(raw)
    return call


def read(call, id="WLC-1", table="AP"):
    return call({"action":"read", "id":id, "table":table, "page":0})


def slot(call, id="WLC-1"):
    return next(item for item in read(call, id)["slots"] if item["id"] == id)


def configure(call, password, *, remember=False, start=False):
    return call({"action": "configure_start" if start else "configure", "username": USER, "password": password, "remember": remember,
                 "hosts": HOSTS})


def check_packaged_radio_blocks(call, capture, device_id, controller_state, *, scenario):
    private = browser_api(capture, endpoint="local-capture")
    key = secrets.token_hex(32)
    original = controller_state["replies"][RADIO_COMMAND]
    title, underline, header, rule, first, second, total = original.splitlines()
    repeat_header, repeat_rule = header, rule
    notes = ("Local fixture annotation for a future firmware format.",)
    counted = scenario == "matching_total"
    if scenario != "unknown_note":
        notes = ('AP followed by "^" indicates that spctrum monitoring is enable on the radio in AP mode',
                 'AP followed by "?" indicates that spctrum monitoring is enable on a radio that does not support it')
        group = header.index("Group")
        repeat_header, repeat_rule, second = [line[:group] + " " * 6 + line[group:]
                                              for line in (header, rule, second)]
    last_noise = "-96/ 24/ 2"
    if scenario == "mismatched_total":
        total = "Total Radios:3"
        second = second.replace(last_noise, "-85/ 67/ 9")
        last_noise = "-85/ 67/ 9"
    controller_state["replies"][RADIO_COMMAND] = "\n".join(
        (title, underline, header, rule, first, *notes, repeat_header, repeat_rule, second, total))
    started = private({"action": "start", "id": device_id, "view": key, "detail": None, "target": None})
    try:
        request = {"action": "view", "id": device_id, "view": key, "run_id": started["run_id"], "command": RADIO_COMMAND}
        data = wait_for("Packaged field view did not receive the radio observation",
                        lambda: private(request)["capture"])
        blocks = data["table"]["blocks"]
        expected_status = "parsed" if counted else "parse_error"
        kinds = ["selected", "repeated"] if counted else ["preview", "preview"]
        if (data["status"] != expected_status or data["truncated"] or not data["prompt_seen"] or data["page_transitions"]
                or any(note not in data["normalized"] or note not in data["raw"] for note in notes)
                or [block["kind"] for block in blocks] != kinds or any(len(block["rows"]) != 1 for block in blocks)):
            raise RuntimeError(f"Packaged radio block classification differed in the {scenario} case")
        radio_fields = ("band", "mode", "nf/u/i")
        rows = [tuple(block["rows"][0][block["columns"].index(field)] for field in radio_fields) for block in blocks]

        def completed_state():
            public = read(call, device_id, "Radio")
            source = next(item for item in public["slots"] if item["id"] == device_id)
            report = next((item for item in source["sources"] if item["command"] == RADIO_COMMAND), None)
            if report and report["run_id"] == started["run_id"] and report["status"] == expected_status:
                return public, report

        public, report = wait_for("Packaged public dashboard did not report this radio collection", completed_state)
        if (rows != [("5", "AP:44+", "-94/ 24/ 5"), ("2.4", "AP:6", last_noise)]
                or any(note in json.dumps(blocks) or note in json.dumps(public) for note in notes)):
            raise RuntimeError("Packaged radio cells or public note isolation differed")
        trace = report["diagnostics"]["structure"]["trace"]
        noise = public["table"]["headers"].index("노이즈(dBm)")
        published = [row[noise] for row in public["table"]["rows"]]
        if counted:
            if (report["rows"] != 2 or report["diagnostics"]["repeated_headers_accepted"] != 1
                    or sorted(published) != ["-94", "-96"]
                    or any(trace[name] != 2 for name in ("expected_rows", "separated_rows", "converted_rows", "stored_rows"))):
                raise RuntimeError("The matched Total Radios did not publish both rows")
        elif scenario == "mismatched_total":
            if (report["reason_code"] != "TABLE_ROW_COUNT_MISMATCH" or "-85" in published
                    or (trace["expected_rows"], trace["separated_rows"], trace["stored_rows"]) != (3, 2, None)):
                raise RuntimeError("A mismatched Total Radios published a new measurement or lost its count evidence")
    finally:
        controller_state["replies"][RADIO_COMMAND] = original
        private({"action": "close", "view": key})


def verify_dashboard_browser(capture, devices, ids, screenshot):
    """Read the installed app's live cache while its six loopback sessions stay connected."""
    from playwright.sync_api import expect, sync_playwright

    def traffic():
        sessions = [session for group, _, _ in devices for session in group]
        return sum(len(s.attempts) for s in sessions), sum(len(s.commands) for s in sessions)

    address = capture.read_text(encoding="utf-8").strip()
    actions = []
    with sync_playwright() as pw, pw.chromium.launch(channel="msedge") as browser:
        page = browser.new_page(viewport={"width": 1280, "height": 800})

        def record(request):
            if request.method == "POST" and urlsplit(request.url).path == "/api/desktop/devices":
                actions.append(request.post_data_json["action"])

        page.on("request", record)
        before = traffic()
        try:
            page.goto(address, wait_until="domcontentloaded")
        except Exception:
            raise RuntimeError("Installed local dashboard did not open") from None
        dashboard = page.locator("#device-nav").get_by_role("button", name="운영 대시보드", exact=True)
        for slot_id in ids:
            dashboard.click()
            card = page.locator(f'#cards [data-slot-id="{slot_id}"]')
            expect(card.locator('[data-metric="cpu"] .metric-value')).to_have_text("20%")
            expect(card.locator('[data-metric="active_connections"] .metric-value')).to_have_text("8")
            card.get_by_role("button", name="Radio", exact=True).click()
            expect(page.locator("#observed-slot")).to_have_value(slot_id)
            expect(page.locator("#table")).to_have_value("Radio")
            expect(page.locator("#readings tbody tr")).to_have_count(2)
        dashboard.click()
        expect(page.locator("#cards [data-slot-id]")).to_have_count(len(devices))
        page.screenshot(path=str(screenshot))
        after = traffic()
        if (after != before or {action for action in actions} != {"read"}
                or any(group[-1].disconnected.is_set() for group, _, _ in devices)
                or urlsplit(page.url).netloc != urlsplit(address).netloc):
            raise RuntimeError("Browsing the installed local dashboard changed collection or left the app")
    return {"wlc_cards_opened": len(ids), "ssh_logins_before_after": [before[0], after[0]],
            "cli_commands_before_after": [before[1], after[1]], "actions": sorted(set(actions)),
            "start_stop_handoff_requests": 0, "active_sessions_retained": len(devices)}


def verify(entry, report, wait_for_refresh=False, browser_dashboard=False):
    with tempfile.TemporaryDirectory(prefix="awqm-device-ui-") as temp, ExitStack() as stack:
        modes = ("allowed", "denied", "user", "allowed", "allowed", "allowed")
        devices = [stack.enter_context(controller(host, mode)) for host, mode in zip(HOSTS, modes, strict=True)]
        ids = [f"WLC-{index}" for index in range(1, len(devices) + 1)]
        sessions, change_key, first = devices[0]
        root = Path(temp)
        profile = root / "user"
        profile.mkdir()
        capture = root / "browser-url"
        handler = Path(__file__).with_name("installed_app_validation.py").resolve()
        env = dict(os.environ, LOCALAPPDATA=str(profile), USERPROFILE=str(profile), AWQM_CAPTURE_FILE=str(capture),
                   BROWSER=f'"{Path(sys.executable).as_posix()}" "{handler.as_posix()}" --capture %s')
        with running(entry, env) as (proc, hwnd):
            call = browser_api(capture)
            if any(s["profile"] for s in read(call)["slots"]):
                raise RuntimeError("Fresh setup already contains a profile")
            configure(call, "deliberately-incorrect-fixture-password", start=True)
            wait_for("Invalid credential did not stop the batch",
                     lambda: slot(call)["test_status"] == "auth_failed" and slot(call, "WLC-2")["test_status"] == "skipped")
            if len(sessions) != 1 or sessions[0].attempts != [USER] or any(device[0] for device in devices[1:]):
                raise RuntimeError("Failed common credential was used more than once")
            configure(call, PASSWORD, start=True)
            def identified():
                state = read(call)
                return (not state["testing"] and [row["id"] for row in state["slots"]] == ids
                        and all(row["test_status"] == "success" and row["hostname_status"] == "confirmed"
                                and row["hostname"] == device[2]["name"] and row["hostname_checked_at"]
                                for row, device in zip(state["slots"], devices)))
            wait_for("Not all devices returned their hostname", identified)
            call({"action":"start_all"})  # repeated clicks preserve healthy sessions
            monitors = [collected(attempts, int(index == 0), "A registered WLC did not collect")
                        for index, (attempts, _, _) in enumerate(devices)]
            monitor = monitors[0]
            for id, mode, session in zip(ids, modes, monitors, strict=True):
                wait_for("A registered WLC did not provide observations", lambda: read(call, id)["table"]["total"] == 1)
                current = slot(call, id)
                sources = {item["command"]: item for item in current["sources"]}
                for metric, command, expected in (("cpu", "show cpuload", 20),
                                                  ("active_connections", "show ap association", 8)):
                    observed = sources[command]["last_success_at"]
                    if not observed or current["summary"][metric] != {
                            "value": expected, "observed_at": observed, "status": "current"}:
                        raise RuntimeError("Installed summary differs from the completed fixture command")
                results = read(call, id, "명령 결과")["table"]["rows"]
                if [(r[0], r[1]) for r in results] != [(name, "조회 성공") for name in READ_ONLY_COMMANDS]:
                    raise RuntimeError("Expected every command after the pager to succeed on the same session")
                radios = read(call, id, "Radio")["table"]["rows"]
                if {r[6] for r in radios} != {"-94", "-96"} or len(radios) != 2:
                    raise RuntimeError("Radio measurements from both pages did not reach the dashboard")
                if session.paging_disabled != (mode == "allowed") or bool(session.page_advances) != (mode != "allowed"):
                    raise RuntimeError("Unexpected paging setup or continuation on the SSH session")
            counts = {}
            for table, expected in (("AP", 1), ("Radio", 2), ("SSID / BSSID", 4)):
                wait_for("Wrong row count: " + table,
                         lambda: read(call, "WLC-1", table)["table"]["total"] == expected)
                counts[table] = expected
            navigation = (verify_dashboard_browser(capture, devices, ids, report.with_suffix(".png"))
                          if browser_dashboard else None)
            if wait_for_refresh:
                # Only the third controller drops its persistent session during the next CPU poll.
                completed_radios = monitor.commands.count(RADIO_COMMAND)
                devices[2][2].update(name="reconnected-third", drop_next_cpu=True)
                # No browser requests during this wait; closing a tab cannot stop collection.
                wait_for("Periodic radio observations did not refresh without browser polling",
                         lambda: monitor.commands.count(RADIO_COMMAND) > completed_radios, timeout=80)
                if monitor.commands.count("show ap database long") != 1:
                    raise RuntimeError("Full AP inventory repeated during the first minute")
                try:
                    wait_for("Third controller did not reconnect independently",
                             lambda: len(devices[2][0]) >= 2, timeout=45)
                except TimeoutError:
                    failed = slot(call, ids[2])
                    raise RuntimeError("Reconnect verification failed: " + str((
                        failed["status"], failed["test_status"], failed["cli"], failed["observation"],
                        failed["current_command"], bool(failed["retry_at"]), len(devices[2][0]),
                        devices[2][2].get("drop_next_cpu", False)))) from None
                monitors[2] = collected(devices[2][0], 1, "Recovery did not resume all readings")
                wait_for("Recovered identity did not reach the dashboard",
                         lambda: slot(call, ids[2])["hostname"] == "reconnected-third")
                if [len(device[0]) for device in devices] != [2,1,2,1,1,1]:
                    raise RuntimeError("A healthy device reconnected when its peer disconnected")
            for id in ids:
                call({"action":"stop","id":id})
            if not all(session.disconnected.wait(5) for session in monitors):
                raise RuntimeError("Stopping monitoring did not close SSH")
            # Report only the fixed categorical ownership state if teardown
            # fails. Never write profile data, host keys or credentials.
            def drained():
                ownership = read(call)["local_ownership"]
                if ownership == "close_unconfirmed":
                    raise RuntimeError("Stopped WLC owner: close_unconfirmed")
                return ownership == "idle"
            wait_for("Stopped WLC owner did not drain", drained)
            state = read(call)
            if state["account"] != {"username":USER,"has_password":True,"remember":False}:
                raise RuntimeError("Unexpected session-only shared-account state")
            call({"action":"interval","seconds":120})
        capture.unlink(missing_ok=True)
        with running(entry, env) as (proc, hwnd):
            call = browser_api(capture)
            state = read(call)
            if state["interval"] != 120 or state["account"] != {"username":USER,"has_password":False,"remember":False}:
                raise RuntimeError("Local settings did not survive restart")
            for id, host, (attempts, _, expected) in zip(ids, HOSTS, devices):
                item = slot(call, id)
                if (item["profile"]["host"] != host or item["hostname"] != expected["name"]
                        or not item["hostname_checked_at"] or item["hostname_status"] != "cached"):
                    raise RuntimeError("Trusted hostname, address or time did not persist")
                if len(attempts) != 1 + int(id == ids[0]) + int(wait_for_refresh and id == ids[2]):
                    raise RuntimeError("Unexpected automatic SSH connection on restart")
            configure(call, PASSWORD, remember=True)
            first["name"] = "renamed-fixture"
            call({"action":"test_one", "id":ids[0]})
            probed(sessions, 2)
            wait_for("Reconnection did not pick up the new name",
                     lambda: not read(call)["testing"] and slot(call)["hostname"] == first["name"])
            devices[-2][2]["deny_cli"] = True
            call({"action":"test_one", "id":ids[-2]})
            def cli_refused():
                item = slot(call, ids[-2])
                return (not read(call)["testing"] and item["status"] == "CLI 열기 실패" and item["cli"].startswith("CLI 열기 실패") and item["can_start"]
                        and item["test_status"] != "success" and not devices[-2][0][-1].commands)
            wait_for("CLI refusal was not reported separately", cli_refused)
            devices[-1][2]["deny_name"] = True
            call({"action":"test_one", "id":ids[-1]})
            def lookup_refused():
                item = slot(call, ids[-1])
                return (not read(call)["testing"] and item["test_status"] == "success" and item["can_start"]
                        and item["hostname_status"] == "permission_denied"
                        and item["hostname"] == devices[-1][2]["name"])
            wait_for("Name lookup failure was not separate from CLI availability", lookup_refused)
        capture.unlink(missing_ok=True)
        change_key()
        devices[-2][2]["deny_cli"] = False
        devices[-1][2]["deny_name"] = False
        with running(entry, env) as (proc, hwnd):
            call = browser_api(capture)
            if read(call)["account"] != {"username":USER,"has_password":True,"remember":True}:
                raise RuntimeError("Remembered shared account did not survive restart")
            call({"action":"test_all"})
            mismatch = wait_for("Changed key did not produce a localized mismatch",
                                lambda: (s if (s := slot(call))["test_status"] == "key_changed" else None))
            if ("비밀번호 전송 전" not in mismatch["connection"] or mismatch["cli"] != "미실행"
                    or mismatch["hostname"] is not None):
                raise RuntimeError("Mismatch did not explain that authentication and commands were stopped")
            wait_for("Changed-key connection did not close", lambda: len(sessions) == 4 and sessions[3].disconnected.is_set())
            rejected = sessions[3]
            if rejected.attempts or rejected.shell_requests or rejected.commands:
                raise RuntimeError("Changed key reached authentication or a device command")
            def remaining_identified():
                state = read(call)
                return (not state["testing"] and state["slots"][0]["test_status"] == "key_changed"
                        and all(item["test_status"] == "success" and item["hostname_status"] == "confirmed"
                                for item in state["slots"][1:]))
            wait_for("A changed key prevented another registered WLC from being queried", remaining_identified)
            for attempts, _, _ in devices[1:]:
                probed(attempts, len(attempts) - 1)
            if [len(attempts) for attempts, _, _ in devices] != [4, 2, 2 + int(wait_for_refresh), 2, 3, 3]:
                raise RuntimeError("Unexpected SSH connection")
            for session_index, scenario in enumerate(("unknown_note", "matching_total", "mismatched_total"), start=2):
                check_packaged_radio_blocks(call, capture, ids[3], devices[3][2], scenario=scenario)
                session = collected(devices[3][0], session_index, "Private view did not complete one collection")
                if not session.disconnected.wait(5):
                    raise RuntimeError("Private field view retained its fixture SSH connection")
        database = profile / "AWQM" / "desktop" / "devices.sqlite3"
        with closing(sqlite3.connect(database.resolve(strict=True).as_uri() + "?mode=ro", uri=True)) as db:
            credentials = db.execute("SELECT id, credential IS NOT NULL FROM profiles ORDER BY id").fetchall()
            common_count = db.execute("SELECT COUNT(*) FROM shared_account WHERE credential IS NOT NULL").fetchone()[0]
        if credentials != [(id, 0) for id in ids] or common_count != 1:
            raise RuntimeError("Expected exactly one protected common credential and no per-WLC credentials")
        if any(PASSWORD.encode() in p.read_bytes() for p in profile.rglob("*") if p.is_file()):
            raise RuntimeError("Password persisted in the user profile")
        result = {"fixture":"six loopback SSH controllers", "registered_and_queried":len(ids), "single_click_single_login":True,
                  "only_disconnected_controller_reconnected":wait_for_refresh,
                  "bare_star_prompt":True, "hostname_retained_after_restart":True, "renamed_hostname_refreshed":True,
                  "cli_rejection_and_hostname_denial_distinguished":True, "changed_key_hides_old_name":True, "application":entry.name,
                  "sessions_disabling_paging":modes.count("allowed"), "pager_after_denied_setup":True,
                  "user_mode_pager_without_setup":True, "radio_rows_across_page_boundary":2,
                  "tables":counts, "web_direct_settings":True, "same_key_after_restart":True,
                  "common_account_and_profiles_persisted":True, "interval_persisted":True,
                  "session_password_forgotten":True, "auth_failure_halts_remaining_logins":True,
                  "unchanged_devices_queried_after_key_change":len(devices) - 1,
                  "changed_key_status":mismatch["status"], "changed_key_authentication_attempts":len(rejected.attempts),
                  "changed_key_device_commands":len(rejected.commands), "private_table_preview_verified":True,
                  "counted_radio_blocks_verified":True, "radio_total_mismatch_verified":True,
                  "stop_closed_connection":True, "local_owner_drain_verified":True,
                  "periodic_refresh_without_browser_polling":wait_for_refresh,
                  "stored_common_password_blobs":common_count}
        result["completed_metrics_per_controller"] = {"cpu": 20, "active_connections": 8}
        if navigation is not None:
            result["dashboard_navigation"] = navigation
        if entry.suffix.lower() == ".exe":
            with entry.open("rb") as application:
                result["application_sha256"] = hashlib.file_digest(application, "sha256").hexdigest()
        report.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        # The UTF-8 evidence file retains localized text. Escaped ASCII stdout also
        # works on hosted Windows consoles redirected through legacy code pages.
        print(json.dumps(result, ensure_ascii=True))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("application", type=Path)
    parser.add_argument("report", type=Path)
    parser.add_argument("--wait-for-refresh", action="store_true")
    parser.add_argument("--browser-dashboard", action="store_true", help="open the installed local dashboard in Microsoft Edge")
    args = parser.parse_args()
    try:
        verify(args.application.resolve(strict=True), args.report, args.wait_for_refresh, args.browser_dashboard)
    except Exception:
        import traceback
        args.report.with_suffix(".error.txt").write_text(traceback.format_exc(), encoding="utf-8")
        raise
