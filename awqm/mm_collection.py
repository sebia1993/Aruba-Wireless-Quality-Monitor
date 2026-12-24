"""Default-off Desktop MM status queries, separate from the admission probe."""
from dataclasses import dataclass, field
from ipaddress import ip_address
import json
import re
import sqlite3
import time

from .cli_command_keys import MM_QUERY
from .collector import DENIED, UNSUPPORTED
from .hang_role_scope import BUILD, FP
from .hang_roles import RoleHeld, attested_mm_context
from .service_config import safe_path

SWITCHES = "show switches"
VRRP = "show vrrp"
LABELS = {SWITCHES: "관리 WLC", VRRP: "VRRP"}
LIMIT = 64
TIMEOUT = 3
ISOLATED = frozenset(("parse_error", "timeout", "permission_denied", "unsupported", "transport_error"))


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate field")
    return result


@dataclass(frozen=True)
class Grant:
    command: str
    seconds: int
    members: tuple
    expires: int
    self_ip: str | None = None


def _member(command, value):
    if command == SWITCHES and isinstance(value, str) and "%" not in value:
        return str(ip_address(value))
    if command == VRRP and type(value) is int and 1 <= value <= 255:
        return value
    raise ValueError("invalid approved member")


def _grants(root, context, now):
    """Read only local, per-build, per-command, expiring approvals. No HTTP override."""
    path = safe_path(root, "config/mm-collection.json")
    with path.open("rb") as stream:
        raw = stream.read(65537)
    if len(raw) > 65536:
        raise ValueError("oversize approval")
    doc = json.loads(raw, object_pairs_hook=_unique)
    if (set(doc) != {"version", "nodes"} or type(doc["version"]) is not int or doc["version"] != 1
            or not isinstance(doc["nodes"], list) or len(doc["nodes"]) > LIMIT):
        raise ValueError("invalid approval")
    found = {}
    for row in doc["nodes"]:
        if (set(row) != {"ip", "fingerprint", "approved_build", "expires_at", "commands"}
                or not FP.fullmatch(row["fingerprint"]) or not BUILD.fullmatch(row["approved_build"])
                or type(row["expires_at"]) is not int or not isinstance(row["commands"], dict)):
            raise ValueError("invalid identity")
        scope = (_member(SWITCHES, row["ip"]), row["fingerprint"], row["approved_build"])
        if scope in found:
            raise ValueError("duplicate approval")
        found[scope] = grants = []
        for name, spec in row["commands"].items():
            if (name not in LABELS or set(spec) != {"seconds", "members"}
                    or type(spec["seconds"]) is not int or not 120 <= spec["seconds"] <= 300
                    or not isinstance(spec["members"], list) or not 1 <= len(spec["members"]) <= LIMIT):
                raise ValueError("invalid command")
            members = tuple(_member(name, value) for value in spec["members"])
            if len(set(members)) != len(members) or scope[0] in members:
                raise ValueError("invalid members")
            grants.append(Grant(name, spec["seconds"], members, row["expires_at"],
                                scope[0] if name == SWITCHES else None))
    selected = found.get(context)
    if selected and now >= selected[0].expires:
        return "expired", ()
    if not selected:
        return "unconfigured", ()
    return "enabled", tuple(selected)


def approved(root, session, now):
    if root is None:
        return "unconfigured", ()
    try:
        context = attested_mm_context(session)
        if not context:
            return "unverified", ()
        return _grants(root, context, now)
    except FileNotFoundError:
        return "unconfigured", ()
    except (OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError, sqlite3.Error):
        return "invalid", ()


def _parse_switches_multicolumn(raw_lines, grant, *, self_status=None, membership=None):
    """Parse ArubaOS multi-column `show switches` output including Type (conductor/standby/MD)."""
    lines = [line.rstrip() for line in raw_lines if line.strip()]
    if not lines:
        return "parse_error", ()
    # Skip optional title banner (e.g. "All Switches" followed by "------------").
    idx = 0
    if lines[idx].strip().lower() == "all switches":
        idx += 1
        if idx < len(lines) and re.fullmatch(r"-+", lines[idx].strip()):
            idx += 1
    if idx >= len(lines):
        return "parse_error", ()
    header_line = lines[idx]
    header_lower = header_line.lower()
    if "ip address" not in header_lower or "status" not in header_lower:
        return "parse_error", ()
    idx += 1
    spans = None
    if idx < len(lines) and re.fullmatch(r"[\s-]+", lines[idx]) and "-" in lines[idx]:
        dash_spans = [m.span() for m in re.finditer(r"-+", lines[idx])]
        # Extend each column span to the start of the next column (or end of line)
        # so values slightly wider than the dash header still slice cleanly.
        spans = [
            (start, dash_spans[i + 1][0] if i + 1 < len(dash_spans) else None)
            for i, (start, _) in enumerate(dash_spans)
        ]
        idx += 1
    if spans is None:
        return "parse_error", ()
    col_names = [header_line[s:e].strip().lower() for s, e in spans]
    ip_col = next((i for i, c in enumerate(col_names) if c == "ip address"), None)
    status_col = next((i for i, c in enumerate(col_names) if c == "status"), None)
    type_col = next((i for i, c in enumerate(col_names) if c == "type"), None)
    if len(col_names) != len(set(col_names)) or ip_col is None or status_col is None:
        return "parse_error", ()
    data_lines = lines[idx:]
    infrastructure_limit = 2 if grant.self_ip is not None and type_col is not None else int(grant.self_ip is not None)
    if not 1 <= len(data_lines) <= LIMIT + infrastructure_limit + 1:
        return "parse_error", ()
    has_total = data_lines[-1].strip().startswith("Total ")
    if has_total:
        footer = " ".join(data_lines.pop().split()).replace(": ", ":")
        if footer != "Total Switches:" + str(len(data_lines)):
            return "parse_error", ()
    if not 1 <= len(data_lines) <= LIMIT + infrastructure_limit:
        return "parse_error", ()
    result = {}
    seen = set()
    self_role = peer_role = None
    typed_members = True
    for line in data_lines:
        s_ip, e_ip = spans[ip_col]
        s_st, e_st = spans[status_col]
        ip_val = line[s_ip:e_ip].strip()
        st_val = line[s_st:e_st].strip().upper()
        if not ip_val or st_val not in ("UP", "DOWN"):
            return "parse_error", ()
        member = _member(SWITCHES, ip_val)
        if member in seen:
            return "parse_error", ()
        seen.add(member)
        role = ""
        if type_col is not None:
            s_ty, e_ty = spans[type_col]
            role = line[s_ty:e_ty].strip().lower()
        if member == grant.self_ip:
            if st_val == "UP" and role in {"conductor", "standby"}:
                self_role = role
            continue
        if (grant.self_ip is not None and role in {"conductor", "standby"}
                and member not in grant.members):
            if peer_role is not None:
                return "parse_error", ()
            # HA peer is infrastructure, never a member or independent role evidence.
            peer_role = role
            continue
        if member not in grant.members:
            return "parse_error", ()
        typed_members = typed_members and role == "md"
        result[member] = {"member": member, "state": st_val}

    if not result and self_role is None:
        return "parse_error", ()
    rows = tuple(result.get(key, {"member": key, "state": "UNKNOWN"}) for key in grant.members)
    status = "parsed" if len(result) == len(rows) else "partial"
    if self_role is not None and self_status is not None:
        self_status.update(role=self_role)
    # Keep legacy status display, but do not derive an area from an untyped or
    # uncounted listing. A counted list can be complete even if fewer than
    # all approved addresses appear; the diagnostics retain UNKNOWN for those.
    if (membership is not None and has_total and self_role and result
            and typed_members and peer_role != self_role):
        membership.update(members=tuple(result))
    return status, rows


def parse_status(grant, reply, *, self_status=None, membership=None):
    """Bounded, literal table contract. Never infer a missing or ambiguous state."""
    name, ev = grant.command, reply.evidence
    text = reply.text
    if (ev.command_key != name or ev.source != "ssh" or ev.sequence is None
            or ev.prompt_status != "matched" or ev.echo_status == "mismatch"
            or ev.received_bytes is None or not 0 < ev.received_bytes <= 65536
            or not isinstance(text, str) or not 0 < len(text) <= 65536 or "\ufffd" in text):
        return "parse_error", ()
    if DENIED.search(text):
        return "permission_denied", ()
    if UNSUPPORTED.search(text):
        return "unsupported", ()
    raw_lines = text.splitlines()
    lines = [" ".join(line.split()) for line in raw_lines if line.strip()]
    switches = name == SWITCHES
    header = "IP Address Status" if switches else "VRID State Admin State"
    if switches and (not lines or lines[0] != header):
        # Ambiguous echo or paged captures may illuminate diagnostics but do
        # not authorize removing a member from the last verified area.
        roster = membership if ev.echo_status == "matched" and not ev.pager_break_offsets else None
        return _parse_switches_multicolumn(raw_lines, grant, self_status=self_status, membership=roster)
    if not 2 <= len(lines) <= LIMIT + 3 or lines[0] != header:
        return "parse_error", ()
    if re.fullmatch(r"-+(?: -+){1,2}", lines[1]):
        del lines[1]
    if lines[-1].startswith("Total "):
        prefix = "Total Switches:" if switches else "Total VRIDs:"
        footer = lines.pop().replace(": ", ":")
        if footer != prefix + str(len(lines) - 1):
            return "parse_error", ()
    result = {}
    for line in lines[1:]:
        cells = line.split()
        if len(cells) != (2 if switches else 3):
            return "parse_error", ()
        if switches:
            member = _member(name, cells[0])
            status = cells[1].upper()
            if status not in ("UP", "DOWN"):
                return "parse_error", ()
            row = {"member": member, "state": status}
        else:
            if not re.fullmatch(r"[1-9][0-9]{0,2}", cells[0]):
                return "parse_error", ()
            member = _member(name, int(cells[0]))
            state, admin = cells[1].upper(), cells[2].upper()
            if state not in ("MASTER", "BACKUP", "INIT") or admin not in ("ENABLED", "DISABLED", "UP", "DOWN"):
                return "parse_error", ()
            row = {"member": member, "state": state, "admin": admin}
        if member not in grant.members or member in result:
            return "parse_error", ()
        result[member] = row
    if not result:
        return "parse_error", ()
    rows = tuple(result.get(key, {"member": key, "state": "UNKNOWN"}) for key in grant.members)
    return ("parsed" if len(result) == len(rows) else "partial"), rows


@dataclass
class MMCollection:
    """One optional command per spare round. A failure isolates only that command."""
    grants: tuple = ()
    records: dict = field(default_factory=dict)
    next_mono: dict = field(default_factory=dict)
    details: dict = field(default_factory=dict)
    area_roster: dict | None = None
    _area_continuity: object = field(default_factory=object, repr=False)

    def configure(self, root, session, now, *, cadence=60):
        status, grants = approved(root, session, now)
        if grants != self.grants:
            self.grants = grants
            self.records.clear()
            self.next_mono.clear()
            self.details.clear()
            self.area_roster = None
            self._area_continuity = object()
            for index, item in enumerate(grants):
                due = now + index * cadence
                self.records[item.command] = dict(
                    command=item.command, label=LABELS[item.command], status="not_run", rows=None,
                    last_attempt_at=None, last_success_at=None, next_due_at=due, scheduled_at=due,
                    period_seconds=item.seconds, attempted_in_run=False, success_in_run=False)
        return status

    def due(self, mono):
        eligible = [g for g in self.grants if self.records[g.command]["status"] not in ISOLATED
                    and self.next_mono.get(g.command, 0) <= mono]
        return min(eligible, key=lambda g: self.next_mono.get(g.command, 0), default=None)

    def run(self, grant, session, *, wall=time.time, clock=time.monotonic):
        name = grant.command
        start = wall()
        self.next_mono[name] = clock() + grant.seconds
        rows = ()
        self_status = {}
        membership = {}
        if name == SWITCHES:
            self.area_roster = None
        try:
            reply = session.run_response(name, target=MM_QUERY, timeout=TIMEOUT, idle_timeout=TIMEOUT)
        except RoleHeld:
            return False
        except Exception as exc:
            diag = getattr(exc, "diagnostics", None)
            reason = (getattr(diag, "structure", None) or {}).get("collection_status")
            status = "timeout" if isinstance(exc, TimeoutError) or reason == "timeout" else "transport_error"
        else:
            try:
                status, rows = parse_status(grant, reply, self_status=self_status, membership=membership)
            except (ValueError, TypeError, AttributeError):
                status = "parse_error"
        end = wall()
        if membership and end < grant.expires:
            self.area_roster = {
                **membership, "observed_at": end,
                "continuity": self._area_continuity,
                "valid_until": min(grant.expires, end + grant.seconds),
                # Not every registered WLC was approved for this observer.
                # Only a complete counted answer can prove omission, and
                # observed DOWN proves membership just like observed UP.
                "approved": grant.members,
                "states": {r["member"]: r["state"] for r in rows if r["member"] in membership["members"]},
            }
        elif name == SWITCHES:
            self._area_continuity = object()
        record = self.records[name]
        self.details.pop(name, None)
        record.update(status=status, last_attempt_at=start, attempted_in_run=True,
                      next_due_at=None if status in ISOLATED else start + grant.seconds,
                      rows=sum(row["state"] != "UNKNOWN" for row in rows) if rows else None,
                      omitted_rows=sum(row["state"] == "UNKNOWN" for row in rows) if rows else None)
        if status == "parsed":
            record.update(last_success_at=end, success_in_run=True, scheduled_at=start + grant.seconds)
        if rows:
            self.details[name] = {"observed_at": end, "rows": rows}
            if self_status and end < grant.expires:
                self.details[name]["self_status"] = {
                    **self_status, "valid_until": min(grant.expires, end + grant.seconds),
                }
        return status in ("timeout", "transport_error")
