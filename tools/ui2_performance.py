"""Supplement the existing Windows qualification tools with comparable per-stage measurements.

Run the same driver against each clean checkout using PYTHONPATH=<checkout>. Inputs are synthetic.
The native Windows job accounts for Python and its descendants, including Chromium.
"""
import argparse
import ctypes
from ctypes import wintypes
from collections import Counter
import hashlib
import json
import math
import msvcrt
import os
import platform
import sqlite3
import statistics
import subprocess
import sys
import threading
import time
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit

import win32api
import win32job

from awqm.diagnostic_view import DiagnosticView
from awqm.storage import Store
from tools import retained_validation, scale_validation


def distribution(samples):
    ordered = sorted(samples)
    if not ordered:
        return {"samples": 0, "p50_seconds": None, "p95_seconds": None}
    return {
        "samples": len(ordered),
        "p50_seconds": round(statistics.median(ordered), 6),
        "p95_seconds": round(ordered[math.ceil(len(ordered) * .95) - 1], 6),
    }


def disk_footprint(root):
    """Measure file lengths and NTFS allocated bytes on the fixture volume."""
    class FileStandardInfo(ctypes.Structure):
        _fields_ = [("AllocationSize", ctypes.c_longlong), ("EndOfFile", ctypes.c_longlong),
                    ("NumberOfLinks", wintypes.DWORD), ("DeletePending", ctypes.c_byte), ("Directory", ctypes.c_byte)]

    query = ctypes.WinDLL("kernel32", use_last_error=True).GetFileInformationByHandleEx
    query.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    query.restype = wintypes.BOOL
    logical = allocated = count = 0
    for path in root.rglob("*"):
        if path.is_file():
            with path.open("rb") as stream:
                info = FileStandardInfo()
                if not query(msvcrt.get_osfhandle(stream.fileno()), 1, ctypes.byref(info), ctypes.sizeof(info)):
                    raise ctypes.WinError(ctypes.get_last_error())
                count += 1
                logical += info.EndOfFile
                allocated += info.AllocationSize
    return {"files":count, "file_length_bytes":logical, "allocated_bytes":allocated}


def resource_totals(job):
    usage = win32job.QueryInformationJobObject(job, win32job.JobObjectBasicAndIoAccountingInformation)
    limits = win32job.QueryInformationJobObject(job, win32job.JobObjectExtendedLimitInformation)
    basic, io = usage["BasicInfo"], usage["IoInfo"]
    return {
        "processes": basic["TotalProcesses"],
        "cpu_seconds": (basic["TotalUserTime"] + basic["TotalKernelTime"]) / 10_000_000,
        "peak_committed_bytes": limits["PeakJobMemoryUsed"],
        "io_read_bytes": io["ReadTransferCount"],
        "io_write_bytes": io["WriteTransferCount"],
    }


def time_call(original, samples):
    def measured(*args, **kwargs):
        start = time.perf_counter()
        try:
            return original(*args, **kwargs)
        finally:
            samples.append(time.perf_counter() - start)
    return measured


def writer_lock_trial(root):
    """Measure acquisition of SQLite's write reservation with and without a second writer."""
    db = root / "lock-fixture.sqlite3"
    with sqlite3.connect(db) as c:
        c.execute("PRAGMA journal_mode=WAL")
        c.execute("CREATE TABLE fixture(value INTEGER)")
    def sample(contended):
        ready = threading.Event()
        go = threading.Event()
        def hold():
            with sqlite3.connect(db) as other:
                other.execute("BEGIN IMMEDIATE")
                ready.set()
                if go.wait(5):
                    time.sleep(.05)
                other.rollback()
        thread = None
        if contended:
            thread = threading.Thread(target=hold)
            thread.start()
            if not ready.wait(5):
                raise RuntimeError("synthetic competing writer failed to acquire its lock")
        try:
            with sqlite3.connect(db, timeout=5) as writer:
                go.set()
                start = time.perf_counter()
                writer.execute("BEGIN IMMEDIATE")
                elapsed = time.perf_counter() - start
                writer.rollback()
                return elapsed
        finally:
            go.set()
            if thread is not None:
                thread.join(6)
    return {name: distribution([sample(contended) for _ in range(12)])
            for name, contended in (("uncontended", False), ("induced_50ms", True))}


def capacity(root):
    reads, writes = [], []
    with patch.object(DiagnosticView, "page", time_call(DiagnosticView.page, reads)), \
         patch.object(Store, "_save_observations", time_call(Store._save_observations, writes)):
        result = scale_validation.scale_test(root / "capacity")
    return {**result, "page_latency": distribution(reads), "store_write_latency": distribution(writes),
            "sqlite_write_lock_trial": writer_lock_trial(root)}


def browser(root):
    from playwright.async_api import Browser
    from tools import browser_load_validation as harness
    times = []
    requests = Counter()
    create_context = Browser.new_context

    def count_request(request):
        path = urlsplit(request.url).path
        if path.startswith("/api/"):
            # All IDs/queries remain outside the report.
            requests[path.split("/", 3)[2]] += 1

    async def measured_context(*args, **kwargs):
        context = await create_context(*args, **kwargs)
        context.on("request", count_request)
        return context

    render = harness.render_read
    async def measured(page, url, query):
        start, end = await render(page, url, query)
        times.append(end-start)
        return start, end
    with patch.object(Browser, "new_context", measured_context), \
         patch.object(harness, "render_read", measured), \
         patch.object(sys, "argv", [str(__file__), "--output", str(root / "browser"), "--active-collection"]):
        status = harness.main()
    result = json.loads((root / "browser/browser-load-result.json").read_text(encoding="utf8"))
    result["all_render_latency"] = distribution(times)
    result["api_requests"] = dict(sorted(requests.items()))
    if status:
        result["result"] = "fail"
    return result


def compare_retained(fixture):
    """Use the same generated history when exercising each checkout's actual query implementation."""
    metadata = json.loads((fixture / "retained-result.json").read_text(encoding="utf8"))
    count = retained_validation.FULL
    if (metadata.get("kind") != "synthetic_retained_history_read_benchmark"
            or metadata.get("fixture_rows") != retained_validation.expected(count)
            or not metadata.get("full_cardinality")
            or metadata.get("result") != "pass"):
        raise ValueError("expected a completed full-size synthetic retained fixture")
    store = Store(fixture / "data", mode="diagnostic", recover=False)
    rows = store.snapshot()["radios"]
    times = {r["observed_at"] for r in rows}
    if (len(rows) != count or len(times) != 1 or
            any(not r["radio_id"].startswith("retained-fixture:") for r in rows)):
        raise RuntimeError("fixture latest catalog no longer matches the benchmark")
    end = int(times.pop())
    view = DiagnosticView(store, lambda: end, key=b"retained-validation-only")
    view.publish({}, [])
    out = {}
    for resolution, window, step, limit in (
        ("raw", 86400, 60, 3), ("5m", 30*86400, 300, 5), ("1h", 365*86400, 3600, 5)
    ):
        samples = []
        for n in (1, count//4, count//2, count*3//4, count):
            rid = retained_validation.radio(n, end).radio_id
            token = view.token(rid)
            start = time.perf_counter()
            page = view.history(token, end-window, end, resolution)
            wire = json.dumps(page, ensure_ascii=False, allow_nan=False)
            samples.append(time.perf_counter()-start)
            stamp, value = ("observed_at", "utilization") if resolution == "raw" else ("bucket", "utilization_avg")
            if (page["count"] != window//step or len(page["rows"]) != window//step or page["truncated"]
                    or rid in wire or (resolution != "raw" and page["coverage"]["valid_samples"] != window//60)
                    or any(row[stamp] != end-window+i*step or row[value] != 40
                           or row["source"] != retained_validation.SOURCE for i,row in enumerate(page["rows"]))):
                raise RuntimeError("retained history no longer preserves coverage, provenance, values and masking")
        stats = distribution(samples)
        out[resolution] = {**stats, "rows_per_query": window//step, "pass": stats["p95_seconds"] <= limit}
    return {"result": "pass" if all(info["pass"] for info in out.values()) else "fail",
            "schema_fixture_rows": metadata["fixture_rows"], "source_generation_bytes": metadata["data_bytes"],
            "retained_files_on_volume": disk_footprint(fixture / "data"),
            "history": out, "ingestion_or_cold_cache_claim": False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("trial", choices=("capacity", "browser", "cadence", "retained-read", "local"))
    parser.add_argument("--output", type=Path, required=True, help="new evidence directory")
    parser.add_argument("--retained-fixture", type=Path)
    args = parser.parse_args()
    if (args.trial == "retained-read") != (args.retained_fixture is not None):
        parser.error("--retained-fixture is required only for retained-read")
    root = args.output.resolve()
    root.mkdir(parents=True, exist_ok=False)
    checkout = Path(scale_validation.__file__).resolve().parents[1]
    source = subprocess.check_output(["git", "-C", checkout, "rev-parse", "HEAD"], text=True).strip()
    dirty = subprocess.check_output(["git", "-C", checkout, "status", "--short", "--untracked-files=no"], text=True)
    driver = Path(__file__).resolve()
    hashes = {p.name: hashlib.sha256(p.read_bytes()).hexdigest()
              for p in (driver, driver.with_name("ui2_local_scale.py")) if p.is_file()}
    report = {"checkout_sha": source, "tracked_changes": dirty.splitlines(), "driver_sha256": hashes,
              "system": platform.platform(), "python": sys.version,
              "sqlite": sqlite3.sqlite_version, "logical_processors": os.cpu_count(),
              "trial": args.trial, "fixture": "synthetic", "result": "incomplete"}
    job = win32job.CreateJobObject(None, "")
    win32job.AssignProcessToJobObject(job, win32api.GetCurrentProcess())
    start = time.perf_counter()
    try:
        if args.trial == "capacity":
            measurements = capacity(root)
        elif args.trial == "browser":
            measurements = browser(root)
        elif args.trial == "local":
            if __package__:
                from .ui2_local_scale import trial
            else:
                from ui2_local_scale import trial
            measurements = trial(distribution, time_call, disk_footprint)
        elif args.trial == "cadence":
            from tools.cadence_validation import cadence_test
            measurements = cadence_test(root / "cadence")
        else:
            measurements = compare_retained(args.retained_fixture.resolve())
        report.update(measurements=measurements, result=measurements["result"])
    finally:
        elapsed = time.perf_counter() - start
        report["elapsed_seconds"] = round(elapsed, 6)
        report["windows_process_tree"] = resource_totals(job)
        report["output_footprint"] = disk_footprint(root)
        (root / "performance.json").write_text(json.dumps(report, indent=2, allow_nan=False), encoding="utf8")
    return 0 if report["result"] == "pass" else 1


if __name__ == "__main__":
    raise SystemExit(main())
