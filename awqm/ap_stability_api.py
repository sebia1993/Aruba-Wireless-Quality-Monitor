"""Committed AP availability projection and writes for the two authenticated hosts.

Only opaque handles cross the HTTP boundary. Neither a query nor an export can
start a collection. Every write resolves the handle again under the writer lock.
"""

import csv
import hashlib
import hmac
import io
import json
import re
import secrets
import sqlite3

from .ap_stability_scope import LedgerScope, incident_owner
from .operations_queries import query_fields
from .reporting import cell, timestamp


ROUTE = "/api/ap-availability"
FIELDS = {
    "view",
    "filter",
    "scope",
    "controller",
    "expected_controller",
    "ref",
    "window",
    "page",
    "size",
    "format",
    "snapshot",
}
WINDOWS = {"15m": 900, "30m": 1800, "60m": 3600, "24h": 86400, "7d": 604800, "30d": 2592000}
FILTERS = (
    "UP",
    "DOWN",
    "UNKNOWN",
    "urgent",
    "stale",
    "queue",
    "repeat",
    "common",
    "maintenance",
    "excluded",
    "unclassified",
    "active",
)
PLANNED = {"MAINTENANCE_MODE", "PLANNED_UPGRADE", "ADMIN_INITIATED_REBOOT"}
CLOSED = {"done", "exception"}
_HANDLE_KEY = secrets.token_bytes(32)


def _digest(value):
    raw = json.dumps(value, separators=(",", ":"), sort_keys=True, ensure_ascii=False).encode()
    return hmac.digest(_HANDLE_KEY, raw, "sha256").hex()[:32]


def _ref(uid):
    return hmac.digest(_HANDLE_KEY, uid.encode(), "sha256").hex()[:32]


def _text(value, length=256, *, required=True):
    if (
        not isinstance(value, str)
        or len(value) > length
        or (required and not value.strip())
        or any(not c.isprintable() for c in value)
        or re.search(
            r"(?:password|passwd|token|community|secret|비밀번호|암호|private.key)\s*[:= ]",
            value,
            re.I,
        )
    ):
        raise ValueError("invalid field")
    return value.strip()


def _pick(row, keys):
    return {k: row[k] for k in keys.split() if k in row}


def _int(value, high):
    if not re.fullmatch("[1-9][0-9]{0,5}", str(value)) or int(value) > high:
        raise ValueError("invalid page")
    return int(value)


def _resolve(tx, ref):
    if isinstance(ref, str) and re.fullmatch("[0-9a-f]{32}", ref):
        for item in tx.rows("watermarks"):
            if hmac.compare_digest(_ref(item["uid"]), ref):
                return item
    raise ValueError("unknown target")


def _revision(row, inspection, version):
    return _digest([row, inspection, version])


def _current(row, now, settings):
    # A stopped collector cannot promote an old DOWN, even before the next writer tick.
    deadline = row.get("deadline")
    if row["state"] != "UNKNOWN" and (
        not settings["enabled"]
        or row["at"] < settings.get("analysis_since", 0)
        or now < row["at"]
        or deadline is not None
        and now > deadline
    ):
        return dict(
            row,
            state="UNKNOWN",
            severity="normal",
            reason="STALE",
            last_state=row["state"],
            exclusion="POLL_INCOMPLETE",
        )
    return row


def _groups(row, inspection):
    groups = set()
    if inspection and inspection["state"] not in CLOSED:
        groups.add("queue")
    if row.get("common") or row.get("common_candidate"):
        groups.add("common")
    if row.get("exclusion") in PLANNED:
        return groups | {"maintenance"}
    if row.get("unclassified"):
        return groups | {"unclassified"}
    if row.get("excluded"):
        return groups | {"excluded"}
    groups.add(row["state"])
    if row["state"] == "DOWN":
        groups.add(row["severity"])
    if row.get("incident") and not row.get("recovered_at"):
        groups.add("active")
    if row["severity"] != "stale" and (
        row["risk"] in ("R1", "R2") or row.get("repeat") or row.get("mandatory")
    ):
        groups.add("repeat")
    return groups


def _sort(row, queue=False):
    urgency = {"urgent": 0, "warning": 1, "watch": 2}.get(row["severity"], 3)
    score = row["metrics"].get("24h", {}).get("occurrences", 0)
    return (
        0 if queue else urgency,
        bool(row.get("common")),
        {"R2": 0, "R1": 1}.get(row["risk"], 2),
        -score,
        -row["at"],
        row["uid"],
    )


def _scope(name, admin):
    if not admin and re.search(
        r"(?:[0-9]{1,3}\.){3}[0-9]{1,3}|(?:[a-fA-F0-9]{2}-){5}[a-fA-F0-9]{2}", name
    ):
        return "범위-" + _ref(name)[:8]
    return name


def _project(row, task, version, admin, token=None, rf_pairs=()):
    item = _pick(
        row,
        "at scope state severity risk reason first_down last_down first_up last_valid "
        "continuous_since started_at recovered_at recurrence kind mandatory repeat exclusion "
        "metrics controller watching rapid risk_reasons db_flags active_flags uptime uptime_source moved last_state",
    )
    item["ref"] = _ref(row["uid"])
    item["name"] = (row.get("name") if admin else None) or "AP-" + item["ref"][:8]
    item["scope"] = _scope(row["scope"], admin)
    if token:
        matched = (row["uid"], row.get("controller")) in rf_pairs
        item["ap_token"] = token("obs-ap\0" + row["uid"]) if matched else None
    item["revision"] = _revision(row, task, version)
    item["has_incident"] = bool(row.get("incident"))
    item["common"] = _ref(row["common"]) if row.get("common") else ""
    item["candidate"] = _ref(row["common_candidate"]) if row.get("common_candidate") else ""
    item["task"] = _pick(task, "state at closed_at snooze_until snooze_kind")
    if admin:
        item["task"].update(_pick(task, "actor reason note assignee result"))
    return item


def _job(row):
    item = _pick(row, "state at mode trigger reason next_at evidence_expired")
    item["summary"] = [
        _pick(s, "code category fact next confidence missing") for s in row.get("summary", [])
    ]
    item["results"] = [_pick(r, "command state reason duration_ms") for r in row.get("results", [])]
    if row.get("uid"):
        item["ref"] = _ref(row["uid"])
    return item


def _configured_target(settings, row):
    return any(
        scope["site"] == row.get("site")
        and scope["scope"] == row["scope"]
        and row["controller"] in scope["controllers"]
        for scope in settings["scopes"]
    )


def _timeline_event(event, admin):
    item = _pick(event, "at kind state severity risk exclusion controller weight "
                 "previous_at first_down last_down first_up recovered_at"
                 + (" reason" if admin or event["kind"] == "GAP" else ""))
    if event["kind"] in ("UPTIME_RESET", "RESET_CLUE"):
        before, after = event.get("before"), event.get("after")
        source = event.get("source")
        observed = (source in ("database_status", "active_uptime")
                    and all(type(n) is int and 0 <= n <= 2**32-1 for n in (before, after)))
        evidence = {"verified": bool(observed and event["kind"] == "UPTIME_RESET"
                                     and before > after and type(event.get("weight")) is int
                                     and event["weight"] == 1)}
        if observed:
            evidence.update(before_seconds=before, after_seconds=after, source=source)
        item["restart"] = evidence
    return item


_PORT_LABEL = re.compile(r"(?:[A-Za-z]{1,12}[- ]?)?[0-9]{1,4}(?:[/][0-9]{1,4}){0,4}", re.ASCII)


def _common_topology(access, group):
    """Project event-time link evidence, without treating correlation as a cause."""
    maps = {}
    members = group.get("members", ())
    anchor = group.get("anchor")
    for uid in members[:200]:
        source = group["sources"][uid]
        record = access.tx.get("events", source.get("key"), {})
        case = access.tx.get("incidents", source.get("incident"), {})
        at, mapped = record.get("at"), record.get("lldp_at")
        owner, chassis, port = (record.get(k) for k in ("controller", "chassis", "port"))
        if (record.get("kind") != "STATE_DOWN" or record.get("uid") != uid
                or record.get("incident") != source.get("incident")
                or record.get("segment") != source.get("segment")
                or record.get("site") != group.get("site") or record.get("scope") != group.get("scope")
                or type(at) is not int or type(mapped) is not int or not 0 <= at - mapped <= 900
                or type(anchor) is not int or abs(at-anchor) > 180
                or case.get("uid") != uid or not owner or incident_owner(access.tx, case) != owner
                or not access.allows(owner, mapped) or not access.allows(owner, at)
                or (access.windows is not None and not any(slot == owner and low <= mapped <= at < high
                                                           for slot, low, high in access.windows))
                or type(chassis) is not str or not 1 <= len(chassis) <= 160
                or type(port) is not str or not _PORT_LABEL.fullmatch(port)):
            continue
        maps.setdefault(chassis, []).append({"ref": _ref(uid), "controller": owner, "port": port})
    switches = []
    for chassis, rows in maps.items():
        # One direct LLDP port cannot prove two physical APs at once. An
        # ambiguous port is omitted, not assigned to the first report.
        counts = {}
        for member in rows:
            key = member["port"].casefold()
            counts[key] = counts.get(key, 0) + 1
        verified = [member for member in rows if counts[member["port"].casefold()] == 1]
        if verified:
            switches.append({"ref": _ref("availability-switch:" + chassis), "ap_count": len(verified),
                             "members": verified, "shared": len(verified) > 1})
    known = sum(item["ap_count"] for item in switches)
    return {"switches": switches, "mapped_aps": known, "total_aps": len(members),
            "partial": known < len(members), "cause_confirmed": False}



def _detail(tx, params, version, now, admin, token, rf_pairs, access):
    from .ap_stability_cli import causes

    row = _current(_resolve(tx, params.get("ref")), now, tx.settings())
    if (not row.get("controller") or row["at"] > now
            or access.slots is not None and row["controller"] not in access.slots
            or params.get("expected_controller", row["controller"]) != row["controller"]
            or params.get("scope") and row["scope"] != params["scope"]):
        raise ValueError("availability outside scope")
    row, task, group = access.current(row)
    since = now - WINDOWS[params.get("window", "7d")] + 1

    def recent(table, n):
        return access.recent(table, row, since, n)

    events = recent("events", 201)
    evidence = recent("evidence", 10)
    jobs = recent("jobs", 10)
    matching = [e for e in evidence if e.get("incident") == row.get("incident")]
    latest = next(
        (j for j in jobs if j.get("incident") == row.get("incident") and j.get("summary")), None
    )
    hints = causes(row, matching[0] if matching else None)
    if latest and (latest.get("evidence_expired") or not matching):
        hints = _job(latest)["summary"]
    timeline = [_timeline_event(event, admin) for event in events[:200]]
    connection_evidence = {
        "observed_down": sum(e["kind"] == "STATE_DOWN" and type(e.get("weight")) is int
                             and e["weight"] == 1 for e in timeline),
        "restart_evidence": sum(e.get("restart", {}).get("verified") is True for e in timeline),
        "restart_clue": sum(e.get("restart", {}).get("verified") is False for e in timeline),
        "partial": len(events) > 200,
    }
    result = {
        "item": _project(row, task, version, admin, token, rf_pairs),
        "configured": _configured_target(tx.settings(), row),
        "timeline": timeline,
        "connection_evidence": connection_evidence,
        "repeat_history": access.repeat_history(row),
        "truncated": len(events) > 200,
        "jobs": [_job(job) for job in jobs],
        "evidence": [
            _pick(
                e,
                "at kind command state reboots bootstraps crash hard soft power temperature "
                "speed_mbps port_status lldp_present port_change link_errors requested supplied signature",
            )
            for e in evidence
        ],
        "causes": hints,
        "maintenance": [
            _pick(m, "kind start end" + (" actor reason" if admin else ""))
            for m in recent("maintenance", 10)
        ],
        "tasks": [
            _pick(
                task,
                "at state closed_at snooze_until" + (" assignee note result actor" if admin else ""),
            )
            for task in recent("inspections", 20)
        ],
    }
    if group:
        result["group"] = {
            "state": group.get("state"),
            "causes": group.get("causes", []) if admin else [],
            "members": [_ref(i) for i in group.get("members", [])[:200]],
            "topology": _common_topology(access, group),
        }
    return result


def _export(rows, window, at, fmt):
    from .ap_stability_cli import causes

    report = [
        [
            "기준 시각(KST)",
            "기간",
            "범위",
            "AP",
            "상태",
            "위험",
            "전이(회)",
            "주기(회)",
            "유효 발생(건)",
            "마지막 확인(KST)",
            "누락·보류",
            "원인 후보",
            "확인자",
            "다음 조치",
        ]
    ]
    for row in rows:
        metric = row["metrics"].get(window, {})
        hints = causes(row)
        report.append(
            [
                timestamp(at),
                window,
                row.get("scope"),
                row["name"],
                row["state"],
                row["risk"],
                metric.get("transitions"),
                metric.get("cycles"),
                metric.get("occurrences"),
                timestamp(row["last_valid"]) if row.get("last_valid") else "미확인",
                row.get("reason"),
                ", ".join(h["category"] for h in hints),
                row["task"].get("actor"),
                ", ".join(h["next"] for h in hints),
            ]
        )
    if fmt == "csv":
        f = io.StringIO(newline="")
        csv.writer(f).writerows([[cell(value) for value in row] for row in report])
        return "\ufeff" + f.getvalue()
    if fmt != "markdown":
        raise ValueError("unsupported format")

    def escape(value):
        return re.sub(
            r"[^가-힣a-zA-Z0-9 ]",
            lambda m: f"&#{ord(m[0])};",
            str(value if value is not None else ""),
        )

    lines = ["| " + " | ".join(map(escape, row)) + " |" for row in report]
    lines.insert(1, "|" + "---|" * len(report[0]))
    return "\n".join(lines) + "\n"



def _connection_overview(tx, settings, rows, access, *, admin, now, problem=None, raw_starts=None, all_attention=False, review_inventory=False):
    scopes = {item["scope"]: item for item in settings["scopes"]
              if access.slots is None or access.slots.intersection(item["controllers"])}
    base = dict(coverage="unconfigured", counts=None, attention_total=0,
                rows=[], last_valid=None, scope_count=len(scopes))
    if problem or not settings["enabled"] or not scopes:
        return {**base, "coverage": "unavailable" if problem else
                "disabled" if not settings["enabled"] else "unconfigured"}
    allowed = [(row, task) for row, task, _ in rows
               if row.get("scope") in scopes and access.allows(row["controller"], row["at"])
               and not row.get("excluded") and row.get("exclusion") not in PLANNED]
    if not allowed:
        state = "unavailable" if any(tx.get("peers", name, {}).get("state") not in (None, "success")
                                     for name in scopes) else "pending"
        return {**base, "coverage": state}
    seen = set()
    counts = dict.fromkeys(("disconnected", "checking", "unavailable", "connected"), 0)
    rank = {key: i for i, key in enumerate(counts)}
    attention = []
    last_valid = None
    for row, task in allowed:
        if row["uid"] in seen:
            continue
        seen.add(row["uid"])
        edge = row.get("active_edge") or {}
        state = {"DOWN": "disconnected", "UNKNOWN": "unavailable", "UP": "connected"}[row["state"]]
        if row.get("unclassified"):
            state = "unavailable"
        elif state == "connected" and edge and not edge.get("closed"):
            state = "unavailable" if edge.get("expired") or now > edge.get("expires", -1) else "checking"
        counts[state] += 1
        valid_at = row.get("last_valid")
        if type(valid_at) is int and access.allows(row["controller"], valid_at):
            last_valid = max(last_valid or valid_at, valid_at)
        else:
            valid_at = None
        repeat = "repeat" in _groups(row, task)
        if state == "connected" and not repeat and not review_inventory:
            continue
        ref = _ref(row["uid"])
        down_since = row.get("first_down")
        started = row.get("started_at")
        if (state != "disconnected" or type(down_since) is not int or type(started) is not int
                or not 0 < started <= down_since or not access.allows(row["controller"], down_since)
                or down_since != (raw_starts or {}).get(row["uid"])):
            down_since = None
        # A private inventory proof is available only from the same
        # configured service-AP watermark. No raw identity leaves the API
        # adapter unless an explicit internal caller requests it.
        uid=row["uid"]
        configured=scopes.get(row.get("scope"),{})
        identity=(review_inventory and row.get("service")=="service"
            and row.get("site")==configured.get("site")
            and row["controller"] in configured.get("controllers",())
            and re.fullmatch(r"[A-Za-z0-9_.-]{1,64}:(?:[0-9a-f]{2}:){5}[0-9a-f]{2}",uid)
            and uid.partition(":")[2]!="00:00:00:00:00:00"
            and not int(uid.partition(":")[2][:2],16)&1
            and row.get("reason") not in ("IDENTITY_UNRESOLVED","OWNER_CONFLICT","OWNER_UNCONFIRMED","SCOPE_CONFLICT","ACTIVE_CONFLICT"))
        attention.append(dict(ref=ref, name=(row.get("name") if admin else None) or "AP-" + ref[:8],
                              state=state, controller=row["controller"], scope=_scope(row["scope"], admin),
                              last_valid=valid_at, down_since=down_since,
                              occurrences=row.get("metrics", {}).get("24h", {}).get("occurrences") if repeat else None,
                              reason="ACTIVE_CONFIRMATION_EXPIRED" if edge.get("expired") else row.get("reason"),
                              **({"_review_uid":uid} if identity else {})))
    missing_scopes = set(scopes) - {row["scope"] for row, _ in allowed}
    bad_peers = any(tx.get("peers", name, {}).get("state") != "success" for name in scopes)
    attention.sort(key=lambda r: (rank[r["state"]], r["scope"], r["name"], r["ref"]))
    return dict(base, coverage="partial" if missing_scopes or bad_peers or counts["unavailable"] else "observed",
                counts=counts, attention_total=(sum(r["state"]!="connected" or r["occurrences"] is not None for r in attention) if review_inventory else len(attention)), rows=attention if all_attention or review_inventory else attention[:25], last_valid=last_valid)

def _listing(tx, params, settings, admin, token, now, access, *, all_attention=False, review_inventory=False):
    selected = params.get("filter", "all")
    if selected not in (*FILTERS, "all"):
        raise ValueError("invalid filter")
    version = settings["version"]
    rows = tx.rows("watermarks", scope=params.get("scope") or None,
                   controller=params.get("controller") or None, until=now)
    raw_starts = ({r["uid"]: r.get("first_down") for r in rows} if params.get("view") == "overview" else None)
    rows = [access.current(_current(r, now, settings)) for r in rows if r.get("controller")
            and (access.slots is None or r["controller"] in access.slots)]
    counts = dict.fromkeys(FILTERS, 0)
    counts["all"] = len(rows)
    selected_rows, top, revisions = [], {}, []
    at = settings.get("updated_at", 0)
    for row, task, _ in sorted(rows, key=lambda r: _sort(r[0], True)):
        groups = _groups(row, task)
        for group in groups & counts.keys():
            counts[group] += 1
        if selected == "all" or selected in groups:
            selected_rows.append((row, task))
        if not groups.intersection({"stale", "maintenance", "excluded", "unclassified"}):
            cluster = top.setdefault(_scope(row["scope"], admin), [])
            if len(cluster) < 5:
                cluster.append(_pick(_project(row, task, version, admin), "name ref risk state"))
        revisions.append((row, task))
        at = max(at, row["at"], task.get("at", 0))
    snapshot = _digest([version, revisions])
    if params.get("snapshot") and params["snapshot"] != snapshot:
        raise RuntimeError("snapshot changed")
    result = dict(counts=counts, top=top, snapshot=snapshot, at=at, total=len(selected_rows))
    if params.get("view") == "overview":
        result["connection"] = _connection_overview(tx, settings, rows, access, admin=admin, now=now, raw_starts=raw_starts, all_attention=all_attention, review_inventory=review_inventory)
        alerts = tx.rows(
            "notifications",
            until=now,
            controller=params.get("controller") or None,
            scope=params.get("scope") or None,
            reverse=True,
            limit=1,
            accept=access.direct,
        )
        if alerts:
            result["alert"] = _pick(alerts[0], "at state" + (" text" if admin else ""))
        return result
    page = _int(params.get("page", 1), 100000)
    size = _int(params.get("size", 25), 200)
    selected_rows.sort(key=lambda pair: _sort(pair[0], selected in ("repeat", "queue")))
    projected = [
        _project(r, t, version, admin, token) for r, t in selected_rows[(page - 1) * size : page * size]
    ]
    if "format" in params:
        if not params.get("snapshot"):
            raise ValueError("snapshot required")
        return {"content": _export(projected, params.get("window", "24h"), at, params["format"])}
    return {**result, "rows": projected, "page": page, "size": size}


def _quick_controls(settings, *, problem, admin, controllers, writable, tray_consent):
    registered = set(controllers or ())
    scopes = settings["scopes"]
    # Uptime interpretation is a separate policy; it is not approval to
    # read a registered WLC, nor a prerequisite to observing basic Up/Down.
    approved = bool(scopes) and all(scope["controllers"] and set(scope["controllers"]) <= registered
                                    for scope in scopes)
    authority = ("administrator_required" if not admin else "storage_unavailable" if problem else
                 "writer_required" if not writable else None)
    watch_reason = authority or (None if approved else "scope_required")
    popup = None
    if tray_consent is not None:
        reason = watch_reason or ("monitor_disabled" if not settings["enabled"] else
                                  "silent_observation" if settings["shadow"] else
                                  "windows_disabled" if not tray_consent else None)
        popup = {"on": settings["tray"], "blocked": authority if settings["tray"] else reason,
                 "reason": reason}
    return {"watch": {"on": settings["enabled"], "blocked": authority if settings["enabled"] else watch_reason,
                      "reason": watch_reason}, "popup": popup}


def query(stability, params, *, admin, now, token=None, rf_pairs=(), allowed_slots=None,
          history_windows=None, quick_context=None, all_attention=False, review_inventory=False):
    if set(params) - FIELDS or params.get("window", "7d") not in WINDOWS:
        raise ValueError("invalid availability request")
    view = params.get("view", "list")
    if "expected_controller" in params and view != "detail":
        raise ValueError("unexpected owner check")
    if owner := params.get("controller"):
        allowed_slots = {owner} if allowed_slots is None else {owner}.intersection(allowed_slots)
    with stability.read() as tx:
        settings = tx.settings()
        access = LedgerScope(tx, now, allowed_slots, history_windows)
        base = {
            "enabled": settings["enabled"],
            "admin": admin,
            "version": settings["version"],
            "deep": settings["deep"],
            "auto": settings["auto"],
            "problem": stability.problem,
        }
        if view == "settings":
            base["settings"] = _pick(
                settings,
                "enabled deep auto shadow history_days evidence_days "
                "retention tray updated_at version" + (" scopes" if admin else ""),
            )
            if admin:
                base["changes"] = []
                for event in tx.rows("audit", kind="settings", until=now, limit=10, reverse=True):
                    before, after = event.get("before", {}), event.get("after", {})
                    values = [
                        {"field": k, "before": before[k], "after": after[k]}
                        for k in base["settings"]
                        if k not in ("updated_at", "version")
                        and k in before
                        and k in after
                        and before[k] != after[k]
                    ]
                    base["changes"].append(dict(_pick(event, "at actor kind reason"), values=values))
        elif view == "diagnostics":
            owner = params.get("controller") or None
            scope = params.get("scope") or None
            return {
                **base,
                "coverage": [
                    dict(
                        _pick(c, "controller command at interval role state reason next_due"),
                        scope=_scope(c.get("scope") or "", admin),
                    )
                    for c in tx.rows("coverage", controller=owner, scope=scope, limit=80,
                                     until=now, reverse=True, accept=access.direct)
                ],
                "jobs": [
                    _job(j)
                    for j in tx.rows("jobs", controller=owner, scope=scope, limit=40,
                                     until=now, reverse=True, accept=access.direct)
                ],
            }
        elif view == "detail":
            detail = _detail(tx, params, settings["version"], now, admin, token, rf_pairs, access)
            return {**base, **detail}
        elif view in ("list", "overview"):
            if view == "overview" and quick_context is not None:
                base["quick"] = _quick_controls(settings, problem=stability.problem, admin=admin, **quick_context)
            if view == "overview" and (not settings["enabled"] or stability.problem):
                return {**base, "connection": _connection_overview(
                    tx, settings, (), access, admin=admin, now=now, problem=stability.problem)}
            return {**base, **_listing(tx, params, settings, admin, token, now, access, all_attention=all_attention, review_inventory=review_inventory)}
        else:
            raise ValueError("invalid view")
    if admin:
        base["preview"] = stability.preview(now)
    return base


def link_current_connection_rows(view, rows):
    """Attach an existing opaque AP token only when one fresh owner matches.

    Connection rows are already projected under the caller's ledger scope.
    Do not link by display name or expose the ledger/RF internal identity.
    """
    if not rows:
        return rows
    refs = {row["ref"] for row in rows}
    with view.lock:
        now = int(view.clock())
        stamp = view.meta.get("published_at")
        if (view.meta.get("available") is not True or view.meta.get("paused")
                or type(stamp) not in (int, float) or not 0 <= now - stamp <= 20):
            return rows
        refs_by_physical = {}
        bindings = {}
        for observed in view.rows:
            physical = view.ap_index.get(observed.get("id"))
            if not physical or observed.get("freshness") != "observed":
                continue
            if physical not in refs_by_physical:
                refs_by_physical[physical] = _ref(physical)
            ref = refs_by_physical[physical]
            if ref not in refs:
                continue
            binding = bindings.setdefault(ref, {"identities": set(), "owners": set(), "fresh": set()})
            binding["identities"].add(physical)
            owner = observed.get("controller")
            binding["owners"].add(owner)
            at = observed.get("observed_at")
            if type(at) in (int, float) and 0 <= now - at < 180:
                binding["fresh"].add(owner)
        output = []
        for row in rows:
            binding = bindings.get(row["ref"])
            owner = row.get("controller")
            if (binding is not None and owner and binding["owners"] == binding["fresh"] == {owner}
                    and len(binding["identities"]) == 1):
                physical = next(iter(binding["identities"]))
                token = view.token("obs-ap\0" + physical)
                match = view.token("noc-ap-owner\0" + physical + "\0" + owner)
                output.append(dict(row, ap_token=token, noc_match=match))
            else:
                output.append(row)
        return output


def overview(view, filters, *, admin, controllers=(), writable=False, tray_consent=None):
    """A feature storage fault never makes the RF dashboard unavailable."""
    try:
        regular = getattr(view, "regular_connections", None)
        if regular is not None:
            info = regular.overview(view, now=int(view.clock()), controller=filters.get("controller", ""),
                slots=getattr(getattr(view, "observation_scope", None), "slots", controllers),
                windows=getattr(view, "history_windows", None), admin=admin)
            return {"ap_availability": info}
        info = query(
            view.store.stability,
            {"view": "overview", "controller": filters.get("controller", "")},
            admin=admin,
            now=int(view.clock()),
            allowed_slots=getattr(getattr(view, "observation_scope", None), "slots", None),
            history_windows=getattr(view, "history_windows", None),
            quick_context=dict(controllers=controllers, writable=writable, tray_consent=tray_consent),
        )
        if info["enabled"] or info["problem"] or "connection" in info:
            connection = info.get("connection")
            if connection and connection.get("rows"):
                connection["rows"] = link_current_connection_rows(view, connection["rows"])
            return {"ap_availability": info}
    except (OSError, sqlite3.Error, ValueError, RuntimeError, AttributeError):
        return {"ap_availability": {"problem": "storage_unavailable"}}
    return {}


def _change(tx, row, data, action, actor, reason, now, key, admin, controllers):
    uid = row["uid"]
    # The scoped revision authorizes the displayed task. Writer safety gates
    # must still inspect the unredacted watermark, including excluded groups.
    visible, task, _ = LedgerScope(tx, now, controllers).current(row)
    settings = tx.settings()
    if data.get("revision") != _revision(visible, task, settings["version"]):
        raise RuntimeError("target changed")
    if action == "confirm":
        from .ap_stability_detector import confirm_common

        candidate = visible.get("common_candidate")
        if not candidate or data.get("candidate") != _ref(candidate):
            raise RuntimeError("candidate changed")
        confirm_common(tx, candidate, now, actor, reason)
    elif action == "diagnose":
        from .ap_stability_actions import request

        if not settings["enabled"] or not settings["deep"]:
            raise PermissionError("diagnostics disabled")
        if (
            not visible.get("incident")
            or row["state"] != "UP"
            or row.get("common")
            or row.get("common_candidate")
            or row.get("exclusion")
        ):
            raise RuntimeError("unavailable target")
        job = request(tx, uid, now, actor, key)
        if job.get("controller") != row["controller"]:
            raise RuntimeError("owner changed")
        return _job(job)
    elif action == "maintenance":
        kind = data.get("kind")
        start, end = data.get("start"), data.get("end")
        if (
            kind not in PLANNED
            or type(start) is not int
            or type(end) is not int
            or not now <= start < end <= 253402300799
        ):
            raise ValueError("invalid maintenance")
        tx.add(
            "maintenance",
            key,
            dict(
                uid=uid,
                controller=row["controller"],
                scope=row["scope"],
                at=now,
                kind=kind,
                start=start,
                end=end,
                reason=reason,
                actor=actor,
                approved_by=actor,
            ),
        )
    elif action in ("inspection", "snooze"):
        if not task or task["state"] in CLOSED:
            raise RuntimeError("inspection unavailable")
        update = dict(task, at=now, reason=reason, actor=actor)
        if action == "snooze":
            hours = data.get("hours")
            kind = data.get("snooze_kind", "all")
            if (
                type(hours) is not int
                or hours not in (2, 8, 24, 168)
                or kind not in ("STATE_DOWN", "UPTIME_RESET", "all")
            ):
                raise ValueError("invalid snooze")
            update.update(snooze_until=now + hours * 3600, snooze_kind=kind)
        else:
            state = data.get("state")
            if state not in ("ack", "working", "done", "exception"):
                raise ValueError("invalid inspection")
            if state == "exception" and not admin:
                raise PermissionError("admin required")
            update.update(state=state, note=reason)
            if "assignee" in data:
                update["assignee"] = _text(data["assignee"], 64, required=False)
            if state in CLOSED:
                update.update(closed_at=now, result=reason)
        tx.put("inspections", row["inspection"], update)
        tx.add(
            "events",
            key,
            {
                "at": now,
                "uid": uid,
                "controller": row["controller"],
                "scope": row["scope"],
                "incident": row.get("incident"),
                "kind": action.upper(),
                **_pick(update, "state actor assignee reason snooze_until"),
            },
        )
    else:
        raise ValueError("invalid action")
    return {"ok": True}


def mutate(stability, data, *, admin, actor, now, controllers=None):
    if not isinstance(data, dict) or not isinstance(actor, str) or not actor.strip():
        raise ValueError("invalid payload")
    action = data.get("action")
    if action not in ("inspection", "snooze") and not admin:
        raise PermissionError("admin required")
    if action in ("settings", "preview"):
        changes = data.get("changes")
        if not isinstance(changes, dict):
            raise ValueError("invalid settings")
        if "scopes" in changes:
            if not isinstance(changes["scopes"], list):
                raise ValueError("invalid scopes")
            for scope in changes["scopes"]:
                if (
                    not isinstance(scope, dict)
                    or not isinstance(scope.get("controllers"), list)
                    or not all(isinstance(item, str) for item in scope["controllers"])
                    or controllers is not None
                    and not set(scope["controllers"]) <= set(controllers)
                ):
                    raise ValueError("unregistered controller")
        if action == "preview":
            return stability.preview(now, changes)
    reason = _text(data.get("reason"))
    ident = data.get("request_id")
    if not isinstance(ident, str) or not re.fullmatch("[a-zA-Z0-9_-]{16,64}", ident):
        raise ValueError("invalid request id")
    if action == "settings":
        version = data.get("version")
        if type(version) is not int:
            raise ValueError("invalid version")
        return stability.configure(
            changes,
            version=version,
            now=now,
            actor=actor,
            reason=reason,
            preview_token=data.get("preview_token", ""),
            request_id=ident,
        )
    key = "http-" + hashlib.sha256((actor + "\0" + ident).encode()).hexdigest()[:32]
    digest = hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()
    from .data_reset_history import ap_stability_action_was_reset

    with stability.write() as tx:
        if ap_stability_action_was_reset(tx.db, key):
            raise RuntimeError("request expired after history reset")
        receipt = tx.get("receipts", key)
        if receipt:
            if receipt.get("digest") != digest:
                raise RuntimeError("request changed")
            return receipt["result"]
        row = _current(_resolve(tx, data.get("ref")), now, tx.settings())
        if (not row.get("controller") or row["at"] > now
                or controllers is not None and row["controller"] not in controllers):
            raise RuntimeError("owner changed")
        if action in ("diagnose", "maintenance", "confirm") and not _configured_target(tx.settings(), row):
            raise RuntimeError("owner changed")
        result = _change(tx, row, data, action, actor, reason, now, key, admin, controllers)
        tx.add("audit", key, dict(at=now, uid=row["uid"], kind=action, actor=actor, reason=reason))
        tx.add("receipts", key, dict(at=now, uid=row["uid"], digest=digest, result=result))
        return result


def _watch_readiness(stability, now, registry, read_workers, writable):
    """Return aggregates only; neither saved membership nor pending frames prove observation."""
    from dataclasses import replace

    from .ap_stability_runtime import ACTIVE, DB, _observe
    from .ap_stability_store import digest

    summary = dict(state="unverified", registered=len(registry), approved=None,
                   verified=None, observed=None, shadow=None)
    try:
        with stability.read() as tx:
            policy = tx.settings()
        enabled, shadow, scopes = (policy.get(key) for key in ("enabled", "shadow", "scopes"))
        if (type(enabled) is not bool or type(shadow) is not bool or not isinstance(scopes, list)
                or len(scopes) > 64
                or not all(isinstance(scope, dict) and isinstance(scope.get("scope"), str)
                           and isinstance(scope.get("controllers"), list) and len(scope["controllers"]) <= 64
                           and all(isinstance(slot, str) for slot in scope["controllers"]) for scope in scopes)):
            return summary
        approved = registry.keys() & {slot for scope in scopes for slot in scope["controllers"]}
        summary.update(approved=len(approved), shadow=shadow)
        if not enabled:
            return {**summary, "state": "disabled"}
        if not approved:
            return {**summary, "state": "approval_required"}
        if stability.problem or not writable or not callable(read_workers) or len(approved) > 64:
            return summary
        workers = read_workers()
        if workers is None:
            return summary
        frames = {}
        since = policy.get("analysis_since", 0)
        if type(since) is not int:
            return summary
        for slot in approved:
            worker = workers.get(slot)
            if worker is None:
                continue
            frames[slot] = {cmd: replace(item, rows=()) for cmd, item in _observe(worker, {}, now).items()
                            if cmd in (DB, ACTIVE) and item.controller == slot
                            and item.role == "WLC_VERIFIED" and item.host == registry[slot]
                            and bool(item.epoch) and item.at > since and item.valid(now)}
        verified = sum(bool(frame) for frame in frames.values())
        observed = set()
        with stability.read() as tx:
            if stability.problem or tx.settings() != policy:
                return {**summary, "approved": None}
            for scope in scopes:
                name = scope["scope"]
                slots = scope["controllers"]
                matches = [frames.get(slot, {}) for slot in slots]
                if not matches or not all(DB in f and ACTIVE in f and
                        (f[DB].generation, f[DB].epoch) == (f[ACTIVE].generation, f[ACTIVE].epoch) for f in matches):
                    continue
                peer = tx.get("peers", name, {})
                if peer.get("state") != "success" or peer.get("snapshot") != digest([f[DB].key for f in matches]):
                    continue
                def covered(item):
                    row = tx.get("coverage", item.key, {})
                    return (row.get("scope"), row.get("controller"), row.get("command"), row.get("generation"),
                            row.get("at"), row.get("state"), row.get("role"), row.get("completeness")) == (
                            name, item.controller, item.command, item.generation, item.at, "success", "WLC_VERIFIED", True)
                if all(covered(frame[cmd]) for frame in matches for cmd in (DB, ACTIVE)):
                    observed.update(slots)
        return {**summary, "state": "observed" if observed == approved else "partial" if observed else "pending",
                "verified": verified, "observed": len(observed)}
    except (OSError, sqlite3.Error, ValueError, TypeError, AttributeError, RuntimeError):
        return summary


def _popup_readiness(stability, tray_consent, writable, controllers):
    if tray_consent is None:
        return "service_unsupported"
    if tray_consent is not True:
        return "windows_disabled"
    if stability.problem:
        return "unverified"
    try:
        with stability.read() as tx:
            settings = tx.settings()
    except (OSError, sqlite3.Error, ValueError):
        return "unverified"
    if not all(type(settings.get(key)) is bool for key in ("enabled", "shadow", "tray")):
        return "unverified"
    if not settings["enabled"]:
        return "monitor_disabled"
    if settings["shadow"]:
        return "silent_observation"
    if not settings["tray"]:
        return "ap_consent_missing"
    scopes = settings.get("scopes")
    active = set(controllers)
    if not isinstance(scopes, list) or not all(isinstance(scope, dict) and
            isinstance(scope.get("controllers"), list) and
            all(isinstance(item, str) for item in scope["controllers"]) for scope in scopes):
        return "unverified"
    if not any(active.intersection(scope["controllers"]) for scope in scopes):
        return "scope_unconfirmed"
    return "settings_ready" if writable is True else "monitor_inactive"


def route(
    stability,
    path,
    payload,
    *,
    admin,
    actor,
    now,
    audit,
    controllers,
    rf_view=None,
    rf_context=None,
    writable=True,
    tray_consent=None,
    watch_registry=None,
    watch_workers=None,
    regular_only=False,
):
    try:
        if payload is None:
            from .observation_scope import bind_scope, resolve_scope
            path, rf_view, scope = bind_scope(path, rf_view, rf_context)
            if scope and scope.problem:
                raise ValueError("availability scope unavailable")
            params = query_fields(path, (), FIELDS)
            if params.get("view") == "watch_readiness":
                if set(params) != {"view"} or scope is not None:
                    raise ValueError("invalid watch readiness scope")
                registry = watch_registry if isinstance(watch_registry, dict) else {}
                return 200, _watch_readiness(stability, now, registry, watch_workers, writable)
            if params.get("view") == "popup_readiness":
                if set(params) != {"view"}:
                    raise ValueError("invalid popup settings scope")
                return 200, {"popup_readiness": _popup_readiness(stability, tray_consent, writable, controllers)}
            if "format" in params:
                audit("ap_availability_export")
            elif params.get("view") == "detail":
                audit("ap_availability_detail")
            pairs = set()
            if rf_view and params.get("view") == "detail":
                # Site, wired MAC and owner all have to agree in one current RF publication.
                # Acquire this snapshot before opening a read transaction.
                with rf_view.lock:
                    pairs = {
                        (rf_view.ap_index[r["id"]], r["controller"])
                        for r in rf_view.rows
                        if r.get("freshness") == "observed" and r["id"] in rf_view.ap_index
                    }
            slots = scope.slots if scope else None
            if not scope and rf_view is not None and rf_context is not None and params.get("view") != "settings":
                # Direct URLs also obey the host's registration and role boundary.
                slots = resolve_scope(rf_view, params, rf_context).slots
            if controllers is not None:
                slots = set(controllers) if slots is None else slots.intersection(controllers)
            regular = getattr(rf_view, "regular_connections", None)
            if regular is not None and params.get("view") == "detail":
                result = regular.project(rf_view, now=now, slots=slots, controller=params.get("controller",""),
                                         windows=getattr(rf_view,"history_windows",None), detail=params, admin=admin)
                if result is not None:
                    if scope:
                        result["history_basis"] = rf_view.history_basis
                    return 200, result
            if regular is not None and params.get("view") == "overview":
                if set(params) - {"controller", "view"}:
                    raise ValueError("invalid connection overview")
                return 200, regular.overview(rf_view, now=now, slots=slots, controller=params.get("controller",""),
                                             windows=getattr(rf_view,"history_windows",None), admin=admin)
            result = query(
                stability,
                params,
                admin=admin,
                now=now,
                token=rf_view.token if pairs else None,
                rf_pairs=pairs,
                allowed_slots=slots,
                history_windows=getattr(rf_view, "history_windows", None),
            )
            if scope:
                result["history_basis"] = rf_view.history_basis
            if params.get("view") == "settings":
                result["tray_consent"] = tray_consent
                if admin:
                    result["controllers"] = list(controllers or ())
            return 200, {**result, "writable": writable}
        if path.query or not isinstance(payload, str) or len(payload.encode()) > 8192:
            raise ValueError("invalid payload")
        body = json.loads(payload)
        if regular_only and isinstance(body, dict) and body.get("action") in (
                "quick_settings", "settings", "preview", "snooze", "diagnose"):
            return 403, {"error":"regular_collection_only"}
        if not writable:
            return 409, {"error": "active_writer_required"}
        if isinstance(body, dict) and body.get("action") == "quick_settings":
            if not admin:
                raise PermissionError("admin required")
            changes = body.get("changes")
            if (set(body) != {"action", "changes", "version", "request_id"} or
                    not isinstance(changes, dict) or len(changes) != 1):
                raise ValueError("invalid quick settings")
            field, value = next(iter(changes.items()))
            if field not in ("enabled", "tray") or type(value) is not bool:
                raise ValueError("invalid quick setting")
            with stability.read() as tx:
                settings = tx.settings()
            quick = _quick_controls(settings, problem=stability.problem, admin=admin,
                                    controllers=controllers, writable=writable, tray_consent=tray_consent)
            state = quick["watch" if field == "enabled" else "popup"]
            if state is None or state["blocked"] or state["on"] is value:
                raise RuntimeError("quick setting not ready")
            label = "AP 연결 감시" if field == "enabled" else "장애·복구 팝업"
            body = {**body, "action": "settings",
                    "reason": f"{label} {'켜기' if value else '끄기'} (기존 승인 범위 유지)"}
        audit("ap_availability_request")
        return 200, mutate(stability, body, admin=admin, actor=actor, now=now, controllers=controllers)
    except PermissionError:
        return 403, {"error": "access_denied"}
    except (ValueError, KeyError, TypeError, RecursionError, OverflowError):
        return 400, {"error": "invalid_request"}
    except RuntimeError:
        return 409, {"error": "revision_changed"}
