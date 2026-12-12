"""Current-user adapter for the operations UI. All entry points require the loopback session."""
from collections.abc import Mapping
from functools import lru_cache
from secrets import token_hex
from time import time
from weakref import ref
from threading import RLock

from .audit import AuditLog
from .ap_focus_history import APFocusHistory, BANDS, FocusConflict
from .ap_detail_host import READ as AP_DETAIL_READ, DESIGNATE as AP_DETAIL_DESIGNATE, CANCEL as AP_DETAIL_CANCEL
from .display_settings import index_groups
from .cli_response import sanitize_diagnostics
from .diagnostic_exports import ExportDenied, prepare_export
from .local_diagnostics import CPU, _safe_user_root
from .service_config import safe_path
from .operations_capacity import Capacity
from .operations_overview import summarize
from .operations_queries import READ_PATHS, local_path, query_fields, read_query, target_id
from . import hang_web
from .service_config import load_hang_policy, set_hang_pilot
from .user_interests import UserInterests


class DesktopOperations:
    def __init__(self, devices, diagnostics):
        self.devices = devices
        self.diagnostics = diagnostics
        self.root = devices.profiles.root
        self._lock = RLock()
        self.capacity = Capacity(self.root / "data")
        self._audit = None
        self._interests = None
        self._focus = None
        self._focus_lock = RLock()
        self._focus_handles = {}
        self._focus_epoch = token_hex(16)

    def _metadata_path(self, name):
        root = _safe_user_root(self.root / "data").parent
        path = safe_path(root, name)
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        for suffix in ("-wal", "-shm", "-journal"):
            safe_path(root, name + suffix)
        return path

    @property
    def interests(self):
        with self._lock:
            path = self._metadata_path("data/interests.db")
            if self._interests is None:
                self._interests = UserInterests(path)
            return self._interests

    @property
    def focus(self):
        with self._lock:
            path=self._metadata_path("data/ap-focus.db")
            if self._focus is None:
                self._focus=APFocusHistory(path,time)
            return self._focus

    @staticmethod
    def _episode_id(value):
        if (not isinstance(value,str) or not value.isascii() or not value.isdigit() or
                not 1<=len(value)<=15 or int(value)<1):
            raise ValueError("invalid focus episode")
        return int(value)

    def _focus_target(self, view, anchor):
        anchor=target_id(anchor)
        with view.lock:
            physical=view.physical_interest_target(anchor)
            cached=next((r for r in view.rows if r["id"]==anchor),None)
            if physical is None or cached is None or cached["band"] not in BANDS:
                return None,None
            fingerprint=self.interests.ap_fingerprint(physical)
            return fingerprint,cached

    def _radio_location(self):
        lookup=self.focus.locations()
        fingerprint=self.interests.ap_fingerprint if lookup else lambda _:None
        @lru_cache(maxsize=12000)
        def resolve(physical):
            return lookup.get(fingerprint(physical)) if physical else None
        return resolve

    def _focus_response(self, path, request):
        route=path.path
        view=self.diagnostics.view()
        fields=request.get("fields")
        if "fields" not in request:
            if route=="/api/ap-focus":
                q=query_fields(path,(),("state","q","impact","controller","page"))
                state=q.get("state","active")
                if state not in {"active","ended"}:
                    raise ValueError("invalid focus status")
                return 200,self.focus.list(ended=state=="ended",query=q.get("q",""),impact=q.get("impact") or None,
                                           controller=q.get("controller",""),page=int(q.get("page","1")))
            if route=="/api/ap-focus/location":
                q=query_fields(path,{"anchor"})
                fingerprint,_=self._focus_target(view,q["anchor"])
                return (200,{"location":self.focus.locations().get(fingerprint)}) if fingerprint else (404,{"error":"focus_target_unconfirmed"})
            if route=="/api/ap-focus/status":
                q=query_fields(path,{"anchor"})
                fingerprint,_=self._focus_target(view,q["anchor"])
                row=self.focus.current(fingerprint) if fingerprint else None
                return 200,{"id":row["id"] if row else None}
            if route=="/api/ap-focus/detail":
                q=query_fields(path,{"id"})
                eid=self._episode_id(q["id"])
                item=self.focus.detail(eid)
                if item is None:
                    return 404,{"error":"focus_episode_unknown"}
                info=self._focus_handles.get(eid)
                ap_token=None
                host=info[0]() if info else None
                if (item["ended"] is None and host is not None and not self.devices.handoff_pending
                        and host is getattr(self.devices,"ap_detail",None) and host.is_current(*info[1:])):
                    ap_token=info[1]
                return 200,{**item,"ap_token":ap_token,"measurement":"local_provider" if ap_token else "not_available"}
            raise ValueError("invalid focus read")
        if type(fields) is not dict or path.query:
            raise ValueError("invalid focus action")
        with self._focus_lock:
            try:
                if route=="/api/ap-focus/start" and set(fields)=={"anchor"}:
                    if self.devices.handoff_pending:
                        return 409,{"error":"local_collection_handoff"}
                    token=target_id(fields["anchor"])
                    fingerprint,row=self._focus_target(view,token)
                    if not fingerprint:
                        return 404,{"error":"focus_target_unconfirmed"}
                    existing=self.focus.current(fingerprint)
                    if existing:
                        return 200,{"id":existing["id"],"already_active":True}
                    current=view.page(size=1,token=token)
                    if not current["available"] or not current["rows"] or not current["rows"][0]["display_fresh"]:
                        return 409,{"error":"focus_current_observation_required"}
                    ap_token=current["rows"][0]["ap_token"]
                    host=getattr(self.devices,"ap_detail",None)
                    generation,binding=None,None
                    if host is not None and (binding:=host.active_receipt(ap_token)) is not None:
                        code,data=host.designate_bound(binding)
                        if code!=202:
                            return code,data
                        generation=data["generation"]
                    try:
                        location=self.focus.locations().get(fingerprint,"")
                        item=self.focus.track(fingerprint,row["ap_name"],location,row["band"],
                                              controller=row.get("controller",""),generation=generation,
                                              epoch=self._focus_epoch if generation is not None else None)
                    except BaseException:
                        if generation is not None:
                            host.finish_bound(binding,generation)
                        raise
                    if generation is not None:
                        self._focus_handles[item["id"]]=(ref(host),ap_token,binding,generation)
                    return 201,{"id":item["id"],"measurement":"local_provider" if generation is not None else "not_available"}
                if route=="/api/ap-focus/location" and set(fields)=={"anchor","location"}:
                    fingerprint,_=self._focus_target(view,fields["anchor"])
                    if not fingerprint:
                        return 404,{"error":"focus_target_unconfirmed"}
                    return 200,{"location":self.focus.set_location(fingerprint,fields["location"])}
                if route=="/api/ap-focus/end" and set(fields)=={"id"}:
                    eid=self._episode_id(fields["id"])
                    state=self.focus.detail(eid)
                    if state is None or state["ended"] is not None:
                        return 409,{"error":"focus_generation_changed"}
                    info=self._focus_handles.pop(eid,None)
                    host=info[0]() if info else None
                    final=host.finish_bound(info[2],info[3]) if host and not self.devices.handoff_pending else None
                    return 200,self.focus.finish(eid,final=final)
                if route=="/api/ap-focus/note" and {"id","text"}<=set(fields)<={"id","text","impact","note"}:
                    eid=self._episode_id(fields["id"])
                    note=self._episode_id(fields["note"]) if "note" in fields else None
                    return 200,self.focus.note(eid,fields["text"],fields.get("impact") or None,note_id=note)
            except FocusConflict as exc:
                return 409,{"error":str(exc)}
        raise ValueError("invalid focus action")

    def audit_log(self):
        with self._lock:
            path = self._metadata_path("logs/web-audit.db")
            if self._audit is None:
                self._audit = AuditLog(path)
            return self._audit

    def record(self, event, target=None):
        self.audit_log().record("desktop-user", event, target)

    def _manual(self, action, fields):
        with self.devices.lock:
            collecting = (not self.devices.closed and not self.devices.handoff_pending and
                          self.devices._ownership() == "active")
            return 200, self.diagnostics.manual_jobs(action, fields, self.audit_log, collecting=collecting)

    def overview(self, view, filters):
        with self.devices.lock:
            slots = tuple(self.devices._registered_ids)
            profiles_list = tuple(self.devices.profiles.list()) if hasattr(self.devices.profiles, "list") else ()
            groups = {}
            if profiles_list and hasattr(self.devices.profiles, "display_groups"):
                groups = index_groups(self.devices.profiles.display_groups()["groups"], {p.id for p in profiles_list})
            scope_rev = int(getattr(self.devices, "observation_scope_revision", 0) or 0)
        if profiles_list:
            ordered_ids = tuple(p.id for p in profiles_list)
            profiles_by_id = {p.id: p for p in profiles_list}
            registered = ordered_ids
        elif slots:
            ordered_ids = slots
            profiles_by_id = {}
            registered = ordered_ids
        elif scope_rev > 0:
            ordered_ids = ()
            profiles_by_id = {}
            registered = ()
        else:
            ordered_ids = ()
            profiles_by_id = {}
            registered = None
        status = []
        disabled = (self.devices.profiles.memory_disabled_hosts()
                    if hasattr(self.devices.profiles,"memory_disabled_hosts") else ())
        # tray_metadata copies fixed fields only, never polls a controller or loads table bodies.
        monitor = self.devices.monitor
        metadata = monitor.tray_metadata(ordered_ids) if (ordered_ids and hasattr(monitor, "tray_metadata")) else ()
        indexed = {r["id"]: r for r in metadata or ()}
        for slot in ordered_ids:
            item = indexed.get(slot, {})
            prof = profiles_by_id.get(slot)
            sources = item.get("sources", ())
            successes = [s["last_success_at"] for s in sources if s.get("last_success_at") is not None]
            failures = [s for s in sources if s.get("reason_code") and s.get("last_attempt_at") is not None]
            latest_error = max(failures, key=lambda s: s["last_attempt_at"], default={})
            status.append({
                "id": slot,
                "status": item.get("status"),
                "connection": item.get("connection"),
                "running": bool(item.get("running", False)),
                "stale": bool(item.get("stale", False)),
                "hostname": item.get("hostname"),
                "hostname_status": item.get("hostname_status"),
                "display_group": groups.get(slot),
                "management_ip": prof.host if prof is not None else None,
                "cpu": item.get("cpu"),
                "cpu_interval_seconds": getattr(self.devices, "interval", None),
                "desktop_memory": ({"status":"disabled"} if prof and prof.host in disabled else
                                   item.get("memory")),
                "cpu_observed_at": next((s.get("last_success_at") for s in sources
                                         if s.get("command") == CPU), None),
                "last_success_at": max(successes, default=None),
                "next_due_at": item.get("next_poll_at") if item.get("running") else None,
                "recent_error": latest_error.get("reason_code"),
            })
        storage = self.diagnostics.status()
        captures = getattr(self.devices, "captures", None)
        capture_lookup = None
        if captures is not None and hasattr(captures, "source_sidecar"):
            def capture_lookup(owner, command, status, run_id):
                return captures.source_sidecar(owner, command, source_status=status, source_run_id=run_id)
        summary = summarize(
            view, filters, source="desktop", storage=storage,
            controller_status=status, capacity=self.capacity,
            registered_controllers=registered,
            capture_lookup=capture_lookup,
        )
        state = self._service_state()
        if state == "running":
            from .hang_local_client import LocalServiceUnavailable, service_request
            try:
                code, current = service_request("GET", "/api/hang/overview", {})
                summary.update(current if code == 200 else {"hang_summary_unavailable": True})
            except LocalServiceUnavailable:
                summary["hang_summary_unavailable"] = True
        elif state in ("stopped", "missing") and not getattr(self.devices, "handoff_pending", False):
            summary.update(hang_web.overview(view, self.root))
        return summary

    def cluster_sources(self, slot):
        """Only local, redacted capture metadata. No raw bytes or account identifiers."""
        from .cluster import AP_LOAD, CLIENT_LOAD, MEMBERSHIP
        captures = getattr(self.devices, "captures", None)
        if not hasattr(captures, "recent_metadata"):
            return []
        rows = []
        for command, label in ((MEMBERSHIP, "클러스터 멤버십"), (AP_LOAD, "클러스터 AP 부하"),
                               (CLIENT_LOAD, "클러스터 단말 부하")):
            meta = captures.recent_metadata(slot, command)
            if meta is not None:
                rows.append({"command": command, "label": label, "status": meta.parse_status,
                             "run_id": meta.run_id, "capture": meta.to_sidecar()})
        return rows

    def desktop_observation_cache(self, *, include_tables=True):
        """Read-only snapshot of cached desktop DeviceMonitor AP/BSS/source tables (zero SSH)."""
        monitor = getattr(self.devices, "monitor", None)
        if monitor is None or not hasattr(monitor, "state"):
            return None
        captures = getattr(self.devices, "captures", None)
        has_sidecar = captures is not None and hasattr(captures, "source_sidecar")
        with self.devices.lock:
            slots_ids = tuple(self.devices._registered_ids)
            profiles = tuple(self.devices.profiles.list()) if hasattr(self.devices.profiles, "list") else ()
        ordered = tuple(p.id for p in profiles) if profiles else slots_ids
        slots = {}
        ap_rows = []
        bss_rows = []

        def _int_or_none(value):
            if isinstance(value, int) and not isinstance(value, bool):
                return value
            if isinstance(value, str):
                s = value.strip()
                if s.isdigit():
                    return int(s)
            return None

        for slot in ordered:
            state = monitor.state(slot) or {}
            if not isinstance(state, dict):
                continue
            tables = state.get("tables") or {}
            filter_keys = state.get("row_filter_keys") or {}
            safe_sources = []
            for src in state.get("sources") or ():
                if not isinstance(src, dict):
                    continue
                item = {
                    k: src.get(k) for k in (
                        "command", "label", "status", "rows", "reason_code",
                        "last_success_at", "last_attempt_at", "next_due_at", "run_id",
                    )
                }
                item["stale"] = bool(src.get("stale"))
                raw_diag = src.get("diagnostics")
                if isinstance(raw_diag, dict):
                    item["diagnostics"] = sanitize_diagnostics(raw_diag)
                if has_sidecar and item.get("command"):
                    try:
                        item["capture"] = captures.source_sidecar(
                            slot, item["command"],
                            source_run_id=item.get("run_id"),
                            source_status=item.get("status"),
                            current_command=state.get("current_command"),
                        )
                    except Exception:
                        item["capture"] = None
                safe_sources.append(item)
            slots[slot] = {
                "hostname": state.get("hostname"),
                "running": bool(state.get("running")),
                "stale": bool(state.get("stale")),
                "current_command": state.get("current_command"),
                "observed_at": state.get("observed_at"),
                "sources": safe_sources,
                "cluster_sources": self.cluster_sources(slot),
            }
            if not include_tables:
                continue
            ap_cols, ap_data = tables.get("AP", ((), ()))
            if ap_cols and ap_data:
                for row in ap_data:
                    if not isinstance(row, (list, tuple)) or len(row) < 6:
                        continue
                    ap_rows.append({
                        "controller": slot,
                        "ap_name": str(row[0]),
                        "ap_group": None if row[2] in ("", "미확인", "—") else str(row[2]),
                        "model": None if row[3] in ("", "미확인", "—") else str(row[3]),
                        "status": None if row[4] in ("", "미확인", "—") else str(row[4]),
                        "active_listed": None if row[5] in ("", "미확인", "—") else str(row[5]),
                        "inventory_at": None if (len(row) < 7 or row[6] in ("", "—")) else str(row[6]),
                        "active_at": None if (len(row) < 8 or row[7] in ("", "—")) else str(row[7]),
                    })
            bss_cols, bss_data = tables.get("SSID / BSSID", ((), ()))
            bss_keys = filter_keys.get("SSID / BSSID") or ()
            if bss_cols and bss_data:
                for idx, row in enumerate(bss_data):
                    if not isinstance(row, (list, tuple)) or len(row) < 4:
                        continue
                    fkey = bss_keys[idx] if idx < len(bss_keys) and isinstance(bss_keys[idx], Mapping) else {}
                    # Exact SSID preservation (including "" and literal "미확인").
                    exact_ssid = fkey["ssid"] if "ssid" in fkey and fkey["ssid"] is not None else (
                        "" if row[1] == "(빈 SSID)" else str(row[1])
                    )
                    band_val = fkey.get("band") or (None if row[3] in ("", "미확인", "—") else str(row[3]))
                    bss_rows.append({
                        "controller": slot,
                        "ap_name": str(row[0]),
                        "ssid": exact_ssid,
                        "bssid": str(row[2]),
                        "band": band_val,
                        "channel": None if (len(row) < 5 or row[4] in ("", "미확인", "—")) else str(row[4]),
                        "bss_clients": _int_or_none(row[5]) if len(row) > 5 else None,
                        "assoc_clients": _int_or_none(row[6]) if len(row) > 6 else None,
                        "bss_at": None if (len(row) < 8 or row[7] in ("", "—")) else str(row[7]),
                        "assoc_at": None if (len(row) < 9 or row[8] in ("", "—")) else str(row[8]),
                    })
        return {"slots": slots, "ap_rows": ap_rows, "bss_rows": bss_rows}

    def evidence(self, view, detail):
        scope = view.incidents.capture_scope(detail["incident_id"], detail["revision"])
        if not scope or scope["observed_at"] != detail["evidence"].get("observed_at"):
            return {"available": False, "reason": "identity_unconfirmed"}
        binding = self.diagnostics.capture_evidence(scope["radio_id"], scope["observed_at"])
        if not binding:
            return {"available": False, "reason": "capture_not_retained"}
        owner = scope["controller"]
        command = "show ap radio-summary"
        if (binding.get("slot_id") != owner or binding.get("scope") != "radio"
                or binding.get("command") != command or binding.get("context") != scope["context"]
                or binding.get("radio_id") != scope["radio_id"] or binding.get("observed_at") != scope["observed_at"]
                or not binding.get("epoch") or not scope["context"].endswith("|" + binding["epoch"])):
            return {"available": False, "reason": "identity_unconfirmed"}
        with self.devices.lock:
            if self.devices.closed or self.devices.handoff_pending or owner not in self.devices._registered_ids:
                return {"available": False, "reason": "capture_scope_changed"}
            state = self.devices.captures.evidence_status(owner, command, binding["run_id"], binding["snapshot_id"],
                                                         binding["identity_epoch"], binding["captured_at"])
        if state != "available":
            return {"available": False, "reason": state}
        return {"available": True, "owner": owner, "command": command, "snapshot_id": binding["snapshot_id"],
                "run_id": binding["run_id"], "revision": detail["revision"], "captured_at": binding["captured_at"], "observed_at": scope["observed_at"]}

    def _manual_available(self):
        try:
            _, state = self._manual("list", {})
            return bool(isinstance(state, dict) and state.get("enabled"))
        except Exception:
            return False

    def rf_context(self):
        with self.devices.lock:
            slots = tuple(self.devices._registered_ids)
            profiles_list = tuple(self.devices.profiles.list()) if hasattr(self.devices.profiles, "list") else ()
            groups = {}
            group_error = False
            if profiles_list and hasattr(self.devices.profiles, "display_groups"):
                try:
                    groups = index_groups(self.devices.profiles.display_groups()["groups"], {p.id for p in profiles_list})
                except Exception:
                    group_error = True
        registered = tuple(p.id for p in profiles_list) if profiles_list else slots
        return {
            "display_groups": groups,
            "display_group_error": group_error,
            "registered_controllers": registered,
        }

    def _service_state(self):
        status = getattr(self.devices, "service_status", None)
        return status() if status else "missing"

    def _hang(self, path, request):
        route = path.path
        fields = request.get("fields")
        service_state = self._service_state()
        if service_state == "running":
            from .hang_local_client import LocalServiceUnavailable, service_request
            try:
                return service_request("POST" if "fields" in request else "GET",
                                       request["source"], fields if "fields" in request else {})
            except LocalServiceUnavailable:
                return 503, {"error": "service_owner_required"}
        if self.devices.handoff_pending:
            return 503, {"error": "service_owner_required"}
        if service_state not in ("missing", "stopped"):
            return 503, {"error": "service_owner_required"}
        if "fields" not in request and route in hang_web.READS:
            owners = {p.host: p.id for p in self.devices.profiles.list()} if route == "/api/hang/detail" else None
            return hang_web.read(path, self.diagnostics.view(), self.record, owners=owners)
        if path.query or not isinstance(fields, dict) and "fields" in request:
            raise ValueError("invalid hang request")
        with self.devices.lock:
            if self.devices.handoff_pending or self.devices.closed:
                return 503, {"error": "service_owner_required"}
            if route == "/api/hang/action" and isinstance(fields, dict):
                return self.diagnostics.record_hang_action(fields, self.record)
            if route == "/api/hang/policy" and "fields" not in request:
                gate = getattr(self.devices.monitor, "role_gate", None)
                policy = load_hang_policy(self.root)
                roles = [hang_web.node_status(self.root, p.id, p.host, gate, policy)
                         for p in self.devices.profiles.list()] if gate else []
                return 200, {"enabled": policy.enabled, "mode": "shadow",
                             "path": "PATH_C_PASSIVE_ONLY", "roles": roles}
            if route == "/api/hang/paths" and fields is not None:
                profile = self.devices._saved().get(fields.get("id"))
                with self.devices.monitor.configuration_lease():
                    return hang_web.set_paths(self.root, getattr(profile, "host", None),
                                              getattr(self.devices.monitor, "role_gate", None),
                                              load_hang_policy(self.root), fields, self.record)
            if route == "/api/hang/policy" and fields is not None and set(fields) == {"enabled"}:
                from .collection_owner import local_collection_lease
                if fields["enabled"] not in ("true", "false"):
                    raise ValueError("invalid pilot toggle")
                if self.devices._ownership() != "idle" or self.devices.batch:
                    return 409, {"error": "stop_collection_before_policy_change"}
                enabled = fields["enabled"] == "true"
                with local_collection_lease():
                    gate = self.devices.make_role_gate() if enabled else None
                    self.record("hang_policy")
                    set_hang_pilot(self.root, enabled)
                    self.devices.monitor.role_gate = gate
                return 200, {"enabled": enabled}
            if route == "/api/hang/trust" and isinstance(fields, dict) and set(fields) == {"id", "public_key", "fingerprint"}:
                gate = getattr(self.devices.monitor, "role_gate", None)
                profile = self.devices._saved().get(fields["id"])
                if not gate or not profile:
                    return 409, {"error": "hang_role_unavailable"}
                self.record("hang_host_trust")
                return 200, self.devices.monitor.approve_role_key(
                    self.devices.profiles, profile, fields["public_key"], fields["fingerprint"])
            if route == "/api/hang/role" and fields is not None and set(fields) == {"id"}:
                gate = getattr(self.devices.monitor, "role_gate", None)
                profile = self.devices._saved().get(fields["id"])
                if not gate or not profile:
                    return 409, {"error": "hang_role_unavailable"}
                username, password, _ = self.devices.profiles.shared_credentials()
                if not password or username != profile.username:
                    return 409, {"error": "credentials_required"}
                self.record("hang_role_recheck")
                self.devices.monitor.recheck_role(profile, password)
                return 202, {"queued": True}
        raise ValueError("unknown hang route")

    def dispatch(self, request):
        if not isinstance(request, dict) or set(request) not in ({"source"}, {"source", "fields"}):
            raise ValueError("Invalid desktop operation")
        path = local_path(request["source"])
        if self.devices.closed:
            raise RuntimeError("Local session closed")
        if path.path.startswith("/api/hang/"):
            return self._hang(path, request)
        if path.path.startswith("/api/admin/") or path.path in ("/api/association-history", "/api/association-history/search"):
            raise ExportDenied("Service administrator controls require an authorized service session")
        if path.path=="/api/ap-focus" or path.path.startswith("/api/ap-focus/"):
            return self._focus_response(path,request)
        if path.path in {AP_DETAIL_READ,AP_DETAIL_DESIGNATE,AP_DETAIL_CANCEL}:
            host=getattr(self.devices,"ap_detail",None)
            if host is None or self.devices.handoff_pending:
                if path.path==AP_DETAIL_READ and "fields" not in request:
                    return 200,{"phase":"detail_unavailable","enabled":False}
                raise ExportDenied("Local AP detail unavailable")
            if path.path==AP_DETAIL_READ and "fields" in request:
                raise ValueError("AP detail read does not accept action fields")
            return host.dispatch(path,request.get("fields"))
        if "fields" in request:
            if path.query:
                raise ValueError("Invalid form")
            return self._change(path.path, request["fields"])
        if path.path == "/api/controller-memory":
            if self.devices.handoff_pending:
                raise ExportDenied("Local collection is handing off")
            q=query_fields(path,{"id"})
            with self.devices.lock:
                profile=self.devices._saved().get(q["id"])
                if profile is None:
                    return 404,{"error":"unknown_controller"}
                enabled=self.devices.profiles.memory_enabled(profile)
            metadata=self.devices.monitor.tray_metadata((profile.id,))
            state=metadata[0].get("memory") if metadata else None
            if not enabled:
                state={"status":"disabled","data":None,"observed_at":None}
            return 200,{"enabled":enabled,**(state or {"status":"not_run","data":None,"observed_at":None})}
        if path.path == "/api/manual-jobs" and not path.query:
            return self._manual("list", {})
        view = self.diagnostics.view()
        if path.path == "/api/interests" and not path.query:
            self.record("interest_list", "self")
            return 200, self.interests.list("desktop-user", view)
        if path.path in READ_PATHS:
            from .preflight import evaluate_preflight
            manual_enabled = self._manual_available() if path.path == "/api/incidents/manual-investigation" else None
            status,data=read_query(
                path, view, self.record, overview=self.overview, evidence=self.evidence,
                interests=self.interests if path.path in ("/api/ap-radios", "/api/observations/ap", "/api/observations/aps") else None,
                preflight=lambda: evaluate_preflight(self.root),
                source="desktop", role="operator",
                desktop_cache=(lambda: self.desktop_observation_cache(include_tables=False)) if path.path == "/api/observations/diagnostics" else (self.desktop_observation_cache if path.path.startswith("/api/observations/") else None),
                manual_available=manual_enabled,
                rf_context=self.rf_context if path.path.startswith("/api/rf/") or path.path=="/api/radios" else None,
                radio_location=self._radio_location() if path.path=="/api/radios" else None,
            )
            if path.path=="/api/radios" and "rf_groups" in data:
                active=self.focus.active_index()
                if active:
                    for row in data.get("rows",()):
                        physical=view.physical_interest_target(row["id"])
                        if physical:
                            row["focus_id"]=active.get(self.interests.ap_fingerprint(physical))
            if status == 200 and path.path in hang_web.ROW_ROUTES and not getattr(self.devices, "handoff_pending", False):
                state = self._service_state()
                if state in ("stopped", "missing"):
                    hang_web.mark_rows(view, path.path, data, self.root)
            return status,data
        if path.path in {
            "/api/history.csv", "/api/history.html", "/api/incident/report.csv", "/api/incident/report.html",
            "/api/incidents/manual-investigation.csv", "/api/incidents/manual-investigation.html",
            "/api/rf/export.xlsx", "/api/rf/export.html",
        }:
            manual_enabled = self._manual_available() if path.path.startswith("/api/incidents/manual-investigation.") else None
            event, target, render = prepare_export(
                request["source"], "operator", view, query_fields,
                host_source="desktop", manual_available=manual_enabled,
                rf_context=self.rf_context if path.path.startswith("/api/rf/") else None,
            )
            self.record(event, target)
            return 200, render()
        return 404, {"error": "unknown_query"}

    def _change(self, route, fields):
        if not isinstance(fields, dict) or not all(isinstance(v, str) for v in fields.values()):
            raise ValueError("Invalid form")
        if route == "/api/controller-memory/configure":
            if set(fields)!={"id","enabled"} or fields["enabled"] not in {"on","off"}:
                raise ValueError("invalid memory collection preference")
            return 200,self.devices.dispatch(dict(action="memory_collection",id=fields["id"],
                                                  enabled=fields["enabled"]=="on"))
        if route in {"/api/manual-jobs/reserve", "/api/manual-jobs/cancel"}:
            action = route.rsplit("/",1)[-1]
            expected = {"epoch","request_id","id"} if action == "reserve" else {"epoch","receipt_id"}
            if set(fields) != expected:
                raise ValueError("Invalid reservation")
            return self._manual(action, fields)
        if route == "/api/incident/review":
            if set(fields) != {"id", "revision", "request_id", "verdict", "reason", "candidate"}:
                raise ValueError("Invalid review")
            return 200, self.diagnostics.review(target_id(fields["id"]), int(fields["revision"]), fields["request_id"],
                                                "desktop-user", fields["verdict"], fields["reason"], fields["candidate"])
        if route not in {"/api/interests/add", "/api/interests/add-ap", "/api/interests/remove"}:
            return 404, {"error": "unknown_action"}
        add_ap = route.endswith("/add-ap")
        if set(fields) != ({"id", "anchor"} if add_ap else {"id"}):
            raise ValueError("Invalid interest")
        ident, view = target_id(fields["id"]), self.diagnostics.view()
        if add_ap:
            value = self.interests.add_ap("desktop-user", ident, target_id(fields["anchor"]), view)
        elif route.endswith("/add"):
            value = self.interests.add("desktop-user", ident, view)
        else:
            value = self.interests.remove("desktop-user", ident, view)
        self.record("interest_remove" if route.endswith("/remove") else "interest_add", ident)
        return 200, value
