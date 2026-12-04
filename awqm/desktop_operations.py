"""Current-user adapter for the operations UI. All entry points require the loopback session."""
from threading import RLock

from .audit import AuditLog
from .diagnostic_exports import ExportDenied, prepare_export
from .local_diagnostics import _safe_user_root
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
                "management_ip": prof.host if prof is not None else None,
                "cpu": item.get("cpu"),
                "last_success_at": max(successes, default=None),
                "next_due_at": item.get("next_poll_at") if item.get("running") else None,
                "recent_error": latest_error.get("reason_code"),
            })
        storage = self.diagnostics.status()
        captures = getattr(self.devices, "captures", None)
        capture_lookup = None
        if captures is not None and hasattr(captures, "source_sidecar"):
            def capture_lookup(owner, command, status):
                return captures.source_sidecar(owner, command, source_status=status)
        return summarize(
            view, filters, source="desktop", storage=storage,
            controller_status=status, capacity=self.capacity,
            registered_controllers=registered,
            capture_lookup=capture_lookup,
        )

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

    def dispatch(self, request):
        if not isinstance(request, dict) or set(request) not in ({"source"}, {"source", "fields"}):
            raise ValueError("Invalid desktop operation")
        path = local_path(request["source"])
        if self.devices.closed:
            raise RuntimeError("Local session closed")
        if path.path.startswith("/api/admin/") or path.path in ("/api/association-history", "/api/association-history/search"):
            raise ExportDenied("Service administrator controls require an authorized service session")
        if "fields" in request:
            if path.query:
                raise ValueError("Invalid form")
            return self._change(path.path, request["fields"])
        if path.path == "/api/manual-jobs" and not path.query:
            return self._manual("list", {})
        view = self.diagnostics.view()
        if path.path == "/api/interests" and not path.query:
            self.record("interest_list", "self")
            return 200, self.interests.list("desktop-user", view)
        if path.path in READ_PATHS:
            return read_query(path, view, self.record, overview=self.overview, evidence=self.evidence,
                              interests=self.interests if path.path == "/api/ap-radios" else None)
        if path.path in {"/api/history.csv", "/api/history.html", "/api/incident/report.csv", "/api/incident/report.html"}:
            event, target, render = prepare_export(request["source"], "operator", view, query_fields)
            self.record(event, target)
            return 200, render()
        return 404, {"error": "unknown_query"}

    def _change(self, route, fields):
        if not isinstance(fields, dict) or not all(isinstance(v, str) for v in fields.values()):
            raise ValueError("Invalid form")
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
