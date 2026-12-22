"""Local desktop capture storage with separated collection staging and viewer grants.

Explicit detail/precision runs keep their short-lived view-scoped storage, while
routine and one-shot desktop polls store bounded immutable per-(device, command)
snapshots that remain reopenable across viewer closes, reloads, and normal stops
until replaced, evicted by memory budget, or invalidated by identity/session changes.
The writer never enters a public snapshot.
"""
from collections import deque
import copy
from dataclasses import dataclass, field
import json
import re
import secrets
from threading import RLock, Timer
from time import monotonic, time as wall_time
import unicodedata

from .cli_response import sanitize_diagnostics
from .internal_diagnostics import record_suppressed_exception


RAW_LIMIT = 128 * 1024
TEXT_LIMIT = 128 * 1024
TABLE_LIMIT = 64 * 1024
TTL_SECONDS = 300
RECENT_MAX_BYTES = 32 * 1024 * 1024
RECENT_MAX_SNAPSHOTS = 128
RECENT_MAX_STAGING = 8
MAX_GRANTS = 4

COMMANDS = frozenset((
    "show cpuload", "show ap radio-summary", "show ap database long",
    "show ap active details", "show ap bss-table", "show ap association",
    "show ap debug client-table", "show ap arm neighbors",
    "show lc-cluster group-membership",
    "show lc-cluster load distribution ap",
    "show lc-cluster load distribution client",
))
DETAIL_COMMANDS = frozenset(("show ap debug client-table", "show ap arm neighbors"))
TRANSPORT = frozenset((
    "complete", "timeout", "disconnected", "cancelled", "byte_limit",
    "capture_limit", "pager_incomplete", "terminal_uncertain", "unavailable",
))
STATUSES = frozenset((
    "parsed", "partial", "parse_error", "transport_error",
    "permission_denied", "unsupported", "budget_deferred",
))
MODES = frozenset(("routine", "once", "detail"))
AVAILABILITIES = frozenset((
    "available", "not_collected", "collecting", "unattributable",
    "evicted", "capacity_limited", "revoked",
))
RELATIONS = frozenset(("same_attempt", "previous_attempt"))
VIEW_KEY = re.compile(r"[0-9a-f]{64}")
SNAPSHOT_ID = re.compile(r"[0-9a-f]{32}")
RUN_ID = re.compile(r"[0-9a-f]{32}")
_BSS_COUNT = re.compile(r"0|[1-9][0-9]{0,63}")
_BSS_DIFFERENCE = re.compile(r"0|-?[1-9][0-9]{0,63}")


def _bounded_bss_totals(value):
    """Copy only internally consistent, bounded decimal strings into private storage."""
    if type(value) is not dict or len(value) != 4 or value.keys() != {
        "consistency", "row_sum", "reported_total", "difference"
    }:
        return None
    state, rows, reported, delta = (value[k] for k in ("consistency", "row_sum", "reported_total", "difference"))
    if type(state) is not str or state not in ("matched", "mismatched", "not_comparable", "not_present"):
        return None
    for number, pattern in ((rows, _BSS_COUNT), (reported, _BSS_COUNT), (delta, _BSS_DIFFERENCE)):
        if number is not None and (type(number) is not str or not pattern.fullmatch(number)):
            return None
    if state in ("matched", "mismatched"):
        if rows is None or reported is None or delta is None or int(rows) - int(reported) != int(delta):
            return None
        if (state == "matched") != (delta == "0"):
            return None
    elif delta is not None or (state == "not_present" and reported is not None) or (
            state == "not_comparable" and rows is not None and reported is not None):
        return None
    return dict(consistency=state, row_sum=rows, reported_total=reported, difference=delta)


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
        entry = {
            "kind": kind if kind in ("selected", "repeated", "separate", "rejected", "preview") else "selected",
            "columns": cells(block.get("columns")),
            "rows": [],
        }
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


def _stage_receive(entry, *, raw, normalized, status, page_transitions, prompt_seen, truncated=False):
    raw_bytes = bytes(raw[:RAW_LIMIT])
    norm_text = normalized[:TEXT_LIMIT]
    entry.update(
        raw=raw_bytes,
        normalized=norm_text,
        transport=status,
        page_transitions=max(0, int(page_transitions)),
        prompt_seen=prompt_seen is True,
        truncated=(
            truncated is True
            or status in ("capture_limit", "byte_limit")
            or len(raw) > RAW_LIMIT
            or len(normalized) > TEXT_LIMIT
        ),
    )


def _complete_entry(entry, command, normalized, parsed_table, diagnostics, *, status, preview_rows=None,
                    isolate_preview=False, bss_client_totals=None):
    # Preview only the transport-attested text, including when a caller supplies a replacement.
    same_reply = normalized is None or normalized == entry["normalized"]
    safe_diag = diagnostics if isinstance(diagnostics, dict) else {}
    entry["bss_client_totals"] = None
    if (command == "show ap bss-table" and status in ("parsed", "partial") and
            entry["transport"] in ("complete", "capture_limit") and entry["prompt_seen"] and
            safe_diag.get("command_key") == command and safe_diag.get("echo_status") != "mismatch" and
            safe_diag.get("reason_code") not in ("CLI_RESPONSE_MIXED", "CLI_BOUNDARY_UNCONFIRMED") and
            isinstance(normalized, str) and
            (same_reply or (len(entry["normalized"]) == TEXT_LIMIT and entry["truncated"] and
                            normalized.startswith(entry["normalized"])))):
        try:
            totals = _bounded_bss_totals(bss_client_totals)
            if totals is not None:
                state = totals["consistency"]
                if (safe_diag.get("secondary_consistency", state) == state and
                        (status == "parsed" or state in ("not_comparable", "not_present"))):
                    entry["bss_client_totals"] = totals
        except Exception as exc:
            # An optional observer must not turn a successful read into a capture failure.
            record_suppressed_exception("local_capture.bss_totals", exc)
    # The transport's normalized prefix is authoritative on incomplete receives.
    if normalized and entry["transport"] == "complete" and command != "show ap bss-table":
        entry["normalized"] = normalized[:TEXT_LIMIT]
        entry["truncated"] |= len(normalized) > TEXT_LIMIT
    if (preview_rows is not None and same_reply and status in ("partial", "parse_error")
            and entry["transport"] == "complete" and entry["prompt_seen"] and not entry["truncated"]
            and safe_diag.get("command_key") == command and safe_diag.get("source_kind") in ("ssh", "synthetic")
            and safe_diag.get("prompt_status") == "matched" and safe_diag.get("echo_status") != "mismatch"
            and safe_diag.get("reason_code") not in ("CLI_RESPONSE_MIXED", "CLI_BOUNDARY_UNCONFIRMED")):
        try:
            preview = preview_rows(entry["normalized"])
        except Exception as exc:
            if not isolate_preview:
                raise
            record_suppressed_exception("local_capture.preview_rows", exc)
            preview = None
        if preview is not None:
            parsed_table = preview
    table = _bounded_table(parsed_table)
    entry.update(
        table=table,
        diagnostics=sanitize_diagnostics(safe_diag),
        status=status if status in STATUSES else "parse_error",
        truncated=entry["truncated"] or table["truncated"],
    )


def _invoke_callbacks(callbacks):
    for callback in callbacks:
        try:
            callback()
        except Exception as exc:
            record_suppressed_exception("local_capture.discard_callback", exc)


@dataclass(frozen=True)
class CaptureMetadata:
    snapshot_id: str | None
    run_id: str | None
    captured_at: int | None
    availability: str
    relation: str
    mode: str
    truncated: bool = False
    command: str = ""
    transport_status: str | None = None
    parse_status: str | None = None

    def to_sidecar(self):
        return {
            "snapshot_id": self.snapshot_id if isinstance(self.snapshot_id, str) and SNAPSHOT_ID.fullmatch(self.snapshot_id) else None,
            "run_id": self.run_id if isinstance(self.run_id, str) and RUN_ID.fullmatch(self.run_id) else None,
            "captured_at": self.captured_at if type(self.captured_at) is int else None,
            "availability": self.availability if self.availability in AVAILABILITIES else "not_collected",
            "relation": self.relation if self.relation in RELATIONS else "same_attempt",
            "mode": self.mode if self.mode in MODES else "routine",
            "truncated": bool(self.truncated),
        }


@dataclass(frozen=True)
class ViewMetadata:
    snapshot_id: str
    run_id: str
    command: str
    captured_at: int | None
    expires_in_ms: int
    mode: str
    owner: str = ""
    availability: str = "available"

    def to_dict(self):
        return {
            "granted": True,
            "snapshot_id": self.snapshot_id,
            "run_id": self.run_id,
            "command": self.command,
            "captured_at": self.captured_at,
            "expires_in_ms": self.expires_in_ms,
            "mode": self.mode,
        }


@dataclass
class _View:
    owner: str
    run_id: str
    expires: float
    timer: Timer | None
    entries: dict = field(default_factory=dict)
    discard_callbacks: set = field(default_factory=set)


@dataclass
class _RecentSnapshot:
    snapshot_id: str
    owner: str
    identity_epoch: int
    command: str
    run_id: str
    captured_at: int
    mode: str
    transport_status: str
    parse_status: str
    page_transitions: int
    prompt_seen: bool
    truncated: bool
    incomplete: bool
    raw: str
    normalized: str
    table: dict
    diagnostics: dict
    bss_client_totals: dict | None
    size_bytes: int
    last_accessed: float
    detail_target: str | None = None

    def to_payload(self, *, expires_in_ms):
        return {
            "snapshot_id": self.snapshot_id,
            "run_id": self.run_id,
            "command": self.command,
            "captured_at": self.captured_at,
            "mode": self.mode,
            "raw": self.raw,
            "normalized": self.normalized,
            "table": copy.deepcopy(self.table),
            "diagnostics": copy.deepcopy(self.diagnostics),
            "bss_client_totals": copy.copy(self.bss_client_totals),
            "transport": self.transport_status,
            "status": self.parse_status,
            "page_transitions": self.page_transitions,
            "prompt_seen": self.prompt_seen,
            "truncated": self.truncated,
            "incomplete": self.incomplete,
            "expires_in_ms": expires_in_ms,
        }


@dataclass
class _RecentGrant:
    owner: str
    identity_epoch: int
    snapshot_id: str
    run_id: str
    command: str
    expires: float
    timer: Timer | None


class CaptureRun:
    """Explicit short-lived diagnostic capture tied to one detail view key."""

    passive = False

    def __init__(self, store, key, run_id):
        self._store, self._key, self.run_id = store, key, run_id

    def on_discard(self, callback):
        callbacks = []
        with self._store._lock:
            view, expired = self._store._view_locked(self._key, self.run_id)
            callbacks.extend(expired)
            if view is None:
                callbacks.append(callback)
            else:
                view.discard_callbacks.add(callback)
        _invoke_callbacks(callbacks)

    def remove_discard_callback(self, callback):
        callbacks = []
        with self._store._lock:
            view, expired = self._store._view_locked(self._key, self.run_id)
            callbacks.extend(expired)
            if view:
                view.discard_callbacks.discard(callback)
        _invoke_callbacks(callbacks)

    def receive(self, command, *, raw, normalized, status, page_transitions, prompt_seen, truncated=False):
        if status not in TRANSPORT or command not in COMMANDS:
            return
        staged = {}
        if status != "unavailable":
            _stage_receive(staged, raw=raw, normalized=normalized, status=status,
                           page_transitions=page_transitions, prompt_seen=prompt_seen, truncated=truncated)
        callbacks = []
        with self._store._lock:
            view, expired = self._store._view_locked(self._key, self.run_id)
            callbacks.extend(expired)
            if view is not None:
                view.entries[command] = staged
        _invoke_callbacks(callbacks)

    def finish(self, command, normalized, parsed_table, diagnostics, *, status, preview_rows=None, bss_client_totals=None):
        callbacks = []
        with self._store._lock:
            received, expired = self._store._entry_locked(self._key, self.run_id, command)
            callbacks.extend(expired)
            if received is None or not received.get("transport"):
                snapshot_entry = None
            else:
                snapshot_entry = dict(received)
        _invoke_callbacks(callbacks)
        if snapshot_entry is None:
            return
        _complete_entry(snapshot_entry, command, normalized, parsed_table, diagnostics,
                        status=status, preview_rows=preview_rows, isolate_preview=False, bss_client_totals=bss_client_totals)
        callbacks = []
        with self._store._lock:
            entry, expired = self._store._entry_locked(self._key, self.run_id, command)
            callbacks.extend(expired)
            if entry is received:
                entry.update(snapshot_entry)
        _invoke_callbacks(callbacks)

    def finalize_diagnostics(self, command, diagnostics):
        safe = sanitize_diagnostics(diagnostics)
        callbacks = []
        with self._store._lock:
            view, expired = self._store._view_locked(self._key, self.run_id)
            callbacks.extend(expired)
            entry = view.entries.get(command) if view else None
            if entry and "status" in entry:
                entry["diagnostics"] = safe
        _invoke_callbacks(callbacks)


class RecentCaptureRun:
    """Passive staging writer for one collection round.

    Performs bounding, preview generation, and serialization outside the store
    lock and swallows observer errors so routine collection is never disrupted.
    """

    passive = True

    def __init__(self, store, owner, identity_epoch, request_token, run_id, *,
                 mode="routine", active=True, omitted_reason=None):
        self._store = store
        self.owner = owner
        self.identity_epoch = identity_epoch
        self.request_token = request_token
        self.run_id = run_id
        self.mode = mode if mode in MODES else "routine"
        self._lock = RLock()
        self._cancelled = not active
        self._published = False
        self._omitted_reason = omitted_reason
        self._entries = {}
        self._unattributable = {}
        self._failed_commands = {}
        self._attempted_commands = set()
        self._discard_callbacks = set()

    def _cancel_and_extract_callbacks(self):
        with self._lock:
            self._cancelled = True
            self._entries.clear()
            callbacks = list(self._discard_callbacks)
            self._discard_callbacks.clear()
            return callbacks

    def on_discard(self, callback):
        invoke = False
        try:
            with self._lock:
                if self._cancelled or self._published:
                    invoke = True
                else:
                    self._discard_callbacks.add(callback)
        except Exception as exc:
            record_suppressed_exception("local_capture.on_discard", exc)
            invoke = True
        if invoke:
            _invoke_callbacks((callback,))

    def remove_discard_callback(self, callback):
        try:
            with self._lock:
                self._discard_callbacks.discard(callback)
        except Exception as exc:
            record_suppressed_exception("local_capture.remove_discard_callback", exc)

    def receive(self, command, *, raw, normalized, status, page_transitions, prompt_seen, truncated=False):
        try:
            if command not in COMMANDS or status not in TRANSPORT:
                return
            with self._lock:
                if self._published:
                    return
                if self._omitted_reason is not None:
                    self._attempted_commands.add(command)
                    return
                if self._cancelled:
                    return
            if status == "unavailable":
                with self._lock:
                    if not self._cancelled and not self._published:
                        self._entries.pop(command, None)
                        self._unattributable[command] = None
                return
            staged = {}
            _stage_receive(staged, raw=raw, normalized=normalized, status=status,
                           page_transitions=page_transitions, prompt_seen=prompt_seen, truncated=truncated)
            with self._lock:
                if self._cancelled or self._published:
                    return
                self._unattributable.pop(command, None)
                self._failed_commands.pop(command, None)
                self._entries[command] = staged
        except Exception as exc:
            record_suppressed_exception("local_capture.receive", exc)
            try:
                with self._lock:
                    if not self._cancelled and not self._published and command in COMMANDS:
                        self._entries.pop(command, None)
                        self._failed_commands[command] = "capacity_limited"
            except Exception as inner_exc:
                record_suppressed_exception("local_capture.receive_rollback", inner_exc)

    def finish(self, command, normalized, parsed_table, diagnostics, *, status, preview_rows=None, bss_client_totals=None):
        try:
            if command not in COMMANDS:
                return
            with self._lock:
                if self._published:
                    return
                if self._omitted_reason is not None:
                    self._attempted_commands.add(command)
                    return
                if self._cancelled:
                    return
                if command in self._unattributable:
                    self._unattributable[command] = status if status in STATUSES else "parse_error"
                    return
                staged = self._entries.get(command)
                if not staged or not staged.get("transport"):
                    return
                working = dict(staged)
            _complete_entry(working, command, normalized, parsed_table, diagnostics,
                            status=status, preview_rows=preview_rows, isolate_preview=True, bss_client_totals=bss_client_totals)
            with self._lock:
                if self._cancelled or self._published or self._entries.get(command) is not staged:
                    return
                self._entries[command] = working
        except Exception as exc:
            record_suppressed_exception("local_capture.finish", exc)
            try:
                with self._lock:
                    if not self._cancelled and not self._published and command in COMMANDS:
                        self._entries.pop(command, None)
                        self._failed_commands[command] = "capacity_limited"
            except Exception as inner_exc:
                record_suppressed_exception("local_capture.finish_rollback", inner_exc)

    def finalize_diagnostics(self, command, diagnostics):
        try:
            if command not in COMMANDS:
                return
            safe = sanitize_diagnostics(diagnostics)
            with self._lock:
                if self._cancelled or self._published:
                    return
                entry = self._entries.get(command)
                if entry and "status" in entry:
                    entry["diagnostics"] = safe
        except Exception as exc:
            record_suppressed_exception("local_capture.finalize_diagnostics", exc)

    def _take_for_publish(self):
        with self._lock:
            if self._published:
                return None
            self._published = True
            callbacks = list(self._discard_callbacks)
            self._discard_callbacks.clear()
            if self._omitted_reason is not None:
                result = ("omitted", self._omitted_reason, set(self._attempted_commands), callbacks)
                self._attempted_commands.clear()
                return result
            if self._cancelled:
                self._entries.clear()
                return ("cancelled", None, {}, callbacks)
            completed = {cmd: entry for cmd, entry in self._entries.items() if "status" in entry}
            unattributable = dict(self._unattributable)
            failed = dict(self._failed_commands)
            self._entries.clear()
            self._unattributable.clear()
            self._failed_commands.clear()
            return ("ready", completed, unattributable, failed, callbacks)


def _prepare_snapshot(owner, identity_epoch, run_id, mode, command, entry, *, captured_at, accessed_at):
    visible_raw = _visible(entry["raw"].decode("utf-8", "backslashreplace"))
    visible_normalized = _visible(entry["normalized"])
    table = copy.deepcopy(entry["table"])
    diagnostics = copy.deepcopy(entry["diagnostics"])
    bss_client_totals = copy.copy(entry.get("bss_client_totals"))
    retained = {
        "raw": visible_raw,
        "normalized": visible_normalized,
        "table": table,
        "diagnostics": diagnostics,
    }
    if bss_client_totals is not None:
        retained["bss_client_totals"] = bss_client_totals
    size_bytes = len(json.dumps(retained, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    transport = entry["transport"]
    prompt_seen = bool(entry["prompt_seen"])
    truncated = bool(entry["truncated"])
    return _RecentSnapshot(
        snapshot_id=secrets.token_hex(16),
        owner=owner,
        identity_epoch=identity_epoch,
        command=command,
        run_id=run_id,
        captured_at=captured_at,
        mode=mode,
        transport_status=transport,
        parse_status=entry["status"],
        page_transitions=entry["page_transitions"],
        prompt_seen=prompt_seen,
        truncated=truncated,
        incomplete=transport != "complete" or not prompt_seen or truncated,
        raw=visible_raw,
        normalized=visible_normalized,
        table=table,
        diagnostics=diagnostics,
        bss_client_totals=bss_client_totals,
        size_bytes=size_bytes,
        last_accessed=accessed_at,
    )


class CaptureStore:
    def __init__(self, *, ttl=TTL_SECONDS, clock=monotonic, wall=wall_time,
                 recent_max_bytes=RECENT_MAX_BYTES,
                 recent_max_snapshots=RECENT_MAX_SNAPSHOTS,
                 recent_max_staging=RECENT_MAX_STAGING,
                 max_grants=MAX_GRANTS):
        self.ttl = ttl
        self._clock = clock
        self._wall = wall
        self._recent_max_bytes = max(0, int(recent_max_bytes))
        self._recent_max_snapshots = max(0, int(recent_max_snapshots))
        self._recent_max_staging = max(0, int(recent_max_staging))
        self._max_grants = max(1, int(max_grants))
        self._lock = RLock()
        self._views = {}
        self._grants = {}
        self._pins = {}
        self._snapshots = {}
        self._recent_bytes = 0
        self._latest = {}
        self._latest_meta = {}
        self._evicted = {}
        self._replaced = {}
        self._staging = set()
        self._epoch_seq = 0
        self._min_epoch = 0
        self._owner_epochs = {}
        self._cancelled_tokens = deque(maxlen=1024)
        self._revoked = deque(maxlen=512)
        self._closed = False

    def _use_timers(self):
        return self._clock is monotonic

    def _prune_revoked_locked(self):
        now = self._clock()
        while self._revoked and self._revoked[0][1] <= now:
            self._revoked.popleft()

    def _release_grant_locked(self, key):
        grant = self._grants.pop(key, None)
        if grant is None:
            return
        if grant.timer is not None:
            grant.timer.cancel()
        pins = self._pins.get(grant.snapshot_id)
        if pins is not None:
            pins.discard(key)
            if not pins:
                del self._pins[grant.snapshot_id]
                # Free replaced snapshots immediately once their last viewer grant closes.
                snap = self._snapshots.get(grant.snapshot_id)
                if snap is not None and self._latest.get((snap.owner, snap.command)) != snap.snapshot_id:
                    self._remove_snapshot_locked(snap.snapshot_id)
                    replaced_log = self._replaced.setdefault((snap.owner, snap.identity_epoch), deque(maxlen=256))
                    replaced_log.append(snap.snapshot_id)

    def _remove_snapshot_locked(self, snapshot_id):
        snap = self._snapshots.pop(snapshot_id, None)
        if snap is not None:
            self._recent_bytes = max(0, self._recent_bytes - snap.size_bytes)
        return snap

    def _prune_expired_grants_locked(self):
        now = self._clock()
        expired = [k for k, g in self._grants.items() if g.expires <= now]
        for key in expired:
            self._release_grant_locked(key)

    def _expire_grant(self, key):
        with self._lock:
            grant = self._grants.get(key)
            if grant is not None and grant.expires <= self._clock():
                self._release_grant_locked(key)

    def identity_epoch(self, owner):
        with self._lock:
            return max(self._min_epoch, self._owner_epochs.get(owner, 0))

    # --- Explicit detail/precision view path (backward-compatible) ---

    def start(self, owner, key):
        if not isinstance(key, str) or not VIEW_KEY.fullmatch(key):
            raise ValueError("로컬 진단 세션을 다시 여세요.")
        with self._lock:
            self._prune_revoked_locked()
            self._prune_expired_grants_locked()
            if (self._closed or key in self._views or key in self._grants
                    or any(k == key for k, _ in self._revoked) or len(self._views) >= self._max_grants):
                raise ValueError("열린 진단 화면을 닫고 다시 실행하세요.")
            run_id = secrets.token_hex(16)
            timer = None
            if self._use_timers():
                timer = Timer(self.ttl, self.discard, (key,))
                timer.daemon = True
            self._views[key] = _View(owner, run_id, self._clock() + self.ttl, timer)
            if timer is not None:
                timer.start()
            return CaptureRun(self, key, run_id)

    def _view_locked(self, key, run_id):
        view = self._views.get(key)
        if view and view.expires <= self._clock():
            self._revoked.append((key, self._clock() + self.ttl))
            return None, self._discard_view_locked(key)
        return (view if view and view.run_id == run_id else None), []

    def _entry_locked(self, key, run_id, command):
        view, expired = self._view_locked(key, run_id)
        if view and command in COMMANDS:
            return view.entries.setdefault(command, {}), expired
        return None, expired

    def read(self, owner, key, run_id, command):
        callbacks = []
        result = None
        with self._lock:
            view, expired = self._view_locked(key, run_id)
            callbacks.extend(expired)
            if view and view.owner == owner and command in COMMANDS:
                entry = view.entries.get(command)
                if entry and "status" in entry:
                    result = {
                        **entry,
                        "raw": _visible(entry["raw"].decode("utf-8", "backslashreplace")),
                        "normalized": _visible(entry["normalized"]),
                        "table": copy.deepcopy(entry["table"]),
                        "diagnostics": copy.deepcopy(entry["diagnostics"]),
                        "bss_client_totals": copy.copy(entry.get("bss_client_totals")),
                        "command": command,
                        "run_id": run_id,
                        "mode": "detail",
                        "expires_in_ms": max(0, int((view.expires - self._clock()) * 1000)),
                        "incomplete": entry["transport"] != "complete" or not entry["prompt_seen"] or entry["truncated"],
                    }
        _invoke_callbacks(callbacks)
        return result

    def active(self, owner, key, run_id):
        callbacks = []
        with self._lock:
            view, expired = self._view_locked(key, run_id)
            callbacks.extend(expired)
            ok = view is not None and view.owner == owner
        _invoke_callbacks(callbacks)
        return ok

    # --- Routine / recent snapshot staging, publication, and grants ---

    def begin_recent(self, owner, identity_epoch, request_token, *, mode="routine"):
        run_id = secrets.token_hex(16)
        with self._lock:
            current_epoch = max(self._min_epoch, self._owner_epochs.get(owner, 0))
            if self._closed or identity_epoch != current_epoch or request_token in self._cancelled_tokens:
                return RecentCaptureRun(self, owner, identity_epoch, request_token, run_id,
                                        mode=mode, active=False, omitted_reason="revoked")
            if len(self._staging) >= self._recent_max_staging:
                return RecentCaptureRun(self, owner, identity_epoch, request_token, run_id,
                                        mode=mode, active=False, omitted_reason="capacity_limited")
            run = RecentCaptureRun(self, owner, identity_epoch, request_token, run_id, mode=mode, active=True)
            self._staging.add(run)
            return run

    def cancel_run(self, run):
        if not isinstance(run, RecentCaptureRun):
            return
        with self._lock:
            self._staging.discard(run)
        callbacks = run._cancel_and_extract_callbacks()
        _invoke_callbacks(callbacks)

    def cancel_owner_runs(self, owner, request_token=None):
        runs = []
        with self._lock:
            if request_token is not None:
                self._cancelled_tokens.append(request_token)
            for run in list(self._staging):
                if run.owner == owner and (request_token is None or run.request_token == request_token):
                    self._staging.discard(run)
                    runs.append(run)
        callbacks = []
        for run in runs:
            callbacks.extend(run._cancel_and_extract_callbacks())
        _invoke_callbacks(callbacks)

    def _record_failed_attempt_locked(self, owner, command, run_id, mode, availability, *, parse_status=None, transport_status=None):
        prev_id = self._latest.get((owner, command))
        prev = self._snapshots.get(prev_id) if prev_id else None
        if prev is not None:
            meta = CaptureMetadata(
                snapshot_id=prev.snapshot_id,
                run_id=prev.run_id,
                captured_at=prev.captured_at,
                availability=availability,
                relation="previous_attempt",
                mode=prev.mode,
                truncated=prev.truncated,
                command=command,
                transport_status=transport_status or prev.transport_status,
                parse_status=parse_status or prev.parse_status,
            )
        else:
            meta = CaptureMetadata(
                snapshot_id=None,
                run_id=run_id,
                captured_at=None,
                availability=availability,
                relation="same_attempt",
                mode=mode,
                truncated=False,
                command=command,
                transport_status=transport_status,
                parse_status=parse_status,
            )
        self._latest_meta[(owner, command)] = meta
        return meta

    def _install_snapshot_locked(self, snap):
        owner, command = snap.owner, snap.command
        if snap.size_bytes > self._recent_max_bytes or self._recent_max_snapshots < 1:
            return self._record_failed_attempt_locked(
                owner, command, snap.run_id, snap.mode, "capacity_limited",
                parse_status=snap.parse_status, transport_status=snap.transport_status,
            )
        old_same_id = self._latest.get((owner, command))
        reclaim_same = (
            self._snapshots[old_same_id]
            if old_same_id in self._snapshots and not self._pins.get(old_same_id)
            else None
        )
        projected_bytes = self._recent_bytes - (reclaim_same.size_bytes if reclaim_same else 0) + snap.size_bytes
        projected_count = len(self._snapshots) - (1 if reclaim_same else 0) + 1
        evict_victims = []
        if projected_bytes > self._recent_max_bytes or projected_count > self._recent_max_snapshots:
            candidates = [
                existing for sid, existing in self._snapshots.items()
                if sid != old_same_id and not self._pins.get(sid)
            ]
            candidates.sort(key=lambda item: (item.last_accessed, item.snapshot_id))
            for victim in candidates:
                evict_victims.append(victim)
                projected_bytes -= victim.size_bytes
                projected_count -= 1
                if projected_bytes <= self._recent_max_bytes and projected_count <= self._recent_max_snapshots:
                    break
        if projected_bytes > self._recent_max_bytes or projected_count > self._recent_max_snapshots:
            return self._record_failed_attempt_locked(
                owner, command, snap.run_id, snap.mode, "capacity_limited",
                parse_status=snap.parse_status, transport_status=snap.transport_status,
            )
        if reclaim_same is not None:
            self._remove_snapshot_locked(reclaim_same.snapshot_id)
            replaced_log = self._replaced.setdefault((reclaim_same.owner, reclaim_same.identity_epoch), deque(maxlen=256))
            replaced_log.append(reclaim_same.snapshot_id)
        for victim in evict_victims:
            self._remove_snapshot_locked(victim.snapshot_id)
            evicted_log = self._evicted.setdefault((victim.owner, victim.identity_epoch), deque(maxlen=256))
            evicted_log.append(victim.snapshot_id)
            if self._latest.get((victim.owner, victim.command)) == victim.snapshot_id:
                del self._latest[(victim.owner, victim.command)]
                self._latest_meta[(victim.owner, victim.command)] = CaptureMetadata(
                    snapshot_id=None,
                    run_id=victim.run_id,
                    captured_at=victim.captured_at,
                    availability="evicted",
                    relation="previous_attempt",
                    mode=victim.mode,
                    truncated=victim.truncated,
                    command=victim.command,
                    transport_status=victim.transport_status,
                    parse_status=victim.parse_status,
                )
        self._snapshots[snap.snapshot_id] = snap
        self._recent_bytes += snap.size_bytes
        self._latest[(owner, command)] = snap.snapshot_id
        meta = CaptureMetadata(
            snapshot_id=snap.snapshot_id,
            run_id=snap.run_id,
            captured_at=snap.captured_at,
            availability="available",
            relation="same_attempt",
            mode=snap.mode,
            truncated=snap.truncated,
            command=command,
            transport_status=snap.transport_status,
            parse_status=snap.parse_status,
        )
        self._latest_meta[(owner, command)] = meta
        return meta

    def publish_recent(self, run, *, is_cancelled=None):
        if not isinstance(run, RecentCaptureRun):
            return {}
        taken = run._take_for_publish()
        if taken is None:
            return {}
        kind = taken[0]
        callbacks = taken[-1]
        if kind == "cancelled":
            with self._lock:
                self._staging.discard(run)
            _invoke_callbacks(callbacks)
            return {}
        if kind == "omitted":
            _, reason, attempted, _ = taken
            published = {}
            with self._lock:
                self._staging.discard(run)
                current_epoch = max(self._min_epoch, self._owner_epochs.get(run.owner, 0))
                if (not self._closed and reason == "capacity_limited"
                        and run.identity_epoch == current_epoch
                        and run.request_token not in self._cancelled_tokens
                        and not (callable(is_cancelled) and is_cancelled())):
                    for command in attempted:
                        published[command] = self._record_failed_attempt_locked(
                            run.owner, command, run.run_id, run.mode, "capacity_limited",
                        )
            _invoke_callbacks(callbacks)
            return published

        _, completed, unattributable, failed, _ = taken
        captured_at = int(self._wall())
        accessed_at = self._clock()
        prepared = {}
        failed_cmds = dict(failed)
        for command, entry in completed.items():
            try:
                prepared[command] = _prepare_snapshot(
                    run.owner, run.identity_epoch, run.run_id, run.mode, command, entry,
                    captured_at=captured_at, accessed_at=accessed_at,
                )
            except Exception as exc:
                record_suppressed_exception("local_capture.prepare_snapshot", exc)
                failed_cmds[command] = "capacity_limited"

        published = {}
        aborted = False
        with self._lock:
            self._staging.discard(run)
            self._prune_expired_grants_locked()
            current_epoch = max(self._min_epoch, self._owner_epochs.get(run.owner, 0))
            if (self._closed or run._cancelled or run.identity_epoch != current_epoch
                    or run.request_token in self._cancelled_tokens
                    or (callable(is_cancelled) and is_cancelled())):
                aborted = True
            else:
                for command, snap in prepared.items():
                    published[command] = self._install_snapshot_locked(snap)
                for command, parse_status in unattributable.items():
                    if command not in published:
                        published[command] = self._record_failed_attempt_locked(
                            run.owner, command, run.run_id, run.mode, "unattributable",
                            parse_status=parse_status, transport_status="unavailable",
                        )
                for command, reason in failed_cmds.items():
                    if command not in published:
                        published[command] = self._record_failed_attempt_locked(
                            run.owner, command, run.run_id, run.mode, reason,
                        )
        _invoke_callbacks(callbacks)
        return {} if aborted else published

    def matches_routine_receipt(self, run, installed, commands):
        """Attest that actual routine publish handles are still current."""
        return self.routine_receipt_reason(run, installed, commands) == "current"

    def routine_receipt_reason(self, run, installed, commands, *, max_age=None):
        """Return only a local provenance category; never return rejected metadata.

        A foreign owner is reported only for an exact still-current handle
        issued by this store, indexed by its underlying snapshot. Guessed,
        reconstructed or superseded handles provide no such evidence.
        """
        if (not isinstance(run, RecentCaptureRun) or run._store is not self or run.mode != "routine"
                or type(installed) is not dict or type(commands) is not tuple
                or not 1 <= len(commands) <= 3
                or any(not isinstance(command,str) for command in commands)
                or len(set(commands)) != len(commands)
                or (max_age is not None and (type(max_age) is not int or max_age < 0))):
            return "unverified"
        with self._lock:
            self._prune_expired_grants_locked()
            current_epoch=max(self._min_epoch,self._owner_epochs.get(run.owner,0))
            if (self._closed or run._cancelled or run.identity_epoch != current_epoch
                    or run.request_token in self._cancelled_tokens):
                return "unverified"
            categories=set()
            stamps=[]
            for command in commands:
                meta=installed.get(command)
                if meta is None:
                    categories.add("missing")
                    continue
                if (type(meta) is not CaptureMetadata or meta.command != command
                        or meta.mode != "routine" or meta.availability != "available"
                        or meta.relation != "same_attempt" or meta.transport_status != "complete"
                        or meta.parse_status != "parsed" or meta.truncated or type(meta.snapshot_id) is not str):
                    categories.add("unverified")
                    continue
                snap=self._snapshots.get(meta.snapshot_id)
                if (snap is None or snap.command!=command
                        or self._latest_meta.get((snap.owner,command)) is not meta):
                    categories.add("unverified")
                    continue
                if snap.owner!=run.owner:
                    categories.add("foreign_owner")
                elif meta.run_id!=run.run_id:
                    categories.add("different_round")
                elif type(meta.captured_at) is int:
                    stamps.append(meta.captured_at)
            if categories:
                return next(iter(categories)) if len(categories)==1 else "unverified"
            if max_age is not None:
                if len(stamps)!=len(commands):return "unverified"
                now=int(self._wall())
                if any(not 0<=now-stamp<=max_age for stamp in stamps):return "time_window"
            return "current"

    def matches_routine_parser_stamps(self, run, installed, commands, stamps):
        """Bind parser completion wall time to exact current issued handles."""
        if type(stamps) is not dict:
            return False
        with self._lock:
            if not self.matches_routine_receipt(run,installed,commands):
                return False
            for command in commands:
                meta=installed[command]
                snapshot=self._snapshots.get(meta.snapshot_id)
                at=stamps.get(command)
                if (snapshot is None or type(at) is not int or not 0<=at<=snapshot.captured_at
                        or type(snapshot.diagnostics.get("last_success_at")) is not int
                        or snapshot.diagnostics["last_success_at"]!=at):
                    return False
            return True

    def recent_metadata(self, owner, command):
        with self._lock:
            self._prune_expired_grants_locked()
            return self._latest_meta.get((owner, command))

    def source_sidecar(self, owner, command, *, source_run_id=None, source_status=None, current_command=None):
        with self._lock:
            self._prune_expired_grants_locked()
            meta = self._latest_meta.get((owner, command))
            epoch = max(self._min_epoch, self._owner_epochs.get(owner, 0))
            if current_command is not None and current_command == command:
                if meta is not None and meta.snapshot_id is not None:
                    return CaptureMetadata(
                        snapshot_id=meta.snapshot_id,
                        run_id=meta.run_id,
                        captured_at=meta.captured_at,
                        availability="collecting",
                        relation="previous_attempt",
                        mode=meta.mode,
                        truncated=meta.truncated,
                        command=command,
                    ).to_sidecar()
                return CaptureMetadata(
                    snapshot_id=None,
                    run_id=None,
                    captured_at=None,
                    availability="collecting",
                    relation="same_attempt",
                    mode="detail" if command in DETAIL_COMMANDS else "routine",
                    truncated=False,
                    command=command,
                ).to_sidecar()
            if meta is None:
                mode = "detail" if command in DETAIL_COMMANDS else "routine"
                availability = "revoked" if (source_run_id is not None and epoch > 0 and command not in DETAIL_COMMANDS) else "not_collected"
                return CaptureMetadata(
                    snapshot_id=None,
                    run_id=None,
                    captured_at=None,
                    availability=availability,
                    relation="same_attempt",
                    mode=mode,
                    truncated=False,
                    command=command,
                ).to_sidecar()
            sidecar = meta.to_sidecar()
            if source_status in ("cpu_protection", "budget_deferred", "not_run"):
                if sidecar["snapshot_id"] is not None or sidecar["captured_at"] is not None:
                    sidecar["relation"] = "previous_attempt"
            elif source_run_id is not None and sidecar["run_id"] is not None and source_run_id != sidecar["run_id"]:
                sidecar["relation"] = "previous_attempt"
            elif source_run_id is None and sidecar["snapshot_id"] is not None:
                sidecar["relation"] = "previous_attempt"
            return sidecar

    def open_recent(self, owner, key, snapshot_id):
        if not isinstance(key, str) or not VIEW_KEY.fullmatch(key):
            raise ValueError("로컬 진단 세션을 다시 여세요.")
        if not isinstance(snapshot_id, str) or not SNAPSHOT_ID.fullmatch(snapshot_id):
            raise ValueError("원문 식별자를 확인하세요.")
        with self._lock:
            self._prune_revoked_locked()
            self._prune_expired_grants_locked()
            if (self._closed or key in self._views or key in self._grants
                    or any(k == key for k, _ in self._revoked)):
                raise ValueError("열린 진단 화면을 닫고 다시 실행하세요.")
            if len(self._grants) >= self._max_grants:
                raise ValueError("열린 원문 창이 너무 많습니다. 기존 창을 닫고 다시 여세요.")
            snap = self._snapshots.get(snapshot_id)
            current_epoch = max(self._min_epoch, self._owner_epochs.get(owner, 0))
            if snap is None or snap.owner != owner or snap.identity_epoch != current_epoch:
                return None
            now = self._clock()
            snap.last_accessed = now
            expires = now + self.ttl
            timer = None
            if self._use_timers():
                timer = Timer(self.ttl, self._expire_grant, (key,))
                timer.daemon = True
            self._grants[key] = _RecentGrant(
                owner=owner,
                identity_epoch=snap.identity_epoch,
                snapshot_id=snap.snapshot_id,
                run_id=snap.run_id,
                command=snap.command,
                expires=expires,
                timer=timer,
            )
            self._pins.setdefault(snap.snapshot_id, set()).add(key)
            if timer is not None:
                timer.start()
            return ViewMetadata(
                snapshot_id=snap.snapshot_id,
                run_id=snap.run_id,
                command=snap.command,
                captured_at=snap.captured_at,
                expires_in_ms=max(0, int((expires - now) * 1000)),
                mode=snap.mode,
                owner=owner,
            )

    def evidence_status(self, owner, command, run_id, snapshot_id, identity_epoch, captured_at):
        """Check an exact pinned reference without issuing a grant or exposing the payload."""
        with self._lock:
            current_epoch = max(self._min_epoch, self._owner_epochs.get(owner, 0))
            if self._closed or current_epoch != identity_epoch:
                return "capture_scope_changed"
            snap = self._snapshots.get(snapshot_id)
            if snap is None:
                return "capture_not_retained"
            if (snap.owner, snap.command, snap.run_id, snap.identity_epoch, snap.captured_at) != (
                    owner, command, run_id, identity_epoch, captured_at):
                return "identity_unconfirmed"
            return "available"

    def unavailable_reason(self, owner, snapshot_id):
        with self._lock:
            current_epoch = max(self._min_epoch, self._owner_epochs.get(owner, 0))
            if snapshot_id in self._evicted.get((owner, current_epoch), ()):
                return "evicted"
            if snapshot_id in self._replaced.get((owner, current_epoch), ()):
                return "unavailable"
            if current_epoch > 0:
                return "revoked"
            return "unavailable"

    def read_recent(self, owner, key, snapshot_id, run_id, command):
        with self._lock:
            self._prune_expired_grants_locked()
            grant = self._grants.get(key)
            current_epoch = max(self._min_epoch, self._owner_epochs.get(owner, 0))
            if (grant is None or grant.owner != owner or grant.snapshot_id != snapshot_id
                    or grant.run_id != run_id or grant.command != command
                    or grant.identity_epoch != current_epoch):
                return None
            snap = self._snapshots.get(snapshot_id)
            if snap is None or snap.owner != owner or snap.identity_epoch != current_epoch:
                return None
            now = self._clock()
            snap.last_accessed = now
            return snap.to_payload(expires_in_ms=max(0, int((grant.expires - now) * 1000)))

    def active_recent(self, owner, key, snapshot_id, run_id):
        with self._lock:
            self._prune_expired_grants_locked()
            grant = self._grants.get(key)
            current_epoch = max(self._min_epoch, self._owner_epochs.get(owner, 0))
            return (
                grant is not None
                and grant.owner == owner
                and grant.snapshot_id == snapshot_id
                and grant.run_id == run_id
                and grant.identity_epoch == current_epoch
                and snapshot_id in self._snapshots
            )

    def recent_stats(self):
        with self._lock:
            self._prune_expired_grants_locked()
            return {
                "snapshots": len(self._snapshots),
                "bytes": self._recent_bytes,
                "pinned": len(self._pins),
                "grants": len(self._grants),
                "staging": len(self._staging),
            }

    # --- Discard, stop, and invalidation boundaries ---

    def _discard_view_locked(self, key):
        view = self._views.pop(key, None)
        if view is None:
            return []
        view.entries.clear()
        if view.timer is not None:
            view.timer.cancel()
        callbacks = list(view.discard_callbacks)
        view.discard_callbacks.clear()
        return callbacks

    def discard(self, key):
        callbacks = []
        with self._lock:
            # A closing tab's keepalive POST can arrive before its in-flight start/open.
            self._revoked.append((key, self._clock() + self.ttl))
            callbacks.extend(self._discard_view_locked(key))
            if key in self._grants:
                self._release_grant_locked(key)
        _invoke_callbacks(callbacks)

    def stop_device(self, owner):
        """Cancel in-flight writers and detail views on normal stop; retain recent snapshots."""
        callbacks = []
        runs = []
        with self._lock:
            for key, view in list(self._views.items()):
                if view.owner == owner:
                    self._revoked.append((key, self._clock() + self.ttl))
                    callbacks.extend(self._discard_view_locked(key))
            for run in list(self._staging):
                if run.owner == owner:
                    self._staging.discard(run)
                    runs.append(run)
        for run in runs:
            callbacks.extend(run._cancel_and_extract_callbacks())
        _invoke_callbacks(callbacks)

    def invalidate_owner(self, owner):
        """Revoke one device's epoch, snapshots, grants, staging writers, and detail views."""
        callbacks = []
        runs = []
        with self._lock:
            self._epoch_seq += 1
            self._owner_epochs[owner] = self._epoch_seq
            for key, view in list(self._views.items()):
                if view.owner == owner:
                    self._revoked.append((key, self._clock() + self.ttl))
                    callbacks.extend(self._discard_view_locked(key))
            for key, grant in list(self._grants.items()):
                if grant.owner == owner:
                    self._revoked.append((key, self._clock() + self.ttl))
                    self._release_grant_locked(key)
            for run in list(self._staging):
                if run.owner == owner:
                    self._staging.discard(run)
                    runs.append(run)
            for pair in [k for k in self._latest if k[0] == owner]:
                del self._latest[pair]
            for pair in [k for k in self._latest_meta if k[0] == owner]:
                del self._latest_meta[pair]
            for pair in [k for k in self._evicted if k[0] == owner]:
                del self._evicted[pair]
            for pair in [k for k in self._replaced if k[0] == owner]:
                del self._replaced[pair]
            for sid, snap in list(self._snapshots.items()):
                if snap.owner == owner:
                    self._pins.pop(sid, None)
                    self._remove_snapshot_locked(sid)
        for run in runs:
            callbacks.extend(run._cancel_and_extract_callbacks())
        _invoke_callbacks(callbacks)

    def discard_device(self, owner):
        self.invalidate_owner(owner)

    def clear(self):
        callbacks = []
        runs = []
        with self._lock:
            self._epoch_seq += 1
            self._min_epoch = self._epoch_seq
            self._owner_epochs.clear()
            for key in list(self._views):
                self._revoked.append((key, self._clock() + self.ttl))
                callbacks.extend(self._discard_view_locked(key))
            for key in list(self._grants):
                self._revoked.append((key, self._clock() + self.ttl))
                self._release_grant_locked(key)
            runs = list(self._staging)
            self._staging.clear()
            self._latest.clear()
            self._latest_meta.clear()
            self._evicted.clear()
            self._replaced.clear()
            self._pins.clear()
            self._snapshots.clear()
            self._recent_bytes = 0
        for run in runs:
            callbacks.extend(run._cancel_and_extract_callbacks())
        _invoke_callbacks(callbacks)

    def close(self):
        with self._lock:
            self._closed = True
        self.clear()
