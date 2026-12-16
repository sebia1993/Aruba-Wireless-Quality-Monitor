"""Measure actual local collection, search and Chromium paint with four synthetic WLCs.

The transport supplies invented bytes. All slots, parsing, persistence, ownership
and both the desktop HTTP server and UI are the checked-out product's defaults.
"""
from collections import Counter
from contextlib import contextmanager
from pathlib import Path
import base64
import hashlib
import secrets
import tempfile
from threading import Thread
import time
from urllib.parse import urlsplit

from tools.command_browser import open_command_browser
from playwright.sync_api import expect, sync_playwright

from awqm.desktop_web import desktop_server
from awqm.device_profiles import Profiles
from awqm.device_web import DeviceWeb
from awqm.ssh_shell import ShellSession
from awqm.storage import Store
from unittest.mock import patch
from tools.aos810_replay_validation import Clock, InteractiveChannel, Transport
from tools.scale_validation import scale_fixtures

ROWS = {"show ap radio-summary": 1000, "show ap active details": 500,
        "show ap database long": 500, "show ap association": 5000, "show ap bss-table": 1000}
QUERIES = (1, 501, 1001, 1501, 500, 1000, 1500, 2000)


class FixtureWire(InteractiveChannel):
    def __init__(self, index, responses):
        prompt = f"(WLC-{index}) [md] # ".encode()
        replies = {}
        for cmd, body in responses.items():
            data = (cmd + "\r\n" + body.replace("\n", "\r\n") + "\r\n").encode() + prompt
            replies[cmd + "\n"] = [data[pos:pos+32768] for pos in range(0, len(data), 32768)]
        replies["no paging\n"] = [b"no paging\r\n" + prompt]
        super().__init__([prompt], replies)
        self.prompt = prompt

    def sendall(self, cmd):
        if cmd not in self.script and cmd.startswith("show "):
            self.script[cmd] = [cmd.strip().encode() + b"\r\n% Invalid input\r\n" + self.prompt]
        super().sendall(cmd)


@contextmanager
def local_server(root, *, extended=False):
    profiles = Profiles(root)
    if extended:
        # Only suites specifically exercising optional collection opt in.
        config = profiles.root / "config"
        config.mkdir(parents=True, exist_ok=True)
        (config / "runtime-scope.json").write_text(
            '{"version":1,"extended":true}', encoding="utf-8"
        )
    profiles.configure_shared("fixture", "fixture-synthetic", False, [f"192.0.2.{i}" for i in range(1,5)])
    replies = {}
    for i in range(1,5):
        replies[i] = dict(scale_fixtures(i), **{"show hostname": f"hostname is DEMO-WLC-{i}"})
    wires = []
    def connect(profile, password, *, stopped):
        index = int(profile.id.removeprefix("WLC-"))
        wire = FixtureWire(index, replies[index])
        wires.append(wire)
        clock = Clock()
        shell = ShellSession(Transport(wire), clock.now, clock.sleep)
        shell.open()
        # The synthetic transport replaces open_session, including its TOFU pin.
        digest = hashlib.sha256(("synthetic-" + profile.id).encode()).digest()
        shell.host_key_fingerprint = "SHA256:" + base64.b64encode(digest).decode().rstrip("=")
        with profiles._database() as db:
            db.execute("INSERT OR IGNORE INTO ssh_host_keys(host, port, fingerprint) VALUES (?,22,?)",
                       (profile.host, shell.host_key_fingerprint))
        return shell
    devices = DeviceWeb(profiles=profiles)
    devices.monitor._factory = connect
    token = secrets.token_hex(32)
    try:
        with desktop_server(0, settings_token=token, devices=devices) as server:
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                yield devices, wires, f"http://127.0.0.1:{server.server_port}", token
            finally:
                server.shutdown()
                thread.join()
    finally:
        devices.close()


def collected(devices):
    status = {}
    for i in range(1,5):
        state = devices.monitor.state(f"WLC-{i}")
        sources = {s["command"]: [s["status"], s["rows"]] for s in state.get("sources", ()) if s["command"] in ROWS}
        status[f"WLC-{i}"] = (state.get("status"), sources)
    return status


def wait_for_desktop_collection(devices, started, *, first_limit):
    """Assert each source by its own phase-relative fixture deadline."""
    offsets = {"show ap association": 1, "show ap bss-table": 2}
    observed = {}
    complete = {}
    while len(complete) < 4:
        elapsed = time.monotonic() - started
        states = collected(devices)
        for slot, (_, sources) in states.items():
            for command, count in ROWS.items():
                key = slot, command
                if key in observed:
                    continue
                limit = first_limit + offsets.get(command,0) * devices.interval
                if elapsed >= limit:
                    # Preserve the original deadline. Report fixture counters
                    # only, never the raw output or endpoint credentials.
                    state = devices.monitor.state(slot)
                    active = state.get("current_command")
                    prior = {cmd: seen for (owner, cmd), seen in observed.items() if owner == slot}
                    raise RuntimeError(
                        f"{slot} fixture {command} did not report {count} rows within {limit}s; "
                        f"elapsed={elapsed:.3f}, state={state.get('status')}, "
                        f"active={active if active in ROWS else bool(active)}, "
                        f"observed={sources.get(command)}, first_seen_seconds={prior}")
                if sources.get(command) == ["parsed", count]:
                    observed[key] = round(elapsed, 3)
            if all((slot, cmd) in observed for cmd in ROWS):
                complete.setdefault(slot, elapsed)
        if len(complete) < 4:
            time.sleep(.1)
    return complete


def wire_counts(wires):
    return {"sessions": len(wires), "commands": sum(len(w.sent) for w in wires)}


def paint(page):
    page.evaluate("() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)))")


def measure_view(browser, base, token, dimensions, zoom, unified, distribution):
    width, height = dimensions
    # Chromium viewport is expressed in CSS px; physical frame and device pixel ratio
    # model Windows browser display scaling without changing the host's display settings.
    ctx = browser.new_context(viewport={"width": round(width/zoom), "height": round(height/zoom)},
                              device_scale_factor=zoom)
    requests = Counter()
    def count(req):
        path = urlsplit(req.url).path
        if path.startswith("/api/"):
            requests[path] += 1
    ctx.on("request", count)
    try:
        page = ctx.new_page()
        page.set_default_timeout(20000)
        began = time.perf_counter()
        page.goto(base + ("/" if unified else "/devices") + "#settings=" + token)
        nav = "#nav" if unified else "#device-nav"
        page.locator(nav + " [data-view=observations]").click()
        open_command_browser(page)
        page.locator("#table").select_option("Radio")
        rows = page.locator("#readings tbody tr")
        expect(rows).to_have_count(100, timeout=20000)
        paint(page)
        startup = time.perf_counter() - began
        elapsed = []
        for idx in QUERIES:
            name = f"DEMO-AP-{idx:04d}"
            page.locator("#observation-query").fill(name)
            start = time.perf_counter()
            page.locator("#observation-search button[type=submit]").click()
            expect(rows).to_have_count(2)
            expect(rows.first).to_contain_text(name)
            paint(page)
            elapsed.append(time.perf_counter() - start)
        return {"frame_px":[width,height], "device_scale_factor":zoom, "css_viewport":page.viewport_size,
                "navigation_and_first_page_seconds":round(startup,6), "radio_search_paint":distribution(elapsed),
                "seconds": [round(s,6) for s in elapsed], "api_requests":dict(sorted(requests.items()))}
    finally:
        ctx.close()


def trial(distribution, time_call, disk_footprint):
    writes = []
    with patch.object(Store, "_save_observations", time_call(Store._save_observations, writes)):
        result = local_trial(distribution, disk_footprint)
    result["store_write_latency"] = distribution(writes)
    return result


def local_trial(distribution, disk_footprint):
    with tempfile.TemporaryDirectory(prefix="AWQM-UI2-local-scale-") as temp:
        root = Path(temp) / "profiles"
        with local_server(root) as (devices, wires, base, token):
            unified = hasattr(devices, "operations")
            started = time.monotonic()
            devices.dispatch({"action":"start_all"})
            wait_for_desktop_collection(devices,started,first_limit=70)
            status = collected(devices)
            collection_seconds = time.monotonic()-started
            diagnostics = getattr(getattr(devices,"operations",None),"diagnostics",None)
            if diagnostics:
                count = diagnostics.view().page()["total"]
                if count != 4000:
                    raise RuntimeError(f"local diagnostic radio coverage {count}/4000")
            before = wire_counts(wires)
            samples = []
            with sync_playwright() as pw:
                browser = pw.chromium.launch()
                try:
                    for dimensions in ((1366,768),(1920,1080)):
                        for zoom in (1.25,1.5):
                            samples.append(measure_view(browser, base, token, dimensions, zoom, unified, distribution))
                finally:
                    browser.close()
            after = wire_counts(wires)
            if after != before:
                raise RuntimeError(f"unexpected fixture activity while navigating: {before} -> {after}")
        recovered = None
        if diagnostics:
            reopened = DeviceWeb(profiles=Profiles(root))
            try:
                reader = reopened.operations.diagnostics
                page = reader.view().page()
                sample = page["rows"][0]
                at = sample["observed_at"]
                history = reader.view().history(sample["id"], at-60, at+1)
                if (page["total"] != 4000 or sample["freshness"] != "stale_or_unconfirmed"
                        or reader.status()["writer_active"] or history["count"] != 1):
                    raise RuntimeError("persisted local radio observations were not safely restored")
                recovered = {"radio_catalog":page["total"], "history_samples":history["count"],
                             "writer_active":False,"first_freshness":sample["freshness"]}
            finally:
                reopened.close()
        physical = disk_footprint(root)
        return {"result":"pass","shell":"unified" if unified else "legacy","local_collection_seconds":round(collection_seconds,6),
                "slots":status,"wire_before_ui":before,"wire_after_ui":after,"views":samples,
                "local_profile_footprint_after_close":physical,"reopened_local_history":recovered}
