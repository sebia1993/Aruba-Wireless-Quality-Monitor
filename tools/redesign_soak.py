"""§8.3. Exercise real Desktop collection against in-memory SSH fixtures only.

Use --seconds 86400 --interval 60 --sessions 2 --output soak.json for acceptance.
Only a full uninterrupted day qualifies. Keep this test separate from the shorter
Windows job. The companion JSONL file records samples even if a run stops early.
"""
from argparse import ArgumentParser
from collections import Counter
from contextlib import ExitStack, closing
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import tempfile
import threading
import time
from types import SimpleNamespace
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from awqm.health_metrics import process_usage
from awqm.ssh_shell import ShellSession
from awqm.storage import ObservationDiskProtection
from tools.redesign_performance import Activity, VIEWPORT, metadata
from tools.ui2_local_scale import collected, local_server, paint, wire_counts
from tools.ui3_performance import TIMERS

DAY = 86400


class ScheduledWork:
    """Count collector rounds, mock CLI invocations and protected concurrency separately."""
    def __init__(self, stack, monitor):
        self.lock = threading.Lock()
        self.started, self.live, self.peak = Counter(), Counter(), Counter()
        self.limit = monitor._max_concurrent_polls
        acquire, release = monitor._acquire_poll_slot, monitor._release_poll_slot
        command = ShellSession.run_response

        def enter(stopped):
            if not acquire(stopped):
                return False
            self.track("poll", 1)
            return True

        def leave():
            self.track("poll", -1)
            release()

        def cli(session, *args, **kwargs):
            self.track("cli", 1)
            try:
                return command(session, *args, **kwargs)
            finally:
                self.track("cli", -1)

        stack.enter_context(patch.object(monitor, "_acquire_poll_slot", enter))
        stack.enter_context(patch.object(monitor, "_release_poll_slot", leave))
        stack.enter_context(patch.object(ShellSession, "run_response", cli))

    def track(self, kind, amount):
        with self.lock:
            self.live[kind] += amount
            if amount > 0:
                self.started[kind] += 1
            self.peak[kind] = max(self.peak[kind], self.live[kind])

    def state(self):
        with self.lock:
            return {"started": dict(self.started), "live": dict(self.live), "peak": dict(self.peak),
                    "poll_limit": self.limit, "actual_device_commands": 0}


def wait_for_collection(devices, prior=0):
    devices.dispatch({"action": "quiet_collection", "enabled": False})
    devices.dispatch({"action": "start_all"})
    deadline = time.monotonic() + 90
    view = devices.operations.diagnostics.view()
    while time.monotonic() < deadline:
        states = collected(devices)
        ready = all(sources.get("show ap radio-summary") == ["parsed", 1000]
                    for _, sources in states.values())
        if ready:
            with view.lock:
                if (len(view.rows) == 4000 and len(set(view.ap_index.values())) == 2000
                        and all(r["observed_at"] > prior for r in view.rows)):
                    return
        time.sleep(.2)
    raise RuntimeError("Scheduled fixture publication incomplete")


def await_disk_recovery(diag):
    """Inject the disk guard reading under the diagnostic lock, without filling a disk."""
    with diag._lock:
        with patch.object(diag, "_usage", lambda _: SimpleNamespace(total=500*2**30, free=0)):
            try:
                diag.check_ready()
            except ObservationDiskProtection:
                assert diag.history_storage() == {"suspended": True, "reason": "disk_low"}
            else:
                raise AssertionError("Publication failed to stop at the disk guard")
        diag.check_ready()
        assert not diag.history_storage()["suspended"]


def persisted(root):
    """Use read-only SQL to avoid growing client-side memory with a day of raw rows."""
    with closing(sqlite3.connect((root / "core.db").as_uri()+"?mode=ro", uri=True)) as db:
        assert db.execute("PRAGMA quick_check").fetchall() == [("ok",)]
        assert db.execute("SELECT count(*) FROM pending").fetchone()[0] == 0
        n, first, last = db.execute("SELECT count(*),min(observed_at),max(observed_at) FROM latest").fetchone()
        assert n == 4000
    return {"radios": n, "oldest": first, "newest": last, "pending": 0, "quick_check": "ok"}


def process_state():
    rss, handles = process_usage()
    if rss is None and os.name == "posix":
        rss = int(subprocess.check_output(["ps", "-o", "rss=", "-p", str(os.getpid())]))*1024
    return {"rss_bytes": rss, "handles": handles, "threads": threading.active_count()}


class Session:
    def __init__(self, browser, url, token):
        self.activity = Activity()
        self.page = page = browser.new_page(viewport=VIEWPORT)
        self.activity.bind(page)
        page.set_default_timeout(12000)
        page.add_init_script(TIMERS)
        self.cdp = page.context.new_cdp_session(page)
        page.goto(url+"/#settings="+token)
        expect(page.locator('[data-focus-key="kpi-radios"] strong')).to_have_text("4,000")
        expect(page.locator('[data-focus-key="kpi-ap"] strong')).to_have_text("2,000")

    def observe(self):
        self.page.locator("#nav [data-view=observations]").click()
        # The current AP analysis intentionally defaults to review candidates.
        # This soak searches arbitrary APs in the full synthetic inventory,
        # including healthy AP 0001. Select the existing All AP scope rather
        # than changing the product's default or reducing the search workload.
        all_aps = self.page.get_by_role("button", name="전체 AP", exact=True)
        if all_aps.get_attribute("aria-pressed") != "true":
            all_aps.click()
        expect(all_aps).to_have_attribute("aria-pressed", "true")
        expect(self.page.locator('table[data-column-schema="obs-ap"] tbody tr').first).to_be_visible()

    def search(self, index):
        label = f"DEMO-AP-{index:04d}"
        self.page.locator("#obs-hub-query").fill(label)
        expect(self.page.locator('table[data-column-schema="obs-ap"] tbody [data-physical-ap]')).to_have_text([label])

    def diagnose(self):
        page = self.page
        go = page.locator("#nav [data-view=overview]")
        go.click()
        page.locator('.controller-card[data-controller="WLC-1"]').click()
        page.locator('[data-wlc-shortcut="diagnostics"]').click()
        expect(page.locator("#diag-wlc-filter")).to_have_value("WLC-1")
        go.click()
        expect(page.locator('.controller-card[data-controller="WLC-1"]')).to_be_visible()
        paint(page)
        self.activity.drain(page)

    def sample(self):
        # Exclude a transient second overview built in the background from the
        # retained-node count, while tracking queue depth and peaks separately.
        self.activity.drain(self.page)
        self.page.locator('#content:not([aria-busy=true]) .ui-kpi').first.wait_for(state="visible")
        # A periodic refresh can replace a KPI tree after the first paint.
        # Record its transient size as well as the retained tree after a quiet
        # interval. Fail if publication churn never allows the page to settle.
        transient = self.cdp.send("Memory.getDOMCounters")
        self.page.evaluate("""() => new Promise((resolve, reject) => {
            const root = document.querySelector('#content');
            let quiet;
            const observer = new MutationObserver(watch);
            function finish(ok) {
                observer.disconnect();
                clearTimeout(quiet);
                clearTimeout(limit);
                if (ok) resolve();
                else reject(new Error('Overview refresh did not settle'));
            }
            function watch() {
                clearTimeout(quiet);
                quiet = setTimeout(() => finish(true), 350);
            }
            const limit = setTimeout(() => finish(false), 6000);
            observer.observe(root, {childList:true, subtree:true});
            watch();
        })""")
        self.activity.drain(self.page)
        paint(self.page)
        self.cdp.send("HeapProfiler.collectGarbage")
        return {**self.activity.summary(), "before_settling": transient, **self.cdp.send("Memory.getDOMCounters"),
                "live_dom": self.page.locator("*").count(),
                "heap_bytes": int(self.cdp.send("Runtime.getHeapUsage")["usedSize"]),
                **self.page.evaluate("awqmProbeTimers()")}


def run(args, journal):
    result = {**metadata(), "seconds_requested": args.seconds, "interval": args.interval,
              "browser_contexts": args.sessions, "fixture": "four scheduled synthetic SSH sessions",
              "smoke_only": args.seconds < DAY, "pass": False}
    actions = {name: Counter() for name in ("observe", "search", "diagnose")}
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve() / "profile"
        with ExitStack() as stack, local_server(root) as (devices, wires, url, token):
            diag = devices.operations.diagnostics
            work = ScheduledWork(stack, devices.monitor)
            wait_for_collection(devices)
            result["poll_interval_seconds"] = devices.interval
            result["database_before"] = persisted(diag.root)
            with sync_playwright() as pw, pw.chromium.launch() as browser:
                result["chromium"] = browser.version
                sessions = [Session(browser, url, token) for _ in range(args.sessions)]

                def sample(phase):
                    with devices.monitor._lock:
                        slots = list(devices.monitor._slots.values())
                        queue = {"pending_sessions": sum(s.pending is not None for s in slots),
                                 "waiting_for_capacity": sum(s.waiting_for_capacity for s in slots)}
                    view = diag.view()
                    with view.lock:
                        stamps = [r["observed_at"] for r in view.rows]
                    row = {"phase": phase, "at": int(time.time()), "age_oldest": int(time.time())-min(stamps),
                           "radios": len(stamps), **process_state(), "collector": work.state(),
                           "queue": {**queue, "pending_writes": view.store.pending_count(),
                                     "pending_api": sum(len(s.activity.probe.live) for s in sessions)},
                           "synthetic_wire": wire_counts(wires), "sessions": [s.sample() for s in sessions]}
                    journal.write(json.dumps(row, separators=(",", ":"))+"\n")
                    journal.flush()
                    return row

                def switch(cycle):
                    for kind in actions:
                        operations = actions[kind]
                        before = work.state()["started"]
                        requests = sum(s.activity.probe.events.total() for s in sessions)
                        for s in sessions:
                            if kind == "search":
                                s.search(1+cycle%499)
                            else:
                                getattr(s, kind)()
                        after = work.state()["started"]
                        operations["actions"] += len(sessions)
                        operations["api_requests"] += sum(s.activity.probe.events.total() for s in sessions)-requests
                        operations["overlapping_scheduled_jobs"] += after["poll"]-before["poll"]
                        operations["overlapping_mock_cli"] += after["cli"]-before["cli"]
                        operations["actual_device_commands"] = 0

                result["cold"] = sample("initial cache")
                switch(0)
                switch(1)
                warm = result["warm"] = sample("warmed cache")
                started = time.monotonic()
                cycles = 0
                previous = started
                longest = 0
                oldest = 0
                while time.monotonic()-started < args.seconds:
                    target = min(started+args.seconds, started+(cycles+1)*args.interval)
                    seconds = max(0, target-time.monotonic())
                    sessions[0].page.wait_for_timeout(seconds*1000)
                    switch(cycles+2)
                    cycles += 1
                    latest = sample("steady")
                    now = time.monotonic()
                    longest = max(longest, now-previous)
                    oldest = max(oldest, latest["age_oldest"])
                    previous = now
                    if any(s["errors"] or s["oldest_seconds"] > 10 for s in latest["sessions"]):
                        raise RuntimeError("Unexpected request error or pending work")
                    if (latest["radios"] != 4000 or latest["collector"]["peak"]["poll"] > work.limit
                            or diag.history_storage()["suspended"]):
                        raise RuntimeError("Collector continuity or protection check failed")
                result.update(elapsed_seconds=round(previous-started, 3), cycles=cycles, last=latest,
                              max_sample_gap=round(longest, 3), oldest_radio_seconds=oldest,
                              operations=actions, process_rss_delta=latest["rss_bytes"]-warm["rss_bytes"])
                result["growth"] = [
                    {key: b[key]-a[key] for key in ("live_dom", "nodes", "jsEventListeners",
                                                   "intervals", "timeouts", "heap_bytes")}
                    for a, b in zip(warm["sessions"], latest["sessions"])]
                for s in sessions:
                    s.page.context.close()
            await_disk_recovery(diag)
            result["disk_guard_stop_and_recovery"] = True
            devices.dispatch({"action": "stop_all"})
        persisted_before_restart = result["database_at_shutdown"] = persisted(diag.root)
        # Observations use second precision. A restart less than a second
        # after a scheduled tick must still prove it wrote fresh rows.
        while int(time.time()) <= persisted_before_restart["newest"]:
            time.sleep(.1)
        with local_server(root) as (devices, _, _, _):
            wait_for_collection(devices, prior=persisted_before_restart["newest"])
            result["restart"] = persisted(devices.operations.diagnostics.root)
            devices.dispatch({"action": "stop_all"})
        assert result["restart"]["oldest"] > persisted_before_restart["newest"]
    # Reuse the warm-to-final browser growth bounds in tools.ui3_performance.
    result["growth_within_bounds"] = all(
        g["live_dom"] <= 100 and g["nodes"] <= 250 and g["jsEventListeners"] <= 20 and
        g["intervals"] <= 0 and g["timeouts"] <= 3 and g["heap_bytes"] <= 5*2**20 for g in result["growth"])
    result["continuity"] = (oldest <= 2*result["poll_interval_seconds"]+30 and
                            longest <= 2*args.interval+30 and cycles >= args.seconds//args.interval)
    result["pass"] = (args.seconds >= DAY and result["elapsed_seconds"] >= DAY and
                      result["growth_within_bounds"] and result["continuity"])
    return result


def main():
    parser = ArgumentParser()
    parser.add_argument("--seconds", type=int, default=DAY)
    parser.add_argument("--interval", type=int, default=60)
    parser.add_argument("--sessions", type=int, default=2)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if not 1 <= args.seconds <= 2*DAY or not 1 <= args.interval <= 60 or not 2 <= args.sessions <= 6:
        parser.error("Use 1–172800 seconds, a 1–60 second interval, and 2–6 browser contexts")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.with_suffix(".samples.jsonl").open("w", encoding="utf-8") as journal:
        result = run(args, journal)
    args.output.write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(json.dumps({k: result[k] for k in ("seconds_requested", "elapsed_seconds", "cycles", "growth_within_bounds",
                                                "continuity", "smoke_only", "pass")}))
    if args.seconds >= DAY and not result["pass"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
