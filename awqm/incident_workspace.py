"""Request-local, read-only incident projections. Never start a collector or a control service."""
from collections import Counter
import sqlite3

from .diagnostic_view import _physical_ap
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
    if view.incidents is None:
        raise RuntimeError("RF ledger unavailable")
    for row in _read(view, view.store.root / "core.db", """
        SELECT incident_id AS id, radio_id, ap_name AS name, controller, band AS reason,
               first_at AS started, last_at AS updated, ended_at AS ended, state,
               persistent_at IS NOT NULL AS suspected
          FROM rf_incidents WHERE first_at < ? AND last_at >= ? AND last_at < ?""", (end, start, end)):
        rid = row.pop("radio_id")
        row["physical"] = _physical_ap({"ap_id": rid.rpartition(":")[0], "radio_id": rid})
        yield row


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
                   EXISTS(SELECT 1 FROM hang_operator_actions a WHERE a.incident_id=i.incident_id
                          AND a.note IS NOT NULL AND a.note!=''),
                   EXISTS(SELECT 1 FROM hang_operator_actions a WHERE a.incident_id=i.incident_id
                          AND (a.action_type='CONFIRM_IMPACT' OR
                               (a.action_type='RETEST' AND a.original_ap=1 AND a.retest_result='FAILURE'))),
                   (SELECT action_type FROM hang_operator_actions a WHERE a.incident_id=i.incident_id
                    ORDER BY a.created_utc DESC, a.action_id DESC LIMIT 1)
              FROM hang_incidents i WHERE i.updated_utc >= ? AND i.updated_utc < ?
            """, (start, end)).fetchmany(_MAX_CASES+1)
    if len(rows) > _MAX_CASES:
        raise RuntimeError("source capacity")
    for ident, ap, owner, stage, impact, reason, close, first, auto, report, registered, updated, ended, note, confirmed, action in rows:
        if ap.startswith("service-group:"):
            continue
        yield {"id": ident, "physical": ap, "controller": context.get("owners", {}).get(owner),
               "state": stage, "impact": bool(confirmed or impact == "IMPACT_CONFIRMED"),
               "service_state": impact,
               "reason": reason, "close": close, "started": first or auto or report or registered,
               "updated": updated, "ended": ended, "noted": bool(note), "action": action,
               "suspected": stage in ("SUSPECTED", "SUSTAINED"), "reported": reason == "OPERATOR_REPORT" and stage == "WATCH"}


def _v15(view, context, start, end):
    from .hang_investigation import INVESTIGATION_DB
    yield from _read(view, safe_path(context["root"], INVESTIGATION_DB), """
        SELECT incident_id AS id, physical_ap_id AS physical, NULLIF(ap_name,physical_ap_id) AS name, owner_wlc_id AS controller,
               state, COALESCE(first_auto_utc,first_report_utc,recorded_at) AS started,
               updated_at AS updated, service_recovered_at AS ended, observed_recovered_at AS observed_recovery,
               service_impact_confirmed AS impact, symptom_type AS reason, note!='' AS noted,
               first_auto_utc IS NOT NULL AS suspected, first_auto_utc IS NULL AS reported
          FROM hang_incidents_v15 WHERE updated_at >= ? AND updated_at < ?""", (start, end))


def _availability(view, context, start, end):
    from .ap_stability_api import _ref
    stability = view.store.stability
    with stability.read() as tx:
        if stability.problem:
            raise RuntimeError("availability unavailable")
        rows = tx.rows("incidents", since=start, until=end-1, limit=_MAX_CASES+1)
        if len(rows) > _MAX_CASES:
            raise RuntimeError("source capacity")
        current = {r["uid"]: r for r in tx.rows("watermarks")}
        for row in rows:
            uid = row.get("uid")
            if not uid or row.get("kind") not in ("STATE_DOWN", "UPTIME_RESET"):
                continue  # A common-cause banner is never a second individual incident.
            ap = current.get(uid, {})
            task = tx.get("inspections", row["inspection"], {}) if row.get("inspection") else {}
            admin = context.get("admin")
            owners = tx.rows("events", incident=row["incident"], until=row.get("started_at"), limit=1, reverse=True)
            slot = row.get("controller") or (owners[0].get("controller") if owners else None)
            yield {"id": row["key"], "physical": uid, "ref": _ref(uid),
                   "name": (ap.get("name") if admin else None) or "AP-"+_ref(uid)[:8],
                   "controller": slot,
                   "started": row.get("started_at"), "updated": row["at"], "ended": row.get("recovered_at"),
                   "state": row["state"], "reason": row["kind"], "suspected": True,
                   "action": task.get("state"), "assignee": task.get("assignee") if admin else None,
                   "noted": bool(admin and task.get("note")), "recurrence": bool(row.get("recurrence")),
                   "common": bool(row.get("common")), "working": task.get("state") == "working"}


def _actions(view, context, start, end):
    from .control_ledger import LEDGER_DB
    # Sent receipts only. An intent, cancelled approval or estimate is not a reboot command.
    yield from _read(view, safe_path(context["root"], LEDGER_DB), """
        SELECT request_id AS id, owner_wlc_id AS controller, ap_name AS name, state,
               sent_at AS started, COALESCE(resolved_at,sent_at) AS updated, resolved_at AS ended,
               'MANUAL_SENT' AS reason
          FROM control_actions WHERE sent_at >= ? AND sent_at < ?""", (start, end))


def cases(view, context, *, section, start, end, page, size=25, kind="all", controller="",
          query="", notes=False, focus=False):
    """Resolve identities once, then count, sort and page across the selected sources."""
    _page(query, page, size)
    validate_filters(controller, "")
    if (section not in ("current", "history") or kind not in ("all", "hang", "availability", "rf")
            or not 0 <= start < end <= min(start+366*86400, 2**62)):
        raise ValueError("invalid incident scope")
    with view.lock:
        names = {}
        keys = {}
        for row in view.rows:
            if physical := view.ap_index.get(row["id"]):
                names[physical] = (row["ap_name"], row["controller"])
                keys[row["id"]] = physical
                keys[view.token("obs-ap\0" + physical)] = physical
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
    if context.get("focus") and (notes or focus):
        try:
            focused, noted = context["focus"](names)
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
            raw = row.pop("physical", "")
            physical = keys.get(raw, raw) or ""
            name, slot = names.get(physical, (None, None))
            slot = row.get("controller") or (slot if section == "current" else None)
            if section == "history" and scope and (not row.get("started") or
                    not in_window(view.history_windows, slot, row["started"])):
                continue
            if (controller and slot != controller) or (scope and slot not in scope.slots):
                continue
            if focus and physical not in focused:
                continue
            if notes and not row.get("noted") and physical not in noted:
                continue
            row.update(name=row.get("name") or name or "이전 AP", controller=slot, kind=family,
                       source=source, impact=bool(row.get("impact")), suspected=bool(row.get("suspected")))
            if query.casefold() not in " ".join(str(row.get(k) or "") for k in ("name", "controller", "id")).casefold():
                continue
            # Unknown identifiers are not APs. Never infer identity from a name or owner.
            verified = physical in names or _physical_ap({"ap_id": physical, "radio_id": physical+":0"})
            if not context.get("admin") and source == "availability":
                # No cross-reference from a redacted AP name to a live identity.
                row["target"] = None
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
                original["updated"] = max(original["updated"], row["updated"])
                continue
            matches[signature] = row
            records.append(row)
    records.sort(key=lambda r: (-r["updated"], r["source"], r["id"]))
    incidents = [r for r in records if r["source"] != "reboot"]
    return {"as_of": end-1, "total": len(records), "page": page, "size": size,
            "targets": len({r["target"] for r in incidents if r["target"]}),
            "unidentified": sum(not r["target"] for r in incidents),
            "confirmed": sum(r["impact"] for r in incidents),
            "rf_confirmed": sum(r["impact"] and r["source"] == "rf" for r in incidents),
            "suspected": sum(r["suspected"] and not r["impact"] for r in incidents),
            "reported": sum(bool(r.get("reported")) and not r["impact"] for r in incidents),
            "counts": dict(counts), "failed": failed, "complete": not failed,
            "rows": records[(page-1)*size:page*size]}
