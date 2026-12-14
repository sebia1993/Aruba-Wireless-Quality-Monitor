"""Read-model for a bounded union of verified, scoped operational observations."""
from collections import deque
from collections.abc import Iterable
from dataclasses import dataclass
from itertools import islice
from threading import Lock
import re

from .field_validation import VERSION

_DAY = 86400
_SOURCE_CAP = 512
_WARNING_GROUP_SPAN = 30 * 60
_GROUPABLE_WARNINGS = frozenset(("ap_flap", "ap_down_observed", "rf_congestion"))
_RANKED_WARNINGS = _GROUPABLE_WARNINGS | {"command_isolation", "command_delay"}
_WARNING_SOURCES = frozenset(("inventory", "policy", "command"))
_AP = re.compile(r"[A-Za-z0-9_.-]{1,64}:(?:[0-9a-f]{2}:){5}[0-9a-f]{2}",re.ASCII)
_SLOT = re.compile(r"[A-Za-z0-9_.-]{1,64}",re.ASCII)
_KINDS = {
    "inventory": frozenset(("ap_flap","ap_down_observed","ap_recovered")),
    "owner": frozenset(("ap_owner_change",)),
    "policy": frozenset(("rf_congestion","rf_recovered")),
    "command": frozenset(("command_isolation","command_delay","firmware_change")),
}
_COMMANDS = frozenset((
    "show cpuload","show memory","show ap radio-summary","show ap active details",
    "show ap database","show ap database long","show ap association","show ap bss-table","show version",
))
_NO_COMMAND = frozenset(("firmware_change",))
_STATE = frozenset(("available","partial","unavailable"))


@dataclass(frozen=True)
class TimelineEvent:
    kind: str
    at: int
    controller: str
    physical_ap: str = ""
    command: str = ""
    from_controller: str = ""


@dataclass(frozen=True)
class TimelineSource:
    state: str
    observed_since: int | None
    readings: object


@dataclass
class FirmwareChangeTracker:
    """Confirmed same-host version, never raw CLI, for this collector lifecycle."""
    version: str | None = None
    observed_at: int = -1
    changed_at: int | None = None

    def observe(self, evidence):
        if not isinstance(evidence,tuple) or len(evidence)!=2:
            return False
        version,at=evidence
        if (type(version) is not str or len(version)>32 or not VERSION.fullmatch(version)
                or type(at) is not int or not self.observed_at < at <= 253402300799):
            return False
        modified=self.version is not None and self.version!=version
        self.version,self.observed_at=version,at
        if modified:
            self.changed_at=at
        return modified

    def recent_change(self, at):
        return self.changed_at is not None and self.changed_at <= at < self.changed_at + 86400


class WLCCommandHistory:
    """Process-local facts owned by one authenticated collector lifecycle."""

    def __init__(self):
        self._observations = deque(maxlen=64)
        self._lock = Lock()

    def record(self, kind, at, command=""):
        if (not isinstance(kind, str) or kind not in _KINDS["command"]
                or type(at) is not int or not 0 < at < 253402268400
                or not isinstance(command, str)
                or (command != "" if kind in _NO_COMMAND else command not in _COMMANDS)):
            return
        with self._lock:
            observation = (at, kind, command)
            if observation not in self._observations:
                self._observations.append(observation)

    def source(self, controller, *, now):
        with self._lock:
            observed = sorted(
                (value for value in self._observations if now - _DAY <= value[0] <= now),
                key=lambda value: (-value[0], value[1:]),
            )
        return TimelineSource("partial", None, tuple(
            TimelineEvent(kind, at, controller, command=command) for at, kind, command in observed
        ))


def _safe_ap_label(name):
    return (isinstance(name,str) and 1<=len(name)<=128 and any(c.isalpha() for c in name)
            and all(c.isalnum() or c in " ._-" for c in name)
            and not re.fullmatch(r"[0-9A-Fa-f]{12}",re.sub(r"[ ._-]", "", name)))


def _warning_groups(keys):
    """Group adjacent known records, not presumed uninterrupted incidents.

    Work with the private canonical key and expose only positions into the
    same public result. Never add a stable identity to the payload.
    """
    groups = []
    i = 0
    while i < len(keys):
        first = keys[i]
        end = i + 1
        if first[2] in _GROUPABLE_WARNINGS and first[4]:
            while (end < len(keys) and keys[end][1:] == first[1:]
                   and first[0] - keys[end][0] <= _WARNING_GROUP_SPAN):
                end += 1
        if end - i > 1:
            groups.append({"first": i, "count": end - i})
        i = end
    return groups


def _warning_frequency(keys, coverage, truncated_sources, *, ap_only):
    """Rank positively observed records by local clock-hour, not outages or rates."""
    sources = _WARNING_SOURCES - {"command"} if ap_only else _WARNING_SOURCES
    if truncated_sources & sources:
        return {"state": "withheld", "observed_count": None, "rank": []}
    states = {coverage[name]["state"] for name in sources}
    if states == {"unavailable"}:
        return {"state": "unavailable", "observed_count": None, "rank": []}
    counts = [0] * 24
    for key in keys:
        if key[2] in _RANKED_WARNINGS:
            counts[(key[0] // 3600 + 9) % 24] += 1
    ranked = sorted(range(24), key=lambda hour: (-counts[hour], hour))
    return {
        "state": "observed" if states == {"available"} else "partial",
        "observed_count": sum(counts),
        "rank": [{"hour": hour, "count": counts[hour]} for hour in ranked if counts[hour]],
    }


def operator_event_timeline(*, now, sources, controllers, labels, target_ap="", target_controller="", limit=100):
    """Accept producer-typed evidence only; absence never certifies an outage-free window."""
    if (type(now) is not int or not _DAY<=now<253402268400 or type(limit) is not int or not 1<=limit<=200
            or not isinstance(sources,dict) or not isinstance(labels,dict) or len(labels)>20000
            or type(controllers) not in (set,frozenset,list,tuple) or len(controllers)>128
            or any(not isinstance(slot,str) or not _SLOT.fullmatch(slot) for slot in controllers)):
        raise ValueError("invalid event timeline scope")
    slots=frozenset(controllers)
    if (not isinstance(target_controller,str) or target_controller and target_controller not in slots
            or not isinstance(target_ap,str) or target_ap and
            (not _AP.fullmatch(target_ap) or not _safe_ap_label(labels.get(target_ap)))):
        raise ValueError("unknown event timeline target")
    start=now-_DAY
    by_key={}
    coverage={}
    truncated_sources=set()
    for source, allowed in _KINDS.items():
        feed=sources.get(source)
        if (not isinstance(feed,TimelineSource) or not isinstance(feed.state,str)
                or feed.state not in _STATE or feed.state=="unavailable"
                or not isinstance(feed.readings,Iterable)):
            coverage[source]={"state":"unavailable","observed_since":None}
            continue
        since=feed.observed_since
        since=max(start,since) if type(since) is int and 0<=since<=now else None
        state="available" if feed.state=="available" and since==start else "partial"
        coverage[source]={"state":state,"observed_since":since}
        for i,entry in enumerate(islice(feed.readings,_SOURCE_CAP+1)):
            if i==_SOURCE_CAP:
                coverage[source]["state"]="partial"
                truncated_sources.add(source)
                break
            if (not isinstance(entry,TimelineEvent) or not isinstance(entry.kind,str) or entry.kind not in allowed
                    or type(entry.at) is not int or not (since if since is not None else start)<=entry.at<=now
                    or not isinstance(entry.controller,str) or entry.controller not in slots
                    or not isinstance(entry.physical_ap,str) or not isinstance(entry.command,str)
                    or not isinstance(entry.from_controller,str)):
                continue
            if target_ap and entry.physical_ap!=target_ap:
                continue
            if target_controller and target_controller not in (entry.controller,entry.from_controller):
                continue
            if source=="command":
                if (entry.physical_ap or entry.from_controller or
                        (entry.command!="" if entry.kind in _NO_COMMAND else entry.command not in _COMMANDS)):
                    continue
                label=entry.controller
            else:
                label=labels.get(entry.physical_ap)
                if not _AP.fullmatch(entry.physical_ap) or not _safe_ap_label(label) or entry.command:
                    continue
                if source=="owner":
                    if entry.from_controller not in slots or entry.from_controller==entry.controller:
                        continue
                elif entry.from_controller:
                    continue
            key=(entry.at,source,entry.kind,entry.controller,entry.physical_ap,entry.command,entry.from_controller)
            row={"at":entry.at,"kind":entry.kind,"source":source,"controller":entry.controller,
                 "target_kind":"ap" if entry.physical_ap else "wlc","target":label}
            if entry.command:
                row["command"]=entry.command
            if entry.from_controller:
                row["from_controller"]=entry.from_controller
            by_key[key]=row
    keys=sorted(by_key,key=lambda key:(-key[0],key[1:]))
    truncated=bool(truncated_sources)
    if all(value["state"]=="unavailable" for value in coverage.values()):
        status="unavailable"
    elif truncated or any(value["state"]!="available" for value in coverage.values()):
        status="limited_observation"
    else:
        status="observed_sources"
    return dict(start=start,end=now,tz="KST",field_validated=False,status=status,sources=coverage,
                observed_count=len(keys),truncated=truncated or len(keys)>limit,
                events=[by_key[key] for key in keys[:limit]],
                warning_groups=[] if truncated else _warning_groups(keys[:limit]),
                warning_frequency=_warning_frequency(keys,coverage,truncated_sources,ap_only=bool(target_ap)))
