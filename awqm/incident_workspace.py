"""Request-local, read-only incident projections. Never start a collector or a control service."""
from collections import Counter
import sqlite3

from .diagnostic_view import _physical_ap
from .ap_incident_review import WORKFLOW_STAGES,case_workflow,case_priority,normalize_impact_at
from .search_filters import validate_filters
from .service_config import safe_path


def _page(query, page, size):
    if (not isinstance(query, str) or len(query) > 128 or not 1 <= page <= 10000 or
            not 1 <= size <= 100):
        raise ValueError("invalid incident page")


def target_page(view, *, kind, page, size=50, query="", controller="", wanted="", aliases=None,
                registered=()):
    """Search all permitted retained latest records, including no-longer-observed APs."""
    validate_filters(controller, "")
    _page(query, page, size)
    if kind not in ("ap", "wlc", "radio", "client") or len(wanted) > 160:
        raise ValueError("invalid target")
    if kind == "client":
        # Temporary clients are passed from their current view only. Never guess another client.
        rows = view.clients_page(token=wanted, controller=controller, size=1)["rows"] if wanted else []
        return {"total": len(rows), "page": 1, "size": size, "rows": [
            {"id": r["id"], "label": r["ap_name"]+" · "+r["controller"]+" · 현재 임시 단말"}
            for r in rows if r["id"] == wanted]}
    with view.lock:
        now = int(view.clock())
        fresh = (view.meta.get("available") and not view.meta.get("paused") and
                 0 <= now - view.meta.get("published_at", 0) <= 20)
        # DiagnosticView publishes Store.snapshot().latest, not just the current poll.
        # Respect source exclusions (including WIPS), never infer identity from a name.
        records = [r for r in view.rows if not controller or r["controller"] == controller]
        identities = dict(view.ap_index)
        slots = set(getattr(view, "registered_controllers", ()) or ())
        if not getattr(view, "observation_scope", None):
            slots.update(registered)
    windows = getattr(view, "history_windows", None)
    if windows is not None:
        from .observation_scope import in_window
    entries = {}
    if kind == "wlc":
        slots.update(r["controller"] for r in records)
        for slot in slots:
            if not controller or slot == controller:
                entries[slot] = {"id": slot, "label": slot}
    else:
        lookup = aliases() if aliases else None
        for row in sorted(records, key=lambda r: (r["observed_at"], r["id"])):
            physical = identities.get(row["id"])
            if kind == "ap" and not physical:
                continue
            identifier = view.token("obs-ap\0" + physical) if kind == "ap" else row["id"]
            active = bool(fresh and row["freshness"] == "observed")
            if not active and windows is not None and not in_window(windows, row["controller"], row["observed_at"]):
                continue
            location = lookup(physical) if physical and lookup else None
            parts = [row["ap_name"], row["controller"], location]
            if kind == "radio":
                parts.append(row["band"])
            parts += [("물리 AP " if kind == "ap" else "Radio ") + identifier[:10],
                      "현재 관측" if active else "보존 이력"]
            entries[identifier] = {"id": identifier, "label": " · ".join(p for p in parts if p),
                                   "controller": row["controller"], "retained": not active,
                                   "last_at": row["observed_at"]}
    records = sorted((r for r in entries.values() if query.casefold() in r["label"].casefold()),
                     key=lambda r: (r["label"].casefold(), r["id"]))
    # Direct entry from Radio/AP detail resolves exactly, even on page 40.
    if wanted:
        index = next((i for i, row in enumerate(records) if row["id"] == wanted), None)
        if index is not None:
            page = index // size + 1
    return {"total": len(records), "page": page, "size": size,
            "rows": records[(page-1)*size:page*size]}


# The cap is fail-closed: a source which cannot be read completely is never
# counted from a prefix. Each source keeps its own original paged work surface.
_MAX_CASES = 50000


def _read(view, path, sql, bindings):
    if not path.is_file():
        return []
    with view.store._read_db(path) as db:
        cursor = db.execute(sql, bindings)
        fields = [c[0] for c in cursor.description]
        rows = cursor.fetchmany(_MAX_CASES + 1)
    if len(rows) > _MAX_CASES:
        raise RuntimeError("source capacity")
    return [dict(zip(fields, row)) for row in rows]


def _rf(view, context, start, end):
    from .incidents import _OVERLAP, _window_rows
    if view.incidents is None:
        raise RuntimeError("RF ledger unavailable")
    with view.store._read_db(view.store.root / "core.db") as db:
        total, rows = _window_rows(db, _OVERLAP, (start, end), end=end, limit=_MAX_CASES, index=True)
        if total > _MAX_CASES:
            raise RuntimeError("source capacity")
        for item in rows:
            rid = item["radio_id"]
            review = item["review"]
            yield {"id": item["incident_id"], "name": item["ap_name"], "controller": item["controller"],
                   "physical": _physical_ap({"ap_id": rid.rpartition(":")[0], "radio_id": rid}),
                   "reason": item["band"], "started": item["first_at"], "state": item["state"],
                   "updated": item["ended_at"] if item["ended_at"] is not None else item["last_at"],
                   "ended": item["ended_at"], "suspected": item["persistent_at"] is not None,
                   "evidence_rev": item["revision"], "history_unavailable": item.get("history_unavailable", False),
                   "review": review and {k: review[k] for k in ("verdict", "at", "revision")},
                   "review_current": item["review_current"],
                   "action": review["verdict"] if item["review_current"] else None}


def _hang(view, context, start, end):
    from .hang_store import HangStore
    store = HangStore(view.store, readonly=True)
    with store._read() as db:
        if db is None:
            return
        rows = db.execute("""
            SELECT i.incident_id, i.ap_key, i.owner_wlc_ip, i.stage, i.service_impact,
                   i.entry_reason, i.close_reason, i.first_observed_utc, i.first_auto_utc,
                   i.first_report_utc, i.first_registered_utc, i.updated_utc, i.closed_utc,
                   i.recovered_utc, i.service_recovered_utc,
                   EXISTS(SELECT 1 FROM hang_operator_actions a WHERE a.incident_id=i.incident_id
                          AND a.note IS NOT NULL AND a.note!=''),
                   EXISTS(SELECT 1 FROM hang_operator_actions a WHERE a.incident_id=i.incident_id
                          AND (a.action_type='CONFIRM_IMPACT' OR
                               (a.action_type='RETEST' AND a.original_ap=1 AND a.retest_result='FAILURE'))),
                   (SELECT action_type FROM hang_operator_actions a WHERE a.incident_id=i.incident_id
                    ORDER BY a.created_utc DESC, a.action_id DESC LIMIT 1),
                   EXISTS(SELECT 1 FROM hang_operator_actions a WHERE a.incident_id=i.incident_id
                          AND a.action_type='MITIGATION'),
                   (SELECT MIN(COALESCE(a.action_utc,a.created_utc)) FROM hang_operator_actions a
                    WHERE a.incident_id=i.incident_id AND (a.action_type='CONFIRM_IMPACT' OR
                          (a.action_type='RETEST' AND a.original_ap=1 AND a.retest_result='FAILURE')))
              FROM hang_incidents i WHERE i.updated_utc >= ? AND i.updated_utc < ?
            """, (start, end)).fetchmany(_MAX_CASES+1)
    if len(rows) > _MAX_CASES:
        raise RuntimeError("source capacity")
    for (ident, ap, owner, stage, impact, reason, close, first, auto, report, registered,
         updated, ended, observed_recovery, service_recovery, note, confirmed, action, actual_work, impact_at) in rows:
        if ap.startswith("service-group:"):
            continue
        yield {"id": ident, "physical": ap, "controller": context.get("owners", {}).get(owner),
               "unassigned_report": not owner and reason == "OPERATOR_REPORT",
               "state": stage, "impact": bool(confirmed or impact == "IMPACT_CONFIRMED"),
               "service_state": impact, "observed_recovery": observed_recovery, "impact_at":impact_at,
               "service_recovery": service_recovery, "working": action == "MITIGATION" and not ended,
               "actual_work":bool(actual_work),
               "reason": reason, "close": close,
               "started": min((t for t in (first, auto, report, registered) if t is not None), default=updated),
               "updated": updated, "ended": ended, "noted": bool(note), "action": action,
               "suspected": stage in ("SUSPECTED", "SUSTAINED"), "reported": reason == "OPERATOR_REPORT" and stage == "WATCH"}


def _v15(view, context, start, end):
    from .hang_investigation import INVESTIGATION_DB
    # An approval or cancellation changes the job, not the incident header.
    # Bind both AP and owner, and expose only its state, never commands/results.
    for row in _read(view, safe_path(context["root"], INVESTIGATION_DB), """
        WITH latest AS (
            SELECT incident_id, physical_ap_id, owner_wlc_id, state, started_at,
                   COALESCE(finished_at,started_at,approved_at) AS changed,
                   ROW_NUMBER() OVER (PARTITION BY incident_id,physical_ap_id,owner_wlc_id
                                      ORDER BY approved_at DESC,rowid DESC) AS seq
              FROM hang_investigations WHERE COALESCE(finished_at,started_at,approved_at) < ?
        )
        SELECT i.incident_id AS id, i.physical_ap_id AS physical,
               NULLIF(i.ap_name,i.physical_ap_id) AS name, i.owner_wlc_id AS controller,
               i.state, COALESCE(i.first_auto_utc,i.first_report_utc,i.recorded_at) AS started,
               MAX(i.updated_at, COALESCE(j.changed,0)) AS updated, i.service_recovered_at AS ended,
               i.observed_recovered_at AS observed_recovery, i.service_impact_confirmed AS impact,
               i.symptom_type AS reason, i.note!='' AS noted, j.state AS action, j.started_at AS work_started,
               i.first_auto_utc IS NOT NULL AS suspected, i.first_auto_utc IS NULL AS reported
          FROM hang_incidents_v15 i LEFT JOIN latest j ON j.incident_id=i.incident_id
            AND i.physical_ap_id=j.physical_ap_id AND i.owner_wlc_id=j.owner_wlc_id AND j.seq=1
         WHERE MAX(i.updated_at, COALESCE(j.changed,0)) >= ? AND i.updated_at < ?""", (end, start, end)):
        row["working"] = row["action"] in ("QUEUED", "RUNNING") and row["ended"] is None
        row["actual_work"] = row.pop("work_started",None) is not None
        yield row


def _availability(view, context, start, end):
    from .ap_stability_api import _ref
    from .ap_stability_scope import LedgerScope, incident_owner
    stability = view.store.stability
    with stability.read() as tx:
        if stability.problem:
            raise RuntimeError("availability unavailable")
        rows = tx.rows("incidents", since=start, limit=_MAX_CASES+1,
                       accept=lambda r: r.get("started_at", r["at"]) < end)
        if len(rows) > _MAX_CASES:
            raise RuntimeError("source capacity")
        current = {r["uid"]: r for r in tx.rows("watermarks")}
        scope = getattr(view, "observation_scope", None)
        access = LedgerScope(tx, end-1, scope.slots if scope else None,
                             getattr(view, "history_windows", None))
        configured = {(item["site"], item["scope"], slot)
                      for item in tx.settings()["scopes"] for slot in item["controllers"]}
        for row in rows:
            uid = row.get("uid")
            if not uid or row.get("kind") not in ("STATE_DOWN", "UPTIME_RESET"):
                continue  # A common-cause banner is never a second individual incident.
            ap = current.get(uid, {})
            admin = context.get("admin")
            slot = incident_owner(tx, row)
            if scope and slot not in scope.slots:
                continue
            # The header retains the opening controller, but later updates
            # (including recovery) may have come from the next owner.
            opened = row.get("started_at", row["at"])
            moves = tx.rows("events", uid=uid, since=opened, until=row["at"],
                            kind="OWNER_MOVED", limit=1,
                            accept=lambda event: event.get("controller") != slot)
            cutoff = min(end, moves[0]["at"]) if moves else end
            reconstructed = row["at"] >= cutoff
            if reconstructed:
                if not slot:
                    continue
                prior = tx.rows("events", uid=uid, incident=row["key"], controller=slot,
                                since=max(start, opened), until=cutoff-1, reverse=True, limit=1,
                                accept=access.direct)
                stamp = prior[0]["at"] if prior else opened
                if not start <= stamp < cutoff:
                    continue
                row = dict(row, at=stamp, recovered_at=None, common="",
                           state="UNCONFIRMED" if cutoff < end else "open")
            task = access.inspection(dict(row, controller=slot))
            # The current detail endpoint is keyed by UID, not incident. Do
            # not attach another WLC's current name or action controls.
            same_owner = bool(not reconstructed and slot and slot == ap.get("controller") and ap["at"] < end)
            name = row.get("name") or (ap.get("name") if same_owner else None)
            yield {"id": row["key"], "physical": uid, "ref": _ref(uid) if same_owner else None,
                   "verified_scope": same_owner and (row["site"], row["scope"], slot) in configured,
                   "name": (name if admin else None) or "AP-"+_ref(uid)[:8],
                   "controller": slot,
                   "started": row.get("started_at"), "updated": row["at"], "ended": row.get("recovered_at"),
                   "state": row["state"], "reason": row["kind"], "suspected": True,
                   "action": task.get("state"), "assignee": task.get("assignee") if admin else None,
                   "assignee_known": bool(admin and (task or not row.get("inspection"))),
                   "noted": bool(admin and task.get("note")), "recurrence": bool(row.get("recurrence")),
                   "common": bool(row.get("common")), "working": task.get("state") == "working"}


def _actions(view, context, start, end):
    from .control_ledger import LEDGER_DB
    # Sent receipts only. An intent, cancelled approval or estimate is not a reboot command.
    yield from _read(view, safe_path(context["root"], LEDGER_DB), """
        SELECT request_id AS id, owner_wlc_id AS controller, ap_name AS name, ap_mac AS wired,
               CASE WHEN resolved_at >= ? THEN 'SENT' ELSE state END AS state,
               sent_at AS started, CASE WHEN resolved_at < ? THEN resolved_at ELSE sent_at END AS updated,
               CASE WHEN resolved_at < ? THEN resolved_at END AS ended, 'MANUAL_SENT' AS reason
          FROM control_actions WHERE sent_at >= ? AND sent_at < ?""", (end, end, end, start, end))


def cases(view, context, *, section, start, end, page, size=25, kind="all", controller="",
          query="", notes=False, focus=False, confirmed_only=False, _all_rows=False, workflow="", _cohort_keys=None, _cohort_complete=True):
    """Resolve identities once, then count, sort and page across the selected sources."""
    _page(query, page, size)
    validate_filters(controller, "")
    if workflow not in (("", "all", *(WORKFLOW_STAGES-{"closed"})) if section=="current" else ("", "follow_up")):
        raise ValueError("invalid incident workflow")
    if (section not in ("current", "history") or kind not in ("all", "hang", "availability", "rf")
            or not 0 <= start < end <= min(start+366*86400, 2**62)):
        raise ValueError("invalid incident scope")
    with view.lock:
        names, keys, wired_ids, observed_owners = {}, {}, {}, {}
        fresh = (view.meta.get("available") and not view.meta.get("paused") and
                 0 <= int(view.clock()) - view.meta.get("published_at", 0) <= 20)
        for row in view.rows:
            if physical := view.ap_index.get(row["id"]):
                slot = row["controller"]
                names[physical, slot] = row["ap_name"]
                if fresh and row.get("freshness") == "observed":
                    observed_owners.setdefault(physical,set()).add(slot)
                keys[row["id"], slot] = physical
                keys[view.token("obs-ap\0" + physical), slot] = physical
                wired_ids.setdefault((physical.split(":", 1)[1], slot), set()).add(physical)
        scope = getattr(view, "observation_scope", None)
    if scope:
        from .observation_scope import in_window
    context = context or {}
    loaders = [("rf", "rf", _rf), ("hang", "hang", _hang), ("hang_v15", "hang", _v15),
               ("availability", "availability", _availability)]
    if section == "history" and context.get("admin"):
        loaders.append(("reboot", "availability", _actions))
    failed, records, matches, counts = [], [], {}, Counter()
    focused, noted = set(), set()
    if focus and not context.get("focus"):
        failed.append("focus")
    if context.get("focus") and (notes or focus):
        try:
            focused, noted = context["focus"]({pid for pid, _ in names})
        except (sqlite3.Error, OSError, ValueError, RuntimeError):
            failed.append("focus")
    for source, family, load in loaders:
        if kind not in ("all", family):
            continue
        try:
            if source != "rf" and not context.get("owner", False):
                raise RuntimeError("owner unavailable")
            rows = list(load(view, context, start, end))
        except (sqlite3.Error, OSError, ValueError, RuntimeError, KeyError, TypeError):
            failed.append(source)
            continue
        counts[source] = 0
        for item in rows:
            row = dict(item)
            if section == "current" and row.get("ended") is not None:
                continue
            slot = row.get("controller")
            # A VOC created before the first Hang observation may have no
            # owner in its header. A single fresh Radio owner can establish
            # the current AP only, never ownership at the report time.
            if row.pop("unassigned_report", False) and section == "current":
                pid = row.get("physical")
                owners = observed_owners.get(pid, ())
                if len(owners) == 1 and pid not in getattr(view, "outside_owner_conflicts", ()):
                    slot = next(iter(owners))
                    row["owner_basis"] = "current_radio"
            # An old owner IP that is no longer registered is not proof of
            # membership on the latest AP owner, even if the MAC is known.
            if (controller and slot != controller) or (scope and slot not in scope.slots):
                continue
            if section == "history" and scope and (row.get("started") is None or
                    not in_window(view.history_windows, slot, row["started"])):
                continue
            raw = row.pop("physical", "") or ""
            physical = keys.get((raw, slot), raw)
            wired = row.pop("wired", "") or ""
            # Availability uses a configured site label. The live merger
            # uses its own site namespace. Require a configured owner and
            # one exact wired-MAC match before joining the two.
            if row.pop("verified_scope", False):
                wired = raw.partition(":")[2]
            if wired and (physical, slot) not in names:
                matches_for_owner = wired_ids.get((wired.replace("-", ":").lower(), slot), ())
                if len(matches_for_owner) == 1:
                    physical = next(iter(matches_for_owner))
            name = names.get((physical, slot))
            has_focus = physical in focused or (physical, slot) in focused
            has_note = physical in noted or (physical, slot) in noted
            if focus and not has_focus:
                continue
            if notes and not row.get("noted") and not has_note:
                continue
            if has_note:
                row["noted"] = True
            row["impact_at"]=normalize_impact_at(row.get("impact_at"))
            row.update(name=row.get("name") or name or "이전 AP", controller=slot, kind=family,
                       source=source, impact=bool(row.get("impact")), suspected=bool(row.get("suspected")))
            if query.casefold() not in " ".join(str(row.get(k) or "") for k in ("name", "controller", "id")).casefold():
                continue
            # Unknown identifiers are not APs. Never infer identity from a name or owner.
            verified = (physical, slot) in names or _physical_ap({"ap_id": physical, "radio_id": physical+":0"})
            row["can_open"] = (physical, slot) in names and physical not in getattr(view, "outside_owner_conflicts", ())
            if not context.get("admin") and source == "availability":
                # No cross-reference from a redacted AP name to a live identity.
                row["target"] = None
                row["can_open"] = False
            else:
                row["target"] = view.token("obs-ap\0"+physical) if verified else None
            row["sources"] = [{"source": source, "id": row["id"]}]
            counts[source] += 1
            signature = (row["kind"], row["id"], row["target"], slot, row["started"])
            if family == "hang" and all(signature) and signature in matches:
                original = matches[signature]
                original["sources"].append({"source":source, "id":row["id"], "state":row["state"],
                                            "updated":row["updated"], "ended":row.get("ended")})
                original["impact"] |= row["impact"]
                original["impact_at"]=min((t for t in (original.get("impact_at"),row.get("impact_at"))
                                            if type(t) is int),default=None)
                for key in ("suspected", "noted", "working", "actual_work", "assignee_known"):
                    original[key] = bool(original.get(key) or row.get(key))
                for key in ("assignee", "action", "close", "observed_recovery", "ended"):
                    if row.get(key) and (not original.get(key) or row["updated"] > original["updated"]):
                        original[key] = row[key]
                original["updated"] = max(original["updated"], row["updated"])
                continue
            matches[signature] = row
            records.append(row)
    if _cohort_keys is not None:
        # Already re-projected by the server from authorized NOC filters.
        # Filter before workflow summaries, sorting, and pagination.
        records=[row for row in records if (row["source"],row["id"],row["controller"]) in _cohort_keys]
        counts=Counter({source:0 for source in counts})
        for row in records:
            counts.update(src["source"] for src in row["sources"])
    if confirmed_only:
        # Filter after joining corroborating sources, and before pagination.
        records = [r for r in records if r["impact"] and r["source"] != "reboot"]
        counts = Counter({source: 0 for source in counts})
        for row in records:
            counts.update(source["source"] for source in row["sources"])
    workflow_summary = None
    if workflow == "follow_up":
        records = [row for row in records if row.get("ended") is not None and
                   row["source"] != "reboot" and case_workflow(row)["follow_up"]]
        for row in records:
            row["workflow"] = case_workflow(row)
        counts = Counter({source:0 for source in counts})
        for row in records:
            counts.update(source["source"] for source in row["sources"])
        records.sort(key=lambda r: (-r["updated"],r["source"],r["id"]))
    elif workflow:
        for row in records:
            row["workflow"] = case_workflow(row)
        stages = Counter(row["workflow"]["stage"] for row in records)
        impact = [row for row in records if row["impact"]]
        workflow_summary={"total":len(records),"action_needed":stages["action_needed"],
                          "working":stages["working"],"recovery_pending":stages["recovery_pending"],
                          "held":stages["held"],"impact_confirmed":len(impact),
                          "confirmed_aps":len({row["target"] for row in impact if row["target"]}),
                          "unidentified_impact":sum(not row["target"] for row in impact)}
        if workflow != "all":
            records = [row for row in records if row["workflow"]["stage"]==workflow]
            counts = Counter({source:0 for source in counts})
            for row in records:
                counts.update(source["source"] for source in row["sources"])
        records.sort(key=case_priority)
    else:
        records.sort(key=lambda r: (-r["updated"], r["source"], r["id"]))
    incidents = [r for r in records if r["source"] != "reboot"]
    missing_proof = (section == "history" and scope and
                     not any(lo < end and hi > start for _, lo, hi in view.history_windows))
    return {"as_of": end-1, "total": len(records), "page": page, "size": size,
            **({"history_basis": "membership_unconfirmed"} if missing_proof else {}),
            **({"workflow_summary":workflow_summary} if workflow_summary is not None else {}),
            "targets": len({r["target"] for r in incidents if r["target"]}),
            "unidentified": sum(not r["target"] for r in incidents),
            "confirmed": sum(r["impact"] for r in incidents),
            "rf_confirmed": sum(r["impact"] and r["source"] == "rf" for r in incidents),
            "suspected": sum(r["suspected"] and not r["impact"] for r in incidents),
            "reported": sum(bool(r.get("reported")) and not r["impact"] for r in incidents),
            "counts": dict(counts), "failed": failed, "complete": not failed and _cohort_complete,
            "rows": records if _all_rows else records[(page-1)*size:page*size]}


def common_causes(path, view, context, rf_context, resolve_area):
    """Analyze the same complete, permitted source set used by the incident index."""
    from .common_cause_analysis import analyze_common_causes
    from .observation_scope import resolve_scope, scoped_view, SCOPE_KEYS
    from .operations_queries import query_fields

    filters = query_fields(path, (), SCOPE_KEYS | {"controller"})
    scope = resolve_scope(view, filters, rf_context)
    if scope.problem:
        return {"available": False, "observation_scope": scope.public(), "complete": False}
    selected = scoped_view(view, scope)
    end = scope.at + 1
    body = cases(selected, context, section="current", start=max(0, end-365*86400), end=end,
                 page=1, _all_rows=True)
    # Use only opaque IDs in the common-cause response, including followups.
    # An AP must have a verified service Radio in the retained inventory.
    by_owner, by_area, areas = {}, {}, {}
    for row in selected.rows:
        physical = selected.ap_index.get(row["id"])
        if not physical or physical in selected.outside_owner_conflicts:
            continue
        token = selected.token("obs-ap\0" + physical)
        slot = row["controller"]
        if (token, slot) in areas:
            continue
        area = resolve_area(physical, ap_name=row["ap_name"])
        areas[token, slot] = area
        by_owner.setdefault(slot, set()).add(token)
        if area.get("area_id"):
            by_area.setdefault(area["area_id"], set()).add(token)
    events, skipped = [], 0
    for row in body["rows"]:
        target, slot = row["target"], row["controller"]
        area = areas.get((target, slot))
        if not area or row.get("started") is None or row.get("owner_basis") == "current_radio":
            skipped += 1
            continue
        symptom = {"rf":"rf_quality", "availability":"disconnect"}.get(row["kind"], row.get("reason"))
        events.append({
            "physical_ap_id": target, "ap_name": row["name"], "owner_wlc_id": slot,
            "area_id": area.get("area_id") or "", "area_label": area.get("label") or "구역 미확인",
            "symptom": symptom, "observed_at": row["started"], "incident_id": row["id"],
            "source": "manual" if row.get("reported") else "auto",
            "auth_or_join_failure": symptom in ("join_fail", "comm_stall", "WLC_ASSOC_FAILURE"),
            "collection_gap_only": row["source"] == "rf" and row["state"] in ("CONTEXT_LOST", "UNCONFIRMED"),
        })
    result = analyze_common_causes(events,
        wlc_service_ap_totals={k:len(v) for k,v in by_owner.items()},
        area_service_ap_totals={k:len(v) for k,v in by_area.items()})
    return {**result, "observation_scope": scope.public(), "complete": body["complete"],
            "failed": body["failed"], "unverified_targets": skipped}
