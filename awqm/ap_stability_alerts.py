"""Durable, coalesced AP availability alerts. Tray readers never call this module."""

from collections import defaultdict
from dataclasses import dataclass
import re
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from .ap_stability_store import digest

_TRAY_PROCESS = uuid4().hex
_KST = timezone(timedelta(hours=9))
_LABELS = ("관찰", "주의", "우선 점검", "DOWN 경고", "DOWN 긴급")


@dataclass(frozen=True, slots=True)
class ConnectionTrayNotice:
    """Local, exact one-AP episode routing. No address or AP identity escapes here."""
    incident_id: str
    down_at: int
    expires_at: int
    hang_refs: tuple
    text: str


def linked_hang_route(event, now):
    """Return an unambiguous local Hang evidence link for a typed Down episode."""
    if not isinstance(event,dict) or event.get("kind")!="ap_stability":
        return None
    incident, observed, expiry, refs = (event.get(k) for k in ("incident_id","at","expires_at","hang_refs"))
    if (not isinstance(incident,str) or not re.fullmatch(r"[a-f0-9]{32}",incident)
            or type(now) is not int or type(observed) is not int or type(expiry) is not int
            or not 0 <= now-observed <= 1800 or not now <= expiry <= now+60
            or type(refs) is not tuple or len(refs)!=1
            or type(refs[0]) is not tuple or len(refs[0])!=2):
        return None
    ident, when=refs[0]
    return (ident if isinstance(ident,str) and re.fullmatch(r"[a-f0-9]{32}",ident)
            and type(when) is int and 0 <= when <= observed else None)


def _connection_notice(stability, item, now):
    if (item.get("kind") != "alert" or item.get("event_type") != "STATE_DOWN"
            or item.get("common") or item["level"] < 3):
        return None
    with stability.read() as tx:
        row = tx.get("watermarks", item["uid"], {})
        if (_subject(row) != item["incident"] or row.get("state") != "DOWN"
                or row.get("trusted") is not True or row.get("service") != "service"
                or row.get("scope") != item.get("scope") or row.get("controller") != item.get("controller")
                or row.get("common") or row.get("exclusion") or not row.get("connection_episode")):
            return None
        start, deadline = row.get("first_down"), row.get("deadline")
        if (type(start) is not int or type(deadline) is not int or not start <= row["at"] <= now <= deadline
                or not re.fullmatch(r"[a-f0-9]{32}", item["incident"])):
            return None
        refs = set()
        for event in tx.rows("events",uid=item["uid"],incident=item["incident"],
                             kind="HANG_EVIDENCE_LINK",since=start,until=start,limit=8):
            hang_id, observed = event.get("hang_incident"), event.get("hang_observed_at")
            if (event.get("connection_episode") == row["connection_episode"]
                    and event.get("controller") == row["controller"] and event.get("scope") == row["scope"]
                    and event.get("segment") == row.get("segment")
                    and isinstance(hang_id,str) and re.fullmatch(r"[a-f0-9]{32}",hang_id)
                    and type(observed) is int and 0 <= observed <= start):
                refs.add((hang_id, observed))
        if not refs:
            return None
        return ConnectionTrayNotice(item["incident"], start, min(deadline,now+60),
                                    tuple(sorted(refs)), item["text"])


def muted(settings):
    return not settings["enabled"] or settings["shadow"] or not settings["tray"]


def _level(row):
    if row.get("state") not in ("UP", "DOWN") or row.get("severity") == "stale":
        return 0
    if row.get("state") == "DOWN":
        level = {"warning": 3, "urgent": 4}.get(row.get("severity"))
        if level:
            return level
    if row.get("risk") == "R2" or row.get("mandatory"):
        return 2
    return int(row.get("risk") == "R1")


def _subject(row):
    return row.get("common") or row.get("incident") or row.get("inspection")


def _text(row, kind, level, *, parent=None):
    if row.get("common"):
        # A group is observed together, but the common cause is not established.
        parent = parent or {}
        members = parent.get("members") or ()
        target = f"AP {len(members)}대" if members else "여러 AP"
        recovered = kind == "recovery"
        stamp = parent.get("recovered_at" if recovered else "anchor") or row["at"]
        mark = datetime.fromtimestamp(stamp, _KST).strftime("%m-%d %H:%M KST")
        if recovered:
            return f"[여러 AP 복구] {target}의 재연결 확인 · {mark}"
        return f"[여러 AP 연결 끊김] {target} · {mark} · 공통 원인 미확인"
    title = {"recovery": "복구 확정", "reminder": "미확인 재안내"}.get(kind, _LABELS[level])
    if row.get("recurrence") and kind == "alert":
        title = "재발 · " + title
    mark = datetime.fromtimestamp(row["at"], _KST).strftime("%m-%d %H:%M KST")
    metrics = row.get("metrics", {}).get("60m", {})
    unit = (
        f" · 최근 60분간 연결 끊김·가동시간 초기화 {metrics['occurrences']}건 · 재연결 {metrics['cycles']}회"
        if all(type(metrics.get(key)) is int and metrics[key] >= 0 for key in ("occurrences", "cycles"))
        else ""
    )
    name = "".join(c for c in str(row.get("name", "")) if c.isprintable())[:64]
    return f"[{title}] {name} · 현재 {row['state']} · {row.get('risk', '')}{unit} · {mark}"


def enqueue(tx, previous, current, now):
    old_incident = _subject(previous)
    recovered = current.get("recovered_at") and current.get("recovered_at") != previous.get(
        "recovered_at"
    )
    incident = _subject(current) or (old_incident if recovered else None)
    common = current.get("common")
    if (
        not incident
        or current.get("state") not in ("UP", "DOWN")
        or (current.get("exclusion") and not common)
        or current.get("severity") == "stale"
    ):
        return
    level = _level(current)
    if common:
        # All children, even with different severities, share one parent alert.
        level = 4
    if recovered:
        if common or not any(
            r["kind"] == "alert" and r["state"] == "sent"
            for r in tx.rows("notifications", incident=incident)
        ):
            return
        level, kind = 0, "recovery"
    elif level and (incident != old_incident or level > _level(previous)):
        kind = "alert"
    else:
        return
    uid = current["uid"]
    receiver = "local_tray"
    key = digest([current["site"], common or uid, incident, kind, level, "tray", receiver])
    if tx.get("notifications", key):
        return
    delay = 0 if kind == "recovery" or level == 4 or common else 180
    due = ((now + delay + 59) // 60) * 60 if delay else now
    reason = "shadow_or_no_consent" if muted(tx.settings()) else ""
    tx.add(
        "notifications",
        key,
        dict(
            at=now,
            uid=uid,
            site=current["site"],
            scope=current["scope"],
            controller=current.get("controller"),
            incident=incident,
            family=common or current.get("family") or incident,
            event_type=current.get("kind"),
            common=common,
            channel="tray",
            recipient=receiver,
            tray_process=_TRAY_PROCESS,
            promoted=(
                current.get("risk", "R0") > previous.get("risk", "R0")
                or (current.get("mandatory") and not previous.get("mandatory"))
            ),
            kind=kind,
            level=level,
            due=due,
            reason=reason,
            text=_text(current, kind, level, parent=tx.get("incidents", common) if common else None),
            state="suppressed" if reason else "pending",
        ),
    )


def recover_common(tx, parent, now):
    """One recovery for the whole parent, only following an accepted alert."""
    sent = next(
        (
            n
            for n in tx.rows("notifications", incident=parent["incident"], state="sent")
            if n["kind"] == "alert"
        ),
        None,
    )
    if not sent or muted(tx.settings()):
        return
    key = digest(["recovery", parent["incident"], sent["channel"], sent["recipient"]])
    tx.add(
        "notifications",
        key,
        dict(
            sent,
            state="pending",
            kind="recovery",
            at=now,
            due=now,
            reason="",
            tray_process=_TRAY_PROCESS,
            level=0,
            text=_text(dict(sent, at=now), "recovery", 0, parent=parent),
        ),
    )


def _validate(tx, notice, now):
    """Re-check immediately before reserving the one delivery attempt."""
    row = tx.get("watermarks", notice["uid"], {})
    kind = notice["kind"]
    parent = None
    if notice.get("common"):
        parent = tx.get("incidents", notice["incident"], {})
        if kind == "recovery":
            if parent.get("state") != "recovered":
                return "reopened"
        elif parent.get("state", "open") != "open":
            return "no_longer_active"
        # A child may recover or move before the others. Choose a current
        # member, keeping the subject and inspection on the parent.
        for uid in parent.get("members", []):
            candidate = tx.get("watermarks", uid, {})
            if (
                candidate.get("common") == notice["incident"]
                and candidate.get("state") in ("UP", "DOWN")
                and candidate.get("at", 0) <= now <= (candidate.get("deadline") or 0)
                and (kind == "recovery" or not candidate.get("recovered_at"))
            ):
                row = candidate
                break
    if (
        row.get("state") not in ("UP", "DOWN")
        or not row.get("at", 0) <= now <= (row.get("deadline") or 0)
        or row.get("severity") == "stale"
        or (row.get("exclusion") and not notice.get("common"))
        or (row.get("common") or "") != (notice.get("common") or "")
    ):
        return "invalid_or_stale"
    if kind == "recovery":
        if not row.get("recovered_at") or (_subject(row) and _subject(row) != notice["incident"]):
            return "reopened"
    elif _subject(row) != notice["incident"] or (not notice.get("common") and not _level(row)):
        return "no_longer_active"
    work = tx.get("inspections", row.get("inspection"), {})
    if kind == "reminder" and (work.get("state", "open") != "open" or row.get("recovered_at")):
        return "acknowledged"
    if (work.get("snooze_until") or 0) > now and work.get("snooze_kind", "all") in (
        "all",
        notice.get("event_type"),
    ):
        notice["due"] = work["snooze_until"]
        return "snoozed"
    if kind == "alert":
        if (not notice.get("common") and notice.get("event_type") == "STATE_DOWN"
                and notice["level"] >= 3):
            # Warning -> urgent changes the same outage's visible severity.
            # A sent or crash-uncertain dispatch already owns its outage popup.
            # Do not suppress a new incident or the durable stable recovery.
            if any(a["kind"] == "alert" and a.get("event_type") == "STATE_DOWN"
                   and a["level"] >= 3 and a["state"] in ("sending", "sent")
                   for a in tx.rows("notifications", incident=notice["incident"])):
                return "outage_already_notified"
        if not notice.get("common") and _level(row) != notice["level"]:
            # A brief warning can end while a simultaneous risk promotion
            # still requires review. Never render a stale DOWN message.
            if notice["promoted"] and 0 < _level(row) < 3 <= notice["level"]:
                notice["level"] = _level(row)
            else:
                return "changed_level"
        for sent in tx.rows("notifications", uid=notice["uid"], state="sent", since=now - 43200):
            if (
                sent["kind"] != "alert"
                or sent["family"] != notice["family"]
                or sent.get("event_type") != notice.get("event_type")
                or sent["level"] < notice["level"]
                or now - sent["at"] >= 43200
            ):
                continue
            if notice["level"] == 4 and sent["incident"] != notice["incident"]:
                continue
            return "cooldown"
    notice["text"] = _text(row, kind, notice["level"], parent=parent)
    return ""


def _reserve(stability, now):
    batches = defaultdict(list)
    with stability.write() as tx:
        off = muted(tx.settings())
        pending = tx.rows("notifications", state="pending", until=now)
        # Urgent notices supersede an ordinary warning for the same subject.
        seen = set()
        for notice in sorted(pending, key=lambda n: -n["level"]):
            if notice["due"] > now:
                continue
            subject = notice["incident"]
            # Pending alerts belong to the process which observed them. Do
            # not let a new process emit a prior alert or an old unpresented
            # recovery. Scheduled reminders retain their separate live-row
            # checks; a previously sending attempt is never selected here.
            if off:
                reason = "shadow_or_no_consent"
            elif notice["kind"] != "reminder" and notice.get("tray_process") != _TRAY_PROCESS:
                reason = "process_restarted"
            else:
                reason = _validate(tx, notice, now)
            if subject in seen:
                reason = "coalesced"
            if not reason:
                seen.add(subject)
                batches[(notice["site"], notice["level"] == 4)].append(notice)
            state = "sending" if not reason else "pending" if reason == "snoozed" else "suppressed"
            tx.put("notifications", notice["key"], dict(notice, state=state, reason=reason, at=now))
    return batches.values()


def deliver(stability, now, publish, *, publish_connection=None):
    """A crash after reservation never redelivers an uncertain popup."""
    with stability.read() as tx:
        if not tx.rows("notifications", state="pending", until=now, limit=1):
            return
    def publish_if_enabled(callback, value):
        # Reservation and dispatch are distinct. Do not send an already
        # reserved popup if consent was withdrawn while preparing it.
        with stability.read() as tx:
            if muted(tx.settings()):
                return None
        return callback(value) is True

    for batch in _reserve(stability, now):
        ordinary, outcomes = [], []
        for item in batch:
            try:
                # Resolve exact evidence before aggregating. A previously
                # shown Hang can consume only its own Down, never a peer's.
                notice = (_connection_notice(stability, item, now)
                          if publish_connection is not None else None)
                if notice is None:
                    ordinary.append(item)
                else:
                    outcomes.append((item, publish_if_enabled(publish_connection, notice)))
            except Exception:
                outcomes.append((item, False))
        if ordinary:
            text = ordinary[0]["text"]
            if len(ordinary) > 1:
                text += f" 외 {len(ordinary) - 1}건"
            try:
                accepted = publish_if_enabled(publish, text)
            except Exception:
                accepted = False
            outcomes.extend((item, accepted) for item in ordinary)
        with stability.write() as tx:
            for item, accepted in outcomes:
                tx.put(
                    "notifications",
                    item["key"],
                    dict(
                        item,
                        at=now,
                        state="suppressed" if accepted is None else "sent" if accepted else "failed",
                        reason=("shadow_or_no_consent" if accepted is None else
                                "" if accepted else "tray_unavailable"),
                    ),
                )
                if accepted and item["kind"] == "alert":
                    key = digest(["reminder", item["incident"], item["channel"], item["recipient"]])
                    tx.add(
                        "notifications",
                        key,
                        dict(
                            item,
                            at=now + 86400,
                            due=now + 86400,
                            kind="reminder",
                            state="pending",
                            text="",
                            reason="",
                        ),
                    )
