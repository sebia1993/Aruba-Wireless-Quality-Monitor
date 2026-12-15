"""Read-only AOS 8 cluster observations. No topology or outage inference.

The public CLI guide documents membership and cluster-wide load tables.
Membership has no count footer: a missing member is unknown, not down.
Load tables are verified against their own totals and exact member mapping.
"""
from copy import deepcopy
import ipaddress,re
from .aos8 import ANSI,cleaned,norm,ParseError
from .controller_resources import observations as resource_observations

MEMBERSHIP="show lc-cluster group-membership"
AP_LOAD="show lc-cluster load distribution ap"
CLIENT_LOAD="show lc-cluster load distribution client"
LOAD_COMMANDS=(AP_LOAD,CLIENT_LOAD)
CLUSTER_COMMANDS=(MEMBERSHIP,AP_LOAD,CLIENT_LOAD)
CPU_MAX_AGE = 90
# Shared evidence limits also govern RF membership and concurrent client peaks.
MEMBERSHIP_MAX_AGE = 120
PEER_ALIGNMENT = 30
# Display continuity only; these never select collection representatives or confirm a link.
MEMBERSHIP_DISPLAY_GRACE = 360
PEER_DISPLAY_ALIGNMENT = 90


def cpu_display_max_age(interval=None):
    return max(180, interval * 2.5) if type(interval) is int and 60 <= interval <= 600 else 180

_SECRET_LINE=re.compile(r"(?i)\b(?:vrrp\s+passphrase|passphrase|password|shared[\s_-]*key|secret|profile\s+name)\b")
_CLUSTER_TITLES={
    MEMBERSHIP:"Cluster Info Table",
    AP_LOAD:"Cluster Load Distribution for APs",
    CLIENT_LOAD:"Cluster Load Distribution for Clients",
}


_PROFILE_NAME_RE = re.compile(
    r'(?im)(?:^|,)\s*(?:cluster\s+)?profile\s+name\s*[:=]\s*"?([A-Za-z0-9_.-]{1,64})"?\s*(?:,|$)'
)


def extract_cluster_profile_name(text):
    """Extract validated cluster profile name from group-membership preamble without exposing passphrases.

    Returns None if unconfirmed or absent (displayed as '프로파일명 미확인').
    """
    if not isinstance(text, str):
        return None
    clean = ANSI.sub("", text).replace("\r\n", "\n").replace("\r", "\n")
    # Only scan preamble above the Cluster Info Table title.
    lines = []
    target = norm(_CLUSTER_TITLES[MEMBERSHIP])
    for line in clean.splitlines():
        if norm(line) == target:
            break
        if re.search(r"(?i)\b(?:vrrp\s+passphrase|passphrase|password|shared[\s_-]*key|secret)\b", line):
            continue
        lines.append(line)
    matches = _PROFILE_NAME_RE.findall("\n".join(lines))
    if len(matches) == 1:
        candidate = matches[0].strip()
        if candidate and candidate.lower() not in ("none", "n/a", "null", "unknown"):
            return candidate
    return None


def redact_cluster_output(command,text):
    """Strip configuration preamble (including profile name and VRRP passphrase) before storage."""
    if not isinstance(text,str):
        return ""
    clean=ANSI.sub("",text).replace("\r\n","\n").replace("\r","\n")
    lines=clean.splitlines()
    title=_CLUSTER_TITLES.get(command)
    if title:
        target=norm(title)
        for idx,line in enumerate(lines):
            if norm(line)==target:
                lines=lines[idx:]
                break
    safe=[]
    for line in lines:
        if _SECRET_LINE.search(line):
            safe.append("[REDACTED]")
        else:
            safe.append(line)
    return "\n".join(safe)


def classify_cluster_parse_error(exc):
    """Map cluster parser errors to (cluster_reason, allowlisted_diag_code)."""
    msg=str(exc).lower()
    if "load totals inconsistent" in msg:
        return "total_mismatch","TABLE_ROW_COUNT_MISMATCH"
    if "load footer missing" in msg:
        return "footer_missing","TABLE_FOOTER_MISSING"
    if "unique cluster table required" in msg or "cluster title separator missing" in msg:
        return "table_missing","TABLE_TITLE_MISSING"
    if "unsupported cluster columns" in msg or "cluster column separator missing" in msg:
        return "header_invalid","TABLE_HEADER_UNRECOGNIZED"
    if "ambiguous" in msg or "unique self required" in msg or "unique load self required" in msg:
        return "member_ambiguous","FIELD_INVALID"
    if "invalid load row" in msg or "wrapped membership row" in msg:
        return "row_invalid","TABLE_ROW_LAYOUT"
    if "invalid cluster address" in msg or "unrecognized member state" in msg or "exceeds supported bound" in msg:
        return "row_invalid","FIELD_INVALID"
    code=getattr(exc,"code",None)
    if code in ("RESPONSE_EMPTY","RESPONSE_INVALID","CLI_ERROR_RESPONSE","PAGING_INCOMPLETE"):
        return code.lower(),code
    return "parse_error","FIELD_INVALID"


def cluster_parsed_table(command,rows):
    """Project parsed cluster rows into bounded CaptureStore table blocks without preamble secrets."""
    if not isinstance(rows,list):
        return {"blocks":[],"truncated":False}
    if command==MEMBERSHIP:
        columns=["Type","Address","Priority","Link","State","Role"]
        body=[
            [str(r.get("type","")),str(r.get("address","")),str(r.get("priority","")),
             str(r.get("link") or "—"),str(r.get("state","")),str(r.get("role") or "—")]
            for r in rows if isinstance(r,dict)
        ]
        return {"blocks":[{"kind":"selected","columns":columns,"rows":body}],"truncated":False}
    if command in LOAD_COMMANDS:
        label="APs" if command==AP_LOAD else "Clients"
        columns=["Type","Address",f"Active {label}",f"Standby {label}"]
        body=[
            [str(r.get("type","")),str(r.get("address","")),str(r.get("active","")),str(r.get("standby",""))]
            for r in rows if isinstance(r,dict)
        ]
        return {"blocks":[{"kind":"selected","columns":columns,"rows":body}],"truncated":False}
    return {"blocks":[],"truncated":False}

def _address(value):
    try:return str(ipaddress.ip_address(value))
    except ValueError as exc:raise ParseError("invalid cluster address") from exc

def _body(text,title,header):
    lines=[line.strip() for line in cleaned(text).splitlines() if line.strip()]
    starts=[i for i,line in enumerate(lines) if norm(line)==norm(title)]
    if len(starts)!=1:raise ParseError("unique cluster table required")
    i=starts[0]+1
    if i>=len(lines) or not re.fullmatch(r"-+",lines[i]):raise ParseError("cluster title separator missing")
    i+=1
    if i+1>=len(lines) or not re.fullmatch(header,norm(lines[i]),re.I):raise ParseError("unsupported cluster columns")
    if not re.fullmatch(r"-+(?:\s+-+)+",lines[i+1]):raise ParseError("cluster column separator missing")
    return lines[i+2:]

def group_membership(text):
    # Do not retain VRRP passphrase or any configuration secrets.
    profile_name = extract_cluster_profile_name(text)
    rows=_body(text,"Cluster Info Table",r"type ipv[46] address priority connection-type status")
    out=[];seen=set()
    for line in rows:
        m=re.fullmatch(r"(self|peer)\s+(\S+)\s+(\d+)\s+(\S+)\s+([A-Z][A-Z -]*?)(?:\s*\(([^()]*)\))?",line,re.I)
        if not m:raise ParseError("unsupported or wrapped membership row")
        kind,addr,priority,connection,state,detail=m.groups()
        addr=_address(addr);state=state.upper().strip()
        if addr in seen or not 0<=int(priority)<=255:raise ParseError("ambiguous member row")
        if state not in ("CONNECTED","DISCONNECTED","CONNECTING","INCOMPATIBLE","NOT CONNECTED","DOWN","UNKNOWN"):
            raise ParseError("unrecognized member state")
        seen.add(addr)
        role=None
        if state=="CONNECTED" and detail:
            r=re.match(r"\s*(Leader|Member)(?:\s*,|\s*$)",detail,re.I)
            if r:role=r[1].lower()
        # Only the known link types are public; unverified states remain unknown.
        link={"l2-connected":"L2","l3-connected":"L3","n/a":None}.get(connection.lower())
        entry={"type":kind.lower(),"address":addr,"priority":int(priority),
               "state":state,"role":role,"link":link}
        if profile_name and kind.lower()=="self":
            entry["profile_name"]=profile_name
        out.append(entry)
        if len(out)>32:raise ParseError("membership exceeds supported bound")
    if not out or sum(x["type"]=="self" for x in out)!=1:raise ParseError("unique self required")
    return out

def load_distribution(text,kind):
    if kind not in ("APs","Clients"):raise ValueError("invalid load type")
    rows=_body(text,"Cluster Load Distribution for "+kind,
               "type ipv[46] address active "+kind.lower()+" standby "+kind.lower())
    if not rows:raise ParseError("load footer missing")
    total=re.fullmatch(r"Total:\s*Active "+kind+r"\s+(\d+)\s+Standby "+kind+r"\s+(\d+)",rows[-1],re.I)
    if not total:raise ParseError("load footer missing")
    out=[];seen=set()
    for line in rows[:-1]:
        m=re.fullmatch(r"(self|peer)\s+(\S+)\s+(\d+)\s+(\d+)",line,re.I)
        if not m:raise ParseError("invalid load row")
        role,addr,a,s=m.groups();addr=_address(addr);a=int(a);s=int(s)
        if addr in seen or max(a,s)>2**31-1:raise ParseError("ambiguous load row")
        seen.add(addr);out.append({"type":role.lower(),"address":addr,"active":a,"standby":s})
    if len(out)>32 or sum(x["type"]=="self" for x in out)!=1:raise ParseError("unique load self required")
    if (sum(x["active"] for x in out),sum(x["standby"] for x in out))!=tuple(map(int,total.groups())):
        raise ParseError("load totals inconsistent")
    return out

def ap_load(text):return load_distribution(text,"APs")
def client_load(text):return load_distribution(text,"Clients")

class ClusterMonitor:
    """Independent controller snapshots with one representative load reader.

    No adding together duplicate cluster-wide tables. No raw addresses or
    device text are exported. Explicit conflict is not a hardware diagnosis.
    """
    def __init__(self,targets,*,aliases=None):
        self.targets={k:_address(v) for k,v in targets.items()}
        if not self.targets or len(set(self.targets.values()))!=len(self.targets):
            raise ValueError("unique registered cluster targets required")
        self.aliases={}
        self.reverse={v:k for k,v in self.targets.items()}
        for slot,alias_ip in (aliases or {}).items():
            if slot not in self.targets:
                continue
            norm_alias=_address(alias_ip)
            owner=self.reverse.get(norm_alias)
            if owner is not None and owner!=slot:
                raise ValueError("duplicate cluster alias address")
            self.aliases[slot]=norm_alias
            self.reverse[norm_alias]=slot
        self.representative=next(iter(self.targets));self.selected_at=None
        self.representatives={self.representative}
        self._group_reps={}
        self.last_confirmed_links={}
        self.last_membership_success_at={}
        self.last_confirmed_membership={}
        self.last_valid_load={"ap":None,"client":None}

    def _slot_addresses(self, slot):
        addrs = (self.targets[slot],)
        alias = self.aliases.get(slot)
        return (self.targets[slot], alias) if alias and alias != self.targets[slot] else addrs

    def _self_row(self, rows_by_addr, slot):
        matches = [rows_by_addr[a] for a in self._slot_addresses(slot) if a in rows_by_addr and rows_by_addr[a]["type"] == "self"]
        return matches[0] if len(matches) == 1 else None

    def _peer_row(self, rows_by_addr, slot):
        matches = [rows_by_addr[a] for a in self._slot_addresses(slot) if a in rows_by_addr and rows_by_addr[a]["type"] == "peer"]
        return matches[0] if len(matches) == 1 else None

    def is_representative(self,controller):
        return controller in self.representatives

    def _fresh(self,frames,source,command,now,age):
        frame=frames.get(source) or {}
        item=frame.get("readings",{}).get(command)
        if not item or not 0<=now-item.observed_at<=age:return None
        if item.status!="success":return None
        return item

    def _candidate_healthy(self,frames,source,now):
        frame=frames.get(source) or {}
        cpu=self._fresh(frames,source,"show cpuload",now,CPU_MAX_AGE)
        membership=self._fresh(frames,source,MEMBERSHIP,now,MEMBERSHIP_MAX_AGE)
        if not (frame.get("connected") and cpu and cpu.data<70 and membership):
            return False
        allowed_self=set(self._slot_addresses(source))
        self_rows=[x for x in membership.data if x["type"]=="self" and x["address"] in allowed_self and x["state"]=="CONNECTED"]
        if len(self_rows)!=1 or any(cmd in frame.get("disabled",()) for cmd in LOAD_COMMANDS):
            return False
        if any(r and r.status in ("parse_error","transport_error","unsupported","permission_denied")
               and 0<=now-r.observed_at<=120 for cmd in LOAD_COMMANDS for r in (frame.get("readings",{}).get(cmd),)):
            return False
        return True

    def verified_ap_owner_groups(self, frames, now):
        """Return only mutually consistent registered connected cohorts.

        The representative/display fallbacks are deliberately not evidence
        for an AP transition. An unavailable cohort cannot turn into all WLCs.
        """
        claims, stamps = {}, {}
        for source in self.targets:
            if not (frames.get(source) or {}).get("connected"):
                continue
            reading = self._fresh(frames, source, MEMBERSHIP, now, MEMBERSHIP_MAX_AGE)
            if not reading or not isinstance(reading.data, (list, tuple)):
                continue
            own_addrs = set(self._slot_addresses(source))
            members = set()
            for row in reading.data:
                address = row.get("address")
                slot = self.reverse.get(address)
                if (slot is None or slot in members or row.get("state") != "CONNECTED"
                        or row.get("type") != ("self" if address in own_addrs else "peer")):
                    break
                members.add(slot)
            else:
                if source in members and len(members) >= 2:
                    claims[source] = frozenset(members)
                    stamps[source] = reading.observed_at
        groups = []
        for members in set(claims.values()):
            if (all(claims.get(slot) == members for slot in members)
                    and all(not peers & members or peers == members for peers in claims.values())
                    and max(stamps[slot] for slot in members) - min(stamps[slot] for slot in members)
                        <= PEER_DISPLAY_ALIGNMENT):
                groups.append(tuple(sorted(members)))
        return tuple(sorted(groups))

    def _observed_groups(self,frames,now):
        """Discover disjoint cluster groups from fresh CONNECTED memberships without exposing IPs."""
        obs_slots={}
        for source in self.targets:
            m=self._fresh(frames,source,MEMBERSHIP,now,MEMBERSHIP_MAX_AGE)
            if not m:continue
            rows={x["address"]:x for x in m.data}
            self_row=self._self_row(rows,source)
            if self_row is None or self_row["state"]!="CONNECTED":
                continue
            # Represent members by canonical slot ID when registered, or raw IP token for unregistered peers.
            obs_slots[source]=frozenset(self.reverse.get(addr, addr) for addr in rows.keys())
        if len(obs_slots)<2:
            return []
        visited=set()
        components=[]
        for start in self.targets:
            if start not in obs_slots or start in visited:
                continue
            comp_sources=set()
            union_keys=set(obs_slots[start])
            queue=[start]
            visited.add(start)
            while queue:
                cur=queue.pop()
                comp_sources.add(cur)
                union_keys.update(obs_slots[cur])
                for other,okeys in obs_slots.items():
                    if other not in visited and (union_keys & okeys):
                        visited.add(other)
                        queue.append(other)
            reg_members=tuple(c for c in self.targets if c in comp_sources or c in union_keys)
            components.append((reg_members,frozenset(union_keys)))
        return components if len(components)>=2 else []

    def _choose_in_pool(self,pool,old,selected_at,frames,now,inflight):
        if old not in pool:
            old=pool[0]
            selected_at=now
        if selected_at is None:
            selected_at=now
        if old in inflight:
            return old,selected_at
        elapsed=now-selected_at
        if elapsed<30:
            return old,selected_at
        candidates=[source for source in pool if self._candidate_healthy(frames,source,now)]
        if not candidates:
            return old,selected_at
        if old not in candidates or elapsed>=120:
            index=pool.index(old)
            for offset in range(1,len(pool)+1):
                source=pool[(index+offset)%len(pool)]
                if source in candidates:
                    return source,now
        return old,selected_at

    def choose(self,frames,now,inflight=()):
        groups=self._observed_groups(frames,now)
        if len(groups)>=2:
            reps=[]
            next_group_reps={}
            for reg_members,_ips in groups:
                gkey=frozenset(reg_members)
                prev_rep,prev_at=self._group_reps.get(gkey,(reg_members[0],None))
                if prev_rep not in reg_members:
                    prev_rep=self.representative if self.representative in reg_members else reg_members[0]
                    prev_at=self.selected_at if prev_rep==self.representative else None
                rep,sel_at=self._choose_in_pool(reg_members,prev_rep,prev_at,frames,now,inflight)
                next_group_reps[gkey]=(rep,sel_at)
                reps.append(rep)
            self._group_reps=next_group_reps
            self.representatives=set(reps)
            if self.representative not in self.representatives and reps:
                self.representative=reps[0]
                self.selected_at=now
            return self.representative
        self._group_reps.clear()
        self.representative,self.selected_at=self._choose_in_pool(
            tuple(self.targets),self.representative,self.selected_at,frames,now,inflight)
        self.representatives={self.representative}
        return self.representative

    def report(self,frames,now):
        memberships={};cpu_rows={};unknown_members=0;unknown_by_source={}
        self_addrs={}
        for source in self.targets:
            r=self._fresh(frames,source,MEMBERSHIP,now,MEMBERSHIP_MAX_AGE)
            cpu=(frames.get(source) or {}).get("readings", {}).get("show cpuload")
            if cpu is not None and (cpu.status != "success" or cpu.observed_at > now):
                cpu=None
            cpu_rows[source]=cpu
            if not r:continue
            rows={x["address"]:x for x in r.data}
            self_row=self._self_row(rows,source)
            if self_row is None:continue
            # Unknown IPs are not leaked or included in registered cluster totals.
            extra=sum(x not in self.reverse for x in rows)
            unknown_members+=extra
            unknown_by_source[source]=extra
            memberships[source]=(r.observed_at,rows)
            self_addrs[source]=self_row["address"]
            prev_ok=self.last_membership_success_at.get(source)
            if prev_ok is None or r.observed_at>prev_ok:
                self.last_membership_success_at[source]=r.observed_at

        nodes=[];links=[];nodes_by_id={}
        for target in self.targets:
            own=memberships.get(target)
            own_row=own[1][self_addrs[target]] if own else None
            self_state=own_row["state"] if own_row else None
            profile_name=own_row.get("profile_name") if own_row else None
            peers=[];aligned=[]
            for observer,(at,rows) in memberships.items():
                if observer==target:continue
                r=self._peer_row(rows,target)
                if r is None:continue
                peers.append(r["state"])
                if own and abs(at-own[0])<=PEER_ALIGNMENT:aligned.append(r["state"])
                links.append({"from":observer,"to":target,"state":r["state"],"link":r["link"],
                              "observed_at":at,"role":r.get("role")})
            # Freshness alone does not make separate snapshots simultaneous.
            # Keep every directional observation, but do not cross-check
            # self against a peer outside the approved 30-second window.
            if self_state=="CONNECTED":
                if not peers:status="self_only"
                elif not aligned:status="time_unaligned"
                elif any(v!="CONNECTED" for v in aligned):status="peer_disagreement"
                else:status="connected_observed"
            elif self_state:
                status="self_issue_observed"
            elif any(v!="CONNECTED" for v in peers):status="peer_issue_observed"
            elif peers:status="peer_only"
            else:status="unknown"
            cross_check={
                "connected_observed":"confirmed",
                "peer_disagreement":"peer_disagreement",
                "time_unaligned":"time_unaligned",
                "self_only":"self_only",
                "peer_only":"peer_only",
                "self_issue_observed":"issue_observed",
                "peer_issue_observed":"issue_observed",
                "unknown":"not_observed",
            }[status]
            frame_info=frames.get(target) or {}
            cpu=cpu_rows[target]
            mem_reading=(frame_info.get("readings") or {}).get(MEMBERSHIP)
            mem_status_code = mem_reading.status if mem_reading is not None else "not_run"
            if status=="connected_observed" and own is not None:
                self.last_confirmed_membership[target]={
                    "observed_at":own[0],
                    "role":own_row.get("role"),
                    "profile_name":profile_name,
                    "peer_count":len(peers),
                }
            last_confirmed=self.last_confirmed_membership.get(target)
            if status=="connected_observed":
                membership_affiliation="confirmed"
            elif mem_status_code in ("permission_denied","unsupported"):
                membership_affiliation=mem_status_code
            elif mem_status_code in ("parse_error","transport_error"):
                membership_affiliation="failed"
            elif status=="self_only" and own is not None and len(own[1])==1:
                membership_affiliation="standalone"
            elif last_confirmed is not None:
                membership_affiliation="last_confirmed"
            else:
                membership_affiliation="awaiting"
            node={"controller":target,"cpu":cpu.data if cpu else None,"state":status,
                  "cpu_observed_at":cpu.observed_at if cpu else None,
                  "connected":bool(frame_info.get("connected")),
                  "collection_timing":frame_info.get("collection_timing", {}),
                  "role":own_row["role"] if own_row else None,
                  "profile_name":profile_name,
                  "profile_label":profile_name or "프로파일명 미확인",
                  "membership_affiliation":membership_affiliation,
                  "last_confirmed_membership":dict(last_confirmed) if last_confirmed else None,
                  "self_state":self_state,"peer_observations":len(peers),
                  "aligned_peer_observations":len(aligned) if own else None,
                  "cross_check_status":cross_check,
                  "observed_at":own[0] if own else None,
                  "last_membership_success_at":self.last_membership_success_at.get(target),
                  "unknown_peer_count":unknown_by_source.get(target,0),
                  "resources":resource_observations(frames.get(target),now)}
            nodes.append(node)
            nodes_by_id[target]=node

        # Track strictly reciprocally confirmed registered links separately from
        # withheld/conflicting/last-confirmed-but-currently-unconfirmed links.
        directional={(l["from"],l["to"]):l for l in links if l["from"] in self.targets and l["to"] in self.targets}
        observed_pairs={(min(a,b),max(a,b)) for a,b in directional if a!=b}
        all_pairs=sorted(observed_pairs | set(self.last_confirmed_links))
        link_history=[]
        for a,b in all_pairs:
            if a not in self.targets or b not in self.targets:
                continue
            fwd=directional.get((a,b))
            rev=directional.get((b,a))
            na,nb=nodes_by_id[a],nodes_by_id[b]
            prev=self.last_confirmed_links.get((a,b))
            link_type=(fwd or {}).get("link") or (rev or {}).get("link") or (prev or {}).get("link")
            confirmed_at=None
            if (fwd and rev and fwd.get("state")=="CONNECTED" and rev.get("state")=="CONNECTED"
                    and na["state"]=="connected_observed" and nb["state"]=="connected_observed"):
                times=[na.get("observed_at"),nb.get("observed_at"),fwd.get("observed_at"),rev.get("observed_at")]
                if all(isinstance(at,(int,float)) and 0<=now-at<=MEMBERSHIP_MAX_AGE for at in times) and max(times)-min(times)<=PEER_ALIGNMENT:
                    confirmed_at=min(times)
            if confirmed_at is not None:
                self.last_confirmed_links[(a,b)]={"from":a,"to":b,"link":link_type,"observed_at":confirmed_at}
                link_history.append({
                    "from":a,"to":b,"link":link_type,
                    "status":"connected_observed","current_confirmed":True,
                    "observed_at":confirmed_at,"last_confirmed_at":confirmed_at,
                    "reason":"reciprocal_connected_aligned",
                })
                continue
            fwd_state=fwd.get("state") if fwd else None
            rev_state=rev.get("state") if rev else None
            if (fwd_state and fwd_state!="CONNECTED") or (rev_state and rev_state!="CONNECTED"):
                if fwd_state=="CONNECTED" or rev_state=="CONNECTED" or na["state"]=="peer_disagreement" or nb["state"]=="peer_disagreement":
                    l_status,l_reason="withheld_peer_disagreement","peer_disagreement"
                else:
                    l_status,l_reason="withheld_issue_observed","membership_issue_observed"
            elif na["state"]=="peer_disagreement" or nb["state"]=="peer_disagreement":
                l_status,l_reason="withheld_peer_disagreement","peer_disagreement"
            elif fwd_state=="CONNECTED" and rev_state=="CONNECTED":
                l_status,l_reason="withheld_time_unaligned","time_unaligned"
            elif fwd or rev:
                l_status,l_reason="withheld_unidirectional","unidirectional_only"
            else:
                l_status,l_reason="last_confirmed_unconfirmed","membership_stale_or_unconfirmed"
            link_history.append({
                "from":a,"to":b,"link":link_type,
                "status":l_status,"current_confirmed":False,
                "observed_at":None,"last_confirmed_at":prev["observed_at"] if prev else None,
                "reason":l_reason,
            })
        observed_groups=self._observed_groups(frames,now)
        multi_cluster=len(observed_groups)>=2
        cluster_groups=[]
        if multi_cluster:
            for idx,(reg_members,_ips) in enumerate(observed_groups,1):
                rep=next((c for c in reg_members if c in self.representatives),reg_members[0])
                cluster_groups.append({"group_id":f"cluster-{idx}","controllers":list(reg_members),"representative":rep})
        else:
            cluster_groups.append({"group_id":"cluster-1","controllers":list(self.targets),"representative":self.representative})

        def _command_diag_entries(cmd,rejection_reasons):
            entries=[]
            for source in self.targets:
                frame=frames.get(source) or {}
                cmd_info=(frame.get("command_status") or {}).get(cmd) or {}
                mem_info=(frame.get("command_status") or {}).get(MEMBERSHIP) or {}
                reading=frame.get("readings",{}).get(cmd)
                disabled=cmd in frame.get("disabled",()) or bool(cmd_info.get("disabled"))
                skip_reason=cmd_info.get("protection_skip_reason")
                skip_at=cmd_info.get("protection_skip_at")
                last_ok=cmd_info.get("last_success_at")
                attempt_at=cmd_info.get("attempt_at")
                next_due=cmd_info.get("next_due_at")
                if reading is not None and reading.status=="success" and last_ok is None:
                    last_ok=reading.observed_at
                if reading is not None and attempt_at is None:
                    attempt_at=reading.observed_at
                rej=rejection_reasons.get(source)
                if rej:
                    c_status,c_reason=rej
                elif disabled:
                    c_status=reading.status if (reading and reading.status in ("permission_denied","unsupported")) else "disabled"
                    c_reason=c_status
                elif skip_reason and (last_ok is None or (skip_at is not None and skip_at>=last_ok)):
                    c_status=skip_reason
                    c_reason=skip_reason
                elif reading is not None:
                    if reading.status=="success":
                        if 0<=now-reading.observed_at<=150:
                            c_status,c_reason="success","ok"
                        else:
                            c_status,c_reason="stale","stale_or_expired"
                    else:
                        c_status=reading.status
                        c_reason=reading.reason or reading.status
                elif not frame.get("connected"):
                    c_status,c_reason="not_connected","not_connected"
                elif not self.is_representative(source):
                    c_status,c_reason="not_representative","not_representative"
                else:
                    c_status,c_reason="not_run","not_run"
                entries.append({
                    "controller":source,
                    "command":cmd,
                    "representative":self.is_representative(source),
                    "status":c_status,
                    "reason":c_reason,
                    "observed_at":reading.observed_at if reading is not None else None,
                    "last_success_at":last_ok,
                    "attempt_at":attempt_at,
                    "next_due_at":next_due,
                    "source_run_id":cmd_info.get("source_run_id"),
                    "membership_run_id":mem_info.get("source_run_id"),
                    "membership_attempt_at":mem_info.get("attempt_at"),
                    "membership_last_success_at":mem_info.get("last_success_at"),
                    "membership_next_due_at":mem_info.get("next_due_at"),
                    "membership_status":mem_info.get("status") or ("success" if source in memberships else "not_run"),
                    "membership_observed_at":memberships[source][0] if source in memberships else mem_info.get("observed_at"),
                    "diagnostics":cmd_info.get("diagnostics") or (reading.diagnostics if reading is not None else None),
                })
            return entries

        def _pick_failure_reason(unaligned_count,rejection_reasons,diag_entries):
            if unaligned_count:
                return "time_unaligned"
            priority=(
                "total_mismatch","footer_missing","table_missing","header_invalid",
                "member_ambiguous","row_invalid","parse_error","member_set_mismatch",
                "membership_not_connected","membership_missing","cpu_protection",
                "budget_deferred","permission_denied","unsupported","transport_error",
                "stale_or_expired","not_connected","not_run",
            )
            seen_reasons={r for _,r in rejection_reasons.values()}
            for d in diag_entries:
                if d["representative"] or d["reason"] not in ("not_representative","not_run","ok"):
                    seen_reasons.add(d["reason"])
            for code in priority:
                if code in seen_reasons:
                    return code
            return "not_run"

        def _evaluate_pool(cmd,pool_controllers,pool_rep,expected_reg_set,*,allow_partial):
            valid=[];unaligned=0;rejections={}
            for source in pool_controllers:
                frame=frames.get(source) or {}
                raw_r=frame.get("readings",{}).get(cmd)
                r=self._fresh(frames,source,cmd,now,150)
                if not r:
                    if raw_r is not None and raw_r.status!="success":
                        rejections[source]=(raw_r.status,raw_r.reason or raw_r.status)
                    elif raw_r is not None and raw_r.status=="success":
                        rejections[source]=("stale","stale_or_expired")
                    continue
                if source not in memberships:
                    rejections[source]=("withheld","membership_missing")
                    continue
                address=self_addrs[source]
                member_at,member_rows=memberships[source]
                if member_rows[address]["state"]!="CONNECTED":
                    rejections[source]=("withheld","membership_not_connected")
                    continue
                rows={x["address"]:x for x in r.data}
                if set(rows)!=set(member_rows) or rows[address]["type"]!="self":
                    rejections[source]=("withheld","member_set_mismatch")
                    continue
                if any(x["type"]!=("self" if a==address else "peer") for a,x in rows.items()):
                    rejections[source]=("withheld","member_ambiguous")
                    continue
                reg_ips={a for a in member_rows if a in self.reverse}
                reg_ctrls={self.reverse[a] for a in reg_ips}
                unreg_count=len(member_rows)-len(reg_ips)
                if reg_ctrls!=expected_reg_set:
                    rejections[source]=("withheld","member_set_mismatch")
                    continue
                if unreg_count>0 and not allow_partial:
                    rejections[source]=("withheld","member_set_mismatch")
                    continue
                # Independent freshness limits do not establish a common
                # cluster context for the load and membership observations.
                if abs(r.observed_at-member_at)>30:
                    unaligned+=1
                    rejections[source]=("time_unaligned","time_unaligned")
                    continue
                scope="partial_cluster_registration" if unreg_count>0 else "complete"
                mapped={self.reverse[a]:(rows[a]["active"],rows[a]["standby"]) for a in reg_ips}
                table_totals=(sum(x["active"] for x in rows.values()),sum(x["standby"] for x in rows.values()))
                valid.append((r.observed_at,source,mapped,member_at,scope,table_totals,unreg_count))
            if not valid:
                return {
                    "status":"time_unaligned" if unaligned else "unknown",
                    "reason":_pick_failure_reason(unaligned,rejections,[]),
                    "registration_scope":"unknown",
                    "source":None,"observed_at":None,"membership_at":None,
                    "rows":[],"active_total":None,"standby_total":None,
                    "registered_active_subtotal":None,"registered_standby_subtotal":None,
                    "cluster_total_active":None,"cluster_total_standby":None,
                    "unregistered_member_count":0,
                },unaligned,rejections
            valid.sort(key=lambda x:(x[0],x[1]==pool_rep),reverse=True)
            at,source,mapped,member_at,scope,table_totals,unreg_count=valid[0]
            # All four observation times must fit one 30s window for
            # cross-checking. Pairwise load freshness alone is insufficient.
            aligned=[x for x in valid[1:] if max(at,member_at,x[0],x[3])-min(at,member_at,x[0],x[3])<=30]
            conflict=any((x[2],x[5],x[6])!=(mapped,table_totals,unreg_count) for x in aligned)
            status="conflicting_observations" if conflict else "crosschecked" if aligned else "single_source"
            if conflict:
                return {
                    "status":status,"reason":"conflicting_observations",
                    "registration_scope":scope,"source":source,"observed_at":at,"membership_at":member_at,
                    "rows":[],"active_total":None,"standby_total":None,
                    "registered_active_subtotal":None,"registered_standby_subtotal":None,
                    "cluster_total_active":None,"cluster_total_standby":None,
                    "unregistered_member_count":unreg_count,
                },unaligned,rejections
            reg_active=sum(x[0] for x in mapped.values())
            reg_standby=sum(x[1] for x in mapped.values())
            complete=scope=="complete"
            return {
                "status":status,
                "reason":"ok" if complete else "partial_cluster_registration",
                "registration_scope":scope,
                "source":source,"observed_at":at,"membership_at":member_at,
                "rows":[{"controller":k,"active":a,"standby":s} for k,(a,s) in sorted(mapped.items())],
                "active_total":reg_active if complete else None,
                "standby_total":reg_standby if complete else None,
                "registered_active_subtotal":reg_active,
                "registered_standby_subtotal":reg_standby,
                "cluster_total_active":table_totals[0],
                "cluster_total_standby":table_totals[1],
                "unregistered_member_count":unreg_count,
            },unaligned,rejections

        loads={}
        for kind,cmd in (("ap",AP_LOAD),("client",CLIENT_LOAD)):
            if multi_cluster:
                group_results=[]
                all_rejections={}
                total_unaligned=0
                for g in cluster_groups:
                    g_ctrls=tuple(g["controllers"])
                    res,g_unaligned,g_rej=_evaluate_pool(
                        cmd,g_ctrls,g["representative"],set(g_ctrls),allow_partial=True)
                    total_unaligned+=g_unaligned
                    all_rejections.update(g_rej)
                    group_results.append({
                        "group_id":g["group_id"],
                        "controllers":list(g_ctrls),
                        "representative":g["representative"],
                        **res,
                    })
                diag_entries=_command_diag_entries(cmd,all_rejections)
                valid_groups=[g for g in group_results if g["status"] in ("single_source","crosschecked")]
                conflict_groups=[g for g in group_results if g["status"]=="conflicting_observations"]
                if valid_groups:
                    top_status="multi_cluster"
                    top_reason="multi_cluster_separated"
                elif conflict_groups:
                    top_status="conflicting_observations"
                    top_reason="conflicting_observations"
                elif total_unaligned:
                    top_status="time_unaligned"
                    top_reason="time_unaligned"
                else:
                    top_status="unknown"
                    top_reason=_pick_failure_reason(total_unaligned,all_rejections,diag_entries)
                entry={
                    "status":top_status,
                    "reason":top_reason,
                    "registration_scope":"multi_cluster",
                    "source":None,"observed_at":None,"membership_at":None,
                    "rows":[],"active_total":None,"standby_total":None,
                    "registered_active_subtotal":None,"registered_standby_subtotal":None,
                    "cluster_total_active":None,"cluster_total_standby":None,
                    "unregistered_member_count":sum(int(g.get("unregistered_member_count") or 0) for g in group_results),
                    "groups":group_results,
                    "command_diagnostics":diag_entries,
                }
                if valid_groups:
                    snap={k:deepcopy(entry[k]) for k in (
                        "status","reason","registration_scope","source","observed_at","membership_at",
                        "rows","active_total","standby_total","registered_active_subtotal",
                        "registered_standby_subtotal","cluster_total_active","cluster_total_standby",
                        "unregistered_member_count","groups")}
                    self.last_valid_load[kind]=snap
                    entry["last_valid"]={**deepcopy(snap),"stale":False}
                else:
                    prev_lv=self.last_valid_load.get(kind)
                    entry["last_valid"]={**deepcopy(prev_lv),"stale":True} if prev_lv else None
                loads[kind]=entry
            else:
                res,unaligned,rejections=_evaluate_pool(
                    cmd,tuple(self.targets),self.representative,set(self.targets),allow_partial=True)
                diag_entries=_command_diag_entries(cmd,rejections)
                if res["status"] in ("unknown","time_unaligned"):
                    res["reason"]=_pick_failure_reason(unaligned,rejections,diag_entries)
                group_entry={
                    "group_id":"cluster-1",
                    "controllers":list(self.targets),
                    "representative":self.representative,
                    **res,
                }
                entry={
                    **res,
                    "groups":[group_entry],
                    "command_diagnostics":diag_entries,
                }
                if res["status"] in ("single_source","crosschecked"):
                    snap={k:deepcopy(entry[k]) for k in (
                        "status","reason","registration_scope","source","observed_at","membership_at",
                        "rows","active_total","standby_total","registered_active_subtotal",
                        "registered_standby_subtotal","cluster_total_active","cluster_total_standby",
                        "unregistered_member_count","groups")}
                    self.last_valid_load[kind]=snap
                    entry["last_valid"]={**deepcopy(snap),"stale":False}
                else:
                    prev_lv=self.last_valid_load.get(kind)
                    entry["last_valid"]={**deepcopy(prev_lv),"stale":True} if prev_lv else None
                loads[kind]=entry

        return {"scope":"field_unvalidated_cluster_observations","at":now,"representative":self.representative,
                "representatives":sorted(self.representatives),"cluster_groups":cluster_groups,
                "membership_sources":len(memberships),"expected":len(self.targets),"unknown_member_observations":unknown_members,
                "nodes":nodes,"links":links,"link_history":link_history,"load":loads,"service_impact":"unverified"}
