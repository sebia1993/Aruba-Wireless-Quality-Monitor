"""Transactional AP investigation requests, gated providers and tray outbox.

The runtime has no provider for new commands. The shielded D07 service can
supply *existing* observations, never a request to add a port target. The
optional investigation provider must own a serialized slot on the existing
connection and supply the corresponding worker, approvals and fresh budget.
"""

from threading import Lock
from time import monotonic
from uuid import uuid4

from . import ap_stability_alerts as alerts
from . import ap_stability_cli as cli
from .ap_stability_cli import causes
from .ap_stability_store import digest

_PROCESS = uuid4().hex
_DISPATCH = Lock()
_OPEN = ("pending", "running", "held")
_CACHE_TTL = {"counters": 300, "lldp": 600}


def _allowed(settings, mode):
    return settings["enabled"] and settings["deep"] and (mode == "manual" or settings["auto"])


def cancel_disabled(tx, settings, now):
    """Called inside the policy change. OFF followed by ON cannot revive work."""
    changed_scope = settings["scopes"] != tx.settings()["scopes"]
    if changed_scope or not _allowed(settings, "auto"):
        for state in _OPEN:
            for row in tx.rows("jobs", state=state):
                if changed_scope or not _allowed(settings, row["mode"]):
                    tx.put(
                        "jobs",
                        row["key"],
                        dict(row, state="cancelled", reason="disabled", next_at=None, ended_at=now),
                    )
    if changed_scope or alerts.muted(settings):
        for notice in tx.rows("notifications", state="pending"):
            tx.put(
                "notifications",
                notice["key"],
                dict(notice, at=now, state="suppressed", reason="shadow_or_no_consent"),
            )


def _queue(tx, row, mode, trigger, now, actor, token):
    key = digest(["ap-stability", mode, row["uid"], actor, token])
    existing = tx.get("jobs", key)
    if existing:
        return existing
    for previous in tx.rows("jobs", uid=row["uid"], reverse=True):
        if previous["state"] in _OPEN:
            if previous.get("incident") != row.get("incident") and previous["state"] != "running":
                tx.put(
                    "jobs", previous["key"], dict(previous, state="cancelled", reason="incident_changed")
                )
                continue
            if trigger == "crash" and previous["state"] != "running":
                previous.update(crash_first=True, next_at=now)
                tx.put("jobs", previous["key"], previous)
            return previous
    delay = 180 if mode == "auto" and trigger != "crash" else 0
    job = dict(
        key=key,
        uid=row["uid"],
        scope=row["scope"],
        incident=row.get("incident"),
        controller=row["controller"],
        at=now,
        requested_at=now,
        actor=actor,
        mode=mode,
        trigger=trigger,
        crash_first=trigger == "crash",
        version=tx.settings()["version"],
        state="pending",
        results=[],
        reason="correlation_wait" if delay else "",
        next_at=now + delay,
    )
    tx.add("jobs", key, job)
    return job


def request(tx, uid, now, actor, request_id):
    """Only the authenticated, revision-checked admin API submits manual jobs."""
    if not _allowed(tx.settings(), "manual"):
        raise PermissionError("diagnostics_disabled")
    row = tx.get("watermarks", uid)
    if not row or not cli.valid_target(row) or not actor or not request_id or not row.get("incident"):
        raise ValueError("invalid_target")
    return _queue(tx, row, "manual", "operator", now, actor, request_id)


def schedule(tx, previous, current, now):
    """Reserve only new decisions, within the detector transaction."""
    settings = tx.settings()
    if not settings["enabled"]:
        return
    alerts.enqueue(tx, previous, current, now)
    if (
        not _allowed(settings, "auto")
        or current.get("common")
        or current.get("exclusion")
        or not current.get("incident")
        or current.get("state") not in ("UP", "DOWN")
    ):
        return
    if previous.get("state") != "UP" and current["state"] == "UP":
        for job in tx.rows("jobs", uid=current["uid"], state="held"):
            if job["reason"] == "down" and job["incident"] == current["incident"]:
                tx.put("jobs", job["key"], dict(job, state="pending", next_at=now, reason="revalidated"))
    promoted = current.get("risk", "R0") > previous.get("risk", "R0")
    if current.get("new_crash") or (current.get("crash") and not previous.get("crash")):
        trigger = "crash"
    elif promoted:
        trigger = current["risk"]
    else:
        return
    _queue(tx, current, "auto", trigger, now, "system", (current["incident"], trigger, current["at"]))


def _reason(row, job, now):
    if (not row or row.get("incident") != job["incident"] or row.get("scope") != job["scope"]
            or row.get("controller") != job["controller"]):
        return "incident_changed"
    if row.get("common") or row.get("common_candidate"):
        return "common"
    if (
        row.get("exclusion")
        or row.get("severity") == "stale"
        or row.get("service", "service") != "service"
        or row.get("trusted", True) is not True
    ):
        return "excluded"
    if not cli.valid_target(row) or not row.get("at", 0) <= now <= (row.get("deadline") or 0):
        return "binding_stale"
    if row.get("state") != "UP":
        return "down" if row.get("state") == "DOWN" else "binding_unverified"
    if job["mode"] == "auto" and row.get("risk") == "R0" and not job.get("crash_first"):
        return "risk_cleared"
    return ""


def _budget(tx, row, job, now):
    last = [
        r["attempted_at"]
        for r in tx.rows("jobs", uid=row["uid"], since=now - 1800)
        if r.get("attempted_at") is not None
    ]
    interval = 1800 if job["mode"] == "auto" else 60
    if last and max(last) + interval > now:
        return "ap_cooldown", max(last) + interval
    attempts = sorted(
        r["attempted_at"]
        for r in tx.rows("jobs", since=now - 599)
        if r["controller"] == row["controller"]
        and r.get("attempted_at") is not None
        and r["attempted_at"] > now - 600
    )
    if len(attempts) >= 10:
        return "wlc_rate_limit", attempts[-10] + 600
    return "", now


def _hold(tx, job, reason, now, next_at=None):
    terminal = reason in ("common", "incident_changed", "risk_cleared", "excluded")
    if next_at is None and reason not in ("down", "field_approval"):
        next_at = now + 60
    tx.put(
        "jobs",
        job["key"],
        dict(
            job,
            reason=reason,
            next_at=None if terminal else next_at,
            state="cancelled" if terminal else "held",
        ),
    )


def _port(tx, row, job, now, lookup):
    if lookup is None:
        return
    port = lookup(job["uid"], now)
    if (
        port
        and port.get("uid") == job["uid"]
        and port.get("controller") == row["controller"]
        and port.get("approved") is True
        and port.get("verified") is True
        and type(port.get("at")) is int
        and 0 <= now - port["at"] <= 120
        and type(port.get("port_change")) is bool
        and (
            port.get("link_errors") is None
            or type(port["link_errors"]) is int
            and port["link_errors"] >= 0
        )
    ):
        key = digest(["D07", job["uid"], port["at"]])
        job["summary"] = causes(row, port)
        job["results"].append(dict(command="D07", state="reused", ref=key))
        tx.add(
            "evidence",
            key,
            dict(
                job=job["key"],
                uid=job["uid"],
                controller=row["controller"],
                at=port["at"],
                incident=job["incident"],
                command="D07",
                state="reused",
                port_change=port["port_change"],
                link_errors=port.get("link_errors"),
            ),
        )


def _begin(stability, key, now, gateway, port_lookup):
    with stability.write() as tx:
        job = tx.get("jobs", key)
        if (
            not job
            or job["state"] not in ("pending", "held")
            or not _allowed(tx.settings(), job["mode"])
        ):
            return None
        row = tx.get("watermarks", job["uid"])
        reason = _reason(row, job, now)
        if reason:
            return _hold(tx, job, reason, now)
        if port_lookup:
            _port(tx, row, job, now, port_lookup)
        if gateway is None:
            return _hold(tx, job, "field_approval", now)
        reason, next_at = _budget(tx, row, job, now)
        if reason:
            return _hold(tx, job, reason, now, next_at)
        job.update(
            state="running",
            reason="",
            controller=row["controller"],
            next_at=None,
            process=_PROCESS,
            started_at=now,
        )
        tx.put("jobs", key, job)
        return job


def _check(tx, job, now, gateway, anchor):
    live = tx.get("jobs", job["key"])
    if not live or live["state"] != "running" or not _allowed(tx.settings(), job["mode"]):
        return None, None, None, "disabled"
    row = tx.get("watermarks", job["uid"])
    reason = _reason(row, job, now)
    if reason:
        return row, None, None, reason
    context = gateway.context(row["uid"], now)
    bound = cli.binding(context, row, now)
    if not bound or (anchor and anchor != bound) or row["controller"] != job["controller"]:
        return row, context, None, "binding_changed"
    return row, context, bound, cli.guard(context, now)


def _execute(gateway, uid, key, target):
    start = monotonic()
    evidence = {}
    try:
        raw, pages = gateway.read(uid, key, target)
        evidence = cli.parse(key, target, raw, pages)
        state = "complete"
    except PermissionError:
        state = "denied"
    except NotImplementedError:
        state = "unsupported"
    except TimeoutError:
        state = "timeout"
    except (TypeError, ValueError):
        state = "parse_error"
    except Exception:
        # Never copy transport exception text or raw evidence into the ledger.
        state = "failed"
    return dict(command=key, state=state, duration_ms=int((monotonic() - start) * 1000)), evidence


def _cache(tx, uid, stamp, key, now):
    if key not in _CACHE_TTL:
        return None
    recent = tx.rows("evidence", uid=uid, since=now - _CACHE_TTL[key] + 1, until=now, reverse=True)
    return next((r for r in recent if r.get("command") == key and r.get("stamp") == stamp), None)


def _record(tx, job, stamp, key, now, evidence):
    uid = job["uid"]
    fresh_crash = False
    if key == "counters":
        receipt = "crash:" + digest(uid)
        fresh_crash = evidence["crash"] and not tx.get("receipts", receipt, {}).get("crash")
        tx.put("receipts", receipt, dict(at=now, uid=uid, crash=evidence["crash"]))
        if fresh_crash:
            from .ap_stability_detector import crash_evidence

            old = tx.get("watermarks", uid)
            crash_evidence(tx, uid, now)
            current = tx.get("watermarks", uid)
            if current.get("risk", "R0") > old.get("risk", "R0"):
                alerts.enqueue(tx, old, current, now)
    if key == "lldp":
        evidence["lldp_present"] = True
    tx.add(
        "evidence",
        digest([job["key"], key]),
        dict(
            evidence,
            uid=uid,
            at=now,
            controller=job["controller"],
            incident=job["incident"],
            job=job["key"],
            stamp=stamp,
            command=key,
            state="complete",
        ),
    )
    return fresh_crash


def _run(stability, job, now, gateway):
    uid, mode = job["uid"], job["mode"]
    order = ["counters", "lldp"]
    if job["crash_first"]:
        order.insert(0, "crash")
    anchor = None
    issue = ""
    facts = {}
    started = monotonic()
    origin = now
    while order:
        now = origin + int(monotonic() - started)
        key = order.pop(0)
        with stability.write() as tx:
            row, ctx, bound, issue = _check(tx, job, now, gateway, anchor)
            if issue:
                break
            if not anchor:
                anchor = bound
                if "r" in (row.get("db_flags") or "") or "p" in (row.get("active_flags") or ""):
                    order.append("power")
                if mode == "manual" and ctx.get("support_case") is True:
                    order.append("system")
            stamp = digest([_PROCESS, *anchor])
            denial = "unsupported:" + digest([_PROCESS, bound[3], bound[4], key])
            blocked = cli.permission(ctx, key, mode) or tx.get("receipts", denial, {}).get("state")
            if blocked:
                job["results"].append(dict(command=key, state=blocked))
                continue
            cached = _cache(tx, uid, stamp, key, now)
            if cached:
                facts.update(cached)
                job["summary"] = causes(row, facts)
                job["results"].append(dict(command=key, state="reused", ref=cached["key"]))
                continue
            if "attempted_at" not in job:
                # Charge the whole job once, even on timeout, error or process loss.
                job.update(attempted_at=now, at=now)
                tx.put("jobs", job["key"], job)
        result, evidence = _execute(gateway, uid, key, row["name"])
        now = origin + int(monotonic() - started)
        with stability.write() as tx:
            _, _, _, issue = _check(tx, job, now, gateway, anchor)
            if issue:
                job["results"].append(dict(command=key, state="discarded", reason=issue))
                break
            job["results"].append(result)
            if result["state"] in ("denied", "unsupported"):
                tx.put("receipts", denial, dict(at=now, state=result["state"]))
            if evidence:
                facts.update(evidence)
                job["summary"] = causes(row, facts)
                fresh_crash = _record(tx, job, stamp, key, now, evidence)
                if fresh_crash and not job["crash_first"]:
                    order.insert(0, "crash")
            tx.put("jobs", job["key"], job)
    with stability.write() as tx:
        live = tx.get("jobs", job["key"])
        if live["state"] != "running":
            tx.put("jobs", job["key"], dict(live, results=job["results"]))
            return
        states = {r["state"] for r in job["results"]}
        if issue and "attempted_at" not in job:
            return _hold(tx, job, issue, now)
        if not states - {"complete", "reused"} and not issue:
            status = "complete"
        elif states.intersection(("complete", "reused")):
            status = "partial"
        elif states == {"unsupported"}:
            status = "unsupported"
        else:
            status = "failed"
        reason = issue or next(
            (r["state"] for r in job["results"] if r["state"] not in ("complete", "reused")), ""
        )
        tx.put("jobs", job["key"], dict(job, state=status, reason=reason, ended_at=now))


def dispatch(stability, now, *, publish=None, gateway=None, port_lookup=None, publish_connection=None):
    """Post-commit pulse. Never block a second worker or open a connection."""
    if not _DISPATCH.acquire(blocking=False):
        return
    try:
        with stability.read() as tx:
            if not tx.settings()["enabled"]:
                return
            interrupted = tx.rows("jobs", state="running")
            due = [
                job["key"]
                for state in ("pending", "held")
                for job in tx.rows("jobs", state=state)
                if job.get("next_at") is not None and job["next_at"] <= now
            ]
        if interrupted:
            with stability.write() as tx:
                for job in interrupted:
                    if job.get("process") != _PROCESS:
                        tx.put("jobs", job["key"], dict(job, state="failed", reason="interrupted"))
        alerts.deliver(stability, now, publish or (lambda text: False), publish_connection=publish_connection)
        for key in due[:64]:
            try:
                job = _begin(stability, key, now, gateway, port_lookup)
                if job:
                    _run(stability, job, now, gateway)
            except (LookupError, ValueError, AttributeError, TypeError, OSError, RuntimeError):
                with stability.write() as tx:
                    job = tx.get("jobs", key)
                    if job and job["state"] in _OPEN:
                        tx.put("jobs", key, dict(job, state="failed", reason="provider_unavailable"))
    finally:
        _DISPATCH.release()
