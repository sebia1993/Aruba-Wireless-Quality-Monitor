"""Capability-scoped current-user device settings and observations for the local browser."""
from collections import deque
from dataclasses import dataclass
import re
from threading import RLock, Thread
import time

from . import __version__
from .cli_response import PARSE_REASON_LABELS, sanitize_diagnostics
from .collection_owner import CollectionBusy
from .device_monitor import ASSOCIATION, CPU, DeviceMonitor
from .desktop_endpoint import dashboard_url
from .device_profiles import Profiles
from .service_config import ID

PAGE_SIZE = 100
TABLES = ("장비", "AP", "Radio", "SSID / BSSID", "명령 결과")
SEARCH_FIELDS = {"AP": (0, 1, 2), "Radio": (0,), "SSID / BSSID": (0, 1, 2)}
MAC_QUERY = re.compile(r"(?:[0-9a-f]{12}|(?:[0-9a-f]{2}:){5}[0-9a-f]{2}|(?:[0-9a-f]{2}-){5}[0-9a-f]{2}|(?:[0-9a-f]{4}\.){2}[0-9a-f]{4})", re.I)


def _mac(value):
    return re.sub(r"[:.\-]", "", value).casefold() if MAC_QUERY.fullmatch(value) else None


def _dashboard_metric(source, live):
    value = source.get("value")
    observed_at = source.get("last_success_at")
    if type(value) not in (int, float) or type(observed_at) not in (int, float):
        return {"value": None, "observed_at": None, "status": "unmeasured"}
    current = live and source.get("status") == "parsed"
    return {"value": value, "observed_at": observed_at, "status": "current" if current else "previous"}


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
                matches.append((source, host, freshness, *row))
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


class DeviceWeb:
    """Share one profile store and monitor across all tabs of the desktop process."""
    def __init__(self, profiles=None, monitor=None, *, service_endpoint=None, service_status=None):
        self.profiles = profiles if profiles is not None else Profiles()
        self.monitor = monitor if monitor is not None else DeviceMonitor()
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
        self.monitor.on_connection_result = self._reconnect_result
        if monitor is None:
            self.monitor.configure_interval(self.interval)

    def close(self):
        with self.lock:
            self.closed = True
            self._cancel_batch()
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
        return {p.id: p for p in self.profiles.list()}

    def _ownership(self):
        owner_state = getattr(self.monitor, "ownership_state", None)
        return owner_state() if owner_state else "unknown"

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
            for src in raw_sources:
                if not isinstance(src, dict):
                    continue
                item = dict(src)
                if "diagnostics" in item:
                    item["diagnostics"] = sanitize_diagnostics(item["diagnostics"])
                if "reason_code" in item and item["reason_code"] not in PARSE_REASON_LABELS:
                    item["reason_code"] = None
                safe_sources.append(item)
            sources_by_command = {src.get("command"): src for src in safe_sources}
            running = state.get("running", False)
            stale = state.get("stale", False)
            live = running and not stale
            entries.append({
                "id": slot, "profile": {"id": p.id, "host": p.host, "username": p.username},
                "hostname": hostname, "hostname_checked_at": checked_at,
                "hostname_status": name_status or ("cached" if hostname else "unknown"),
                "test_status": self.checks.get(slot, "untested"),
                "can_start": not running and bool(password),
                "observed_host": observed.host if observed else None,
                "status": state.get("status", "대기"), "running": running,
                "stale": stale, "observed_at": state.get("observed_at"),
                "summary": {"cpu": _dashboard_metric(sources_by_command.get(CPU, {}), live),
                            "active_connections": _dashboard_metric(sources_by_command.get(ASSOCIATION, {}), live)},
                "connection": state.get("connection", "미연결"), "cli": state.get("cli", "미실행"),
                "observation": state.get("observation") or "미측정",
                "current_command": state.get("current_command"), "retry_at": state.get("retry_at"),
                "next_poll_at": state.get("next_poll_at"), "sources": safe_sources,
            })
        if query is None:
            if id not in saved:
                id = next(iter(saved), None)
            headers, rows = states.get(id, {}).get("tables", {}).get(table, ((), ()))
            if table == "장비" and rows and names.get(id):
                rows = [("호스트네임", names[id]), *rows]
        else:
            headers, rows = _search_rows(states, names, table, query)
        start = page * PAGE_SIZE
        return {"collector_version": __version__, "local_ownership": self._ownership(),
                "handoff_pending": self.handoff_pending,
                "slots": entries, "account": {"username":username, "has_password":bool(password), "remember":remember},
                "testing": self.batch is not None,
                "interval": self.interval, "alerts_enabled": self.alerts_enabled,
                "alerts": list(self.alert_history), "table": {"id": id, "name": table, "headers": headers,
                "rows": rows[start:start + PAGE_SIZE], "total": len(rows), "page": page,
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
            for p in batch.remaining:
                self.checks[p.id] = "skipped"

    def _next_login(self, batch):
        profile = batch.remaining.popleft()
        batch.current = profile.id
        username, password, _ = self.profiles.shared_credentials()
        if not password or username != profile.username:
            raise ValueError("공통 조회 계정과 비밀번호를 다시 입력하세요.")
        login = self.monitor.start(profile, password, probe=batch.probe)
        self.checks[profile.id] = "testing"
        self.unsaved_names.discard(profile.id)
        self.alert_conditions.pop(profile.id, None)
        if batch.probe:
            self.monitored.discard(profile.id)
        else:
            self.monitored.add(profile.id)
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

    def _begin_sequence(self, action, id):
        if self.batch is not None:
            if action == "start_all" and not self.batch.probe:
                return {"ok": True}
            raise ValueError("진행 중인 연결 작업을 기다려 주세요.")
        saved = self._saved()
        if action == "test_one" and id not in saved:
            raise ValueError("등록된 WLC를 선택하세요.")
        targets = [saved[id]] if action == "test_one" else list(saved.values())
        probe = action != "start_all"
        targets = [p for p in targets if not self.monitor.state(p.id).get("running")]
        if not targets:
            if saved and not probe:
                return {"ok": True}
            raise ValueError("연결할 장비를 등록하거나 진행 중인 점검을 중지하세요.")
        self.monitor.reset_login_block()
        batch = _LoginBatch(deque(targets), probe)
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
        if account_changed or before != after:
            self._cancel_batch()
        for id, old in before.items():
            current = after.get(id)
            if current != old or account_changed:
                self.checks.pop(id, None)
                self.unsaved_names.discard(id)
                self.monitored.discard(id)
                self.alert_conditions.pop(id, None)
                if current and (current.host, current.fingerprint, current.known_hosts) == (old.host, old.fingerprint, old.known_hosts):
                    self.monitor.stop(id)
                else:
                    self.monitor.forget(id)
        return {"ok": True}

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
                    self._cancel_batch()
                    self.checks.clear()
                    self.monitored.clear()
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
                self.alert_conditions.pop(id, None)
                if action == "stop":
                    self.monitor.stop(id)
                else:
                    self.checks.pop(id, None)
                    self.unsaved_names.discard(id)
                    self.monitor.forget(id)
                    self.profiles.remove(id)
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
