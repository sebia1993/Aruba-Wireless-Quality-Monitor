"""Protected, declarative site evidence for counted AOS association-failure tables."""
from dataclasses import replace
from hashlib import sha256
import hmac
import ipaddress
import json
import os
import re
import secrets
import sqlite3
from threading import RLock
import time
from uuid import uuid4

from .aos8 import ParseError, cleaned, mac, norm, table
from .cli_command_keys import HANG_FAILURE_COMMANDS, HANG_FAILURE_PROBE
from .collector import DENIED, UNSUPPORTED
from .hang_observations import BSS, source_frame
from .hang_optional import (Approval, CANDIDATE, COMMON, NOISE, EligibilityLost, ExecutedTargetTimeout,
                            FailureRow, FailureTable, verified_failure_request)
from .hang_roles import confirmed_md
from .service_config import safe_path


MANIFEST = "config/hang-failure-scopes.json"
SETTINGS = "config/hang-failure-opt-in.json"
LATCHES = "data/hang-failure-demotions.json"
LOCK = RLock()
CHECKS = {"read_only", "target_comparison", "complete_footer", "output_scope", "row_identity",
          "reason_mapping", "timing_and_load", "current_owner_bssid"}
COLUMNS = {"ap_name", "bssid", "client_mac", "reason", "ssid", "idle_seconds", "failure_count", "event_id"}
REQUIRED = {"ap_name", "bssid", "client_mac", "reason", "ssid"}


def _read(root, name):
    path = safe_path(root,name)
    try:
        with path.open("rb") as source:
            raw = source.read(262145)
    except FileNotFoundError:
        return {}
    if len(raw) > 262144:
        raise ValueError("HANG_SITE_FILE_TOO_LARGE")
    doc = json.loads(raw)
    if not isinstance(doc,dict):
        raise ValueError("HANG_SITE_DOCUMENT_INVALID")
    return doc


def _replace(root, name, value):
    path = safe_path(root,name)
    path.parent.mkdir(parents=True,exist_ok=True)
    tmp = safe_path(root,name+"."+uuid4().hex+".tmp")
    try:
        with tmp.open("x", encoding="utf-8") as f:
            json.dump(value,f,ensure_ascii=False,allow_nan=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp,path)
    finally:
        tmp.unlink(missing_ok=True)


def _label(value, size=128):
    return isinstance(value,str) and 0 < len(value) <= size and value.strip() == value and value.isprintable()


def _parse_profiles(root):
    data = _read(root, MANIFEST)
    if not data:
        return {}
    if (set(data) != {"version","nodes"} or type(data["version"]) is not int or data["version"] not in (1,2)
            or not isinstance(data["nodes"],list) or len(data["nodes"]) > 64):
        raise ValueError("HANG_SITE_MANIFEST_INVALID")
    output = {}
    required = {"owner","fingerprint","account","model","build","scope","revision","approved_utc","expires_utc",
                "checks","physical_aps_compared","bulk_syntax","targeted_syntax","mac_syntax","quoted_names",
                "idle_recurrence","count_recurrence","title","footer_label","columns","reasons"}
    if data["version"] == 2:
        required.add("approved_target_aps")
    for row in data["nodes"]:
        if not isinstance(row,dict) or set(row) != required:
            raise ValueError("HANG_SITE_SCOPE_INVALID")
        owner = str(ipaddress.ip_address(row["owner"]))
        if data["version"] == 2:
            targets = row["approved_target_aps"]
            if (not isinstance(targets,list) or len(targets)>256
                    or any(type(ap) is not str or not re.fullmatch(
                        r"[A-Za-z0-9_.-]{1,64}:(?:[0-9a-f]{2}:){5}[0-9a-f]{2}",ap,flags=re.ASCII)
                        or int(ap.rsplit(":",6)[-6],16)&1 for ap in targets)
                    or len(set(targets))!=len(targets)
                    or bool(row["targeted_syntax"])!=bool(targets)):
                raise ValueError("HANG_SITE_TARGET_SCOPE_INVALID")
        labels = ("account","model","build","scope","revision","title","footer_label")
        flags = ("mac_syntax","quoted_names","idle_recurrence","count_recurrence")
        if (owner in output or not all(_label(row[k]) for k in labels) or not all(type(row[k]) is bool for k in flags)
                or not re.fullmatch(r"SHA256:[A-Za-z0-9+/]{43}",row["fingerprint"])
                or not re.fullmatch(r"8\.\d+\.\d+\.\d+",row["build"])
                or type(row["approved_utc"]) is not int or type(row["expires_utc"]) is not int
                or not 0 < row["approved_utc"] < row["expires_utc"] or not isinstance(row["checks"],dict)
                or set(row["checks"]) != CHECKS or not all(v is True for v in row["checks"].values())):
            raise ValueError("HANG_SITE_PROOF_INVALID")
        for k in ("bulk_syntax","targeted_syntax"):
            if row[k] not in ("",*HANG_FAILURE_COMMANDS):
                raise ValueError("HANG_SITE_SYNTAX_INVALID")
        if (not (row["bulk_syntax"] or row["targeted_syntax"]) or type(row["physical_aps_compared"]) is not int
                or row["physical_aps_compared"] < (2 if row["bulk_syntax"] else 1)):
            raise ValueError("HANG_SITE_TARGET_COMPARISON_REQUIRED")
        cols, reasons = row["columns"], row["reasons"]
        if (not isinstance(cols,dict) or not REQUIRED <= cols.keys() <= COLUMNS
                or not all(_label(v,64) for v in cols.values()) or len({norm(v) for v in cols.values()}) != len(cols)
                or (row["idle_recurrence"] and "idle_seconds" not in cols)
                or (row["count_recurrence"] and "failure_count" not in cols)
                or not isinstance(reasons,dict) or not 1 <= len(reasons) <= 128
                or not all(_label(k) and v in (CANDIDATE | COMMON | NOISE) for k,v in reasons.items())):
            raise ValueError("HANG_SITE_SCHEMA_INVALID")
        output[owner] = {**row,"owner":owner}
    return output


def _profiles(root):
    try:
        return _parse_profiles(root)
    except (TypeError, KeyError) as exc:
        raise ValueError("HANG_SITE_SCOPE_INVALID") from exc


def _tag(p):
    # Every change of scope, field mapping or approval invalidates existing opt-ins.
    return sha256(json.dumps(p,sort_keys=True,ensure_ascii=False).encode()).hexdigest()


def _options(root, p):
    setting = _read(root,SETTINGS).get(p["owner"],{})
    return setting if isinstance(setting,dict) and setting.get("tag") == _tag(p) else {}


def node_setting(root, owner):
    with LOCK:
        p = _profiles(root).get(str(ipaddress.ip_address(owner)))
        active = p is not None and p["approved_utc"] <= time.time() < p["expires_utc"]
        setting = _options(root,p) if active else {}
        return dict(bulk_supported=bool(active and p["bulk_syntax"]),
                    targeted_supported=bool(active and p["targeted_syntax"] and p.get("approved_target_aps")),
                    bulk_opt_in=setting.get("bulk") is True, targeted_opt_in=bool(active and p.get("approved_target_aps") and setting.get("targeted") is True),
                    targeted_scope_required=bool(active and p["targeted_syntax"] and not p.get("approved_target_aps")))


def node_demotion(root, owner):
    with LOCK:
        owner = str(ipaddress.ip_address(owner))
        p = _profiles(root).get(owner)
        row = _read(root,LATCHES).get(owner)
        if (not p or not isinstance(row,dict) or row.get("tag") != _tag(p)
                or row.get("reason") not in {"SCOPE_OR_COST_UNVERIFIED","FAILURE_TABLE_AMBIGUOUS",
                                             "FAILURE_IDENTITY_HISTORY_FULL","FAILURE_TABLE_UNAVAILABLE"}
                or type(row.get("utc")) is not int):
            return dict(demoted=False,reason=None,at_utc=None)
        return dict(demoted=True,reason=row["reason"],at_utc=row["utc"])


def set_node_opt_in(root, owner, *, bulk, targeted):
    with LOCK:
        if type(bulk) is not bool or type(targeted) is not bool:
            raise ValueError("HANG_SITE_OPT_IN_INVALID")
        owner = str(ipaddress.ip_address(owner))
        supported = node_setting(root,owner)
        if (bulk and not supported["bulk_supported"]) or (targeted and not supported["targeted_supported"]):
            raise ValueError("HANG_SITE_NOT_QUALIFIED")
        p = _profiles(root).get(owner)
        settings = _read(root,SETTINGS)
        if p and (bulk or targeted):
            prior = _options(root,p)
            epoch = prior.get("epoch") if prior.get("bulk") is bulk and prior.get("targeted") is targeted else None
            settings[owner] = {"tag":_tag(p),"bulk":bulk,"targeted":targeted,"epoch":epoch or uuid4().hex}
        else:
            settings.pop(owner,None)
        _replace(root,SETTINGS,settings)
        return node_setting(root,owner)


class SiteFailureAdapter:
    def __init__(self, root, store, site, targets, policy):
        self.root, self.store, self.site, self.targets, self.policy = root,store,site,targets,policy
        self.salt = secrets.token_bytes(32)
        self.local_demotion = set()

    def approval(self, owner):
        # Invalid optional configuration revokes optional admission, never
        # interrupts passive collection or exposes the malformed contents.
        try:
            return self._approval(owner)
        except (OSError,ValueError):
            return None

    def _approval(self, owner):
        with LOCK:
            p = _profiles(self.root).get(owner)
            if not p or not p["approved_utc"] <= time.time() < p["expires_utc"]:
                return None
            s = _options(self.root,p)
            # Unreadable demotion evidence cannot grant optional dispatch.
            latch = _read(self.root,LATCHES).get(owner)
            if latch is not None and not isinstance(latch,dict):
                raise ValueError("HANG_SITE_DEMOTION_INVALID")
            return Approval(owner, p["fingerprint"], p["build"], p["scope"], _tag(p), p["expires_utc"],
                            bool(p["bulk_syntax"]),bool(p["targeted_syntax"] and p.get("approved_target_aps")),s.get("bulk") is True,
                            bool(p.get("approved_target_aps") and s.get("targeted") is True),p["idle_recurrence"],p["count_recurrence"],
                            p["bulk_syntax"],p["targeted_syntax"],p["mac_syntax"],p["quoted_names"],
                            s.get("epoch",""),tuple(p.get("approved_target_aps",())))

    def supported_steps(self, approval):
        return {"targeted_failure"} if approval.targeted else set()

    def demote(self, owner, rev, reason):
        with LOCK:
            self.local_demotion.add((owner,rev))
            data = _read(self.root,LATCHES)
            data[owner] = dict(tag=rev,reason=reason,utc=int(time.time()))
            _replace(self.root,LATCHES,data)

    def is_demoted(self, owner, rev):
        with LOCK:
            try:
                row=_read(self.root,LATCHES).get(owner)
                if row is not None and not isinstance(row,dict):
                    return True
                return (owner,rev) in self.local_demotion or (row or {}).get("tag")==rev
            except (OSError,ValueError):
                return True

    def verified_build(self, worker):
        proof = confirmed_md(worker.session)
        if not proof:
            return None
        try:
            row = _profiles(self.root).get(proof[0])
        except (OSError,ValueError):
            return None
        if row is None or row["fingerprint"] != proof[1]:
            return None
        shell = getattr(worker.session,"source",worker.session)
        client = getattr(getattr(shell,"transport",None),"client",None)
        transport = client.get_transport() if client else None
        version = worker.outcomes.get("show version")
        if (not transport or not transport.is_authenticated() or transport.get_username() != row["account"]
                or getattr(shell,"no_paging_status",None) != "completed_no_error"
                or not version or version.status != "success" or version.generation != worker.generation
                or not 0 <= worker.wall()-version.observed_at <= 660 or version.data != (row["model"],row["build"])):
            return None
        return row["build"]

    def _bss(self,worker):
        reading = worker.outcomes.get(BSS)
        if reading is None:
            return {}
        owner = self.targets[worker.controller]
        frame = source_frame(self.site,owner,worker,reading,self.policy(),int(worker.wall()),None)
        if not frame.complete:
            return {}
        return {key:v for key,v in frame.aps.items() if v.up and not v.excluded and v.members is not None}

    def current_bssids(self, worker):
        return {(ap,radio,bss):True for ap,v in self._bss(worker).items() for radio,bss in v.members}

    def packet_impact_bindings(self,worker,ap):
        """Existing BSS evidence only; stock adapter does not enable packet reads."""
        from .hang_observations import ACTIVE,INVENTORY
        generation=worker.generation
        frames=tuple(worker.outcomes.get(cmd) for cmd in (BSS,ACTIVE,INVENTORY))
        if any(frame is None for frame in frames):
            return ()
        entry=self._bss(worker).get(ap)
        if entry is None or not entry.members:
            return ()
        axes={radio:(band,channel) for radio,band,channel in entry.radios}
        pairs={}
        for row in frames[0].data:
            if row.get("ap_name")!=entry.name or row.get("service") is not True:
                continue
            bssid=row.get("bssid");ssid=row.get("ssid")
            matches=[radio for radio,mac in entry.members if mac==bssid]
            if len(matches)!=1 or type(ssid) is not str or not ssid:
                continue
            radio=matches[0];axis=axes.get(radio)
            if axis!=(row.get("band"),row.get("channel")) or bssid in pairs:
                return ()
            pairs[bssid]=(radio,axis[0],ssid,bssid,axis[1])
        if (worker.generation!=generation or any(worker.outcomes.get(cmd) is not frame
                for cmd,frame in zip((BSS,ACTIVE,INVENTORY),frames,strict=True))
                or set(pairs)!={mac for _,mac in entry.members}):
            return ()
        return tuple(pairs.values())

    def bulk_scope_ready(self,worker):
        return bool(self._bss(worker))

    def packet_incident_transition(self, owner, ap, session, previous, current, *, require_operator_close=True):
        return self.store.hang.packet_incident_transition(owner,ap,session,previous,current,
            require_operator_close=require_operator_close)

    def open_targets(self, owner):
        return {s["ap_key"] for s in self.store.hang.open_states() if s["owner_wlc_ip"] == owner}

    def _target_is_approved(self,approval,ap):
        return bool(approval and approval.targeted and approval.target_opt_in and type(ap) is str
                    and ap.startswith(self.site+":") and ap in approval.approved_target_aps)

    def target_permits(self, worker, incident, ap, step, session):
        if step != "targeted_failure":
            return False
        owner = self.targets[worker.controller]
        approval = self.approval(owner)
        if not self._target_is_approved(approval,ap):
            return False
        row = self.store.hang.ap_summary(ap)
        return bool(row and row["active_incident_id"] == incident and row["session_gen"] == session
                    and row["owner_wlc_ip"] == owner and self.target_result_permits(worker,ap))

    def _target_connection_clear(self,owner,controller,session,ap,now):
        """Use only committed exact same-owner/session Down; never request it."""
        from .ap_stability_store import digest
        ledger = getattr(self.store,"stability",None)
        if ledger is None:
            return True
        approval = self.approval(owner)
        if not self._target_is_approved(approval,ap):
            return False
        try:
            regular = getattr(ledger, "regular_snapshot", None)
            if regular is not None:
                return not regular.confirmed_down(self.site, owner, controller, session, ap, now, approval.key)
            if not ledger.enabled:
                return True
            with ledger.read() as tx:
                policy = tx.settings()
                if not policy["enabled"]:
                    return True
                mark = tx.get("watermarks",ap,{})
                since,deadline = mark.get("first_down"),mark.get("deadline")
                if (mark.get("state")!="DOWN" or mark.get("trusted") is not True
                        or mark.get("service")!="service" or mark.get("site")!=self.site
                        or mark.get("controller")!=controller or mark.get("generation")!=session
                        or mark.get("epoch")!=digest([owner,approval.key])
                        or mark.get("kind")!="STATE_DOWN" or not mark.get("incident")
                        or type(since) is not int or type(deadline) is not int
                        or not policy.get("analysis_since",0)<=since<=now<=deadline
                        or not any(x["site"]==mark.get("site") and x["scope"]==mark.get("scope")
                                   and controller in x["controllers"] for x in policy["scopes"])):
                    return True
                starts=tx.rows("events",uid=ap,incident=mark["incident"],controller=controller,
                    since=since,until=since,kind="STATE_DOWN",limit=2)
                return not (len(starts)==1 and starts[0].get("segment")==mark.get("segment")
                    and type(starts[0].get("weight")) is int and starts[0]["weight"]==1)
        except (OSError,sqlite3.Error):
            # An enabled ledger that cannot be verified cannot grant additional work.
            return False

    def target_result_permits(self,worker,ap):
        owner = self.targets[worker.controller]
        approval=self.approval(owner)
        if not self._target_is_approved(approval,ap):
            return False
        session=f"{worker.instance_id}:{worker.generation}"
        row=self.store.hang.ap_summary(ap)
        if (not row or not row.get("active_incident_id") or row.get("session_gen")!=session
                or row.get("owner_wlc_ip")!=owner or ap not in self.open_targets(owner)):
            return False
        scope=self._bss(worker)
        if ap not in scope:
            return False
        if not approval.mac_syntax and (not scope[ap].name
                or sum(v.name.casefold()==scope[ap].name.casefold() for v in scope.values())!=1):
            return False
        return self._target_connection_clear(owner,worker.controller,session,ap,int(worker.wall()))

    def target_hold_reason(self,worker,proof,ap):
        """Privacy-safe passive status, also when no incident has been queued."""
        policy=self.policy()
        if not policy.enabled or not policy.allow_targeted_detail:
            return "INVESTIGATION_DISABLED"
        if not proof or len(proof)!=2 or proof[0]!=self.targets[worker.controller]:
            return "TARGET_SCOPE_UNVERIFIED"
        try:
            approval=self._approval(proof[0])
        except (OSError,ValueError):
            return "TARGET_SCOPE_UNVERIFIED"
        if not approval or ap not in approval.approved_target_aps:
            return "TARGET_AP_APPROVAL_REQUIRED"
        if not approval.targeted or not approval.targeted_syntax or not approval.target_opt_in:
            return "TARGET_COMMAND_UNSUPPORTED"
        if (approval.path(policy,proof,self.verified_build(worker),worker.wall(),
                self.is_demoted(proof[0],approval.revision))=="PATH_C_PASSIVE_ONLY"):
            return "TARGET_SCOPE_UNVERIFIED"
        scope=self._bss(worker)
        if (ap not in scope or not approval.mac_syntax and (not scope[ap].name
                or sum(v.name.casefold()==scope[ap].name.casefold() for v in scope.values())!=1)):
            return "TARGET_SCOPE_UNVERIFIED"
        if not self._target_connection_clear(proof[0],worker.controller,
                f"{worker.instance_id}:{worker.generation}",ap,int(worker.wall())):
            return "TARGET_CONNECTION_HOLD"
        return None

    def target_frame_permits(self,frame,ap):
        approval=self.approval(frame.owner)
        controllers=[name for name,owner in self.targets.items() if owner==frame.owner]
        if not self._target_is_approved(approval,ap) or len(controllers)!=1:
            return False
        row=self.store.hang.ap_summary(ap)
        return bool(row and row.get("active_incident_id") and row.get("session_gen")==frame.session
            and row.get("owner_wlc_ip")==frame.owner and self._target_connection_clear(
                frame.owner,controllers[0],frame.session,ap,frame.utc))

    def verified_ap_name(self, worker, ap):
        value = self._bss(worker).get(ap)
        return value.name if value else None

    def has_prior_packet_activity(self, owner, ap, session):
        # The field manifest attests only failure-table semantics.
        return False

    def read_verified(self, worker, step, target, timeout, *, wire_command):
        from .ssh_shell import DispatchedProbeTimeout, ShellError
        owner = self.targets[worker.controller]
        proof=confirmed_md(worker.session)
        try:
            p = _profiles(self.root).get(owner)
        except (OSError,ValueError):
            raise EligibilityLost("HANG_SITE_APPROVAL_REQUIRED") from None
        approval = self.approval(owner)
        bulk = step == "bulk_failure"
        if not p or not approval or _tag(p) != approval.revision or step not in {"bulk_failure","targeted_failure"}:
            raise EligibilityLost("HANG_SITE_APPROVAL_REQUIRED")
        policy, build = self.policy(), self.verified_build(worker)
        path = approval.path(policy, proof, build, worker.wall(),
                             self.is_demoted(owner,approval.revision))
        if ((bulk and path != "PATH_A_BULK_FAIL") or (not bulk and (path == "PATH_C_PASSIVE_ONLY"
                or not policy.allow_targeted_detail or not approval.target_opt_in
                or not self.target_result_permits(worker,target)))):
            raise EligibilityLost("HANG_SITE_APPROVAL_REQUIRED")
        scope = self._bss(worker)
        if (bulk and not scope) or (not bulk and target not in scope):
            raise EligibilityLost("HANG_CURRENT_BSSID_UNAVAILABLE")
        base = p["bulk_syntax"] if bulk else p["targeted_syntax"]
        session = f"{worker.instance_id}:{worker.generation}"
        try:
            expected = (verified_failure_request(base) if bulk else
                verified_failure_request(base,wired_mac=":".join(target.rsplit(":",6)[-6:]),mac_syntax=True)
                if approval.mac_syntax else verified_failure_request(base,ap_name=scope[target].name,
                    quoted_names=approval.quoted_names))
        except (KeyError,ValueError):
            raise EligibilityLost("HANG_SITE_TARGET_SCOPE_INVALID") from None
        if (wire_command != expected or (not bulk and not self.target_result_permits(worker,target))
                or self.approval(owner)!=approval or self.policy()!=policy
                or confirmed_md(worker.session)!=proof or self.verified_build(worker)!=build
                or (bulk and self.is_demoted(owner,approval.revision))):
            raise EligibilityLost("HANG_SITE_TARGET_SCOPE_INVALID")
        try:
            reply = worker.session.run_response(base,target=(HANG_FAILURE_PROBE,wire_command),
                                                timeout=timeout,idle_timeout=min(10,timeout))
        except DispatchedProbeTimeout as exc:
            if not bulk and target and self.approval(owner) == approval and self.policy() == policy and self.target_result_permits(worker,target):
                raise ExecutedTargetTimeout(f"{session}:{exc.sequence}",target,session) from None
            raise OSError("HANG_FAILURE_TABLE_TRANSPORT") from None
        except ShellError:
            raise OSError("HANG_FAILURE_TABLE_TRANSPORT") from None
        if (self.approval(owner) != approval or confirmed_md(worker.session) != proof or self.policy() != policy
                or self.verified_build(worker) != build or (bulk and self.is_demoted(owner,approval.revision))
                or (not bulk and not self.target_result_permits(worker,target))):
            raise EligibilityLost("HANG_SITE_APPROVAL_REQUIRED")
        ev, body = reply.evidence, reply.text
        out = FailureTable(owner,session,approval.scope,f"{session}:{ev.sequence}",int(worker.wall()),
                           (ev.elapsed_ms or 0)/1000,ev.received_bytes or 0,0,(),target=target)
        if DENIED.search(body):
            raise PermissionError("HANG_COMMAND_DENIED")
        if (ev.sequence is None or ev.elapsed_ms is None or ev.received_bytes is None or ev.command_key != base
                or ev.source != "ssh" or ev.no_paging_status != "completed_no_error" or ev.prompt_status != "matched"
                or ev.echo_status == "mismatch" or ev.pager_break_offsets or UNSUPPORTED.search(body)):
            return replace(out,status="incomplete")
        if (out.byte_count > policy.bulk_fail_max_bytes or out.duration > policy.bulk_fail_max_sec
                or len(body) > policy.bulk_fail_max_bytes or body.count("\n") > policy.bulk_fail_max_rows + 16):
            return replace(out,status="over_budget")
        try:
            rows = self._decode(worker,p,body)
        except (ValueError,ParseError):
            return replace(out,status="incomplete")
        return replace(out,row_count=len(rows),rows=tuple(rows))

    def _decode(self, worker, p, body):
        columns = {k:norm(v) for k,v in p["columns"].items()}
        footer = re.escape(p["footer_label"]) + r"\s*(\d+)"
        lines = [line for line in cleaned(body).splitlines() if line.strip()]
        if (not lines or norm(lines[0]) != norm(p["title"]) or not re.fullmatch(footer,lines[-1].strip(),re.I)):
            raise ValueError("HANG_SITE_SCOPE_CHANGED")
        header = next((i for i in range(2,min(9,len(lines))) if
                       re.fullmatch(r"\s*-+(?:\s+-+)+\s*",lines[i])), None)
        if header is None:
            raise ValueError("HANG_SITE_COLUMNS_CHANGED")
        cuts = [m.start() for m in re.finditer(r"-+",lines[header])]
        actual = [norm(lines[header-1][a:b]) for a,b in zip(cuts,cuts[1:]+[None])]
        if len(actual) != len(columns) or set(actual) != set(columns.values()):
            raise ValueError("HANG_SITE_COLUMNS_CHANGED")
        rows = table(body,p["title"],tuple(columns.values()),footer)
        bsses = {(v.name,bss):(ap,rid) for ap,v in self._bss(worker).items() for rid,bss in v.members}
        output = []
        for row in rows:
            if set(row) != set(columns.values()):
                raise ValueError("HANG_SITE_COLUMNS_CHANGED")
            cells = {k:row[v] for k,v in columns.items()}
            bssid, client = mac(cells["bssid"]), mac(cells["client_mac"])
            # Keep unmatched records in the baseline, without inventing an Up
            # physical AP. Admission for candidates is checked by current_bssids.
            ap,radio = bsses.get((cells["ap_name"],bssid),("",""))
            token = hmac.new(self.salt,client.encode(),sha256).hexdigest()
            numbers = []
            for field in ("idle_seconds","failure_count"):
                val = cells.get(field)
                if val is not None and not re.fullmatch(r"[0-9]{1,20}",val):
                    raise ValueError("HANG_SITE_COUNTER_INVALID")
                numbers.append(int(val) if val is not None else None)
            output.append(FailureRow(ap,radio,bssid,token,cells["ssid"],
                                     p["reasons"].get(cells["reason"],"UNMAPPED"),*numbers,
                                     stable_id=cells.get("event_id","")))
        return output
