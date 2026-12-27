"""Current-user adapter for the operations UI. All entry points require the loopback session."""
from collections.abc import Mapping
from functools import lru_cache
from hashlib import sha256
from json import dumps
from secrets import token_hex, token_bytes
from sqlite3 import Error as SqliteError
from time import monotonic, time
from weakref import ref
from threading import RLock
from urllib.parse import parse_qsl

from .audit import AuditLog
from .ap_focus_history import APFocusHistory, BANDS, FocusConflict
from .ap_alias_backup import decode_alias_backup, encode_alias_backup
from . import ap_pin_backup
from .ap_detail_host import READ as AP_DETAIL_READ, DESIGNATE as AP_DETAIL_DESIGNATE, CANCEL as AP_DETAIL_CANCEL, USAGE_ROUTES
from .display_settings import index_groups
from .controller_maintenance import AUDIT_EVENTS, UNDO_AUDIT_EVENT, reported_remaining_seconds
from .cli_response import sanitize_diagnostics
from .command_status import TIMING_FIELDS
from .diagnostic_exports import ExportDenied, prepare_export
from .restore_preview_receipts import RestorePreviewError
from .local_diagnostics import CPU, _safe_user_root
from .service_config import safe_path
from .operations_capacity import Capacity
from .operations_overview import summarize
from .collection_restart import full_restart_scope
from .management_areas import project_overview_groups
from .operations_queries import (
    AP_AS_OF, AP_WEEKDAY_CLIENTS, AP_CAPACITY, AP_STABILITY, CLIENT_ANALYSIS_PATHS, FLOOR_CLIENT_WEEK, OPERATOR_EVENT_TIMELINE, PREVIOUS_RF, READ_PATHS, WEEKLY_RF_PATHS, WLC_DAILY_COLLECTION, local_path, note_identity_payload, previous_rf_query, query_fields, read_query,
    target_id, ap_capacity_response, ap_stability_response, floor_client_response, ap_asof_response, ap_weekday_response, operator_timeline_response, weekly_rf_response, wlc_daily_collection_scope, wlc_pin_identity_payload,
)
from . import hang_web, ap_stability_api
from .service_config import load_hang_policy, set_hang_pilot
from .user_interests import UserInterests
from .user_interventions import UserInterventionStore
from .internal_diagnostics import record_suppressed_exception
from .manual_history_web import ManualHistoryReview, ROUTE as MANUAL_HISTORY_ROUTE
from .manual_history_plan import ManualHistoryPlanner
from .desktop_backup_location import DesktopBackupLocation, DesktopCollectionLocation, LocationRejected, parse_windows_backup_target
from .desktop_storage_fence import DesktopStorageFence
from .desktop_observation_restore import DesktopObservationRestore, ROUTE as OBSERVATION_RESTORE_ROUTE
from .desktop_backup_delete import DesktopBackupDelete, ROUTE as BACKUP_DELETE_ROUTE


class OfflinePreviewChanged(ValueError):
    """The entitled local export needs a fresh preview."""


class DesktopOperations:
    def __init__(self, devices, diagnostics, *, startup_storage=None):
        self.devices = devices
        self.diagnostics = diagnostics
        self.root = devices.profiles.root
        self._lock = RLock()
        from .storage_locations import resolve_runtime_storage_locations,require_desktop_startup_storage
        if startup_storage is None:
            startup_storage=resolve_runtime_storage_locations(self.root,owner="desktop")
        else:
            require_desktop_startup_storage(self.root,startup_storage)
        from .manual_history_raw_candidate import require_raw_candidate_startup_clear
        require_raw_candidate_startup_clear(startup_storage.state)
        self.storage_paths=startup_storage
        self.capacity = Capacity(self.storage_paths.collection,backup_selection=self._backup_capacity_selection,
            growth=getattr(diagnostics,"storage_growth",None),storage_revision=self.storage_paths.revision,
            stop_policy=getattr(getattr(diagnostics,"storage_threshold",None),"current",None))
        self._backup_location=DesktopBackupLocation(self.root)
        self.storage_fence=DesktopStorageFence()
        self._collection_location=DesktopCollectionLocation(self.root,guard=self._collection_location_guard,
            prepare_approved=self.close)
        from .restore_resume_offer import RestoreResumeOffer
        self._restore_resume=RestoreResumeOffer(self.root,
            binding=self._restore_resume_owner,revision=lambda:self.storage_paths.revision,
            profile_binding=self._restore_resume_profile_binding)
        self._observation_restore=DesktopObservationRestore(self.root,
            guard=lambda state,auth,idle:self._collection_location_guard(state,auth,idle,restore=True),
            prepare=self.close,confirmed=self._restore_resume.publish)
        self._backup_delete=DesktopBackupDelete()
        from .manual_history_candidate import NativeHistoryCandidate
        self._manual_history = ManualHistoryReview(ManualHistoryPlanner(self.storage_paths.collection),
            state_root=self.root if self.storage_paths.revision==0 else None,
            candidate=NativeHistoryCandidate(lambda:self.devices.lock))
        self._audit = None
        self._offline_receipt = None
        self._manual_backup_offer=None
        self._manual_backup_job=None
        self._interests = None
        self._interventions = None
        self._focus = None
        self._focus_lock = RLock()
        self._focus_handles = {}
        self._focus_epoch = token_hex(16)
        self._v15 = None
        from .data_reset import Confirmations
        from .desktop_reset_backup_review import DesktopResetBackupReview
        self._reset_confirmations=Confirmations()
        self._reset_backup_review=DesktopResetBackupReview()
        self.reset_handoff = None

    @property
    def v15(self):
        from .storage_locations import require_desktop_startup_storage
        with self._lock:
            require_desktop_startup_storage(self.root,self.storage_paths)
            if self._v15 is None:
                from .v15_api import V15Services
                self._v15 = V15Services(self.root, self.storage_paths.collection, owner="desktop")
            return self._v15

    def close(self):
        with self._lock:
            if self._v15 is not None:
                self._v15.close()
                self._v15 = None

    def _metadata_path(self, name):
        if name in ("data/interests.db","data/user-interventions.db","data/ap-focus.db"):
            from .storage_locations import require_desktop_startup_storage
            require_desktop_startup_storage(self.root,self.storage_paths)
            root,name=self.storage_paths.collection,name.removeprefix("data/")
        else:
            root=_safe_user_root(self.root/"data").parent
        path=safe_path(root,name)
        path.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
        for suffix in ("-wal","-shm","-journal"):
            safe_path(root,name+suffix)
        return path

    @property
    def interests(self):
        with self._lock:
            path = self._metadata_path("data/interests.db")
            if self._interests is None:
                self._interests = UserInterests(path)
            return self._interests

    @property
    def interventions(self):
        with self._lock:
            path = self._metadata_path("data/user-interventions.db")
            if self._interventions is None:
                self._interventions = UserInterventionStore(path)
            return self._interventions

    def ap_note_ref(self, physical):
        try:
            return self.interests.ap_note_id("desktop-user", physical)
        except (OSError, RuntimeError, ValueError, SqliteError):
            return None

    def wlc_note_ids(self, rows):
        try:
            with self.devices.lock:
                profiles = {p.id:p for p in self.devices.profiles.list()}
                fingerprints = self.devices.profiles.host_key_fingerprints()
            return {slot:self.interests.wlc_note_id("desktop-user", slot, host, fingerprints.get(host, ""))
                    for slot, host in rows if slot in profiles and profiles[slot].host == host
                    and (not profiles[slot].fingerprint or profiles[slot].fingerprint==fingerprints.get(host))}
        except (AttributeError, OSError, RuntimeError, ValueError, SqliteError):
            return {}  # Optional display identity does not block observation.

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

    def _search_ap_locations(self):
        try:
            return self._radio_location()
        except SqliteError:
            return None  # A local alias read must not break name-based lookup.

    def _preview_ap_locations(self, physical_ids):
        identities = {value:self.interests.ap_fingerprint(value) for value in physical_ids}
        try:
            locations = self.focus.locations_for(identities.values())
        except SqliteError:
            return {}  # Optional labels must not hide the observation table.
        return {physical:locations[key] for physical,key in identities.items() if key in locations}

    def _ap_pin_backup(self, path, request):
        query_fields(path,())
        if self.devices.handoff_pending:
            return 409,{"error":"collection_handoff_pending"}
        view,user=self.diagnostics.view(),"desktop-user"
        if "fields" not in request:
            raw=self.interests.export_ap_pin_backup(user,view)
            return 200,("application/json; charset=utf-8",ap_pin_backup.FILENAME,raw)
        fields=request["fields"]
        if (type(fields) is not dict or set(fields) not in ({"selection"},{"selection","revision"})
                or not all(type(value) is str for value in fields.values())):
            raise ValueError("invalid AP pin backup request")
        raw=fields["selection"].encode("utf-8")
        if "revision" in fields:
            return 200,self.interests.restore_ap_pin_backup(user,view,raw,fields["revision"])
        return 200,self.interests.preview_ap_pin_backup(user,view,raw)

    def _ap_alias_backup(self, path, request):
        query_fields(path,())
        if self.devices.handoff_pending:
            return 409,{"error":"collection_handoff_pending"}
        interests=self.interests

        def bindings():
            if self.devices.handoff_pending or self.devices.closed:
                return {}
            view=self.diagnostics.view()
            return {target:interests.ap_fingerprint(physical)
                    for physical in view.current_physical_alias_targets()
                    if (target:=interests.desktop_location_backup_ref(physical)) is not None}

        if "fields" not in request:
            raw,_=self.focus.export_location_backup(bindings)
            return 200,("application/json; charset=utf-8","AWQM-ap-location-aliases.json",raw)
        fields=request["fields"]
        if (type(fields) is not dict or not {"mode","selection"}<=fields.keys()<={"mode","selection","revision"}
                or not all(type(value) is str for value in fields.values())):
            raise ValueError("invalid AP alias backup request")
        incoming=decode_alias_backup(fields["selection"].encode("utf-8"))
        if not 1<=len(incoming)<=10:
            raise ValueError("invalid AP alias selection")
        raw=encode_alias_backup(incoming)
        mode,signer=fields["mode"],interests.sign_desktop_location_backup
        if "revision" not in fields:
            return 200,self.focus.preview_location_backup(bindings,signer,raw,mode)
        try:
            return 200,self.focus.restore_location_backup(bindings,signer,raw,mode,fields["revision"])
        except FocusConflict as error:
            return 409,{"error":str(error)}

    def _focus_response(self, path, request):
        route=path.path
        view=self.diagnostics.view()
        fields=request.get("fields")
        if "fields" not in request:
            from .observation_scope import bind_scope, in_window
            path, view, scope = bind_scope(path, view, self.rf_context)
            if scope and scope.problem:
                raise ValueError("focus scope unavailable")
            if route=="/api/ap-focus":
                q=query_fields(path,(),("state","q","impact","controller","page","notes","start","end"))
                state=q.get("state","active")
                if state not in {"active","ended"} or q.get("notes","1")!="1":
                    raise ValueError("invalid focus status")
                windows = None
                if scope:
                    windows = (view.history_windows if state=="ended" else
                               tuple((slot, 0, 2**62) for slot in scope.slots))
                result = self.focus.list(ended=state=="ended",query=q.get("q",""),impact=q.get("impact") or None,
                                           controller=q.get("controller",""),page=int(q.get("page","1")),
                                           notes="notes" in q,start=int(q.get("start","0")),
                                           end=int(q.get("end",str(2**62))), windows=windows)
                if windows == ():
                    result["history_basis"] = "membership_unconfirmed"
                return 200,result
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
                if item is None or scope and (
                        item["controller"] not in scope.slots or
                        item["ended"] is not None and not in_window(view.history_windows, item["controller"], item["started"])):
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
            sites, site_error = {}, False
            if profiles_list and hasattr(self.devices.profiles, "wlc_sites"):
                try:
                    sites = self.devices.profiles.wlc_sites()["group_names"]
                except (RuntimeError, ValueError):
                    site_error = True  # Optional metadata cannot block the operational overview.
            management = {}
            if profiles_list and hasattr(self.devices.profiles, "management_areas"):
                try:
                    management = self.devices.profiles.management_areas()
                except (OSError, RuntimeError, SqliteError, ValueError):
                    management = {}  # Optional projection cannot interrupt monitoring.
            management_overview = ()
            if management and hasattr(self.devices.profiles, "management_overview_groups"):
                try:
                    management_overview = self.devices.profiles.management_overview_groups()
                except (OSError, RuntimeError, SqliteError, ValueError):
                    pass  # Optional evidence must not interrupt the ordinary overview.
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
        planned = getattr(monitor, "planned_maintenance_remaining", None)
        planned_st = getattr(monitor, "planned_maintenance_status", None)
        read_metadata = (monitor.overview_metadata if hasattr(type(monitor), "overview_metadata")
                         else getattr(monitor, "tray_metadata", None))
        metadata = read_metadata(ordered_ids) if ordered_ids and read_metadata else ()
        indexed = {r["id"]: r for r in metadata or ()}
        cadence = getattr(self.devices, "interval", None)
        read_cadence = getattr(self.devices, "collection_cadence", None)
        configured = read_cadence() if callable(read_cadence) else None
        if isinstance(configured, dict) and type(configured.get("effective_seconds")) is int:
            cadence = configured["effective_seconds"]
        captures = getattr(self.devices, "captures", None)
        for slot in ordered_ids:
            item = indexed.get(slot, {})
            prof = profiles_by_id.get(slot)
            sources = item.get("sources", ())
            successes = [s["last_success_at"] for s in sources if s.get("last_success_at") is not None]
            failures = [s for s in sources if s.get("reason_code") and s.get("last_attempt_at") is not None]
            latest_error = max(failures, key=lambda s: s["last_attempt_at"], default={})
            safe_sources = []
            for src in sources:
                if not isinstance(src, dict):
                    continue
                s_item = {
                    k: src.get(k) for k in (
                        "command", "label", "status", "rows", "reason_code",
                        "last_success_at", "last_attempt_at", "next_due_at", "run_id", *TIMING_FIELDS,
                    )
                }
                s_item["stale"] = bool(src.get("stale"))
                if captures is not None and hasattr(captures, "source_sidecar") and s_item.get("command"):
                    try:
                        s_item["capture"] = captures.source_sidecar(
                            slot, s_item["command"],
                            source_run_id=s_item.get("run_id"),
                            source_status=s_item.get("status"),
                            current_command=item.get("current_command"),
                        )
                    except Exception:
                        s_item["capture"] = None
                safe_sources.append(s_item)
            try:
                device_role = (
                    self.devices.profiles.device_role(prof)
                    if prof is not None and hasattr(self.devices.profiles, "device_role")
                    else "wlc"
                )
            except (OSError, RuntimeError, SqliteError, ValueError):
                device_role = "unknown"
            status.append({
                "id": slot,
                "device_role": device_role,
                "mm_details": item.get("mm_details", {}) if device_role == "mm" else {},
                **({"mm_live_area_at":item["mm_live_area_at"]}
                   if device_role == "mm" and "mm_live_area_at" in item else {}),
                "collection_role": "unknown" if device_role == "unknown" else item.get("collection_role"),
                "status": item.get("status"),
                "connection": item.get("connection"),
                "running": bool(item.get("running", False)),
                "stale": bool(item.get("stale", False)),
                "hostname": item.get("hostname"),
                "hostname_status": item.get("hostname_status"),
                "display_group": groups.get(slot),
                "group_name": sites.get(slot),
                "management_area": management.get(slot) if device_role == "wlc" else None,
                "group_name_error": site_error,
                "management_ip": prof.host if prof is not None else None,
                "cpu": item.get("cpu"),
                "daily_cpu_peak": item.get("daily_cpu_peak"),
                "routine_cpu": item.get("routine_cpu"),
                "cpu_interval_seconds": cadence,
                "collection_success": item.get("collection_success"),
                "collection_timeline": item.get("collection_timeline"),
                "collection_schedule_summary": item.get("collection_schedule_summary"),
                "collection_schedule_bins": item.get("collection_schedule_bins"),
                "collection_failures": item.get("collection_failures"),
                "sources": safe_sources,
                "current_command": item.get("current_command"),
                "planned_maintenance_seconds": reported_remaining_seconds(planned(prof))
                if prof is not None and callable(planned) else None,
                "maintenance_status": (
                    (lambda v: v if isinstance(v, dict) else None)(planned_st(prof))
                    if prof is not None and callable(planned_st) else None
                ),
                "cpu_reply_ms": item.get("cpu_reply_ms") if item.get("running") and not item.get("stale") else None,
                "cpu_reply_at": item.get("cpu_reply_at"),
                "desktop_memory": ({"status":"disabled"} if prof and prof.host in disabled else
                                   item.get("memory")),
                "cpu_observed_at": next((s.get("last_success_at") for s in sources
                                         if s.get("command") == CPU), None),
                "last_success_at": max(successes, default=None),
                "next_due_at": item.get("next_poll_at") if item.get("running") else None,
                "recent_error": latest_error.get("reason_code"),
            })
        overview_snapshot = getattr(self.diagnostics, "overview_snapshot", None)
        if callable(overview_snapshot):
            storage, snapshot = overview_snapshot()
        else:
            storage = self.diagnostics.status()
            health = getattr(self.diagnostics, "collector_health", None)
            snapshot = health() if callable(health) else None
        captures = getattr(self.devices, "captures", None)
        capture_lookup = None
        if captures is not None and hasattr(captures, "source_sidecar"):
            def capture_lookup(owner, command, status, run_id):
                return captures.source_sidecar(owner, command, source_status=status, source_run_id=run_id)
        management_scope = getattr(view, "observation_scope", None)
        if management_scope is not None and management_scope.management_area:
            registered = tuple(slot for slot in registered if slot in management_scope.slots)
            status = [row for row in status if row["id"] in management_scope.slots]
        result = summarize(
            view, filters, source="desktop", storage=storage,
            controller_status=status, capacity=self.capacity,
            registered_controllers=registered,
            capture_lookup=capture_lookup, ap_note_ref=self.ap_note_ref, noc_link_allowed=True,
        )
        if management_scope is not None and management_scope.management_area and filters.get("controller"):
            result.pop("management_area_summaries", None)  # A member is not an area total.
        if management_overview:
            allowed = result.get("controllers", ())
            if result.get("topology", {}).get("filter_active"):
                allowed = [row for row in allowed if row.get("matches_filter") is True]
            groups = project_overview_groups(management_overview, allowed)
            if groups:
                result["management_area_groups"] = groups
        if snapshot is not None:
            if not full_restart_scope(view, filters):
                snapshot = {k: v for k, v in snapshot.items() if k != "restart_gap"}
            result["collector_health"] = snapshot
        state = self._service_state()
        if (filters.get("noc_current") == "1" and state in ("stopped", "missing")
                and not getattr(self.devices, "handoff_pending", False)):
            result.update(hang_web.noc_current(view,self.root,filters,admin=True,
                owners={p.id:p.host for p in self.devices.profiles.list()}))
            from .ap_incident_review import noc_review_frame
            try:
                result["incident_review"]=noc_review_frame(view,self._incident_context(),filters,
                    source="desktop",rf_list_reference=self.v15.ap_rf_list_reference(),
                    desktop_cache=self.desktop_observation_cache())
            except (OSError, ValueError, RuntimeError, SqliteError, AttributeError):
                result["incident_review"]={"schema":1,"state":"unavailable"}
        if getattr(view, "observation_scope", None) is not None:
            # Do not substitute the unscoped delegated ledger in Service mode.
            if state in ("stopped", "missing") and not getattr(self.devices, "handoff_pending", False):
                result.update(hang_web.overview(view, self.root,
                    scope_owners={profile.id: profile.host for profile in self.devices.profiles.list()}))
            return result
        if state == "running":
            from .hang_local_client import LocalServiceUnavailable, service_request
            try:
                code, current = service_request("GET", "/api/hang/overview", {})
                result.update(current if code == 200 else {"hang_summary_unavailable": True})
            except LocalServiceUnavailable:
                result["hang_summary_unavailable"] = True
        elif state in ("stopped", "missing") and not getattr(self.devices, "handoff_pending", False):
            result.update(hang_web.overview(view, self.root))
            result.update(ap_stability_api.overview(view, filters, admin=True,
                controllers=registered, writable=storage.get("writer_active") is True,
                tray_consent=getattr(self.devices, "alerts_enabled", False)))
        return result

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

    def desktop_observation_cache(self, *, include_tables=True, include_ap_down=False, include_ap_idle=False,
                                  include_ap_area_loss=False, include_ap_models=False, include_ap_summary=False):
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
        ap_model_identity = {}
        ssid_counts = {}

        def _int_or_none(value):
            if isinstance(value, int) and not isinstance(value, bool):
                return value
            if isinstance(value, str):
                s = value.strip()
                if s.isdigit():
                    return int(s)
            return None

        read_state = getattr(monitor, "observation_state", monitor.state) if include_ap_models else monitor.state
        for slot in ordered:
            if include_ap_summary and callable(lookup_ssids := getattr(monitor,"ap_ssid_counts",None)):
                ssid_counts[slot]=lookup_ssids(slot)
            state = read_state(slot) or {}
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
                "ap_inventory_delta": state.get("ap_inventory_delta"),
            }
            if not include_tables:
                continue
            if include_ap_models and (models := state.get("_ap_model_identity")):
                ap_model_identity[slot] = dict(models)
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
        result = {"slots": slots, "ap_rows": ap_rows, "bss_rows": bss_rows}
        if include_ap_summary:
            result["ssid_counts"]=ssid_counts
        if include_ap_models:
            result["ap_model_identity"] = ap_model_identity
        lookup = getattr(monitor, "ap_stability_evidence", None)
        if include_tables and callable(lookup):
            result["ap_stability_evidence"] = lookup
        if include_tables and callable(impact_lookup := getattr(self.diagnostics,"current_hang_packet_impact",None)):
            result["hang_packet_impact"]=impact_lookup
        if include_tables and callable(inventory_status := getattr(self.diagnostics, "desktop_inventory_status", None)):
            result["desktop_inventory_status"] = inventory_status
        if include_ap_down and callable(lookup_down := getattr(monitor, "ap_down_reports", None)):
            result["ap_down_reports"] = lookup_down
        if include_ap_down and callable(lookup_identified := getattr(monitor, "down_inventory", None)):
            result["down_inventory"] = lookup_identified
        if include_ap_idle and callable(lookup_idle := getattr(monitor, "ap_idle_reports", None)):
            result["ap_idle_reports"] = lookup_idle
        if include_ap_area_loss and callable(lookup_area := getattr(monitor, "ap_area_loss_reports", None)):
            result["ap_area_loss_reports"] = lookup_area
        return result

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
            roles = self.devices.profiles.device_roles() if profiles_list and hasattr(self.devices.profiles, "device_roles") else {}
            management = {}
            if profiles_list and hasattr(self.devices.profiles, "management_areas"):
                try:
                    management = self.devices.profiles.management_areas()
                except (OSError, RuntimeError, SqliteError, ValueError):
                    management = {}
        registered = tuple(p.id for p in profiles_list) if profiles_list else slots
        return {
            "device_roles": {p.id: roles.get(p.host, "wlc") for p in profiles_list},
            "display_groups": groups,
            "management_areas": management,
            "management_area_windows": getattr(self.devices.profiles, "management_area_windows", None),
            "display_group_error": group_error,
            "registered_controllers": registered or None,
        }

    def _service_state(self):
        status = getattr(self.devices, "service_status", None)
        return status() if status else "missing"

    def _incident_context(self):
        profiles = tuple(self.devices.profiles.list())
        def focus(physical_ids):
            active, noted = self.focus.incident_flags(by_controller=True)
            # Resolve the validated store once per request, not once per AP.
            fingerprint = self.interests.ap_fingerprint
            keys = {fingerprint(pid): pid for pid in physical_ids}
            return ({(keys[key], slot) for key, slot in active if key in keys},
                    {(keys[key], slot) for key, slot in noted if key in keys})
        return {"root": self.root, "admin": True, "aliases": self._search_ap_locations,
                "registered": tuple(p.id for p in profiles), "owners": {p.host: p.id for p in profiles},
                "owner": self._service_state() in ("missing", "stopped") and not self.devices.handoff_pending,
                "focus": focus}

    def _hang(self, path, request):
        route = path.path
        fields = request.get("fields")
        service_state = self._service_state()
        if service_state == "running":
            from .hang_local_client import LocalServiceUnavailable, delegated_hang_request
            try:
                return delegated_hang_request(self.devices, self.diagnostics.view(), path, request)
            except LocalServiceUnavailable:
                return 503, {"error": "service_owner_required"}
        if self.devices.handoff_pending:
            return 503, {"error": "service_owner_required"}
        if service_state not in ("missing", "stopped"):
            return 503, {"error": "service_owner_required"}
        if "fields" not in request and route in hang_web.READS:
            owners = {p.host: p.id for p in self.devices.profiles.list()}
            return hang_web.read(path, self.diagnostics.view(), self.record,
                                 owners=owners, scope_context=self.rf_context)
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
                    gate = self.devices.make_role_gate()
                    self.record("hang_policy")
                    set_hang_pilot(self.root, enabled)
                    self.devices.monitor.registration_gate = gate
                    self.devices.monitor.role_gate = gate if enabled else None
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

    def _desktop_reset_review(self,path,request,owner,authorize):
        """Local one-use approval; the browser never executes a native reset."""
        from .data_reset import Mode,StalePlan,preview
        from .desktop_reset_handoff import RESET_CONFIRMATION,validate_reset_plan_support
        from .data_reset_fence import RecoveryRequired
        from .data_reset_journal import _root
        from .data_reset_quiescence import _is_windows,_native_scope_root
        from .desktop_reset_backup_review import parse_local_destination
        from .reset_backup_logical import review_reset_backup_coverage
        from pathlib import Path
        import json
        if not owner or not callable(authorize):
            raise ExportDenied("local session changed")
        authorize()
        if path.query:
            return 409,{"error":"reset_local_scope_unavailable"}
        fields=request.get("fields")
        if type(fields) is dict and fields.keys()=={"payload"}:
            from .offline_analysis_http import _unique_keys
            try:
                if type(fields["payload"]) is not str or len(fields["payload"])>1024:
                    raise ValueError
                fields=json.loads(fields["payload"],object_pairs_hook=_unique_keys)
            except (ValueError,RecursionError):
                return 400,{"error":"invalid_reset_review"}
        if type(fields) is not dict:
            return 400,{"error":"invalid_reset_review"}
        action=fields.get("action")
        from .reset_storage_scope import default_reset_storage_scope, reset_storage_recovery_clear
        if action not in ("cancel","cancel_pending"):
            if not reset_storage_recovery_clear(self.root):
                return 409,{"error":"history_recovery_pending"}
            if not default_reset_storage_scope(self.root):
                return 409,{"error":"reset_storage_scope_unavailable"}
        if action=="retained_operator_records":
            if fields.keys()!={"action","group"} or fields["group"]!="actions":
                return 400,{"error":"invalid_retained_operator_review"}
            from .retained_history_review import retained_history,RetainedHistoryUnavailable
            from .collection_owner import local_collection_lease,CollectionBusy
            from .control_ledger import settings_restore_guard,ControlLedgerError
            try:
                root=_root(self.root,"desktop")
                if _is_windows() and root!=_native_scope_root("desktop"):
                    return 409,{"error":"retained_operator_records_unavailable"}
                def admitted():
                    authorize()
                    return self._reset_runtime_idle()
                with self.devices.lock,self.diagnostics._lock:
                    if not admitted():
                        return 409,{"error":"retained_operator_records_unavailable"}
                    # The same cross-session collection and control fences
                    # protect a stopped Desktop read from reset/restart/SSH.
                    with local_collection_lease(),settings_restore_guard(root,strict_global=True):
                        result=retained_history(root,fields["group"],authorized=admitted)
                        if not admitted():
                            return 409,{"error":"retained_operator_records_unavailable"}
                        return 200,result
            except (OSError,ValueError,CollectionBusy,ControlLedgerError,RetainedHistoryUnavailable):
                return 409,{"error":"retained_operator_records_unavailable"}
        if action in ("cancel","cancel_pending"):
            if fields.keys()!={"action","receipt"} or type(fields["receipt"]) is not str:
                return 400,{"error":"invalid_reset_review"}
            authorize()
            # Revocation does not touch data; service ownership can only gate a new reset.
            if action=="cancel":
                cancelled=self._reset_confirmations.cancel(owner,fields["receipt"])
                self._reset_backup_review.cancel(owner,fields["receipt"])
            else:
                cancelled=self.reset_handoff is not None and self.reset_handoff.cancel(
                    session=owner,receipt=fields["receipt"])
            if not cancelled:
                return 409,{"error":"reset_preview_changed"}
            return 200,{"cancelled":True}
        if action=="backup_only_status":
            if fields.keys()!={"action","job"} or type(fields["job"]) is not str:
                return 400,{"error":"invalid_reset_backup_review"}
            try:
                authorize()
                return 200,self._reset_backup_review.status(owner,fields["job"])
            except StalePlan:
                return 409,{"error":"reset_preview_changed"}
        if self.devices.handoff_pending or self._service_state() not in ("missing","stopped"):
            return 409,{"error":"reset_local_scope_unavailable"}
        if action in ("backup_destination_review","backup_acknowledge","backup_create_only"):
            required=({"action","receipt","mode","destination"} if action=="backup_destination_review" else
                      {"action","receipt","mode","backup_receipt","acknowledged"})
            partial_key="partial" if action=="backup_destination_review" else "partial_acknowledged"
            if partial_key in fields:
                if fields[partial_key] is not True:
                    return 400,{"error":"invalid_reset_backup_review"}
                required.add(partial_key)
            if (fields.keys()!=required or type(fields["receipt"]) is not str
                    or type(fields["mode"]) is not str or fields["mode"] not in ("history","full")
                    or action!="backup_destination_review" and (type(fields["backup_receipt"]) is not str
                                                        or fields["acknowledged"] is not True)):
                return 400,{"error":"invalid_reset_backup_review"}
            def admitted():
                authorize()
                return self._reset_runtime_idle()
            if not _is_windows() or not admitted():
                return 409,{"error":"reset_local_scope_unavailable"}
            try:
                root=_root(self.root,"desktop")
                if root!=_native_scope_root("desktop"):
                    return 409,{"error":"reset_local_scope_unavailable"}
                mode=Mode(fields["mode"])
                plan=self._reset_confirmations.inspect(owner,fields["receipt"],mode=mode,
                                                       scope="desktop",backup=True)
                if plan.root!=root or preview(root,"desktop",mode)!=plan:
                    return 409,{"error":"reset_preview_changed"}
                if action=="backup_destination_review":
                    destination=Path(str(parse_local_destination(fields["destination"])))
                    result=self._reset_backup_review.review(plan,destination,owner=owner,
                        reset_receipt=fields["receipt"],authorized=admitted,partial=fields.get("partial",False))
                else:
                    select=(self._reset_backup_review.queue_backup_only if action=="backup_create_only"
                            else self._reset_backup_review.acknowledge)
                    result=select(plan,owner=owner,reset_receipt=fields["receipt"],
                        backup_receipt=fields["backup_receipt"],acknowledged=fields["acknowledged"],
                        authorized=admitted,partial_acknowledged=fields.get("partial_acknowledged",False))
                return (202 if action=="backup_create_only" else 200),result
            except StalePlan:
                return 409,{"error":"reset_preview_changed"}
            except (OSError,ValueError,RecoveryRequired):
                return 409,{"error":"reset_backup_destination_unavailable"}
        if fields.get("action") == "execute_partial":
            required={"action","receipt","mode","backup_job","confirmation","final_omissions_confirmed","omitted_count"}
            if (fields.keys()!=required or type(fields["receipt"]) is not str
                    or fields["mode"] not in ("history","full") or type(fields["backup_job"]) is not str
                    or fields["confirmation"]!=RESET_CONFIRMATION[Mode(fields["mode"])]
                    or fields["final_omissions_confirmed"] is not True
                    or type(fields["omitted_count"]) is not int or fields["omitted_count"]<1):
                return 400,{"error":"invalid_reset_review"}
            if (not _is_windows() or self.reset_handoff is None
                    or getattr(self.reset_handoff,"partial_enabled",False) is not True):
                return 409,{"error":"reset_partial_native_unavailable"}
            if self._reset_backup_review.running():return 409,{"error":"reset_backup_running"}
            def admitted():
                authorize()
                return self._reset_runtime_idle()
            try:
                root=_root(self.root,"desktop")
                if root!=_native_scope_root("desktop") or not admitted():return 409,{"error":"reset_local_scope_unavailable"}
                mode=Mode(fields["mode"])
                plan=self._reset_confirmations.inspect(owner,fields["receipt"],mode=mode,scope="desktop",backup=True)
                if plan.root!=root or preview(root,"desktop",mode)!=plan:return 409,{"error":"reset_preview_changed"}
                coverage=review_reset_backup_coverage(plan)
                if not coverage.selected or coverage.omissions!=fields["omitted_count"]:
                    return 409,{"error":"reset_preview_changed"}
                validate_reset_plan_support(plan,backup=True,partial=True)
                if self._reset_confirmations.consume(owner,fields["receipt"],mode=mode,scope="desktop",backup=True)!=plan:
                    return 409,{"error":"reset_preview_changed"}
                preparation=self._reset_backup_review.take_verified_partial_for_prearm(plan,owner=owner,
                    reset_receipt=fields["receipt"],job=fields["backup_job"],final_confirmed=True,
                    final_omissions_confirmed=True,authorized=admitted)
                if not admitted() or not self.reset_handoff.queue(plan,session=owner,receipt=fields["receipt"],
                        partial_preparation=preparation,partial_job=fields["backup_job"]):return 409,{"error":"reset_local_scope_unavailable"}
                return 202,{"status":"queued_for_explicit_exit","expires_in_seconds":180}
            except StalePlan:return 409,{"error":"reset_preview_changed"}
            except (OSError,ValueError,RecoveryRequired):return 409,{"error":"reset_plan_unavailable"}
        if fields.get("action") == "execute":
            required = {"action","receipt","mode","backup","confirmation"}
            if fields.get("backup") is True and "backup_job" in fields:
                required.add("backup_job")
            if (fields.keys() != required
                    or type(fields["receipt"]) is not str or type(fields["mode"]) is not str
                    or fields["mode"] not in ("history","full") or type(fields["backup"]) is not bool
                    or type(fields["confirmation"]) is not str
                    or fields["confirmation"] != RESET_CONFIRMATION[Mode(fields["mode"])]):
                return 400,{"error":"invalid_reset_review"}
            if fields["backup"] and (self.reset_handoff is None
                                     or getattr(self.reset_handoff,"backed_enabled",False) is not True):
                return 409,{"error":"reset_backup_not_verified"}
            if fields["backup"] and type(fields.get("backup_job")) is not str:
                return 400,{"error":"invalid_reset_backup_review"}
            if self._reset_backup_review.running():
                return 409,{"error":"reset_backup_running"}
            if not _is_windows() or self.reset_handoff is None:
                return 409,{"error":"reset_local_scope_unavailable"}
            try:
                root=_root(self.root,"desktop")
                if root != _native_scope_root("desktop") or not self._reset_runtime_idle():
                    return 409,{"error":"reset_local_scope_unavailable"}
                mode=Mode(fields["mode"])
                authorize()
                plan=self._reset_confirmations.consume(owner,fields["receipt"],mode=mode,
                                                       scope="desktop",backup=fields["backup"])
                if plan.root!=root or preview(root,"desktop",mode)!=plan:
                    return 409,{"error":"reset_preview_changed"}
                validate_reset_plan_support(plan,backup=fields["backup"])
                authorize()
                def admitted():
                    authorize()
                    return self._reset_runtime_idle()
                if not admitted():
                    return 409,{"error":"reset_local_scope_unavailable"}
                evidence = {}
                if fields["backup"]:
                    evidence["backup_evidence"] = self._reset_backup_review.take_verified_for_drained_handoff(
                        plan,owner=owner,reset_receipt=fields["receipt"],job=fields["backup_job"],
                        final_confirmed=True,authorized=admitted)
                if not admitted() or not self.reset_handoff.queue(
                        plan,session=owner,receipt=fields["receipt"],**evidence):
                    return 409,{"error":"reset_local_scope_unavailable"}
                return 202,{"status":"queued_for_explicit_exit","expires_in_seconds":180}
            except StalePlan:
                return 409,{"error":"reset_preview_changed"}
            except (OSError,ValueError,RecoveryRequired):
                return 409,{"error":"reset_plan_unavailable"}
        if (fields.keys()!={"action","mode","backup"} or fields["action"]!="preview"
                or type(fields["mode"]) is not str or fields["mode"] not in ("history","full")
                or type(fields["backup"]) is not bool):
            return 400,{"error":"invalid_reset_review"}
        try:
            root=_root(self.root,"desktop")
            if _is_windows() and root!=_native_scope_root("desktop"):
                return 409,{"error":"reset_local_scope_unavailable"}
            plan=preview(root,"desktop",Mode(fields["mode"]))
            authorize()
            if self.devices.closed or self.devices.handoff_pending or self._service_state() not in ("missing","stopped"):
                return 409,{"error":"reset_local_scope_unavailable"}
            receipt=self._reset_confirmations.issue(owner,plan,backup=fields["backup"])
            runnable=False
            if _is_windows() and self.reset_handoff is not None and not fields["backup"]:
                try:
                    validate_reset_plan_support(plan,backup=False)
                    runnable=self._reset_runtime_idle()
                except RecoveryRequired:
                    pass
            public={"receipt":receipt,"plan":plan.public(),"backup":fields["backup"],
                    "local_folder":str(root),"can_queue":runnable}
            if fields["backup"]:
                coverage=review_reset_backup_coverage(plan)
                public["backup_coverage"]=coverage.public()
                if (_is_windows() and getattr(self.reset_handoff,"partial_enabled",False) is True
                        and self._reset_runtime_idle() and coverage.selected and (coverage.omissions)):
                    try:
                        validate_reset_plan_support(plan,backup=True,partial=True)
                        public["can_queue_verified_partial_backup"]=True
                    except RecoveryRequired:
                        pass
                if (_is_windows() and getattr(self.reset_handoff,"backed_enabled",False) is True
                        and self._reset_runtime_idle()):
                    try:
                        validate_reset_plan_support(plan,backup=True)
                        public["can_queue_verified_backup"]=True
                    except RecoveryRequired:
                        pass
            return 200,public
        except (OSError,ValueError,RecoveryRequired):
            return 409,{"error":"reset_preview_unavailable"}

    def _reset_runtime_idle(self):
        from .reset_storage_scope import default_reset_storage_scope
        return (default_reset_storage_scope(self.root) and not self.storage_fence.restart_required
                and not self.devices.closed and not self.devices.handoff_pending
                and self.devices.batch is None and self.devices._exception_probe is None
                and self.devices._ownership()=="idle"
                and self._service_state() in ("missing","stopped")
                and self.diagnostics.status().get("writer_active") is False)

    def _storage_threshold_settings(self,request,owner,authorize):
        import json
        from .control_ledger import settings_restore_guard
        from .offline_analysis_http import _unique_keys
        if not owner or not callable(authorize):
            raise ExportDenied("Local session changed")
        def admitted():
            authorize()
            return (not self.devices.closed and not self.devices.handoff_pending
                    and self._service_state() in ("missing","stopped")
                    and self._current_storage_paths()==self.storage_paths)
        policy=getattr(self.diagnostics,"storage_threshold",None)
        if policy is None or not admitted():
            return 409,{"error":"desktop_storage_owner_required"}
        if "fields" not in request:
            return 200,policy.describe()
        try:
            body=request["fields"]
            if type(body) is not dict or body.keys()!={"payload"} or type(body["payload"]) is not str or len(body["payload"])>256:
                raise ValueError
            fields=json.loads(body["payload"],object_pairs_hook=_unique_keys)
            if type(fields) is not dict or fields.keys()!={"percent","revision","confirmed"} or fields["confirmed"] is not True:
                raise ValueError
        except (ValueError,RecursionError):
            return 400,{"error":"explicit_storage_threshold_confirmation_required"}
        try:
            with self.devices.lock,settings_restore_guard(self.root):
                result=policy.configure(fields["revision"],fields["percent"],authorized=admitted)
        except (OSError,ValueError,RuntimeError):
            return 409,{"error":"storage_threshold_not_admitted"}
        return 200,result

    def _backup_schedule_settings(self, request, owner, authorize):
        """Only the authenticated local owner may configure its own schedule.

        The same control mutex serializes config changes with a reservation
        and the currently executing backup; stale revisions cannot replay.
        """
        from dataclasses import asdict
        import hashlib
        import json
        import time
        from .backup_schedule import BackupSchedule, BackupScheduleStore, schedule_window
        from .control_ledger import settings_restore_guard
        if not owner or not callable(authorize):
            raise ExportDenied("Local session changed")
        def admitted():
            authorize()
            return (not self.devices.closed and not self.devices.handoff_pending
                    and self._service_state() in ("missing", "stopped"))
        def revision(record):
            return hashlib.sha256(record.encode()).hexdigest()
        def describe(record, now):
            value=asdict(record.policy)
            value.pop("enabled_at")
            _,next_at=schedule_window(record.policy, now, last_claimed=record.last_claimed)
            recent=getattr(self.diagnostics,"scheduled_backup_event",lambda:None)()
            from .backup_operation_events import BackupOperationEvents,backup_operation_text
            manual=BackupOperationEvents(self.root).read()
            return {"revision":revision(record),**value,"next_at":next_at,"event":recent,
                    "manual_events":[text for event in manual if (text:=backup_operation_text(event)) is not None]}
        if not admitted():
            return 409, {"error":"local_backup_owner_required"}
        store=BackupScheduleStore(self.root)
        fields=request.get("fields")
        if "fields" not in request:
            return 200, describe(store.read(), int(time.time()))
        if type(fields) is dict and fields.keys()=={"payload"}:
            from .offline_analysis_http import _unique_keys
            try:
                if type(fields["payload"]) is not str or len(fields["payload"])>1024:
                    raise ValueError
                fields=json.loads(fields["payload"],object_pairs_hook=_unique_keys)
            except (ValueError,RecursionError):
                return 400, {"error":"invalid_backup_schedule"}
        if (type(fields) is not dict or fields.keys()!={"revision","confirmed","enabled","hours",
                "mode","anchor_minutes","weekday"} or fields["confirmed"] is not True
                or type(fields["revision"]) is not str or len(fields["revision"])!=64
                or type(fields["enabled"]) is not bool):
            return 400, {"error":"explicit_backup_schedule_confirmation_required"}
        with settings_restore_guard(self.root):
            if not admitted():
                return 409, {"error":"local_backup_owner_required"}
            previous=store.read()
            if fields["revision"]!=revision(previous):
                return 409, {"error":"backup_schedule_changed"}
            now=int(time.time())
            try:
                settings={key:fields[key] for key in ("enabled","hours","mode","anchor_minutes","weekday")}
                old=asdict(previous.policy)
                old.pop("enabled_at")
                policy=BackupSchedule(**settings,enabled_at=now if settings["enabled"] else None)
                if settings==old:
                    updated=previous
                else:
                    updated=store.configure(previous,policy,authorized=admitted)
            except ValueError:
                return 409, {"error":"backup_schedule_not_admitted"}
            return 200, describe(updated, now)

    def _reset_storage_clear(self):
        from .reset_storage_scope import reset_clear_for_history
        return reset_clear_for_history(self.root) and not (self.reset_handoff is not None and self.reset_handoff.pending())

    def _manual_backup(self,request,owner,authorize):
        """One-use owner-bound preview, confirmation and asynchronous status."""
        import json
        from .offline_analysis_http import _unique_keys
        if not owner or not callable(authorize):
            raise ExportDenied("Local session changed")
        authorize()
        runtime=getattr(self.diagnostics,"_runtime",None)
        background=getattr(runtime,"maintenance",None)
        def admitted():
            try:
                authorize()
                return (not self.devices.closed and not self.devices.handoff_pending
                        and self._service_state() in ("missing","stopped")
                        and runtime is not None and self.diagnostics._runtime is runtime
                        and background is not None and not background.maintenance.stop_requested.is_set())
            except Exception:
                return False
        if not admitted():
            return 409,{"error":"local_backup_owner_required"}
        fields=request.get("fields")
        if type(fields) is dict and fields.keys()=={"payload"}:
            try:
                if type(fields["payload"]) is not str or len(fields["payload"])>1024:raise ValueError
                fields=json.loads(fields["payload"],object_pairs_hook=_unique_keys)
            except (ValueError,RecursionError):return 400,{"error":"invalid_manual_backup"}
        with self._lock:
            if not admitted():return 409,{"error":"local_backup_owner_required"}
            saved=self._manual_backup_job
            if "fields" not in request:
                status=background.manual_backup_status(saved[2]) if saved and saved[:2]==(owner,runtime) else None
                return 200, status or {"state":"idle","at":None}
            if fields=={"action":"preview"}:
                if not self._reset_storage_clear():return 409,{"state":"reset_recovery_pending"}
                if saved and saved[:2]==(owner,runtime) and background.manual_backup_status(saved[2])=={"state":"running","at":None}:
                    return 409,{"error":"manual_backup_running"}
                token=token_hex(24)
                self._manual_backup_offer=(owner,runtime,token,monotonic()+90)
                return 200,{"receipt":token,"scope":"radio_core","expires_seconds":90}
            if (type(fields) is not dict or fields.keys()!={"action","receipt"} or fields["action"] not in ("confirm","cancel")
                    or type(fields["receipt"]) is not str or len(fields["receipt"])!=48):
                return 400,{"error":"manual_backup_confirmation_required"}
            current=self._manual_backup_offer
            if not current or current[:3]!=(owner,runtime,fields["receipt"]) or monotonic()>=current[3]:
                return 409,{"error":"manual_backup_preview_expired"}
            self._manual_backup_offer=None
            if fields["action"]=="cancel":return 200,{"state":"cancelled"}
            job=token_hex(24)
            if not self._reset_storage_clear():return 409,{"state":"reset_recovery_pending"}
            if not background.submit_manual_backup(job,authorized=lambda:admitted() and self._reset_storage_clear()):
                return 409,{"error":"manual_backup_running_or_unavailable"}
            self._manual_backup_job=(owner,runtime,job)
            return 202,{"state":"running","at":None}

    def _manual_history_review(self, request, owner, authorize):
        if not owner or not callable(authorize):
            raise ExportDenied("Local session changed")

        def authorized():
            try:
                authorize()
                return (not self.devices.closed and not self.devices.handoff_pending
                        and self._service_state() in ("missing", "stopped"))
            except (ExportDenied, OSError, RuntimeError):
                return False

        reset_clear=self._reset_storage_clear
        def quiescent():
            return (reset_clear() and authorized() and not self.storage_fence.restart_required
                    and self.devices.batch is None and self.devices._exception_probe is None
                    and self.devices._ownership()=="idle"
                    and self.diagnostics.status().get("writer_active") is False)

        fields=request.get("fields")
        from .manual_history_web import _body
        from .manual_history_plan import PlanRejected
        from .manual_history_raw_candidate import require_raw_candidate_startup_clear
        try:
            action=_body(fields)["action"]
        except (ValueError,RecursionError):
            return 400,{"state":"invalid_request"}
        if action!="cancel" and not reset_clear():
            return 409,{"state":"reset_recovery_pending"}
        if action in ("inventory","cancel"):
            return self._manual_history.request(fields,owner=owner,
                                                authorized=authorized,quiescent=quiescent)
        # An explicitly stopped collector is not enough: the UI can still
        # hold the HourlyRF connection or reopen it in another request.
        # Reuse the relocation/restore fence, then the actual Desktop admission
        # lock. Do not stop a writer or acquire the native lease implicitly.
        with self.storage_fence.exclusive(), self.devices.lock:
            if not reset_clear():
                return 409,{"state":"reset_recovery_pending"}
            if not authorized():
                return 403,{"state":"access_denied"}
            if not quiescent():
                return 409,{"state":"not_ready"}
            try:
                require_raw_candidate_startup_clear(self.storage_paths.state)
                if self._current_storage_paths()!=self.storage_paths:
                    return 409,{"state":"not_ready"}
                self.close()
            except (OSError,ValueError,RuntimeError,PlanRejected,SqliteError):
                return 409,{"state":"not_ready"}
            if not quiescent():
                return 409,{"state":"not_ready"}
            return self._manual_history.request(fields,owner=owner,
                                                authorized=authorized,quiescent=quiescent)

    def _current_storage_paths(self):
        from .storage_locations import resolve_runtime_storage_locations
        return resolve_runtime_storage_locations(self.root,owner="desktop")

    def _backup_capacity_selection(self):
        try:
            selected=self._current_storage_paths()
            if selected.backup_available:
                return selected.backup,bool(selected.revision),selected.revision
        except (OSError,ValueError):
            pass
        return None

    def _collection_location_guard(self,state,authorized,quiescent,*,restore=False):
        from contextlib import contextmanager
        from .desktop_backup_location import _native_guard
        @contextmanager
        def guard():
            # Drain authenticated HTTP traffic first, then stop direct
            # Desktop/tray starts for the entire copy and pointer switch.
            with self.storage_fence.exclusive(), self.devices.lock:
                native=(_native_guard(state,authorized,quiescent,owns_control_fence=True) if restore
                        else _native_guard(state,authorized,quiescent))
                with native as proof:
                    try:
                        yield proof
                    finally:
                        try:
                            selected=self._current_storage_paths()
                            if selected.collection!=self.storage_paths.collection:
                                self.storage_fence.restart_required=True
                        except (ValueError,OSError):
                            self.storage_fence.restart_required=True
        return guard()

    def _desktop_backup_location(self,request,owner,authorize,*,collection=False):
        import json
        from .offline_analysis_http import _unique_keys
        if not owner or not callable(authorize):
            raise ExportDenied("Local session changed")
        authorize()
        coordinator=self._collection_location if collection else self._backup_location
        fields=request.get("fields")
        if fields is None:
            try:
                from dataclasses import replace
                selected=self._current_storage_paths()
                matches=(self.storage_paths.backup_available and
                         replace(selected,backup_available=True)==replace(self.storage_paths,backup_available=True))
                return 200,{"collection":str(selected.collection),"backup":str(selected.backup),
                            "backup_available":selected.backup_available,"collection_change_available":True,
                            "activation":"unavailable" if not selected.backup_available else
                                "current_startup_selection" if matches else "restart_required",
                            "restart_required":not matches}
            except (OSError,ValueError):
                return 409,{"state":"location_review_unavailable"}
        try:
            if type(fields) is not dict or fields.keys()!={"payload"}:
                raise ValueError
            payload=fields["payload"]
            if type(payload) is not str or len(payload)>1024:
                raise ValueError
            fields=json.loads(payload,object_pairs_hook=_unique_keys)
            if type(fields) is not dict or type(fields.get("action")) is not str:
                raise ValueError
            action=fields["action"]
            keys={"preview":{"action","target"},"apply":{"action","receipt","approved"},
                  "cancel":{"action","receipt"},"status":{"action","job"}}
            if fields.keys()!=keys.get(action):
                raise ValueError
            if collection and self.storage_fence.restart_required and action!="status":
                return 409,{"state":"restart_required"}
            for key in ("receipt","job"):
                if key in fields and (type(fields[key]) is not str or len(fields[key])!=32):
                    raise ValueError
        except (ValueError,TypeError,RecursionError):
            return 400,{"state":"invalid_request"}

        def authorized():
            try:
                authorize()
                return not self.devices.closed
            except (ExportDenied,OSError,RuntimeError):
                return False

        def quiescent():
            return (self._reset_storage_clear() and authorized() and not self.devices.handoff_pending
                    and self._service_state() in ("missing","stopped")
                    and self.devices.batch is None and self.devices._exception_probe is None
                    and self.devices._ownership()=="idle"
                    and self.diagnostics.status().get("writer_active") is False)
        try:
            if action=="cancel":
                if not coordinator.cancel(owner,fields["receipt"]):raise LocationRejected()
                return 200,{"state":"cancelled"}
            if action=="status":
                return 200,coordinator.status(owner,fields["job"])
            if not self._reset_storage_clear():return 409,{"state":"reset_recovery_pending"}
            if action=="preview":
                return 200,coordinator.preview(parse_windows_backup_target(fields["target"]),
                    owner=owner,authorized=authorized,quiescent=quiescent)
            return 202,coordinator.apply(owner,fields["receipt"],approved=fields["approved"],
                                                   authorized=authorized,quiescent=quiescent)
        except LocationRejected:
            return 409,{"state":"location_review_unavailable"}

    def _restore_resume_owner(self):
        from hashlib import sha256
        from .storage_locations import LocationSelectionStore
        return sha256(repr(LocationSelectionStore(self.root,owner="desktop")._binding()).encode()).hexdigest()

    def _restore_resume_profile_binding(self,ids):
        # Only a bounded non-secret digest is kept across restart. Current
        # credentials or session tokens are deliberately not a part of it.
        import sqlite3
        from contextlib import closing
        from hashlib import sha256
        from .collection_policy import load_collection_policy
        try:
            with self.devices.profiles._lock, closing(sqlite3.connect(
                    (self.root/"devices.sqlite3").absolute().as_uri()+"?mode=ro",uri=True,timeout=.15)) as db:
                db.execute("BEGIN")
                account=db.execute("SELECT username,revision,credential IS NULL FROM shared_account WHERE id=1").fetchone()
                if account is None or not account[-1]:return None
                items=[]
                for id in ids:
                    profile=db.execute("SELECT host,username,revision,credential IS NULL FROM profiles WHERE id=?",(id,)).fetchone()
                    if profile is None or not profile[-1] or profile[1]!=account[0]:return None
                    host=profile[0]
                    role=db.execute("SELECT role FROM device_roles WHERE host=?",(host,)).fetchone()
                    pin=db.execute("SELECT fingerprint FROM ssh_host_keys WHERE host=? AND port=22",(host,)).fetchone()
                    blocked=db.execute("SELECT 1 FROM paused_collection WHERE host=? UNION ALL SELECT 1 FROM wlc_account_exceptions WHERE id=? LIMIT 1",(host,id)).fetchone()
                    if blocked or not pin or (role and role[0] not in ("wlc","mm")):return None
                    items.append((id,profile,role,pin))
            policy=load_collection_policy(self.root).policy_version
            return sha256(repr((account,items,policy)).encode()).hexdigest()
        except (OSError,ValueError,sqlite3.Error,RuntimeError):return None

    def _capture_restore_resume(self,owner,authorized):
        # Read exact ordinary, healthy workers under the existing monitor
        # lock. This does not send CLI, stop or restart a device.
        devices=self.devices
        with devices.lock:
            if (not authorized() or devices.batch is not None or devices._exception_probe is not None
                    or devices._paused_targets or devices._ap_detail):return 0
            epoch=devices.profiles.storage_resume_epoch()
            if epoch is None:return 0
            with devices.monitor._lock:
                cohort=devices.monitor._storage_resume_cohort_locked()
            profiles={p.id:p for p in devices.profiles.list()}
            ids=tuple(sorted(item.slot for item in cohort))
            if not ids or any(item.slot not in profiles or
                    devices.profiles.storage_resume_identity_current(profiles[item.slot],item.fingerprint,epoch) is None
                    for item in cohort):return 0
            count=self._restore_resume.capture(owner,ids)
            with devices.monitor._lock:
                still_current=cohort==devices.monitor._storage_resume_cohort_locked()
            if not still_current or authorized() is not True:
                self._restore_resume.cancel(owner)
                return 0
            return count

    def _desktop_observation_restore(self, request, owner, authorize):
        import json
        from .offline_analysis_http import _unique_keys
        if not owner or not callable(authorize):
            raise ExportDenied("Local session changed")
        authorize()

        def authorized():
            try:
                authorize()
                return not self.devices.closed and not self.devices.handoff_pending
            except (ExportDenied,OSError,RuntimeError):
                return False

        def quiescent():
            return (self._reset_storage_clear() and authorized() and self._service_state() in ("missing","stopped")
                    and self.devices.batch is None and self.devices._exception_probe is None
                    and self.devices._ownership()=="idle"
                    and self.diagnostics.status().get("writer_active") is False)

        try:
            fields=request.get("fields")
            if type(fields) is not dict or fields.keys()!={"payload"}:
                raise ValueError
            raw=fields["payload"]
            if type(raw) is not str or len(raw)>1024:
                raise ValueError
            fields=json.loads(raw,object_pairs_hook=_unique_keys)
            keys={"preview":{"action","target","requested_at"},"rollback_preview":{"action"},"apply":{"action","receipt","approved"},
                  "cancel":{"action","receipt"},"status":{"action","job"},
                  "capture_resume":{"action"},"resume_offer":{"action"},
                  "review_resume":{"action","receipt","approved"}}
            if type(fields) is not dict or type(fields.get("action")) is not str or fields.keys()!=keys.get(fields["action"]):
                raise ValueError
            for key in ("receipt","job"):
                if key in fields and (type(fields[key]) is not str or len(fields[key])!=32):
                    raise ValueError
        except (TypeError,ValueError,RecursionError):
            return 400,{"state":"invalid_request"}
        action=fields["action"]
        coordinator=self._observation_restore
        try:
            if action=="status":
                return 200,coordinator.status(owner,fields["job"])
            if action=="resume_offer":
                return 200,{"offer":self._restore_resume.status() if authorized() else None}
            if action=="review_resume":
                if authorized() is not True:return 403,{"state":"access_denied"}
                ids=self._restore_resume.consume(fields["receipt"],approved=fields["approved"])
                return (200,{"state":"reviewed","targets":ids,"started":0}) if ids else (409,{"state":"stale"})
            if self.storage_fence.restart_required:
                return 409,{"state":"restart_required"}
            if action=="capture_resume":
                self._restore_resume.cancel(owner)
                count=self._capture_restore_resume(owner,authorized)
                return 200,{"state":"captured" if count else "unavailable","count":count}
            if action=="cancel":
                self._restore_resume.cancel(owner)
                return 200,coordinator.cancel(owner,fields["receipt"])
            if not self._reset_storage_clear():return 409,{"state":"reset_recovery_pending"}
            if action=="rollback_preview":
                self._restore_resume.cancel(owner)
                return 200,coordinator.preview_rollback(owner=owner,authorized=authorized,quiescent=quiescent)
            if action=="preview":
                return 200,coordinator.preview(parse_windows_backup_target(fields["target"]),
                    fields["requested_at"],owner=owner,authorized=authorized,quiescent=quiescent)
            return 202,coordinator.apply(owner,fields["receipt"],approved=fields["approved"],
                                         authorized=authorized,quiescent=quiescent)
        except (OSError,ValueError,RuntimeError,RecursionError,SqliteError):
            return 409,{"state":"restore_unavailable"}

    def _desktop_backup_delete(self, request, owner, authorize):
        import json
        from .offline_analysis_http import _unique_keys
        from contextlib import contextmanager
        from .desktop_backup_location import _native_guard
        if not owner or not callable(authorize):
            raise ExportDenied("Local session changed")

        def authorized():
            try:
                authorize()
                return not self.devices.closed and not self.devices.handoff_pending
            except (ExportDenied, OSError, RuntimeError):
                return False

        def quiescent():
            return (self._reset_storage_clear() and authorized() and self.devices.batch is None and self.devices._exception_probe is None
                    and self.devices._ownership()=="idle"
                    and self.diagnostics.status().get("writer_active") is False)

        effective = None
        @contextmanager
        def lease():
            nonlocal effective
            with self.devices.lock, _native_guard(self.root.resolve(),authorized,quiescent) as (allowed,_):
                effective=allowed
                yield

        def active():
            return effective is not None and effective() is True

        fields=request.get("fields")
        if type(fields) is dict and fields.keys()=={"payload"}:
            try:
                if type(fields["payload"]) is not str or len(fields["payload"])>1024:
                    raise ValueError
                fields=json.loads(fields["payload"],object_pairs_hook=_unique_keys)
            except (ValueError,RecursionError):
                return 400,{"state":"invalid_request"}
        if type(fields) is dict and fields.get("action")=="cancel" and fields.keys()=={"action","receipt"}:
            if not authorized():return 409,{"state":"backup_delete_unavailable"}
            return self._backup_delete.cancel_offer(owner,fields["receipt"])
        if not self._reset_storage_clear():return 409,{"state":"reset_recovery_pending"}
        return self._backup_delete.request(fields,owner=owner,authorize=active,
                                           select=self._current_storage_paths,lease=lease)


    def dispatch(self, request, *, restore_owner=None, authorize_restore=None):
        if not isinstance(request, dict) or set(request) not in ({"source"}, {"source", "fields"}):
            raise ValueError("Invalid desktop operation")
        path = local_path(request["source"])
        if self.devices.closed:
            raise RuntimeError("Local session closed")
        if path.path=="/api/operations/data-reset-review":
            with self.storage_fence.exclusive(), self.devices.lock:
                return self._desktop_reset_review(path,request,restore_owner,authorize_restore)
        if path.path==OBSERVATION_RESTORE_ROUTE:
            if path.query:raise ValueError("invalid observation restore route")
            return self._desktop_observation_restore(request,restore_owner,authorize_restore)
        if path.path==BACKUP_DELETE_ROUTE:
            if path.query:raise ValueError("invalid backup deletion route")
            return self._desktop_backup_delete(request,restore_owner,authorize_restore)
        if path.path=="/api/operations/observation-restore-review":
            from .desktop_restore_review import review_restore_point, RestoreReviewUnavailable
            if path.query or not restore_owner or not callable(authorize_restore):
                raise ExportDenied("Local session changed")
            authorize_restore()
            fields=request.get("fields")
            if type(fields) is not dict or fields.keys()!={"requested_at"} or type(fields["requested_at"]) is not str:
                return 400,{"error":"invalid_restore_review"}
            stamp=fields["requested_at"]
            if not stamp.isascii() or not stamp.isdecimal() or len(stamp)>12:
                return 400,{"error":"invalid_restore_review"}
            def review_authorized():
                authorize_restore()
                return not self.devices.closed and not self.devices.handoff_pending
            try:
                result=review_restore_point(self._current_storage_paths,int(stamp),authorized=review_authorized,owner_state=self.root)
                authorize_restore()
                return 200,result
            except RestoreReviewUnavailable:
                return 409,{"state":"restore_review_unavailable","activation_available":False}
        if path.path in ("/api/operations/backup-location","/api/operations/collection-location"):
            if path.query:raise ValueError("invalid storage location route")
            return self._desktop_backup_location(request,restore_owner,authorize_restore,
                collection=path.path.endswith("/collection-location"))
        if path.path == MANUAL_HISTORY_ROUTE:
            if path.query:
                raise ValueError("invalid history review route")
            return self._manual_history_review(request,restore_owner,authorize_restore)
        if path.path == "/api/operations/manual-backup":
            if path.query:raise ValueError("invalid manual backup route")
            return self._manual_backup(request,restore_owner,authorize_restore)
        if path.path == "/api/operations/backup-schedule":
            if path.query:
                raise ValueError("invalid backup schedule route")
            return self._backup_schedule_settings(request,restore_owner,authorize_restore)
        if path.path == "/api/operations/storage-threshold":
            if path.query:
                raise ValueError("invalid storage threshold route")
            return self._storage_threshold_settings(request,restore_owner,authorize_restore)
        if path.path == ap_stability_api.ROUTE:
            if self._service_state() not in ("missing", "stopped") or self.devices.handoff_pending:
                return 503, {"error":"service_owner_required"}
            view = self.diagnostics.view()
            registry = {p.id: p.host for p in self.devices.profiles.list()}
            options = dict(admin=True, actor="desktop-user", audit=self.record,
                           controllers=tuple(registry),
                           rf_view=view, now=int(view.clock()))
            if "fields" not in request:
                return ap_stability_api.route(view.store.stability, path, None,
                    writable=self.diagnostics.status()["writer_active"],
                    tray_consent=self.devices.alerts_enabled, rf_context=self.rf_context,
                    watch_registry=registry, watch_workers=self.diagnostics.ap_watch_workers, **options)
            fields = request["fields"]
            if not isinstance(fields, dict) or set(fields) != {"payload"} or not isinstance(fields["payload"], str):
                raise ValueError("invalid availability operation")
            with self.diagnostics._lock:
                if not self.diagnostics._runtime or self.devices.handoff_pending:
                    return 409, {"error":"active_writer_required"}
                self.diagnostics.check_ready()
                return ap_stability_api.route(self.diagnostics._runtime.engine.store.stability, path,
                                              fields["payload"], tray_consent=self.devices.alerts_enabled, **options)
        if path.path.startswith("/api/hang/"):
            return self._hang(path, request)
        if path.path.startswith("/api/admin/") or path.path in ("/api/association-history", "/api/association-history/search"):
            raise ExportDenied("Service administrator controls require an authorized service session")
        if path.path=="/api/settings/note-identities":
            if "fields" in request:
                raise ValueError("invalid memo proof request")
            q=query_fields(path,{"kind"})
            if q["kind"]=="ap":
                if self.devices.handoff_pending:
                    return 409,{"error":"collection_handoff_pending"}
                view=self.diagnostics.view()
                refs=(self.ap_note_ref(physical) for physical in view.current_physical_alias_targets())
            elif q["kind"] in ("wlc","wlc-pins"):
                identities=self.wlc_note_ids((p.id,p.host) for p in self.devices.profiles.list())
                if q["kind"]=="wlc-pins":
                    return 200,wlc_pin_identity_payload(identities)
                refs=identities.values()
            else:
                raise ValueError("invalid memo scope")
            return 200,note_identity_payload(q["kind"],refs)
        if path.path==ap_pin_backup.ROUTE:
            return self._ap_pin_backup(path,request)
        if path.path=="/api/settings/ap-alias-backup":
            return self._ap_alias_backup(path,request)
        if path.path=="/api/ap-focus" or path.path.startswith("/api/ap-focus/"):
            return self._focus_response(path,request)
        if path.path in USAGE_ROUTES:
            host=getattr(self.devices,"ap_detail",None)
            if host is None or self.devices.handoff_pending:
                return 403,{"error":"ap_detail_not_approved"}
            if authorize_restore is None:
                return 403,{"error":"ap_detail_not_approved"}
            authorize_restore()
            from .observation_scope import bind_scope
            original=path
            path,_,scope=bind_scope(path,self.diagnostics.view(),self.rf_context)
            allowed=scope.slots if scope and not scope.problem else frozenset() if scope else None
            scope_key=None if scope is None else (
                scope.mode,scope.configured,scope.observed,scope.management_area,
                dict(parse_qsl(original.query)).get("controller",""),
            )
            result=host.usage(path,request.get("fields"),restore_owner,allowed=allowed,scope_key=scope_key)
            authorize_restore()
            return result
        if path.path in {AP_DETAIL_READ,AP_DETAIL_DESIGNATE,AP_DETAIL_CANCEL}:
            host=getattr(self.devices,"ap_detail",None)
            if host is None or self.devices.handoff_pending:
                if path.path==AP_DETAIL_READ and "fields" not in request:
                    return 200,{"phase":"detail_unavailable","enabled":False}
                raise ExportDenied("Local AP detail unavailable")
            if path.path==AP_DETAIL_READ and "fields" in request:
                raise ValueError("AP detail read does not accept action fields")
            return host.dispatch(path,request.get("fields"))
        if path.path.startswith("/api/v15/"):
            return self._handle_v15(path, request, restore_owner=restore_owner, authorize_restore=authorize_restore)
        if "fields" in request:
            if path.query:
                raise ValueError("Invalid form")
            return self._change(path.path, request["fields"])
        if path.path == "/api/operations/settings-audit":
            if path.query:
                raise ValueError("Settings audit is a fixed projection")
            return 200, {"events": self.audit_log().recent_settings()}
        if path.path == "/api/user-interventions":
            q = query_fields(path, (), ("controller", "kind", "limit"))
            limit = int(q["limit"]) if "limit" in q and q["limit"].isdigit() else 200
            try:
                events = self.interventions.list_events(
                    controller=q.get("controller"),
                    kind=q.get("kind"),
                    limit=limit,
                )
            except (OSError, RuntimeError, ValueError, SqliteError) as exc:
                record_suppressed_exception("desktop_operations.list_interventions", exc)
                return 503, {"error": "intervention_history_unavailable"}
            return 200, {"ok": True, "events": events,
                         "history_incomplete": bool(getattr(self.devices, "intervention_history_incomplete", False))}
        if path.path == "/api/controller-planned-maintenance":
            q = query_fields(path, {"id"})
            return self._planned_maintenance(q["id"])
        if (path.path == PREVIOUS_RF or path.path in WEEKLY_RF_PATHS):
            def endpoint_proofs(profiles):
                cached = self.devices.profiles.host_key_fingerprints()
                return {slot:(p.host, cached.get(p.host) or p.fingerprint) for slot,p in profiles.items()}

            with self.devices.lock:
                if self.devices.handoff_pending:
                    return 409, {"error":"collection_handoff_pending"}
                profiles = self.devices._saved()
                revision = self.devices.observation_scope_revision
                proofs = endpoint_proofs(profiles) if path.path in WEEKLY_RF_PATHS else None
            view = self.diagnostics.view()
            if path.path in WEEKLY_RF_PATHS:
                status,result = weekly_rf_response(path, view, slots=profiles, grant="desktop-local-operator",
                                                   endpoint_proofs=proofs)
            else:
                token, weekday, maintenance = previous_rf_query(path)
                status = 200
                result = view.previous_rf(token, controller_scope=profiles, grant="desktop-local-operator",
                                          maintenance=maintenance, previous_weekday=weekday)
            with self.devices.lock:
                if (self.devices.handoff_pending or profiles != self.devices._saved()
                        or revision != self.devices.observation_scope_revision
                        or (proofs is not None and proofs != endpoint_proofs(profiles))):
                    return 409, {"error":"collection_scope_changed"}
            return status, result
        if path.path == OPERATOR_EVENT_TIMELINE:
            def host_proofs(profiles):
                cached = self.devices.profiles.host_key_fingerprints()
                return {slot: cached.get(profile.host) or profile.fingerprint for slot, profile in profiles.items()}

            with self.devices.lock:
                if self.devices.handoff_pending:
                    return 409, {"error":"collection_handoff_pending"}
                profiles = self.devices._saved()
                revision = self.devices.observation_scope_revision
                keys = host_proofs(profiles)
            monitor = self.devices.monitor
            verified = {}

            def command_source(slot, *, now=None):
                key = (slot, now)
                if key not in verified:
                    read = getattr(monitor, "command_timeline_source", None)
                    verified[key] = read(slot, now=now, expected_profile=profiles[slot], expected_key=keys[slot]) if (
                        keys.get(slot) and callable(read)) else None
                return verified[key]

            def inventory(name):
                lookup = getattr(monitor, name, None)
                return (lambda slot: lookup(slot) if command_source(slot) is not None else None) if callable(lookup) else None

            status, result = operator_timeline_response(
                path,self.diagnostics.view(),slots=profiles,commands=command_source,
                flap_events=inventory("ap_flap_timeline_events") or inventory("ap_intermittent_events"),
                down_events=inventory("ap_loss_events"),
            )
            with self.devices.lock:
                if (self.devices.closed or self.devices.handoff_pending or revision != self.devices.observation_scope_revision
                        or profiles != self.devices._saved() or keys != host_proofs(profiles)):
                    return 409, {"error":"collection_scope_changed"}
            return status, result
        if path.path == AP_AS_OF:
            with self.devices.lock:
                if self.devices.handoff_pending:
                    return 409, {"error":"collection_handoff_pending"}
                profiles=self.devices._saved()
                epoch=self.devices.observation_scope_revision
                keys=self.devices.profiles.host_key_fingerprints()
                slots={slot for slot,profile in profiles.items() if keys.get(profile.host) or profile.fingerprint}
            status,result=ap_asof_response(path,self.diagnostics.view(),slots)
            with self.devices.lock:
                current_keys=self.devices.profiles.host_key_fingerprints()
                if (self.devices.closed or self.devices.handoff_pending or epoch!=self.devices.observation_scope_revision
                        or profiles!=self.devices._saved() or any(
                           keys.get(profiles[slot].host)!=current_keys.get(profiles[slot].host) for slot in slots)):
                    return 409, {"error":"collection_scope_changed"}
            return status,result
        if path.path in CLIENT_ANALYSIS_PATHS:
            def host_proofs(profiles):
                known = self.devices.profiles.host_key_fingerprints()
                return {slot:known.get(profile.host) or profile.fingerprint for slot,profile in profiles.items()}
            with self.devices.lock:
                if self.devices.handoff_pending:
                    return 409, {"error":"collection_handoff_pending"}
                profiles, epoch = self.devices._saved(), self.devices.observation_scope_revision
                keys = host_proofs(profiles)
            active_analysis = {
                AP_CAPACITY: ("ap_capacity_candidates",ap_capacity_response),
                AP_STABILITY: ("ap_weekly_stability_sources",ap_stability_response),
                FLOOR_CLIENT_WEEK: ("ap_floor_client_week",floor_client_response),
            }
            method,respond=active_analysis.get(path.path,("ap_floor_clients",floor_client_response))
            read = getattr(self.devices.monitor,method,None)
            def floor_lookup(slot,*scope):
                return read(slot,*scope,expected_profile=profiles[slot],expected_key=keys[slot]) if (
                    keys.get(slot) and callable(read)) else None
            status,result = respond(path,self.diagnostics.view(),slots=profiles,lookup=floor_lookup)
            with self.devices.lock:
                current = self.devices._saved()
                if (self.devices.closed or self.devices.handoff_pending or epoch!=self.devices.observation_scope_revision
                        or profiles!=current or keys!=host_proofs(current)):
                    return 409, {"error":"collection_scope_changed"}
            return status,result
        if path.path == AP_WEEKDAY_CLIENTS:
            def weekday_lookup(slot, mac):
                with self.devices.lock:
                    if self.devices.handoff_pending:
                        return None
                    profile=self.devices._saved().get(slot)
                    reader=getattr(self.devices.monitor,"ap_weekday_clients",None)
                    return reader(slot,mac,expected_profile=profile) if profile and callable(reader) else None
            return ap_weekday_response(path,self.diagnostics.view(),weekday_lookup)
        if path.path == WLC_DAILY_COLLECTION:
            slot, days = wlc_daily_collection_scope(path)
            with self.devices.lock:
                if self.devices.handoff_pending:
                    return 409, {"error":"collection_handoff_pending"}
                profile = self.devices._saved().get(slot)
                if profile is None:
                    return 404, {"error":"unknown_controller"}
                snapshot = getattr(self.devices.monitor, "daily_collection_snapshot", None)
                window = {"days":7} if days==7 else {}
                return 200, {"collection":snapshot(slot, expected_profile=profile, **window) if callable(snapshot) else None}
        if path.path == "/api/controller-link":
            if self.devices.handoff_pending:
                raise ExportDenied("Local collection is handing off")
            q = query_fields(path, {"id"})
            with self.devices.lock:
                profile = self.devices._saved().get(q["id"])
                if profile is None:
                    return 404, {"error": "unknown_controller"}
                return 200, {"wan_slow_link": self.devices.profiles.wan_slow_link(profile)}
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
        if path.path == "/api/interests":
            from .operations_queries import scoped_interests
            self.record("interest_list", "self")
            return 200, scoped_interests(path, view, self.rf_context,
                                         lambda: self.interests.list("desktop-user", view))
        if path.path in READ_PATHS:
            from .preflight import evaluate_preflight
            manual_enabled = self._manual_available() if path.path == "/api/incidents/manual-investigation" else None
            cache = None
            if path.path == "/api/observations/diagnostics":
                cache = lambda: self.desktop_observation_cache(include_tables=False)
            elif path.path == "/api/observations/aps":
                cache = lambda: self.desktop_observation_cache(
                    include_ap_down=True, include_ap_idle=True, include_ap_area_loss=True,
                    include_ap_models="model_chips=1" in path.query.split("&"),
                )
            elif path.path == "/api/observations/ap":
                cache=lambda: self.desktop_observation_cache(include_ap_summary=True)
            elif path.path.startswith("/api/observations/") or (path.path=="/api/incidents/cases" and "noc_cohort=1" in path.query.split("&")):
                cache = self.desktop_observation_cache
            surge_lookup = (getattr(self.devices.monitor, "ap_client_surge_reference", None)
                            if path.path in ("/api/observations/aps", "/api/observations/ap") else None)
            status,data=read_query(
                path, view, self.record, overview=self.overview, evidence=self.evidence,
                incident_context=self._incident_context() if path.path in
                ("/api/incidents/targets", "/api/incidents/cases", "/api/observations/aps", "/api/observations/ap") else None,
                interests=self.interests if path.path in ("/api/ap-radios", "/api/observations/ap", "/api/observations/aps") else None,
                preflight=lambda: evaluate_preflight(self.root),
                source="desktop", role="operator",
                desktop_cache=cache,
                wlc_note_ids=self.wlc_note_ids, ap_note_ref=self.ap_note_ref,
                ap_client_surge=surge_lookup,
                ap_loss=(getattr(self.devices.monitor, "ap_loss_reference", None)
                         if path.path in ("/api/observations/aps", "/api/observations/ap") else None),
                ap_group_loss=(getattr(self.devices.monitor, "ap_group_loss_reference", None)
                               if path.path == "/api/observations/aps" else None),
                ap_loss_events=(getattr(self.devices.monitor, "ap_loss_events", None)
                                if path.path == "/api/observations/aps" else None),
                ap_intermittent=(getattr(self.devices.monitor, "ap_intermittent_reference", None)
                                 if path.path in ("/api/observations/aps", "/api/observations/ap") else None),
                ap_intermittent_events=(getattr(self.devices.monitor, "ap_intermittent_events", None)
                                        if path.path == "/api/observations/aps" else None),
                manual_available=manual_enabled,
                rf_context=self.rf_context,
                radio_location=self._radio_location() if path.path=="/api/radios" else None,
                ap_locations=self._preview_ap_locations if path.path=="/api/observations/aps" else None,
                ap_rf_list_reference=self.v15.ap_rf_list_reference if path.path in ("/api/observations/aps","/api/observations/ap","/api/incidents/cases") else None,
                ap_location_search=self._search_ap_locations if path.path=="/api/observations/aps" else None,
            )
            if status == 200 and path.path == "/api/rf/radio" and isinstance(data, dict) and data.get("gaps"):
                ctrls = []
                if data.get("last_controller"):
                    ctrls.append(data["last_controller"])
                for slot_id in (data.get("member_slots") or ()):
                    if slot_id and slot_id not in ctrls:
                        ctrls.append(slot_id)
                try:
                    data["gaps"] = self.interventions.annotate_rf_gaps(data["gaps"], controllers=ctrls or None)
                except (OSError, RuntimeError, ValueError, SqliteError) as exc:
                    record_suppressed_exception("desktop_operations.annotate_rf_gaps", exc)
                    data["history_incomplete"] = True
            if status == 200 and path.path == "/api/observations/ap" and data.get("summary") is not True:
                # An episode belongs to a physical AP. Use each verified Radio
                # anchor and the same generation check as /api/ap-focus/detail.
                active = self.focus.active_index()
                for radio in data.get("radios", ()):
                    if radio.get("band") not in BANDS:
                        continue
                    fingerprint, _ = self._focus_target(view, radio["id"])
                    if not fingerprint:
                        continue
                    eid = active.get(fingerprint)
                    radio["focus_id"] = eid
                    if eid:
                        handle = self._focus_handles.get(eid)
                        host = handle[0]() if handle else None
                        if (host is not None and not self.devices.handoff_pending and
                                host is getattr(self.devices, "ap_detail", None) and
                                handle[1] == data["id"] and host.is_current(*handle[1:])):
                            radio["focus_generation"] = handle[3]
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
            "/api/rf/export.xlsx", "/api/rf/export.html", "/api/rf/export.csv",
        }:
            manual_enabled = self._manual_available() if path.path.startswith("/api/incidents/manual-investigation.") else None
            event, target, render = prepare_export(
                request["source"], "operator", view, query_fields,
                host_source="desktop", manual_available=manual_enabled,
                rf_context=self.rf_context,
            )
            self.record(event, target)
            return 200, render()
        return 404, {"error": "unknown_query"}

    def _planned_maintenance(self, id, choice=None, *, offer_undo=False, undo=None):
        monitor = self.devices.monitor
        with self.devices.lock:
            if self.devices.closed or self.devices.handoff_pending:
                raise ExportDenied("Local collection is handing off")
            profile = self.devices._saved().get(id)
            if profile is None:
                return 404, {"error": "unknown_controller"}
            owner = None
            if offer_undo or undo is not None:
                proof=self.devices.profiles.host_key_fingerprints().get(profile.host)
                if proof and (not profile.fingerprint or profile.fingerprint==proof):
                    owner=sha256(dumps([profile.id,profile.host,proof]).encode("utf-8")).hexdigest()
            if undo is not None:
                restore=getattr(monitor,"undo_planned_maintenance",None)
                remaining=restore(profile,undo,owner,lambda:self.record(UNDO_AUDIT_EVENT,profile.id)) if owner and callable(restore) else None
                if remaining is None:return 409,{"error":"maintenance_undo_unavailable"}
            elif choice is None:
                remaining = monitor.planned_maintenance_remaining(profile)
            else:
                self.record(AUDIT_EVENTS[choice], profile.id)
                if owner:
                    remaining,receipt=monitor.set_planned_maintenance(profile,choice,undo_owner=owner)
                    if receipt:return 200,{"remaining_seconds":remaining,"undo_receipt":receipt}
                else:
                    remaining=monitor.set_planned_maintenance(profile,choice)
        return 200, {"remaining_seconds": remaining}

    def _change(self, route, fields):
        if not isinstance(fields, dict) or not all(isinstance(v, str) for v in fields.values()):
            raise ValueError("Invalid form")
        if route == "/api/controller-planned-maintenance":
            if set(fields)=={"id","undo"}:
                return self._planned_maintenance(fields["id"],undo=fields["undo"])
            if (set(fields) not in ({"id","mode"},{"id","mode","offer_undo"}) or
                    fields["mode"] not in AUDIT_EVENTS or fields.get("offer_undo","1")!="1"):
                raise ValueError("invalid WLC planned maintenance mode")
            return self._planned_maintenance(fields["id"], fields["mode"],offer_undo="offer_undo" in fields)
        if route == "/api/controller-link/configure":
            if set(fields) != {"id","enabled"} or fields["enabled"] not in {"on","off"}:
                raise ValueError("invalid slow link preference")
            return 200, self.devices.dispatch(dict(action="wan_slow_link", id=fields["id"],
                                                   enabled=fields["enabled"] == "on"))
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

    def _known_aps_map(self) -> dict:
        view = self.diagnostics.view()
        snap = view.store.snapshot() if hasattr(view, "store") else {}
        out = {}
        for r in snap.get("radios", ()):
            ap_id = r.get("ap_id")
            if ap_id and ap_id not in out:
                site = ap_id.split(":", 1)[0] if ":" in ap_id else "default"
                mac = ap_id.split(":", 1)[1] if ":" in ap_id else ""
                out[ap_id] = {"wired_mac": mac, "ap_name": r.get("ap_name", ""), "site": site}
        return out

    def offline_radio_file(self, fields, *, authorize, owner_binding, preview=False):
        """Preview exact bounded source projection, then consume its one-use receipt."""
        from .diagnostic_view import _physical_ap
        from .offline_analysis_producer import project_radio_package
        from .offline_analysis_package import PackageError, encode_verified_package, measure_package

        allowed={"tokens","start","end","encrypt","mask_addresses"}
        if not preview:
            allowed.update(("password","receipt"))
        if (type(fields) is not dict or set(fields)!=allowed or
                type(fields["tokens"]) is not list or not 1 <= len(fields["tokens"]) <= 20 or
                type(fields["start"]) is not int or type(fields["end"]) is not int or
                not 0 <= fields["start"] < fields["end"] or fields["end"]-fields["start"] > 7*86400 or
                type(fields["encrypt"]) is not bool or type(fields["mask_addresses"]) is not bool):
            raise PackageError("Invalid analysis file selection")
        if not preview and ((fields["encrypt"] and (type(fields["password"]) is not str or
                    not 1 <= len(fields["password"].encode("utf-8")) <= 1024)) or
                (not fields["encrypt"] and fields["password"] is not None) or
                type(fields["receipt"]) is not str or len(fields["receipt"])!=48):
            raise PackageError("Invalid analysis file selection")
        tokens=tuple(dict.fromkeys(target_id(token) for token in fields["tokens"]))
        if len(tokens)!=len(fields["tokens"]):
            raise PackageError("Duplicate analysis Radio selection")
        view=self.diagnostics.view()

        def proof():
            authorize()
            if self._service_state() not in ("missing","stopped"):
                raise ExportDenied("Collection belongs to another host")
            with self.devices.lock:
                if self.devices.closed or self.devices.handoff_pending or self.diagnostics.view() is not view:
                    raise ExportDenied("Local session changed")
                profiles={p.id:p for p in self.devices.profiles.list()}
                roles=self.devices.profiles.device_roles()
                with view.lock:
                    if not view.meta.get("available") or view.meta.get("paused") or view.pending_writes_blocked:
                        raise ExportDenied("Observation scope unavailable")
                    selected={}
                    for row in view.rows:
                        token=row["id"]
                        if token not in tokens:
                            continue
                        rid, physical = view.index.get(token), view.ap_index.get(token)
                        owner, stamp = row.get("controller"), row.get("observed_at")
                        profile=profiles.get(owner)
                        if (not rid or not physical or type(stamp) is not int or
                                profile is None or roles.get(profile.host,"wlc") != "wlc" or
                                row.get("freshness") != "observed"):
                            raise ExportDenied("Observation scope unavailable")
                        selected[token]=(rid,physical,owner,stamp,profile)
                    if set(tokens)!=set(selected):
                        raise ExportDenied("Observation scope unavailable")
                    return selected

        scope = (tokens,fields["start"],fields["end"],fields["encrypt"],fields["mask_addresses"])
        if preview:
            self._offline_receipt=None
            cutoff,salt=int(view.clock()),token_bytes(32)
        else:
            receipt=self._offline_receipt
            if not receipt or receipt[0]!=owner_binding or receipt[1]!=fields["receipt"]:
                raise OfflinePreviewChanged("Missing offline preview")
            self._offline_receipt=None
            _,_,deadline,saved_scope,cutoff,salt,expected,expected_size=receipt
            if monotonic()>=deadline or saved_scope!=scope:
                raise OfflinePreviewChanged("Offline preview no longer matches")

        # Freeze the intersection with the server clock, not the browser's.
        # The original user range remains bound to the receipt and file.
        effective_end=min(fields["end"],cutoff)
        if effective_end<=fields["start"]:
            raise PackageError("No elapsed portion of the requested period")
        selection=proof()
        owners,bindings={},{}
        for rid,physical,owner,stamp,_profile in selection.values():
            witness=view.store.offline_raw_radio_rows((rid,),stamp,stamp+1,limit=1)
            if (len(witness)!=1 or witness[0].get("controller")!=owner or
                    _physical_ap(witness[0])!=physical or witness[0].get("complete") is not True or
                    type(witness[0].get("epoch")) is not str or not witness[0]["epoch"]):
                raise ExportDenied("Radio identity not verified")
            owners[rid]=owner
            bindings[rid]=(physical,witness[0]["epoch"])
        identity=[(token,*selection[token][:4],selection[token][4].host,bindings[selection[token][0]])
                  for token in tokens]
        def project():
            manifest,sections=project_radio_package(view.store,owners,fields["start"],effective_end,
                                                  cutoff=cutoff,bindings=bindings,salt=salt,
                                                  requested_end=fields["end"])
            evidence=sha256(dumps((id(view),identity,manifest,sections),sort_keys=True,
                ensure_ascii=False,separators=(",",":"),allow_nan=False).encode("utf-8")).digest()
            return manifest,sections,evidence
        manifest,sections,evidence=project()
        if proof()!=selection:
            raise ExportDenied("Observation scope changed during export")
        authorize()
        if preview:
            package_size=measure_package(manifest,sections,encrypt=scope[3],mask_addresses=scope[4])
            if proof()!=selection:
                raise ExportDenied("Observation scope changed during preview")
            receipt_id=token_hex(24)
            self._offline_receipt=(owner_binding,receipt_id,monotonic()+90,scope,cutoff,salt,evidence,package_size)
            radio=sections["radio"]
            return {"receipt":receipt_id,"requested_start":manifest["requested_start"],
                    "requested_end":manifest["requested_end"],"actual_start":manifest["actual_start"],
                    "wlc_count":len({row["wlc_id"] for row in radio}),
                    "ap_count":len({row["ap_id"] for row in radio}),
                    "actual_end":manifest["actual_end"],"cutoff":manifest["cutoff"],
                    "items":{name:{**item,"count":len(sections.get(name,()))} for name,item in manifest["items"].items()},
                    "encrypted":scope[3],"masked":scope[4],"package_bytes":package_size}
        if evidence!=expected or monotonic()>=deadline:
            raise OfflinePreviewChanged("Offline observations changed after preview")
        try:
            data=encode_verified_package(manifest,sections,expected_size=expected_size,
                                         password=fields["password"],encrypt=scope[3],mask_addresses=scope[4])
        except PackageError:
            raise OfflinePreviewChanged("Offline package verification failed") from None
        _,_,rechecked=project()
        if rechecked!=expected or proof()!=selection or monotonic()>=deadline:
            raise OfflinePreviewChanged("Offline scope changed before download")
        return data

    def policy_file_restore(self, body, *, preview, restore_owner, authorize_restore):
        if not restore_owner or authorize_restore is None:
            raise ExportDenied("local restore session required")
        def check_ready():
            authorize_restore()
            if self.devices.closed or self.devices.handoff_pending or self._service_state() not in ("missing", "stopped"):
                raise RestorePreviewError("settings_restore_owner_changed")
        prior = None
        def runtime():
            return (self.devices.collection_policy, self.devices.interval,
                    self.devices.profiles.collection_preference_rows(), self.devices.monitor.collection_runtime_snapshot())
        def sync_collection(cpol):
            nonlocal prior
            prior = runtime()
            self.devices.collection_policy = cpol
            self.devices.interval = cpol.business_interval
            self.devices.profiles.set_poll_interval(cpol.business_interval)
            self.devices.profiles.set_quiet_collection(cpol.differentiated)
            self.devices.monitor.configure_collection_policy(cpol)
        def verify_collection(cpol):
            return runtime() == (cpol, cpol.business_interval, (cpol.business_interval, int(cpol.differentiated)),
                                 (cpol, cpol.business_interval, cpol.differentiated))
        def rollback_collection():
            if prior is None:
                return True  # No live writes before the snapshot succeeds.
            policy, interval, profile, monitor = prior
            self.devices.collection_policy, self.devices.interval = policy, interval
            failed = False
            for restore, value in ((self.devices.profiles.restore_collection_preference_rows, profile),
                                   (self.devices.monitor.restore_collection_runtime, monitor)):
                try:
                    restore(value)
                except (OSError, ValueError, RuntimeError, SqliteError) as error:
                    record_suppressed_exception("desktop_collection_rollback", error)
                    failed = True
            return not failed and runtime() == prior
        with self.devices.lock:
            result = self.v15.policy_restore_request(
                body, preview=preview, scope=("desktop", restore_owner),
                actor="desktop-user", check_ready=check_ready, sync_collection=sync_collection,
                verify_collection=verify_collection, rollback_collection=rollback_collection,
                on_applied=lambda result:self.record("desktop_backup_restored", "device_policy"),
            )
        return result

    def _handle_v15(self, path, request, *, restore_owner=None, authorize_restore=None):
        import json as _json
        from urllib.parse import parse_qs

        route = path.path
        params = {k: v[-1] for k, v in parse_qs(path.query, keep_blank_values=True).items() if v}
        body = None
        if "json" in request and isinstance(request["json"], dict):
            body = request["json"]
        elif "fields" in request and isinstance(request["fields"], dict):
            f = request["fields"]
            body = _json.loads(f["payload"]) if "payload" in f else dict(f)

        if body is None and route in self.v15.RF_ROUTES:
            if route.startswith("/api/v15/comparison/export."):
                self.record("comparison_export", params.get("physical_ap_id") or params.get("area_id") or "comparison")
            return 200, self.v15.read_rf(path, self.diagnostics.view, self.rf_context)
        if route == "/api/v15/rf-policy":
            if body is None:
                return 200, self.v15.rf_policy_snapshot()
            res = self.v15.update_rf_policy(body, actor="desktop-user")
            if res["ok"]:
                self.record("desktop_rf_policy_changed", res["policy"]["policy_version"])
            return 200, res
        if route == "/api/v15/collection-policy":
            if body is None:
                from .collection_policy import read_saved_collection_policy
                with self.devices.lock:
                    policy=self.devices.collection_policy
                    saved=read_saved_collection_policy(self.devices.profiles.root)
                    rows=self.devices.profiles.collection_preference_rows()
                    readback={
                        "file_version": saved.policy_version if saved else None,
                        "file_updated_at": saved.updated_at if saved else None,
                        "preferences_match": rows==(policy.business_interval,int(policy.differentiated)),
                    }
                    return 200, {"ok":True,"policy":policy.to_dict(),"cadence":self.devices.collection_cadence(),
                                 "readback":readback}
            return 200, self.devices.dispatch({"action": "collection_policy", "policy": body})
        if route == "/api/v15/areas" and body is None:
            return 200, {"ok": True, "assignments": self.v15.area_store.list_assignments()}
        if route == "/api/v15/areas/assign" and body is not None:
            saved = self.v15.assign_area(
                physical_ap_id=str(body.get("physical_ap_id") or ""),
                site=str(body.get("site") or "default"),
                building=str(body.get("building") or ""),
                floor=str(body.get("floor") or ""),
                zone=str(body.get("zone") or ""),
                source="manual",
                actor="desktop-user",
                wired_mac=str(body.get("wired_mac") or ""),
                ap_name=str(body.get("ap_name") or ""),
            )
            return 200, {"ok": True, "assignment": saved}
        if route == "/api/v15/areas/remove" and body is not None:
            removed = self.v15.remove_area(str(body.get("physical_ap_id") or ""))
            return 200, {"ok": True, "removed": removed}
        if route == "/api/v15/areas/import-preview" and body is not None:
            return 200, {"ok": True, "preview": self.v15.preview_area_import(body, known_aps=self._known_aps_map())}
        if route == "/api/v15/areas/import-apply" and body is not None:
            return 200, self.v15.apply_area_import(body, known_aps=self._known_aps_map(), actor="desktop-user")
        if route == "/api/v15/areas/export.csv" and body is None:
            return 200, {"ok": True, "filename": "awqm-ap-areas.csv", "csv": self.v15.area_store.export_csv()}
        if route == "/api/v15/collection-schedule" and body is None:
            ctrls = self._controller_status()
            wlc_id = params.get("id")
            if wlc_id:
                ctrls = [c for c in ctrls if c["id"] == wlc_id]
            return 200, {
                "ok": True,
                "controllers": [
                    {
                        "id": c["id"],
                        "hostname": c.get("hostname"),
                        "summary": c.get("collection_schedule_summary"),
                        "bins": c.get("collection_schedule_bins"),
                        "maintenance_status": c.get("maintenance_status"),
                    }
                    for c in ctrls
                ],
            }
        if route == "/api/v15/backup/policy-export" and body is None:
            meta = {}
            try:
                meta = {"groups": self.devices.profiles.display_groups().get("groups", []),
                        "sites": self.devices.profiles.wlc_sites().get("group_names", {})}
            except Exception:
                meta = {}
            return 200, self.v15.export_policy_bundle(wlc_metadata=meta)
        if route in ("/api/v15/backup/policy-preview", "/api/v15/backup/policy-apply"):
            if path.query:
                raise ValueError("restore does not accept query parameters")
            return 200, self.policy_file_restore(
                body, preview=route.endswith("preview"), restore_owner=restore_owner,
                authorize_restore=authorize_restore,
            )
        if route == "/api/v15/self-diagnostics" and body is None:
            return 200, self.v15.self_diag.snapshot()
        if route == "/api/v15/hang/incidents" and body is None:
            if "anchor" in params or "owner_wlc_id" in params:
                return hang_web.read_physical_incidents(path, self.diagnostics.view(), self.v15.hang_investigations)
            return 200, {"ok": True, "incidents": self.v15.hang_investigations.list_incidents(
                physical_ap_id=params.get("physical_ap_id") or None,
                state=params.get("state") or None,
            )}
        if route == "/api/v15/hang/investigations" and body is None:
            return 200, {
                "ok": True,
                "investigations": self.v15.hang_investigations.list_investigations(
                    owner_wlc_id=params.get("owner_wlc_id") or None,
                    state=params.get("state") or None,
                ),
                "queue": self.v15.hang_investigations.queue_stats(),
            }
        if route == "/api/v15/hang/manual-report" and body is not None:
            inc = self.v15.register_manual_hang_report(body, actor="desktop-user")
            self.record("hang_operator_action", inc["incident_id"])
            return 200, {"ok": True, "incident": inc}
        if route == "/api/v15/hang/investigate" and body is not None:
            job = self.v15.approve_hang_investigation(body, actor="desktop-user")
            self.record("hang_operator_action", job["job_id"])
            return 200, {"ok": True, "job": job}
        if route == "/api/v15/hang/cancel" and body is not None:
            job = self.v15.cancel_hang_investigation(body, actor="desktop-user")
            self.record("hang_operator_action", job["job_id"])
            return 200, {"ok": True, "job": job}
        if route == "/api/v15/hang/recovery" and body is not None:
            inc = self.v15.record_hang_recovery(body, actor="desktop-user")
            self.record("hang_operator_action", inc["incident_id"])
            return 200, {"ok": True, "incident": inc}
        if route == "/api/v15/common-cause" and body is None:
            from .incident_workspace import common_causes
            return 200, common_causes(path, self.diagnostics.view(), self._incident_context(), self.rf_context,
                                      self.v15.area_store.build_batch_resolver())
        if route == "/api/v15/control/status" and body is None:
            return 200, self.v15.control_status()
        if route == "/api/v15/control/account" and body is not None:
            if body.get("clear") is True:
                st = self.v15.control_credentials.clear()
                self.record("control_account_updated", "cleared")
                return 200, {"ok": True, "account": st}
            st = self.v15.control_credentials.configure(
                username=str(body.get("username") or ""),
                password=str(body.get("password") or ""),
                remember=bool(body.get("remember", False)),
                enable_password=body.get("enable_password"),
            )
            self.record("control_account_updated", "configured")
            return 200, {"ok": True, "account": st}
        if route == "/api/v15/control/attestation" and body is not None:
            rec = self.v15.control_credentials.record_attestation(
                wlc_id=str(body.get("wlc_id") or ""),
                management_ip=str(body.get("management_ip") or ""),
                host_key_fingerprint=str(body.get("host_key_fingerprint") or ""),
                apboot_wired_mac_supported=bool(body.get("apboot_wired_mac_supported")),
                privileged_exec_verified=bool(body.get("privileged_exec_verified")),
                attested_by="desktop-user",
                firmware=str(body.get("firmware") or ""),
                model=str(body.get("model") or ""),
                note=str(body.get("note") or ""),
            )
            self.record("control_account_updated", f"attest:{rec['wlc_id']}")
            return 200, {"ok": True, "attestation": rec}
        if route == "/api/v15/control/resolve" and body is not None:
            act = self.v15.reboot_controller.resolve_unconfirmed(
                str(body.get("request_id") or ""),
                actor="desktop-user",
                confirmation_note=str(body.get("confirmation_note") or ""),
            )
            self.record("ap_reboot_resolved", act["request_id"])
            return 200, {"ok": True, "action": act}
        return 404, {"error": "unknown_v15_route"}
