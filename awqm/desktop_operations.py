"""Current-user adapter for the operations UI. All entry points require the loopback session."""
from collections.abc import Mapping
from threading import RLock

from .audit import AuditLog
from .ap_detail_host import READ as AP_DETAIL_READ, DESIGNATE as AP_DETAIL_DESIGNATE, CANCEL as AP_DETAIL_CANCEL
from .display_settings import index_groups
from .cli_response import sanitize_diagnostics
from .diagnostic_exports import ExportDenied, prepare_export
from .local_diagnostics import CPU, _safe_user_root
from .service_config import safe_path
from .operations_capacity import Capacity
from .operations_overview import summarize
from .operations_queries import READ_PATHS, local_path, query_fields, read_query, target_id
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
        return summarize(
            view, filters, source="desktop", storage=storage,
            controller_status=status, capacity=self.capacity,
            registered_controllers=registered,
            capture_lookup=capture_lookup,
        )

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

    def desktop_observation_cache(self):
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

    def dispatch(self, request):
        if not isinstance(request, dict) or set(request) not in ({"source"}, {"source", "fields"}):
            raise ValueError("Invalid desktop operation")
        path = local_path(request["source"])
        if self.devices.closed:
            raise RuntimeError("Local session closed")
        if path.path.startswith("/api/admin/") or path.path in ("/api/association-history", "/api/association-history/search"):
            raise ExportDenied("Service administrator controls require an authorized service session")
        if path.path in {AP_DETAIL_READ,AP_DETAIL_DESIGNATE,AP_DETAIL_CANCEL}:
            host=getattr(self.devices,"ap_detail",None)
            if host is None or self.devices.handoff_pending:
                if path.path==AP_DETAIL_READ and "fields" not in request:
                    return 200,{"phase":"field_approval_required","enabled":False}
                raise ExportDenied("Local AP detail provider not approved")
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
            return read_query(
                path, view, self.record, overview=self.overview, evidence=self.evidence,
                interests=self.interests if path.path in ("/api/ap-radios", "/api/observations/ap") else None,
                preflight=lambda: evaluate_preflight(self.root),
                source="desktop", role="operator",
                desktop_cache=self.desktop_observation_cache if path.path.startswith("/api/observations/") else None,
                manual_available=manual_enabled,
                rf_context=self.rf_context if path.path.startswith("/api/rf/") or path.path=="/api/radios" else None,
            )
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
