"""Run and independently assess the approved v1.0.45 shortened synthetic trial.

The original redesign_soak runner owns both raw files and the 24-hour result.
This wrapper records a plan before launch and never edits the runner's output.
"""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import platform
import subprocess
import sys


BOUNDS = {"live_dom": 100, "nodes": 250, "jsEventListeners": 20, "intervals": 0,
          "timeouts": 3, "heap_bytes": 5 * 2**20}


def collection_progress(rows, max_age):
    def counts(r):
        started = r["collector"]["started"]
        return started["poll"], started["cli"], r["synthetic_wire"]["commands"]

    last_change = [rows[0]["at"]] * 3
    for a, b in zip(rows, rows[1:]):
        for i, (prior, current) in enumerate(zip(counts(a), counts(b))):
            if current < prior:
                return False
            if current > prior:
                last_change[i] = b["at"]
            elif b["at"] - last_change[i] > max_age:
                return False
    return all(b > a for a,b in zip(counts(rows[1]), counts(rows[-1])))


def evaluate(plan, raw, rows, *, exit_code, same_source):
    """Check the original runner gates plus continuity of its raw journal."""
    seconds, interval, contexts = (plan[k] for k in ("seconds_requested", "interval", "browser_contexts"))
    cycles = raw["cycles"]
    warm, final = raw["warm"]["sessions"], raw["last"]["sessions"]
    before, after = raw["database_at_shutdown"], raw["restart"]
    queues = ("pending_writes", "pending_api", "waiting_for_capacity", "pending_sessions")
    checks = {
        "source": (same_source and raw["sha"] == plan["sha"] and not raw["dirty"] and raw["synthetic"]
                   and not raw["field_verified"] and raw["physical_aps"] == 2000 and raw["radios"] == 4000),
        "plan": (14400 <= seconds <= 28800 and interval == 60 and contexts == 2 and
                 all(plan[k] == raw[k] for k in ("seconds_requested", "interval", "browser_contexts"))),
        "original_day_gate_unchanged": raw["smoke_only"] is True and raw["pass"] is False,
        "normal_exit": exit_code == 0,
        "duration": raw["elapsed_seconds"] >= seconds and cycles >= seconds // interval,
        "samples": (len(rows) == cycles + 2 and rows[:2] == [raw["cold"], raw["warm"]] and
                    rows[-1] == raw["last"] and all(r["phase"] == "steady" for r in rows[2:])),
        # Journal timestamps precede both browser drains. Compare to the
        # runner's post-drain monotonic clock, allowing for sampling latency.
        "continuity": (raw["continuity"] and raw["max_sample_gap"] <= 2*interval+30 and
                       abs(rows[-1]["at"]-rows[1]["at"]-raw["elapsed_seconds"]) <= 15 and
                       all(0 < b["at"]-a["at"] <= min(2*interval+30, raw["max_sample_gap"]+15)
                           for a,b in zip(rows[1:], rows[2:]))),
        "collection": all(r["radios"] == 4000 and 0 <= r["age_oldest"] <= 2*raw["poll_interval_seconds"]+30
                          and r["collector"]["peak"]["poll"] <= r["collector"]["poll_limit"]
                          and r["collector"]["actual_device_commands"] == 0 for r in rows),
        "synthetic_activity": collection_progress(rows, 2*raw["poll_interval_seconds"]+30),
        "queue": all(0 <= r["queue"][key] <= 4 for r in rows
                     for key in ("waiting_for_capacity", "pending_sessions")),
        "operations": all(raw["operations"][k]["actions"] == contexts*(cycles+2) and
                          raw["operations"][k]["actual_device_commands"] == 0
                          for k in ("observe", "search", "diagnose")),
        "requests": all(len(r["sessions"]) == contexts and all(
            not s["errors"] and s["oldest_seconds"] <= 10 for s in r["sessions"]) for r in rows),
        "growth": raw["growth_within_bounds"] and all(
            b[key]-a[key] <= limit for a,b in zip(warm, final) for key,limit in BOUNDS.items()),
        "storage": (raw["disk_guard_stop_and_recovery"] and after["oldest"] > before["newest"] and
                    all(db["pending"] == 0 and db["quick_check"] == "ok" and db["radios"] == 4000
                        for db in (raw["database_before"], before, after))),
    }
    return {"short_soak_accepted": all(checks.values()), "checks": checks, "cycles": cycles,
            "elapsed_seconds": raw["elapsed_seconds"], "samples": len(rows),
            "queue_peaks": {key: max(r["queue"][key] for r in rows) for key in queues},
            "max_outstanding": max(s["outstanding"] for r in rows for s in r["sessions"]),
            "max_sample_gap": raw["max_sample_gap"], "collector": rows[-1]["collector"]}


def source():
    def git(*args):
        return subprocess.check_output(["git", *args]).decode("utf-8").strip()
    return {"sha": git("rev-parse", "HEAD"), "tree": git("rev-parse", "HEAD^{tree}"),
            "dirty": bool(git("status", "--porcelain"))}


def save(path, record):
    with path.open("x", encoding="utf-8") as out:
        json.dump(record, out, indent=2)


def timestamp():
    return datetime.now(timezone.utc).isoformat()


def suspended_seconds():
    """Read Windows sleep time without changing power policy."""
    if sys.platform != "win32":
        return None
    import ctypes
    kernel = ctypes.windll.kernelbase
    elapsed, active = ctypes.c_ulonglong(), ctypes.c_ulonglong()
    kernel.QueryInterruptTimePrecise(ctypes.byref(elapsed))
    kernel.QueryUnbiasedInterruptTimePrecise(ctypes.byref(active))
    return (elapsed.value - active.value) / 10_000_000


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seconds", type=int, required=True)
    parser.add_argument("--directory", type=Path, required=True, help="new directory outside checkout")
    args = parser.parse_args()
    root = args.directory.resolve()
    origin = source()
    if (not 14400 <= args.seconds <= 28800 or origin["dirty"] or root.is_relative_to(Path.cwd())
            or sys.flags.optimize):
        parser.error("Use a clean source, assertions enabled and 14400–28800 seconds outside checkout")
    root.mkdir(parents=True)
    result, journal = root/"soak-short.json", root/"soak-short.samples.jsonl"
    command = [sys.executable, "-m", "tools.redesign_soak", "--seconds", str(args.seconds),
               "--interval", "60", "--sessions", "2", "--output", str(result)]
    plan = dict(origin, seconds_requested=args.seconds, interval=60, browser_contexts=2,
                start_utc=timestamp(), platform=platform.platform(), python=platform.python_version(),
                supervisor_pid=os.getpid(), command=command)
    plan["suspended_seconds"] = suspended_seconds()
    save(root/"plan.json", plan)
    record = dict(origin, short_soak_accepted=False, start_utc=plan["start_utc"], seconds_requested=args.seconds)
    try:
        with (root/"stdout.log").open("xb") as out, (root/"stderr.log").open("xb") as err:
            process = subprocess.Popen(command, stdout=out, stderr=err)
            try:
                save(root/"process.json", {"pid":process.pid, "launched_utc":timestamp()})
                while process.poll() is None:
                    try:
                        process.wait(timeout=60)
                    except subprocess.TimeoutExpired:
                        if source() != origin:
                            record["failure"] = "source_changed"
                            raise RuntimeError("Source changed during trial")
            finally:
                if process.poll() is None:
                    process.terminate()
                record.update(exit_code=process.wait(), end_utc=timestamp(), pid=process.pid)
        if process.returncode == 0:
            raw = json.loads(result.read_bytes())
            with journal.open(encoding="utf-8") as f:
                rows = [json.loads(line) for line in f]
            decision = evaluate(plan, raw, rows, exit_code=process.returncode, same_source=source()==origin)
            if plan["suspended_seconds"] is not None:
                record["sleep_seconds"] = round(suspended_seconds() - plan["suspended_seconds"], 3)
                decision["checks"]["no_sleep"] = abs(record["sleep_seconds"]) < 0.1
                decision["short_soak_accepted"] = all(decision["checks"].values())
            record.update(decision)
    finally:
        record["sha256"] = {p.name: hashlib.sha256(p.read_bytes()).hexdigest()
                            for p in (result, journal) if p.exists()}
        save(root/"short-soak-acceptance.json", record)
    print(json.dumps(record))
    return 0 if record["short_soak_accepted"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
