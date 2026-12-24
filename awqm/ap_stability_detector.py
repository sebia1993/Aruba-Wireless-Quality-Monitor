"""Transactional AP stability decisions, shared by desktop and service.

Input is a settled, owner-checked batch. Neither cached RF rows nor HTTP reads
are observations. All changes including outbox records use the caller's tx.
"""

from collections import defaultdict
from hashlib import sha256
import json

from .ap_stability_metrics import DAY, classify, rollup


_RULE = "2.1"
_WORK = {"PLANNED_UPGRADE", "ADMIN_INITIATED_REBOOT", "MAINTENANCE_MODE"}
_NOTICE_FIELDS = (
    "state",
    "severity",
    "risk",
    "mandatory",
    "incident",
    "recovered_at",
    "common",
    "common_candidate",
    "inspection",
    "new_crash",
    "exclusion",
)
_IDENTITY = ("site", "scope", "controller", "name", "ip", "serial", "group", "model")
_MEMBERSHIP = (
    "controller",
    "group",
    "chassis",
    "port",
    "lldp_at",
    "controller_total",
    "group_total",
    "switch_total",
)


def _id(*parts):
    # Bind identities to physical keys and source times, never a time bucket.
    return sha256(json.dumps(parts, separators=(",", ":")).encode()).hexdigest()[:32]


def _select(row, fields):
    return {k: row[k] for k in fields if k in row}


def _event(tx, row, kind, **detail):
    event = _select(
        row,
        (
            "uid",
            "at",
            "scope",
            "site",
            "incident",
            "family",
            "segment",
            "state",
            "controller",
            "reason",
            "exclusion",
            "source_event_at",
            "coverage_id",
            "observed_at",
            "ingested_at",
        ),
    )
    event.update(kind=kind, rule=_RULE)
    event.update(detail)
    if kind in {"STATE_DOWN", "RECOVERED"} and row.get("connection_episode"):
        event["connection_episode"] = row["connection_episode"]
    key = _id(row["uid"], event["at"], kind, event["incident"], event.get("target", ""))
    tx.add("events", key, event)
    return key


def _maintenance(sample, windows):
    for item in windows:
        if item.get("uid"):
            matches = (item["uid"] == sample["uid"] and item.get("controller")
                       and item["controller"] == sample.get("controller"))
        else:
            matches = (
                item.get("scope") == sample["scope"]
                and item.get("site", sample["site"]) == sample["site"]
            )
        if (
            matches
            and item.get("approved_by")
            and item.get("reason")
            and item.get("kind") in _WORK
            and item["start"] <= sample["at"] < item["end"]
        ):
            return item["kind"]
    if "X" in (sample.get("db_flags") or ""):
        return "MAINTENANCE_MODE"
    return sample.get("exclusion", "")


def _record_source(tx, old, row, sample, changed):
    identity = _select(row, _IDENTITY)
    if row["state"] != "UNKNOWN" and (
        old.get("state") == "UNKNOWN" or identity != _select(old, _IDENTITY)
    ):
        tx.put("identity", row["uid"], dict(identity, uid=row["uid"], at=row["at"]))
        changed = True
    if changed or any(old.get(k) != row.get(k) for k in ("reason", "db_flags", "active_flags")):
        observation = _select(
            row,
            (
                "uid",
                "at",
                "incident",
                "state",
                "reason",
                "exclusion",
                "coverage_id",
                "uptime",
                "uptime_source",
                "db_flags",
                "active_flags",
                "ingested_at",
                "source_event_at",
            ),
        )
        observation.update(identity, reported=sample["state"], rule=_RULE)
        tx.add("observations", _id(row["uid"], row["at"]), observation)


def _matching_open_edge(tx, mark, when):
    """An existing scoped Active change is a clue, never physical Down by itself."""
    edge = mark.get("active_edge") or {}
    binding = [mark.get(k) for k in ("controller", "generation", "epoch")]
    stamp, expiry, episode = edge.get("at"), edge.get("expires"), edge.get("incident")
    if (mark.get("state") != "UP" or mark.get("trusted") is not True
            or mark.get("service") != "service" or mark.get("exclusion")
            or edge.get("closed") is not False or edge.get("expired")
            or edge.get("binding") != binding
            or any(not isinstance(v, str) or not v for v in (*binding, mark.get("uid"),
                                                              mark.get("site"), mark.get("scope")))
            or not isinstance(episode, str) or len(episode) != 64
            or any(ch not in "0123456789abcdef" for ch in episode)
            or any(type(v) is not int for v in (stamp, expiry, when))
            or not stamp <= when <= expiry):
        return None
    from .ap_stability_store import digest
    source = tx.get("events", digest([episode, "ACTIVE_MISSING"]), {})
    expected = {
        "kind": "ACTIVE_MISSING", "incident": episode, "uid": mark["uid"],
        "at": stamp, "site": mark["site"], "scope": mark["scope"], "controller": binding[0],
    }
    if any(source.get(k) != value for k, value in expected.items()) or not source.get("coverage_id"):
        return None
    return edge


def _attach_hang_evidence(tx, old, row, edge):
    """Link committed Hang clues once, only on the corresponding physical Down edge."""
    from .ap_stability_store import digest

    for receipt in tx.rows("receipts", uid=row["uid"], incident=edge["incident"],
                           since=edge["at"], until=row["at"], kind="HANG_EDGE_CANDIDATE", limit=8):
        hang = receipt.get("hang_incident")
        if (receipt.get("site") != row["site"] or receipt.get("scope") != row["scope"]
                or receipt.get("binding") != edge["binding"]
                or not isinstance(hang, str) or len(hang) != 32
                or any(ch not in "0123456789abcdef" for ch in hang)
                or receipt["key"] != digest(["hang-active-edge", edge["incident"], hang])):
            continue
        _event(tx, row, "HANG_EVIDENCE_LINK", target=hang, hang_incident=hang,
               hang_observed_at=receipt["at"], connection_episode=edge["incident"],
               previous_at=old.get("last_valid"))


def _reset(old, row, moved):
    """Return (suspected reset, eligible occurrence) for comparable UP pairs."""
    before, after = old.get("uptime"), row.get("uptime")
    if (
        moved
        or not row.get("uptime_source")
        or row["uptime_source"] != old.get("uptime_source")
        or type(before) is not int
        or type(after) is not int
        or min(before, after) < 0
        or row.get("epoch") != old.get("epoch")
    ):
        return False, False
    delta = row["at"] - old["at"]
    reversal = before - after > 60
    hint = delta - (after - before) > 60 and after < delta
    return reversal or hint, bool(reversal and row.get("uptime_verified") and old.get("uptime_verified"))


def _open(tx, row, kind, occurrence):
    if row["incident"] and row["recovered_at"] is None:
        return
    if row["common"]:
        row["inspection"] = row.pop("individual_inspection", "")
    past = row["recoveries"].get(kind)
    recurrence = bool(occurrence and past and 0 < row["at"] - past["at"] <= DAY)
    incident = _id(row["uid"], kind, row["at"])
    family = past["family"] if recurrence else incident
    row.update(
        incident=incident,
        family=family,
        kind=kind,
        recovered_at=None,
        recurrence=recurrence,
        additional_evidence=False,
        common="",
        common_candidate="",
    )
    tx.add(
        "incidents",
        incident,
        dict(
            uid=row["uid"],
            at=row["at"],
            scope=row["scope"],
            site=row["site"],
            # Retain the opening owner when events expire or the AP moves.
            controller=row.get("controller"),
            name=row.get("name"),
            incident=incident,
            family=family,
            state="open",
            kind=kind,
            recurrence=recurrence,
            recovered_at=None,
            common="",
            started_at=row["at"],
        ),
    )
    _event(tx, row, "RECURRENCE" if recurrence else "OPENED", incident_kind=kind)


def _recover(tx, row):
    if not row["incident"] or row["recovered_at"] is not None or row["state"] != "UP":
        return
    if row["at"] - row["continuous_since"] < max(600, 2 * row["interval"]):
        return
    row["recovered_at"] = row["at"]
    if not row["common"]:
        row["recoveries"] = {
            **row["recoveries"],
            row["kind"]: _select(row, ("at", "family", "incident")),
        }
    _event(tx, row, "RECOVERED", first_up=row["first_up"])


def _review(tx, row, trigger):
    """A recovery is not a completion. Only a new trigger can reopen work."""
    review = tx.get("inspections", row["inspection"]) if row["inspection"] else None
    incident = row["incident"]
    if review and row.get("controller") and incident not in review["linked"]:
        from .ap_stability_scope import LedgerScope

        if not LedgerScope(tx, row["at"]).task_matches(review, row):
            # Do not move an existing note/assignment to a new owner's incident.
            review = None
            row["inspection"] = ""
    if review and review["state"] not in {"done", "exception"}:
        if incident and incident not in review["linked"] and review["uid"] == row["uid"]:
            review["linked"].append(incident)
            review.update(incident=incident, at=row["at"])
            tx.put("inspections", review["key"], review)
            _event(tx, row, "INSPECTION_LINK", inspection=review["key"])
    elif trigger:
        key = _id("review", row["uid"], incident, row["at"])
        row["inspection"] = key
        tx.add(
            "inspections",
            key,
            dict(
                uid=row["uid"],
                at=row["at"],
                scope=row["scope"],
                controller=row.get("controller"),
                state="open",
                actor="",
                note="",
                reason="",
                linked=[incident],
                incident=incident,
                closed_at=None,
                snooze_until=None,
            ),
        )
        _event(tx, row, "INSPECTION_OPEN", inspection=key)


def _sync_incident(tx, row):
    if not row["incident"]:
        return
    case = tx.get("incidents", row["incident"])
    if not case or case.get("recovered_at") is not None:
        return
    case.update(
        _select(
            row,
            (
                "severity",
                "risk",
                "inspection",
                "recovered_at",
                "common",
                "recurrence",
                "last_down",
                "first_up",
                "family",
                "common_candidate",
            ),
        )
    )
    if row["kind"] == "STATE_DOWN":
        case.setdefault("first_down", row["first_down"])
    case.update(
        at=row["at"],
        availability=row["state"],
        state="recovered" if row["recovered_at"] is not None else "open",
    )
    tx.put("incidents", row["incident"], case)


def _assess(tx, old, row, *, correction=False, event_time=None):
    classify(row, correction=correction)
    if old.get("risk", "R0") != row["risk"] or old.get("severity", "normal") != row["severity"]:
        _event(
            tx,
            row,
            "LEVEL",
            at=event_time if event_time is not None else row["at"],
            previous=old.get("risk", "R0"),
            risk=row["risk"],
            severity=row["severity"],
            reasons=row["risk_reasons"],
        )
    qualifies = row["risk"] != "R0" or row["mandatory"] or row["severity"] in {"warning", "urgent"}
    trigger = qualifies and (
        old.get("incident") != row["incident"]
        or old.get("risk", "R0") < row["risk"]
        or (row["mandatory"] and not old.get("mandatory"))
        or (old.get("severity") != row["severity"] and row["severity"] in {"warning", "urgent"})
    )
    if not row["common"] and row["state"] != "UNKNOWN" and (row["inspection"] or trigger):
        _review(tx, row, trigger)
    _sync_incident(tx, row)


def _apply(tx, old, sample, windows):
    at = sample["at"]
    row = dict(
        incident="",
        family="",
        kind="",
        recovered_at=None,
        inspection="",
        recurrence=False,
        first_down=None,
        last_down=None,
        first_up=None,
        last_valid=None,
        last_state="UNKNOWN",
        started_at=at,
        risk="R0",
        segment="",
        common="",
        common_candidate="",
        recoveries={},
    )
    row.update(old)
    row.update(
        _select(
            sample,
            (
                *_IDENTITY,
                *_MEMBERSHIP,
                "uid",
                "at",
                "deadline",
                "interval",
                "coverage_id",
                "model",
                "generation",
                "trusted",
                "service",
                "service_at",
                "observed_at",
            ),
        )
    )
    for key in ("controller_total", "group_total", "switch_total"):
        row[key] = sample.get(key)
    row.update(
        unclassified=row.get("service") == "unclassified",
        excluded=row.get("service") == "excluded",
        reason=sample.get("reason", ""),
        exclusion=_maintenance(sample, windows),
        severity="normal",
        state=sample["state"],
        rule=_RULE,
        source_event_at=sample.get("source_event_at"),
        ingested_at=sample.get("ingested_at", at),
        uptime=sample.get("uptime"),
        uptime_verified=sample.get("uptime_verified", False),
        uptime_source=sample.get("uptime_source"),
        epoch=sample.get("epoch"),
        db_flags=sample.get("db_flags") or "",
        active_flags=sample.get("active_flags") or "",
        crash=sample.get("crash", False),
        new_crash=bool(sample.get("crash") and not old.get("crash")),
    )
    if (
        row["unclassified"]
        or row["excluded"]
        or row["state"] not in {"UP", "DOWN"}
        or row["exclusion"] in _WORK | {"POLL_INCOMPLETE"}
    ):
        row["state"] = "UNKNOWN"
        row["exclusion"] = row["exclusion"] or "POLL_INCOMPLETE"
        row["reason"] = row["reason"] or row["exclusion"]
    gap = bool(
        old and (at > old["deadline"] or sample.get("break_continuity") or old["scope"] != row["scope"])
    )
    prev = None if gap else old.get("state")
    state = row["state"]
    changed = prev != state
    moved = sample.get("moved") or (old and old.get("controller") != row.get("controller"))
    row["moved"] = bool(moved and state == "UP")
    if old.get("state") == "DOWN" and (state != "DOWN" or gap):
        _event(tx, row, "RANGE_END", start=old["first_down"], end=old["last_down"])
    if (gap or state == "UNKNOWN") and old.get("state") != "UNKNOWN":
        _event(tx, row, "GAP", previous_at=old.get("last_valid"), reason=row["reason"] or "LATE")
    if state == "UNKNOWN":
        row.pop("active_edge", None)
        if old.get("state") in {"UP", "DOWN"}:
            row["last_sample"] = _select(
                old,
                (
                    "at",
                    "state",
                    "controller",
                    "uptime",
                    "uptime_source",
                    "db_flags",
                    "active_flags",
                    "coverage_id",
                ),
            )
        row.update(continuous_since=None, cycle_open=False)
    else:
        row.pop("last_sample", None)
        row.update(last_valid=at, last_state=state)
        if moved or not old:
            row["owner_since"] = at
        if changed:
            row.update(continuous_since=at)
        if moved:
            _event(
                tx,
                row,
                "OWNER_MOVED",
                previous=old.get("controller"),
                exclusion="CLUSTER_HITLESS_FAILOVER"
                if state == prev == "UP"
                and row["uptime"] is not None
                and old.get("uptime") is not None
                and row["uptime"] >= old["uptime"]
                else "",
            )
            changed = True
        if state == "DOWN":
            if prev != "DOWN":
                edge = None
                row.pop("connection_episode", None)
                if (prev == "UP" and row.get("trusted") is True and row.get("service") == "service"
                        and not moved and not row.get("exclusion")):
                    edge = _matching_open_edge(tx, old, at)
                    if edge and edge["binding"] != [row["controller"], row["generation"], row["epoch"]]:
                        edge = None
                if edge:
                    row["connection_episode"] = edge["incident"]
                row.update(
                    first_down=at,
                    first_up=None,
                    cycle_open=prev == "UP",
                    segment=_id(row["uid"], "DOWN", old.get("at"), at),
                )
                _open(tx, row, "STATE_DOWN", prev == "UP")
                bounds = dict(previous_at=old.get("last_valid"), weight=int(prev == "UP"))
                if prev == "UP":
                    # Only use membership from before the loss. A partial
                    # inventory can never supply a ratio denominator.
                    bounds.update(_select(old, _MEMBERSHIP))
                _event(tx, row, "STATE_DOWN" if prev == "UP" else "BASELINE_DOWN", **bounds)
                if edge:
                    _attach_hang_evidence(tx, old, row, edge)
            row["last_down"] = at
            duration = at - row["first_down"]
            row["severity"] = (
                "stale"
                if duration >= 7 * DAY
                else "urgent"
                if duration >= 900
                else "warning"
                if duration >= 300
                else "watch"
            )
        elif prev != "UP":
            row["first_up"] = at
            if prev == "DOWN":
                _event(tx, row, "STATE_UP", cycle=int(old["cycle_open"]), previous_at=old["last_down"])
            row["cycle_open"] = False
        else:
            clue, eligible = _reset(old, row, moved)
            if clue:
                changed = True
                if eligible:
                    row.update(
                        continuous_since=at, first_up=at, segment=_id(row["uid"], "RESET", old["at"], at)
                    )
                    _open(tx, row, "UPTIME_RESET", True)
                _event(
                    tx,
                    row,
                    "UPTIME_RESET" if eligible else "RESET_CLUE",
                    weight=int(eligible),
                    previous_at=old["at"],
                    before=old["uptime"],
                    after=row["uptime"],
                    source=row["uptime_source"],
                )
        if (
            row["incident"]
            and not row["recovered_at"]
            and (set(row["db_flags"]) & set("TtrF") or row["new_crash"])
        ):
            row["additional_evidence"] = True
        _recover(tx, row)
    _record_source(tx, old, row, sample, changed)
    if state == "UNKNOWN" and old.get("last_valid") is not None:
        # Preserve the last verified binding. A conflicting serial or owner
        # must not authorize its own replacement on the following poll.
        row.update(_select(old, _IDENTITY))
        row["trusted"] = False
    rollup(tx, row, changed=changed)
    _assess(tx, old, row)
    tx.put("watermarks", row["uid"], row)
    return row


def _notify(tx, old, row, now):
    if any(old.get(k) != row.get(k) for k in _NOTICE_FIELDS) and row["incident"]:
        from .ap_stability_actions import schedule

        schedule(tx, old, row, now)


def crash_evidence(tx, uid, now):
    """Attach a new, verified crash to an existing case without a fresh poll."""
    old = tx.get("watermarks", uid)
    if not old or not old["incident"] or old["common"] or old["recovered_at"] is not None:
        return
    row = dict(old, additional_evidence=True, crash=True)
    _event(tx, row, "CRASH", at=now)
    _assess(tx, old, row, event_time=now)
    tx.put("watermarks", uid, row)


def _eligible(kind, events):
    totals = {e.get(kind + "_total") for e in events}
    total = next(iter(totals)) if len(totals) == 1 else None
    n = len(events)
    complete = type(total) is int and total >= n
    if kind == "switch":
        return n >= 3 or (n >= 2 and complete and n * 2 >= total)
    return n >= 5 or (n >= 3 and complete and n * 5 >= total)


def _groups(events):
    """Test each pre-loss association once, without assuming complete LLDP."""
    groups = defaultdict(dict)
    for e in events:
        for kind in ("controller", "group"):
            if e.get(kind):
                groups[(kind, e[kind])].setdefault(e["uid"], e)
        if (
            e.get("chassis")
            and e.get("port")
            and e.get("lldp_at") is not None
            and 0 <= e["at"] - e["lldp_at"] <= 900
        ):
            groups[("switch", e["chassis"])].setdefault(e["uid"], e)
    return [
        (kind, members) for (kind, _), members in groups.items() if _eligible(kind, members.values())
    ]


def _cohorts(events):
    """Overlapping physical and logical evidence belongs to one parent."""
    buckets = []
    for kind, members in _groups(events):
        reasons, keep = {kind}, []
        for other, labels in buckets:
            if members.keys() & other.keys():
                members.update(other)
                reasons.update(labels)
            else:
                keep.append((other, labels))
        buckets = keep + [(members, reasons)]
    return buckets


def _correlate(tx, rows, previous, now, starts):
    for (site, scope), anchor in starts.items():
        recent = tx.rows("events", scope=scope, since=anchor - 180, until=anchor + 180)
        events = [e for e in recent if e["kind"] == "STATE_DOWN" and e["site"] == site]
        if len(events) < 2:
            continue
        for members, causes in _cohorts(events):
            # A rolling chain must not extend an existing correlation window.
            marks = {uid: rows.get(uid) or tx.get("watermarks", uid) for uid in members}
            existing = {m["common_candidate"] for m in marks.values() if m and m["common_candidate"]}
            if len(existing) > 1:
                continue
            old = tx.get("incidents", next(iter(existing))) if existing else None
            fixed = old["anchor"] if old else anchor
            if any(
                not m
                or m["common"]
                or m["incident"] != members[u]["incident"]
                or abs(members[u]["at"] - fixed) > 180
                for u, m in marks.items()
            ):
                continue
            parent = old["key"] if old else _id("common", site, scope, fixed, sorted(members))
            sources = {
                **(old["sources"] if old else {}),
                **{uid: _select(e, ("key", "segment", "incident")) for uid, e in members.items()},
            }
            evidence = sorted(causes | set(old["causes"] if old else ()))
            tx.put(
                "incidents",
                parent,
                dict(
                    incident=parent,
                    family=parent,
                    uid=parent,
                    site=site,
                    scope=scope,
                    at=now,
                    anchor=fixed,
                    state="candidate",
                    recovered_at=None,
                    kind="COMMON_INFRA_OUTAGE",
                    causes=evidence,
                    members=sorted(sources),
                    sources=sources,
                    inspection="",
                ),
            )
            for uid, mark in marks.items():
                if mark["common_candidate"] == parent:
                    continue
                previous.setdefault(uid, mark)
                rows[uid] = dict(mark, common_candidate=parent)
                _event(tx, rows[uid], "COMMON_CANDIDATE", at=now, parent=parent, causes=evidence)
                _sync_incident(tx, rows[uid])
                tx.put("watermarks", uid, rows[uid])


def _recover_common(tx, key, now):
    parent = tx.get("incidents", key)
    if not parent or parent["state"] != "open":
        return
    for source in parent["sources"].values():
        child = tx.get("incidents", source["incident"])
        if not child or child.get("recovered_at") is None:
            return
    parent.update(state="recovered", recovered_at=now, at=now)
    tx.put("incidents", key, parent)
    _event(tx, parent, "RECOVERED")
    from .ap_stability_alerts import recover_common

    recover_common(tx, parent, now)


def confirm_common(tx, candidate_id, now, actor, reason):
    """An approved, independently verified outage can correct a coarse poll.

    Never replace a source event or a previously sent notification. A stale
    case must be reviewed again, never attached to a newer AP incident.
    """
    parent = tx.get("incidents", candidate_id)
    if not actor or not reason or not reason.strip():
        raise ValueError("confirmation requires evidence")
    if not parent or parent["state"] != "candidate" or parent["kind"] != "COMMON_INFRA_OUTAGE":
        raise RuntimeError("common incident changed")
    members = [tx.get("watermarks", uid) for uid in parent["members"]]
    if any(
        not m
        or m.get("common_candidate") != candidate_id
        or m["incident"] != parent["sources"][m["uid"]]["incident"]
        for m in members
    ):
        raise RuntimeError("common members changed")
    parent.update(at=now, state="open", actor=actor, reason=reason)
    _review(tx, parent, True)
    _event(tx, parent, "COMMON_CONFIRMED", actor=actor, reason=reason)
    tx.put("incidents", candidate_id, parent)
    for old in members:
        uid = old["uid"]
        source = parent["sources"][uid]
        row = dict(
            old,
            common=candidate_id,
            common_candidate="",
            recurrence=False,
            family=old["incident"],
            inspection=parent["inspection"],
            exclusion="COMMON_INFRA_OUTAGE",
        )
        row["recoveries"] = {
            k: v for k, v in old["recoveries"].items() if v["incident"] != old["incident"]
        }
        _event(
            tx,
            row,
            "CORRECTION",
            at=now,
            target=source["segment"],
            previous=source["key"],
            common=candidate_id,
            actor=actor,
            reason=reason,
            weight=0,
        )
        # The parent takes over review, without closing unrelated prior work.
        if old.get("inspection"):
            review = tx.get("inspections", old["inspection"])
            if review and review["linked"] != [old["incident"]]:
                row["individual_inspection"] = old["inspection"]
            if (
                review
                and review["state"] not in {"done", "exception"}
                and review["linked"] == [old["incident"]]
            ):
                review.update(
                    at=now,
                    state="exception",
                    actor=actor,
                    reason=reason,
                    closed_at=now,
                    common=candidate_id,
                )
                tx.put("inspections", old["inspection"], review)
                _event(
                    tx,
                    row,
                    "REVIEW_TRANSFERRED",
                    at=now,
                    previous=old["inspection"],
                    inspection=row["inspection"],
                )
        rollup(tx, row, changed=True)
        _assess(tx, old, row, correction=True, event_time=now)
        case = tx.get("incidents", old["incident"])
        case.update(
            common=candidate_id,
            common_candidate="",
            recurrence=False,
            family=row["family"],
            inspection=row["inspection"],
            risk=row["risk"],
        )
        tx.put("incidents", old["incident"], case)
        tx.put("watermarks", uid, row)
        _notify(tx, old, row, now)
    _recover_common(tx, candidate_id, now)
    return tx.get("incidents", candidate_id)


def evaluate(tx, samples, now):
    """Consume one settled batch. The owner admits attempts and commits once."""
    windows = tx.rows("maintenance")
    # Legacy plans have no controller. Resolve them against the last recorded
    # binding at approval time without rewriting the original plan.
    for item in windows:
        if item.get("uid") and not item.get("controller") and item.get("at") is not None:
            records = tx.rows("observations", uid=item["uid"], until=item["at"], reverse=True, limit=1)
            if records and records[0]["state"] in ("UP", "DOWN"):
                item["controller"] = records[0].get("controller")
    rows, previous, starts = {}, {}, {}
    for sample in samples:
        uid = sample["uid"]
        old = rows.get(uid) or tx.get("watermarks", uid, {})
        if old and sample["at"] <= old["at"]:
            # A newly failed peer can invalidate the current display within
            # the same second. Never infer a physical transition on this path.
            if not (
                sample.get("invalidate") and sample["state"] == "UNKNOWN" and sample["at"] == old["at"]
            ):
                continue
        previous.setdefault(uid, old)
        row = rows[uid] = _apply(tx, old, sample, windows)
        if row["state"] == "DOWN" and row["cycle_open"] and row["first_down"] == row["at"]:
            starts.setdefault((row["site"], row["scope"]), row["at"])
    _correlate(tx, rows, previous, now, starts)
    recovered = set()
    for uid, row in rows.items():
        if row["common"] and row["recovered_at"] and not previous[uid].get("recovered_at"):
            recovered.add(row["common"])
        _notify(tx, previous[uid], row, now)
    for key in recovered:
        _recover_common(tx, key, now)
    return list(rows.values())
