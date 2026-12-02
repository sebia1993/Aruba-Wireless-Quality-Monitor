"""Short-lived local desktop capture storage. The writer never enters a public snapshot."""
from dataclasses import dataclass, field
from collections import deque
import re
import secrets
from threading import RLock, Timer
from time import monotonic
import unicodedata

from .cli_response import sanitize_diagnostics


RAW_LIMIT = 128 * 1024
TEXT_LIMIT = 128 * 1024
TABLE_LIMIT = 64 * 1024
TTL_SECONDS = 300
COMMANDS = frozenset(("show cpuload", "show ap radio-summary", "show ap database long",
                      "show ap active details", "show ap bss-table", "show ap association",
                      "show ap debug client-table", "show ap arm neighbors"))
TRANSPORT = frozenset(("complete", "timeout", "disconnected", "cancelled", "byte_limit",
                       "capture_limit", "pager_incomplete", "terminal_uncertain", "unavailable"))
STATUSES = frozenset(("parsed", "partial", "parse_error", "transport_error",
                      "permission_denied", "unsupported", "budget_deferred"))
VIEW_KEY = re.compile(r"[0-9a-f]{64}")


def _visible(text):
    """Render controls literally, including bidi controls and terminal escape introducers."""
    return "".join(ch if ch == "\n" or unicodedata.category(ch) not in {"Cc", "Cf", "Cs"}
                   else ascii(ch)[1:-1] for ch in text)


def _bounded_table(source):
    result = {"blocks": [], "truncated": False}
    if not isinstance(source, dict):
        return result
    remaining = TABLE_LIMIT
    blocks = source.get("blocks", [])
    if not isinstance(blocks, list):
        return result
    result["truncated"] = bool(source.get("truncated")) or len(blocks) > 16

    def cells(row):
        nonlocal remaining
        if not isinstance(row, (list, tuple)):
            return []
        if len(row) > 64:
            result["truncated"] = True
        values = []
        for cell in row[:64]:
            if remaining <= 0:
                result["truncated"] = True
                break
            text = cell if isinstance(cell, str) else ""
            size = min(remaining, 2048, len(text))
            result["truncated"] |= size < len(text)
            values.append(_visible(text[:size]))
            remaining -= size + 1
        return values

    for block in blocks[:16]:
        if not isinstance(block, dict):
            continue
        kind = block.get("kind")
        entry = {"kind": kind if kind in ("selected", "repeated", "separate", "rejected", "preview") else "selected",
                 "columns": cells(block.get("columns")), "rows": []}
        result["blocks"].append(entry)
        rows = block.get("rows", [])
        if isinstance(rows, (tuple, list)):
            result["truncated"] |= len(rows) > 256
            for row in rows[:256]:
                if remaining <= 0:
                    result["truncated"] = True
                    break
                entry["rows"].append(cells(row))
    return result


@dataclass
class _View:
    owner: str
    run_id: str
    expires: float
    timer: Timer
    entries: dict = field(default_factory=dict)
    discard_callbacks: set = field(default_factory=set)


class CaptureRun:
    def __init__(self, store, key, run_id):
        self._store, self._key, self.run_id = store, key, run_id

    def on_discard(self, callback):
        with self._store._lock:
            view = self._store._view(self._key, self.run_id)
            if view is None:
                callback()
            else:
                view.discard_callbacks.add(callback)

    def remove_discard_callback(self, callback):
        with self._store._lock:
            view = self._store._view(self._key, self.run_id)
            if view:
                view.discard_callbacks.discard(callback)

    def receive(self, command, *, raw, normalized, status, page_transitions, prompt_seen, truncated=False):
        with self._store._lock:
            entry = self._store._entry(self._key, self.run_id, command)
            if entry is None or status not in TRANSPORT or status == "unavailable":
                return
            entry.update(raw=bytes(raw[:RAW_LIMIT]), normalized=normalized[:TEXT_LIMIT], transport=status,
                         page_transitions=max(0, int(page_transitions)), prompt_seen=prompt_seen is True,
                         truncated=(truncated is True or status in ("capture_limit", "byte_limit") or len(raw) > RAW_LIMIT
                                    or len(normalized) > TEXT_LIMIT))

    def finish(self, command, normalized, parsed_table, diagnostics, *, status, preview_rows=None):
        with self._store._lock:
            entry = self._store._entry(self._key, self.run_id, command)
            if entry is None or not entry.get("transport"):
                return
            # Preview only the transport-attested text, including when a caller supplies a replacement.
            same_reply = normalized is None or normalized == entry["normalized"]
            # The transport's normalized prefix is authoritative on incomplete receives.
            if normalized and entry["transport"] == "complete":
                entry["normalized"] = normalized[:TEXT_LIMIT]
                entry["truncated"] |= len(normalized) > TEXT_LIMIT
            if (preview_rows is not None and same_reply and status in ("partial", "parse_error")
                    and entry["transport"] == "complete" and entry["prompt_seen"] and not entry["truncated"]
                    and diagnostics.get("command_key") == command and diagnostics.get("source_kind") in ("ssh", "synthetic")
                    and diagnostics.get("prompt_status") == "matched" and diagnostics.get("echo_status") != "mismatch"
                    and diagnostics.get("reason_code") not in ("CLI_RESPONSE_MIXED", "CLI_BOUNDARY_UNCONFIRMED")):
                preview = preview_rows(entry["normalized"])
                if preview is not None:
                    parsed_table = preview
            table = _bounded_table(parsed_table)
            entry.update(table=table, diagnostics=sanitize_diagnostics(diagnostics),
                         status=status if status in STATUSES else "parse_error",
                         truncated=entry["truncated"] or table["truncated"])

    def finalize_diagnostics(self, command, diagnostics):
        with self._store._lock:
            view = self._store._view(self._key, self.run_id)
            entry = view.entries.get(command) if view else None
            if entry and "status" in entry:
                entry["diagnostics"] = sanitize_diagnostics(diagnostics)


class CaptureStore:
    def __init__(self, *, ttl=TTL_SECONDS):
        self.ttl = ttl
        self._lock = RLock()
        self._views = {}
        self._revoked = deque(maxlen=512)
        self._closed = False

    def start(self, owner, key):
        if not isinstance(key, str) or not VIEW_KEY.fullmatch(key):
            raise ValueError("로컬 진단 세션을 다시 여세요.")
        with self._lock:
            while self._revoked and self._revoked[0][1] <= monotonic():
                self._revoked.popleft()
            if self._closed or key in self._views or any(k == key for k, _ in self._revoked) or len(self._views) >= 4:
                raise ValueError("열린 진단 화면을 닫고 다시 실행하세요.")
            run_id = secrets.token_hex(16)
            timer = Timer(self.ttl, self.discard, (key,))
            timer.daemon = True
            self._views[key] = _View(owner, run_id, monotonic() + self.ttl, timer)
            timer.start()
            return CaptureRun(self, key, run_id)

    def _view(self, key, run_id):
        view = self._views.get(key)
        if view and view.expires <= monotonic():
            self.discard(key)
            return None
        return view if view and view.run_id == run_id else None

    def _entry(self, key, run_id, command):
        view = self._view(key, run_id)
        if view and command in COMMANDS:
            return view.entries.setdefault(command, {})
        return None

    def read(self, owner, key, run_id, command):
        with self._lock:
            view = self._view(key, run_id)
            if not view or view.owner != owner or command not in COMMANDS:
                return None
            entry = view.entries.get(command)
            if not entry or "status" not in entry:
                return None
            return {**entry, "raw": _visible(entry["raw"].decode("utf-8", "backslashreplace")),
                    "normalized": _visible(entry["normalized"]), "command": command, "run_id": run_id,
                    "expires_in_ms": max(0, int((view.expires - monotonic()) * 1000)),
                    "incomplete": entry["transport"] != "complete" or not entry["prompt_seen"] or entry["truncated"]}

    def active(self, owner, key, run_id):
        with self._lock:
            view = self._view(key, run_id)
            return view is not None and view.owner == owner

    def discard(self, key):
        with self._lock:
            # A closing tab's keepalive POST can arrive before its in-flight start.
            self._revoked.append((key, monotonic() + self.ttl))
            view = self._views.pop(key, None)
            if view:
                view.entries.clear()
                view.timer.cancel()
                for callback in view.discard_callbacks:
                    callback()
                view.discard_callbacks.clear()

    def discard_device(self, owner):
        with self._lock:
            for key, view in list(self._views.items()):
                if view.owner == owner:
                    self.discard(key)

    def clear(self):
        with self._lock:
            for key in list(self._views):
                self.discard(key)

    def close(self):
        with self._lock:
            self._closed = True
            self.clear()
