"""Capability-scoped current-user device settings and observations for the local browser."""
from collections import deque
from dataclasses import dataclass
import re
from threading import RLock, Thread
import time

from .cli_response import PARSE_REASON_LABELS, sanitize_diagnostics
from . import __version__
from .collection_owner import CollectionBusy
from .collector import AP
from .device_monitor import ASSOCIATION, CPU, DeviceMonitor, projected_row_count
from .desktop_endpoint import dashboard_url
from .device_profiles import Profiles
from .local_capture import CaptureStore, SNAPSHOT_ID, VIEW_KEY
from .service_config import ID
from .tray_status import LocalTraySnapshot

PAGE_SIZE = 100
TABLES = ("장비", "AP", "Radio", "SSID / BSSID", "명령 결과")
SEARCH_FIELDS = {"AP": (0, 1, 2), "Radio": (0,), "SSID / BSSID": (0, 1, 2)}
DASHBOARD_COMMANDS = {"cpu": CPU, "active_connections": ASSOCIATION}
MAC_QUERY = re.compile(r"(?:[0-9a-f]{12}|(?:[0-9a-f]{2}:){5}[0-9a-f]{2}|(?:[0-9a-f]{2}-){5}[0-9a-f]{2}|(?:[0-9a-f]{4}\.){2}[0-9a-f]{4})", re.I)


def _mac(value):
    return re.sub(r"[:.\-]", "", value).casefold() if MAC_QUERY.fullmatch(value) else None


def _dashboard_metric(source, live):
    value, stamp = source.get("value"), source.get("last_success_at")
    if value is None or stamp is None:
        return {"value": None, "observed_at": None, "status": "unmeasured"}
    current = live and source.get("status") == "parsed" and not source.get("stale")
    return {"value": value, "observed_at": stamp, "status": "current" if current else "previous"}


def _search_rows(states, names, table, query):
    """Search only displayed identifiers from existing observations, not raw CLI or credentials.

    Preserve the individual WLC claims and their observation timestamps. This is
    not a reconciled physical inventory and never proves AP Down or recovery.
    """
    headers, matches = (), []
    folded, mac = query.casefold(), _mac(query)
    for slot, state in states.items():
        observed = state.get("profile")
        if observed is None:
            continue
        columns, rows = state.get("tables", {}).get(table, ((), ()))
        if columns:
            headers = columns
        host = observed.host
        source = names.get(slot) or slot
        source_match = any(folded in field.casefold() for field in (source, slot, host))
        freshness = ("갱신 지연 / 이전 관측" if state.get("stale") else
                     (state.get("observation") or "수집 중") if state.get("running") else "수집 중 아님")
        for row in rows:
            identifiers = [str(row[i]) for i in SEARCH_FIELDS[table] if i < len(row)]
            bssid_match = (table == "SSID / BSSID" and len(row) > 2 and
                           mac is not None and _mac(str(row[2])) == mac)
            if source_match or bssid_match or any(folded in v.casefold() for v in identifiers):
                matches.append((slot, (source, host, freshness, *row)))
    return ("출처 WLC", "관측 WLC IP", "수집 상태", *headers), matches
# Collection failure is not evidence of AP Down or a service outage.
FAILURES = frozenset(("SSH 키 불일치", "SSH 키 미확인", "인증 실패", "CLI 열기 실패",
                      "설정 확인 필요", "SSH 연결 실패", "조회 실패", "CLI 통신 실패",
                      "호스트네임 조회 중 CLI 연결 종료", "호스트네임 응답 처리 실패"))


@dataclass
class _LoginBatch:
    remaining: deque
    probe: bool
    current: str = ""
    once: bool = False
    capture: object = None
    detail: tuple | None = None


class DeviceWeb:
    """Share one profile store and monitor across all tabs of the desktop process."""
    def __init__(self, profiles=None, monitor=None, *, service_endpoint=None, service_status=None):
        self.profiles = profiles if profiles is not None else Profiles()
        if monitor is None:
            self.captures = CaptureStore()
            self.monitor = DeviceMonitor(captures=self.captures)
        else:
            self.monitor = monitor
            existing = getattr(monitor, "captures", None)
            self.captures = existing if isinstance(existing, CaptureStore) else CaptureStore()
        self.lock = RLock()
        self.closed = False
        self.handoff_pending = False
        self.service_endpoint = service_endpoint
        self.service_status = service_status
        self.interval = self.profiles.poll_interval()
        self.alerts_enabled = self.profiles.alerts_enabled()
        self.monitored = set()
        self.alert_conditions = {}
        self.alert_history = deque(maxlen=50)
        self.batch = None
        self.checks = {}
        self.unsaved_names = set()
        self.invalid_names = set()
        self._registered_ids = tuple(p.id for p in self.profiles.list())
        self._oneshot_kinds = {}
        self.monitor.on_connection_result = self._reconnect_result
        if monitor is None:
            self.monitor.configure_interval(self.interval)

    def close(self):
        with self.lock:
            self.closed = True
            self.captures.close()
            self._cancel_batch()
            self._oneshot_kinds.clear()
            self.monitor.close()
            self.profiles.forget_session()

    def poll_alerts(self):
        """Called by the desktop timer independently of browser activity.
        
        An explicit one-shot connection test, manual stop and removal never
        trigger a monitoring alert. Do not infer AP/WLC availability.
        """
        with self.lock:
            if self.closed or not self.alerts_enabled:
                return []
            events = []
            for id in sorted(self.monitored):
                state = self.monitor.state(id)
                status = state.get("status")
                if status in ("재접속 대기", "재접속 중"):
                    failure = "연결 끊김"
                elif status in FAILURES:
                    failure = status
                else:
                    failure = "관측 갱신 지연" if state.get("running") and state.get("stale") else None
                previous = self.alert_conditions.get(id)
                if failure == previous:
                    continue
                self.alert_conditions[id] = failure
                if failure is None:
                    # A new login or collection request is not proven recovery.
                    continue
                event = {"id": id, "status": failure, "at": int(time.time())}
                self.alert_history.appendleft(event)
                events.append(event)
            return events

    def _saved(self):
        saved = {p.id: p for p in self.profiles.list()}
        self._registered_ids = tuple(saved.keys())
        return saved

    def _ownership(self):
        owner_state = getattr(self.monitor, "ownership_state", None)
        return owner_state() if owner_state else "unknown"

    def tray_snapshot(self, *, blocking=True):
        """Read lightweight in-memory monitoring intent and metadata without SQLite or SSH."""
        if not self.lock.acquire(blocking=blocking):
            return LocalTraySnapshot(available=False)
        try:
            monitored_ids = tuple(sorted(self.monitored))
            pending_monitor_ids = ()
            batch_oneshot = None
            if self.batch is not None:
                if self.batch.probe:
                    batch_oneshot = "probe"
                elif self.batch.once:
                    batch_oneshot = "observe_once"
                else:
                    pending_monitor_ids = tuple(
                        p.id for p in self.batch.remaining if p.id not in self.monitored
                    )
            oneshot_check_ids = tuple(
                dev_id for dev_id in self._oneshot_kinds if dev_id not in self.monitored
            )
            query_ids = tuple(dict.fromkeys((*monitored_ids, *oneshot_check_ids)))
            tray_state = getattr(self.monitor, "tray_state", None)
            if tray_state is not None:
                mstate = tray_state(query_ids, blocking=blocking)
                if mstate is None:
                    return LocalTraySnapshot(available=False)
                all_meta = {item["id"]: item for item in mstate["devices"]}
                ownership = mstate["ownership"]
                monitor_closed = bool(mstate["closed"])
            else:
                tray_meta = getattr(self.monitor, "tray_metadata", None)
                if tray_meta is not None:
                    raw = tray_meta(query_ids, blocking=blocking)
                    if raw is None:
                        return LocalTraySnapshot(available=False)
                    all_meta = {item["id"]: item for item in raw}
                else:
                    all_meta = {}
                    for dev_id in query_ids:
                        st = self.monitor.state(dev_id) or {}
                        raw_sources = st.get("sources") or ()
                        all_meta[dev_id] = {
                            "id": dev_id,
                            "running": bool(st.get("running", False)),
                            "stale": bool(st.get("stale", False)),
                            "status": st.get("status", "수집 대기"),
                            "connection": st.get("connection", "미연결"),
                            "cli": st.get("cli", "미실행"),
                            "observation": st.get("observation", "첫 관측 대기"),
                            "observed_at": st.get("observed_at"),
                            "current_command": st.get("current_command"),
                            "retry_at": st.get("retry_at"),
                            "next_poll_at": st.get("next_poll_at"),
                            "sources": tuple(
                                {
                                    "command": src.get("command"),
                                    "label": src.get("label"),
                                    "status": src.get("status", "not_run"),
                                    "rows": src.get("rows"),
                                    "reason_code": src.get("reason_code"),
                                    "last_success_at": src.get("last_success_at"),
                                    "last_attempt_at": src.get("last_attempt_at"),
                                    "next_due_at": src.get("next_due_at"),
                                }
                                for src in raw_sources
                                if isinstance(src, dict)
                            ),
                        }
                ownership = self._ownership()
                monitor_closed = False

            oneshot_activity = batch_oneshot
            if oneshot_activity is None:
                for dev_id in oneshot_check_ids:
                    meta = all_meta.get(dev_id)
                    if meta and meta.get("running"):
                        oneshot_activity = self._oneshot_kinds.get(dev_id)
                        break

            devices = tuple(all_meta[dev_id] for dev_id in monitored_ids if dev_id in all_meta)
            return LocalTraySnapshot(
                available=True,
                closed=bool(self.closed or monitor_closed),
                handoff_pending=bool(self.handoff_pending),
                ownership=ownership,
                interval=self.interval,
                registered_count=len(self._registered_ids),
                monitored_ids=monitored_ids,
                pending_monitor_ids=pending_monitor_ids,
                oneshot_activity=oneshot_activity,
                devices=devices,
            )
        finally:
            self.lock.release()

    def _snapshot(self, id, table, page, *, query=None):
        saved = self._saved()
        username, password, remember = self.profiles.shared_credentials()
        entries = []
        states = {}
        names = {}
        cached = self.profiles.hostnames()
        for slot, p in saved.items():
            state = self.monitor.state(slot)
            states[slot] = state
            observed = state.get("profile")
            hostname, checked_at = cached.get(slot, (None, None))
            name_status = state.get("hostname_status")
            if state.get("status") == "SSH 키 불일치" or p.host in self.invalid_names:
                hostname, checked_at, name_status = None, None, "key_changed"
            elif slot in self.unsaved_names:
                name_status = "save_failed"
            elif name_status == "confirmed" and (not hostname or hostname != state.get("hostname")
                    or self.checks.get(slot) != "success" or state.get("stale")
                    or state.get("status") == "중지됨" or state.get("status") in FAILURES):
                name_status = None
            names[slot] = hostname
            raw_sources = state.get("sources", [])
            safe_sources = []
            metric_sources = {}
            for src in raw_sources:
                if not isinstance(src, dict):
                    continue
                item = {k: src[k] for k in ("command", "label", "status", "rows", "reason_code",
                        "diagnostics", "stale", "last_success_at", "last_attempt_at", "next_due_at") if k in src}
                command = item.get("command")
                if command in (CPU, ASSOCIATION):
                    value = src.get("value")
                    if ((command == CPU and type(value) in (int, float) and 0 <= value <= 100)
                            or (command == ASSOCIATION and type(value) is int and value >= 0)):
                        item["value"] = value
                    stamp = item.get("last_success_at")
                    # The browser represents Unix timestamps up to 10^8 days from the epoch.
                    if type(stamp) not in (int, float) or not 0 <= stamp <= 8_640_000_000_000:
                        item["last_success_at"] = None
                    metric_sources[command] = item
                run_id = src.get("run_id")
                if isinstance(run_id, str) and re.fullmatch(r"[a-f0-9]{32}", run_id):
                    item["run_id"] = run_id
                if "diagnostics" in item:
                    item["diagnostics"] = sanitize_diagnostics(item["diagnostics"])
                if "reason_code" in item and item["reason_code"] not in PARSE_REASON_LABELS:
                    item["reason_code"] = None
                item["capture"] = self.captures.source_sidecar(
                    slot,
                    item.get("command"),
                    source_run_id=item.get("run_id"),
                    source_status=item.get("status"),
                    current_command=state.get("current_command"),
                )
                safe_sources.append(item)
            live = state.get("running", False) and not state.get("stale", False)
            entries.append({
                "id": slot, "profile": {"id": p.id, "host": p.host, "username": p.username},
                "hostname": hostname, "hostname_checked_at": checked_at,
                "hostname_status": name_status or ("cached" if hostname else "unknown"),
                "test_status": self.checks.get(slot, "untested"),
                "can_start": not state.get("running") and bool(password),
                "observed_host": observed.host if observed else None,
                "status": state.get("status", "대기"), "running": state.get("running", False),
                "stale": state.get("stale", False), "observed_at": state.get("observed_at"),
                "summary": {name: _dashboard_metric(metric_sources.get(command, {}), live)
                            for name, command in DASHBOARD_COMMANDS.items()},
                "connection": state.get("connection", "미연결"), "cli": state.get("cli", "미실행"),
                "observation": state.get("observation") or "미측정",
                "current_command": state.get("current_command"), "retry_at": state.get("retry_at"),
                "next_poll_at": state.get("next_poll_at"), "sources": safe_sources,
            })
        start = page * PAGE_SIZE
        page_by_slot = {}
        if query is None:
            if id not in saved:
                id = next(iter(saved), None)
            headers, rows = states.get(id, {}).get("tables", {}).get(table, ((), ()))
            if table == "장비" and rows and names.get(id):
                rows = [("호스트네임", names[id]), *rows]
            page_rows = rows[start:start + PAGE_SIZE]
            page_by_slot[id] = page_rows
        else:
            headers, rows = _search_rows(states, names, table, query)
            page_rows = []
            for slot, row in rows[start:start + PAGE_SIZE]:
                page_rows.append(row)
                page_by_slot.setdefault(slot, []).append(row[3:])
        for entry in entries:
            selected = query is not None or entry["id"] == id
            for source in entry["sources"]:
                diag = source.get("diagnostics") or {}
                structure = diag.get("structure")
                trace = structure.get("trace") if structure else None
                if trace is None:
                    continue
                trace["displayed_rows"] = None
                if (selected and source.get("status") == "parsed" and trace["storage_kind"] == "memory"
                        and diag["command_key"] == source.get("command")
                        and trace["run_id"] and trace["run_id"] == source.get("run_id")
                        and trace["projected_rows"] is not None):
                    trace["displayed_rows"] = projected_row_count(source.get("command"), table,
                                                                  page_by_slot.get(entry["id"], ()))
        return {"local_ownership": self._ownership(), "collector_version": __version__,
                "handoff_pending": self.handoff_pending,
                "slots": entries, "account": {"username":username, "has_password":bool(password), "remember":remember},
                "testing": self.batch is not None,
                "interval": self.interval, "alerts_enabled": self.alerts_enabled,
                "alerts": list(self.alert_history), "table": {"id": id, "name": table, "headers": headers,
                "rows": page_rows, "source_slots": [slot for slot, values in page_by_slot.items() if values],
                "total": len(rows), "page": page,
                "page_size": PAGE_SIZE, "scope": "all" if query is not None else "slot"}}

    def _reconnect_result(self, id, result):
        with self.lock:
            if self.closed or self.handoff_pending or id not in self.monitored:
                return
            state = self.monitor.state(id)
            if self._saved().get(id) != state.get("profile") or state.get("status") == "중지됨":
                return
            self.checks[id] = result
            self.unsaved_names.discard(id)
            self._save_identity(id, result)

    def _cancel_batch(self):
        batch, self.batch = self.batch, None
        if batch is not None:
            self.monitor.stop(batch.current)
            self.checks.pop(batch.current, None)
            self._oneshot_kinds.pop(batch.current, None)
            for p in batch.remaining:
                self.checks[p.id] = "skipped"

    def _next_login(self, batch):
        profile = batch.remaining.popleft()
        batch.current = profile.id
        username, password, _ = self.profiles.shared_credentials()
        if not password or username != profile.username:
            raise ValueError("공통 조회 계정과 비밀번호를 다시 입력하세요.")
        options = {}
        if batch.once:
            options["once"] = True
            if batch.capture is not None:
                options["capture"] = batch.capture
            if batch.detail is not None:
                options["detail"] = batch.detail
        login = self.monitor.start(profile, password, probe=batch.probe, **options)
        self.checks[profile.id] = "testing"
        self.unsaved_names.discard(profile.id)
        self.alert_conditions.pop(profile.id, None)
        if batch.probe:
            self.monitored.discard(profile.id)
            self._oneshot_kinds[profile.id] = "probe"
        elif batch.once:
            self.monitored.discard(profile.id)
            self._oneshot_kinds[profile.id] = "observe_once"
        else:
            self.monitored.add(profile.id)
            self._oneshot_kinds.pop(profile.id, None)
        return login

    def _finish_sequence(self, batch, login):
        while True:
            result = login.result()
            with self.lock:
                if self.batch is not batch:
                    return
                self._save_identity(batch.current, result)
                self.checks[batch.current] = result if result != "cancelled" else "untested"
                if result in ("auth_failed", "auth_blocked") or self._ownership() == "close_unconfirmed":
                    for p in batch.remaining:
                        self.checks[p.id] = "skipped"
                    self.batch = None
                    return
                if not batch.remaining:
                    self.batch = None
                    return
                try:
                    login = self._next_login(batch)
                except (ValueError, OSError, RuntimeError):
                    self.checks[batch.current] = "failed"
                    for p in batch.remaining:
                        self.checks[p.id] = "skipped"
                    self.batch = None
                    return

    def _save_identity(self, id, result):
        state = self.monitor.state(id)
        profile = state.get("profile")
        if not profile:
            return
        if result == "key_changed":
            self.invalid_names.add(profile.host)
            self.captures.invalidate_owner(id)
        try:
            if profile.host in self.invalid_names:
                self.profiles.discard_hostname(profile)
                self.invalid_names.remove(profile.host)
            if result == "success" and state.get("hostname_status") == "confirmed":
                if not self.profiles.record_hostname(profile, state.get("host_key_fingerprint"),
                        state["hostname"], state["hostname_checked_at"]):
                    self.unsaved_names.add(id)
        except (ValueError, RuntimeError, OSError):
            self.unsaved_names.add(id)

    def _begin_sequence(self, action, id, *, capture=None, detail=None):
        if self.batch is not None:
            if action == "start_all" and not self.batch.probe:
                return {"ok": True}
            raise ValueError("진행 중인 연결 작업을 기다려 주세요.")
        saved = self._saved()
        single = action in ("test_one", "observe_once")
        if single and id not in saved:
            raise ValueError("등록된 WLC를 선택하세요.")
        targets = [saved[id]] if single else list(saved.values())
        probe = action in ("test_all", "test_one")
        targets = [p for p in targets if not self.monitor.state(p.id).get("running")]
        if not targets:
            if saved and action == "start_all":
                return {"ok": True}
            raise ValueError("연결할 장비를 등록하거나 진행 중인 점검을 중지하세요.")
        self.monitor.reset_login_block()
        batch = _LoginBatch(deque(targets), probe, once=action == "observe_once", capture=capture, detail=detail)
        login = self._next_login(batch)
        for p in batch.remaining:
            self.checks[p.id] = "pending"
        self.batch = batch
        try:
            Thread(target=self._finish_sequence, args=(batch, login), name="AWQM-login-sequence", daemon=True).start()
        except RuntimeError:
            self._cancel_batch()
            raise
        return {"ok": True}

    def _configure(self, data):
        if set(data) != {"action","username","password","remember","hosts"}:
            raise ValueError("공통 계정과 WLC 목록을 확인하세요.")
        if data["action"] == "configure_start" and not data["hosts"]:
            raise ValueError("점검할 WLC 관리 IP를 하나 이상 입력하세요.")
        before = self._saved()
        account_changed = self.profiles.configure_shared(data["username"], data["password"], data["remember"], data["hosts"])
        after = self._saved()
        if account_changed:
            self._cancel_batch()
            self.captures.clear()
        elif before != after:
            self._cancel_batch()
            for id in set(before) | set(after):
                if before.get(id) != after.get(id):
                    self.captures.invalidate_owner(id)
        for id, old in before.items():
            current = after.get(id)
            if current != old or account_changed:
                self.checks.pop(id, None)
                self.unsaved_names.discard(id)
                self.monitored.discard(id)
                self._oneshot_kinds.pop(id, None)
                self.alert_conditions.pop(id, None)
                if current and (current.host, current.fingerprint, current.known_hosts) == (old.host, old.fingerprint, old.known_hosts):
                    self.monitor.stop(id)
                else:
                    self.monitor.forget(id)
        return {"ok": True}

    def capture_request(self, data):
        """Dedicated authenticated desktop POST; the snapshot never reads capture data."""
        if not isinstance(data, dict):
            raise ValueError("로컬 진단 요청을 확인하세요.")
        action, key, owner = data.get("action"), data.get("view"), data.get("id")
        with self.lock:
            if self.closed:
                raise RuntimeError("로컬 세션이 종료되었습니다.")
            valid_key = isinstance(key, str) and VIEW_KEY.fullmatch(key)
            if action == "close" and set(data) == {"action", "view"} and valid_key:
                self.captures.discard(key)
                return {"ok": True}
            if self.handoff_pending:
                raise CollectionBusy("local handoff", reason="handoff_pending")
            if not isinstance(owner, str) or owner not in self._saved():
                raise ValueError("등록된 WLC를 선택하세요.")
            if action == "open" and set(data) == {"action", "id", "snapshot_id", "view"} and valid_key:
                snapshot_id = data["snapshot_id"]
                if not isinstance(snapshot_id, str) or not SNAPSHOT_ID.fullmatch(snapshot_id):
                    raise ValueError("원문 식별자를 확인하세요.")
                view_meta = self.captures.open_recent(owner, key, snapshot_id)
                if view_meta is None:
                    return {
                        "granted": False,
                        "snapshot_id": None,
                        "reason": self.captures.unavailable_reason(owner, snapshot_id),
                    }
                return view_meta.to_dict()
            if action == "check" and valid_key:
                if set(data) == {"action", "view", "id", "run_id"} and isinstance(data["run_id"], str):
                    return {"active": self.captures.active(owner, key, data["run_id"])}
                if (set(data) == {"action", "view", "id", "run_id", "snapshot_id"}
                        and isinstance(data["run_id"], str) and isinstance(data["snapshot_id"], str)):
                    return {"active": self.captures.active_recent(owner, key, data["snapshot_id"], data["run_id"])}
                raise ValueError("로컬 진단 요청을 확인하세요.")
            if action == "view" and valid_key:
                if set(data) == {"action", "view", "id", "command", "run_id"}:
                    if not isinstance(data["run_id"], str) or not isinstance(data["command"], str):
                        raise ValueError("실행과 명령을 확인하세요.")
                    return {"capture": self.captures.read(owner, key, data["run_id"], data["command"])}
                if set(data) == {"action", "view", "id", "command", "run_id", "snapshot_id"}:
                    if (not isinstance(data["run_id"], str) or not isinstance(data["command"], str)
                            or not isinstance(data["snapshot_id"], str)):
                        raise ValueError("실행과 명령을 확인하세요.")
                    return {"capture": self.captures.read_recent(
                        owner, key, data["snapshot_id"], data["run_id"], data["command"],
                    )}
                raise ValueError("로컬 진단 요청을 확인하세요.")
            rows = self.monitor.state(owner).get("tables", {}).get("AP", ((), ()))[1]
            if action == "targets" and set(data) == {"action", "id"}:
                return {"targets": sorted({row[0] for row in rows if row and isinstance(row[0], str)
                                          and AP.fullmatch(row[0])})}
            if action != "start" or set(data) != {"action", "id", "view", "detail", "target"}:
                raise ValueError("로컬 진단 요청을 확인하세요.")
            detail = None
            if data["detail"] is not None or data["target"] is not None:
                target = data["target"]
                if (not valid_key or data["detail"] not in ("show ap debug client-table", "show ap arm neighbors")
                        or not isinstance(target, str) or not AP.fullmatch(target)
                        or not any(row and row[0] == target for row in rows)):
                    raise ValueError("선택 장비에서 관측한 AP를 선택하세요.")
                detail = (data["detail"], target)
            run = self.captures.start(owner, key) if key is not None else None
            try:
                self._begin_sequence("observe_once", owner, capture=run, detail=detail)
            except Exception:
                if run is not None:
                    self.captures.discard(key)
                raise
            return {"ok": True, "run_id": run.run_id if run else None, "expires_in_ms": int(self.captures.ttl * 1000)}

    def dispatch(self, data):
        if type(data) is not dict or not isinstance(data.get("action"), str):
            raise ValueError("요청 형식을 확인하세요.")
        action = data["action"]
        with self.lock:
            if self.closed:
                raise RuntimeError("장비 모니터가 종료되었습니다.")
            if action == "read":
                if set(data) != {"action", "id", "table", "page"}:
                    raise ValueError("조회 요청을 확인하세요.")
                id, table, page = data["id"], data["table"], data["page"]
                if ((id is not None and (not isinstance(id, str) or not ID.fullmatch(id)))
                        or table not in TABLES or type(page) is not int or page < 0):
                    raise ValueError("조회 범위를 확인하세요.")
                return self._snapshot(id, table, page)
            if action == "search":
                if set(data) != {"action", "table", "query", "page"}:
                    raise ValueError("검색 요청을 확인하세요.")
                table, query, page = data["table"], data["query"], data["page"]
                if (type(table) is not str or table not in SEARCH_FIELDS or type(page) is not int or page < 0
                        or type(query) is not str or len(query) > 128 or not query.strip()
                        or any(ord(ch) < 32 or ord(ch) == 127 for ch in query)):
                    raise ValueError("검색 범위를 확인하세요.")
                return self._snapshot(None, table, page, query=query.strip())
            if action in ("service_setup", "service_dashboard"):
                if set(data) != {"action"}:
                    raise ValueError("운영 화면 요청을 확인하세요.")
                # Resolve only after an explicit handoff and confirmed local drain.
                # Never accept a URL, proxy credentials, probe WLCs, or start SCM.
                drained = self.handoff_pending and self._ownership() == "idle"
                if action == "service_setup":
                    try:
                        state = self.service_status() if self.service_status else "unknown"
                    except (OSError, RuntimeError):
                        state = "unknown"
                    if state not in ("missing", "stopped", "starting", "running", "stopping", "other"):
                        state = "unknown"
                    if not drained:
                        return {"service": state, "address": "handoff_required"}
                elif not drained:
                    raise CollectionBusy("local handoff not ready", reason="handoff_pending")
                try:
                    value = self.service_endpoint() if self.service_endpoint else None
                    endpoint = dashboard_url(value) if value is not None else None
                except (OSError, ValueError, RuntimeError):
                    endpoint = None
                if action == "service_setup":
                    return {"service": state, "address": "approved" if endpoint else "unavailable"}
                return {"url": endpoint}
            if action in ("prepare_handoff", "enable_local"):
                if set(data) != {"action"}:
                    raise ValueError("수집 전환 요청을 확인하세요.")
                if action == "prepare_handoff":
                    # Serialize with every web start/save request. Set the latch
                    # before cancellation so an error cannot reopen collection.
                    self.handoff_pending = True
                    self.captures.clear()
                    self._cancel_batch()
                    self.checks.clear()
                    self.monitored.clear()
                    self._oneshot_kinds.clear()
                    self.alert_conditions.clear()
                    self.monitor.stop_all()
                else:
                    # No automatic reconnect and no inference about SCM state.
                    # A subsequent explicit start still acquires the shared
                    # machine guard and checks the actual SCM state.
                    if self._ownership() != "idle":
                        raise CollectionBusy("local collection drain unconfirmed",
                                             reason="handoff_pending")
                    self.handoff_pending = False
                return {"ok": True, "local_ownership": self._ownership(),
                        "handoff_pending": self.handoff_pending}
            if action == "interval":
                if set(data) != {"action", "seconds"}:
                    raise ValueError("수집 주기를 확인하세요.")
                seconds = data["seconds"]
                self.profiles.set_poll_interval(seconds)
                self.monitor.configure_interval(seconds)
                self.interval = seconds
                return {"ok": True}
            if action == "alerts":
                if set(data) != {"action", "enabled"} or type(data["enabled"]) is not bool:
                    raise ValueError("알림 설정을 확인하세요.")
                if data["enabled"] != self.alerts_enabled:
                    self.profiles.set_alerts_enabled(data["enabled"])
                    self.alerts_enabled = data["enabled"]
                    self.alert_conditions.clear()
                return {"ok": True}
            id = data.get("id")
            if action in ("stop", "remove"):
                if not isinstance(id, str) or id not in self._saved() or set(data) != {"action", "id"}:
                    raise ValueError("장비 요청을 확인하세요.")
                if self.batch:
                    self.batch.remaining = deque(p for p in self.batch.remaining if p.id != id)
                    if self.checks.get(id) == "pending":
                        self.checks.pop(id, None)
                self.monitored.discard(id)
                self._oneshot_kinds.pop(id, None)
                self.alert_conditions.pop(id, None)
                if action == "stop":
                    self.captures.stop_device(id)
                    self.monitor.stop(id)
                else:
                    self.captures.invalidate_owner(id)
                    self.checks.pop(id, None)
                    self.unsaved_names.discard(id)
                    self.monitor.forget(id)
                    self.profiles.remove(id)
                    self._registered_ids = tuple(item for item in self._registered_ids if item != id)
                return {"ok": True}
            if self.handoff_pending:
                # In particular, a stale tab must not change saved credentials
                # or restart a session while the operator is handing off.
                raise CollectionBusy("explicit local enable required", reason="handoff_pending")
            if action in ("configure", "configure_start"):
                self._configure(data)
                return self._begin_sequence("start_all", None) if action == "configure_start" else {"ok": True}
            if action in ("test_all", "start_all") and set(data) == {"action"}:
                return self._begin_sequence(action, None)
            if action == "test_one" and isinstance(id, str) and set(data) == {"action", "id"}:
                return self._begin_sequence(action, id)
            raise ValueError("장비 설정 요청을 확인하세요.")
