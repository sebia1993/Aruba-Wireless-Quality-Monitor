"""Privacy-safe internal telemetry for suppressed non-fatal exceptions.

Only static code location names, exception class names, counts, and timestamps
are recorded. Never record exception message text, credentials, request bodies,
tokens, IP addresses, or raw CLI output.
"""
import logging
import threading
import time

_LOGGER = logging.getLogger("awqm.diagnostics")
_MAX_ENTRIES = 256
_LOCK = threading.Lock()
_COUNTERS: dict[tuple[str, str], dict] = {}


def record_suppressed_exception(location: str, exc: BaseException) -> dict:
    """Record a non-identifying counter entry for a suppressed exception."""
    loc = str(location or "unknown")[:128]
    exc_type = type(exc).__name__
    now = int(time.time())
    key = (loc, exc_type)
    with _LOCK:
        entry = _COUNTERS.get(key)
        if entry is None:
            if len(_COUNTERS) >= _MAX_ENTRIES:
                oldest = min(_COUNTERS.items(), key=lambda item: item[1]["last_at"])[0]
                del _COUNTERS[oldest]
            entry = {"location": loc, "exception_type": exc_type, "count": 0, "last_at": now}
            _COUNTERS[key] = entry
        entry["count"] += 1
        entry["last_at"] = now
        snapshot = dict(entry)
    _LOGGER.debug(
        "suppressed_exception location=%s type=%s count=%d",
        snapshot["location"],
        snapshot["exception_type"],
        snapshot["count"],
    )
    return snapshot


def suppressed_exception_snapshot() -> dict:
    """Return a JSON-safe, privacy-safe copy of suppressed exception counters."""
    with _LOCK:
        entries = sorted(
            (dict(item) for item in _COUNTERS.values()),
            key=lambda item: (item["location"], item["exception_type"]),
        )
        total = sum(item["count"] for item in entries)
    return {"total": total, "entries": entries}


def reset_suppressed_exceptions() -> None:
    """Clear accumulated suppressed-exception counters (primarily for tests)."""
    with _LOCK:
        _COUNTERS.clear()
