"""Shared read-only incident review evidence; no device commands or state writes."""
from collections import Counter
from math import isfinite
from .radio_attention import evaluate_radio_observation_attention


def _finite_utc(value):
    """A valid epoch number; keep fractional seconds for chronological ordering."""
    if type(value) in (int, float) and 0 <= value <= 2**53-1 and isfinite(value):
        return value
    return None


def normalize_impact_at(value):
    """Normalize finite SQLite REAL UTC epoch seconds to integer display precision."""
    stamp=_finite_utc(value)
    return int(stamp) if stamp is not None else None


class RadioReviewFrames:
    """Bounded contiguous committed Radio evidence, never advance on UI reads.

    A policy/scope change reclassifies only its authorized observations.
    Retention truncation is explicit: the oldest retained observation is a
    lower bound, never silently relabeled as the first observed episode.
    """
    _MAX_FRAMES=8
    _MAX_ROWS=80000

    def __init__(self):
        self._frames = {}

    def retain(self, slots):
        for slot in self._frames.keys() - set(slots):
            del self._frames[slot]

    def advance(self, slot, at, rows, prior_at):
        if len(rows) > 20000:
            self._frames.pop(slot, None)
            return
        if slot not in self._frames and len(self._frames) >= 64:
            return
        last, current, history, truncated = self._frames.get(slot, (None, {}, (), False))
        if last is not None and at <= last:
            return
        if last is not None and last == prior_at:
            history=(*history,(last,current))
        else:
            history=();truncated=False
        current = {token: (ident, {field: values.get(field) for field in
                    ("observed_at", "utilization", "interference", "noise")})
                   for token, (ident, values) in rows.items()
                   if values.get("observed_at") == at}
        while history and (len(history)+1>self._MAX_FRAMES or
                           len(current)+sum(len(frame) for _,frame in history)>self._MAX_ROWS):
            history=history[1:];truncated=True
        self._frames[slot] = (at, current, history, truncated)

    def reasons(self, slot, token, identity, row, *, policy, prior_allowed=lambda at: True):
        at = row.get("observed_at")
        stamp, current, history, truncated = self._frames.get(slot, (None, {}, (), False))
        if (policy is None or stamp is None or at != stamp or token not in current
                or current[token][0] != identity):
            return []
        latest = current[token][1]
        if any(row.get(k) != v for k, v in latest.items()):
            return []
        prior=[]
        for old_at,frame in reversed(history):
            item=frame.get(token)
            if (item is None or item[0]!=identity or not prior_allowed(old_at)
                    or policy.updated_at is not None and old_at<policy.updated_at):
                break
            prior.append(item[1])
        found=radio_reasons(latest,policy=policy,prior=prior[0] if prior else None)
        if not found or not prior:return found
        valid={(r["metric"],r["kind"]):r for r in found}
        for values in prior:
            old=evaluate_radio_observation_attention(values,eligible=True,policy=policy)
            active={(t["metric"],"rf_"+t["level"]) for t in old["triggers"]}
            for key in tuple(valid):
                if key not in active:
                    del valid[key];continue
                reason=valid[key]
                reason["first_at"]=values["observed_at"]
                reason["observed_seconds"]=at-values["observed_at"]
            if not valid:break
        if truncated and len(prior)==len(history):
            for reason in valid.values():
                reason["first_at"]=None
                reason["onset_unconfirmed"]=True
        return found

    def current_reasons(self, slot, token, physical, row, *, policy, prior_allowed=lambda at: True):
        _, current, _, _ = self._frames.get(slot, (None, {}, (), False))
        item = current.get(token)
        if item and item[0][:3] == (physical, row.get("band"), row.get("channel")):
            return self.reasons(slot, token, item[0], row, policy=policy, prior_allowed=prior_allowed)
        return [r for r in radio_reasons(row, policy=policy) if r["kind"] == "rf_danger"]


def radio_reasons(row, *, policy, prior=None):
    """Current danger is sufficient; watch needs the same valid metric twice."""
    if policy is None:
        return []
    now = evaluate_radio_observation_attention(row, eligible=True, policy=policy)
    at = row["observed_at"]
    old = (evaluate_radio_observation_attention(prior, eligible=True, policy=policy)
           if prior and prior.get("observed_at") is not None and prior["observed_at"] < at else {})
    older = {(t["metric"], t["level"]) for t in old.get("triggers", ())}
    result = []
    for trigger in now["triggers"]:
        metric, level = trigger["metric"], trigger["level"]
        repeated = (metric, level) in older
        if level == "watch" and not repeated:
            continue
        first = prior["observed_at"] if repeated else at
        result.append({"kind": "rf_" + level, "metric": metric,
                       "value": row[metric], "first_at": first, "last_at": at,
                       "observed_seconds": at-first})
    return result


WORKFLOW_STAGES = frozenset(("action_needed", "working", "recovery_pending", "held", "closed"))


def case_workflow(row):
    """Separate actual work, recovery and assignment from incident observation.

    A queue or assignment is not evidence that work began. Unknown/unsupported
    assignee metadata is distinct from a verified empty assignment field.
    """
    action = row.get("action")
    closed = row.get("ended") is not None
    assignee = ("assigned" if row.get("assignee") else
                "unassigned" if row.get("assignee_known") else "unconfirmed")
    if closed:
        stage = "closed"
        # Only an explicitly outstanding task is a definite follow-up.
        follow_up = (row.get("source") == "availability" and
                     action in ("ack", "working", "pending", "open"))
        next_action = "review_follow_up" if follow_up else "review_history"
    else:
        follow_up = False
        if row.get("observed_recovery") is not None and not row.get("service_recovery"):
            stage, next_action = "recovery_pending", "verify_recovery"
        elif action in ("exception", "hold", "held", "snoozed") or row.get("state") in ("HELD","EXCEPTION"):
            stage, next_action = "held", "review_exception"
        elif row.get("actual_work") or (row.get("source") == "availability" and action == "working"):
            stage, next_action = "working", "review_work"
        else:
            stage = "action_needed"
            next_action = ("assign" if assignee == "unassigned" else
                           "verify_impact" if row.get("reported") or row.get("kind") == "hang" else
                           "review_connection" if row.get("kind") == "availability" else
                           "review_rf" if row.get("kind") == "rf" else "review_evidence")
    return {"stage": stage, "assignee_state": assignee, "follow_up": follow_up,
            "next_action": next_action}


def case_priority(row):
    """Confirmed impact before any suspected observation; order is stable."""
    workflow = case_workflow(row)
    if row.get("impact"):
        rank = 0
    elif workflow["stage"] == "recovery_pending":
        rank = 6
    elif row.get("reason") == "STATE_DOWN":
        rank = 1
    elif row.get("kind") == "hang" and row.get("suspected"):
        rank = 2
    elif row.get("kind") == "availability":
        rank = 3
    elif row.get("kind") == "rf":
        rank = 4
    else:
        rank = 5
    # Notes and live redraws do not reshuffle incident priority.
    started = _finite_utc(row.get("started"))
    return (rank, started if started is not None else 2**62,
            str(row.get("source") or ""), str(row.get("id") or ""),
            str(row.get("controller") or ""))


REVIEW_MODES = frozenset(("all", "review", "confirmed", "unknown", "normal"))
REVIEW_ORDER = {kind: rank for rank, kind in enumerate(
    ("impact", "down", "hang", "repeat", "rf_danger", "rf_watch"))}


def project_ap_review(rows, *, connections, hangs, incidents, mode, preserve_order=False, coverage=None,
                      collection=None, on_status=None):
    """Project the already authorized and filtered physical AP cohort.

    Join only opaque identity + exact owner. No current Radio is inferred from
    a case or from a name. All reasons survive one physical row; source gaps
    are independent of the existence of a valid reason. Caller pages afterward.
    """
    if mode not in REVIEW_MODES:
        raise ValueError("invalid AP review mode")
    def index(items, key):
        result = {}
        for item in items:
            if item.get(key) and item.get("controller"):
                result.setdefault((item[key],item["controller"]), []).append(item)
        return result
    connection_index = index(connections,"ap_token")
    hang_index = index(hangs,"ap_token")
    incident_index = index(incidents,"target")
    counts = dict(all=len(rows),review=0,confirmed=0,unknown=0,normal=0)
    collection = collection or {}
    primary_reasons = Counter()
    selected = []
    for row in rows:
        identity = (row["id"],row["controller"])
        owner = row["controller"]
        op = row.get("operator_reading") or {}
        reasons = []
        cutoff = collection.get("stopped_at", {}).get(owner)
        paused = collection.get("paused") or owner in collection.get("paused_controllers", ())
        live = not paused and collection.get("available", True)
        connection = connection_index.get(identity,())
        connection = connection[0] if live and len(connection)==1 else {}
        if cutoff is not None and (connection.get("last_valid") or 0) <= cutoff:
            connection = {}
        fresh_rf = bool(live and op.get("fresh_rows") and
                        (cutoff is None or (op.get("review_observed_at") or row.get("observed_at") or 0) > cutoff))
        fresh_connection = connection.get("state") in ("connected", "disconnected")
        hangs_now = [event for event in hang_index.get(identity, ()) if live and
                     (cutoff is None or (event.get("observed_at") or 0) > cutoff)]
        awaiting = cutoff is not None and not (fresh_rf or fresh_connection or hangs_now)
        state = ("paused" if paused else "unavailable" if not live else
                 "active" if fresh_rf or fresh_connection or hangs_now else "awaiting")
        confirmed = {item["id"] for item in incident_index.get(identity,())
                     if live and not awaiting and item.get("impact") and item.get("id")
                     and not item.get("observed_recovery")
                     and (cutoff is None or (item.get("impact_at") or item.get("started") or 0) > cutoff)}
        if confirmed:
            timing=[stamp for item in incident_index.get(identity,())
                    if item.get("id") in confirmed
                    and (stamp:=normalize_impact_at(item.get("impact_at"))) is not None]
            reasons.append(dict(kind="impact",cases=sorted(confirmed),impact_at=min(timing,default=None)))
        if connection.get("state")=="disconnected":
            first,last=connection.get("down_since"),connection.get("last_valid")
            valid=type(first) is int and type(last) is int and first<=last
            reasons.append(dict(kind="down",first_at=first if valid else None,
                                last_at=last,observed_seconds=last-first if valid else None,
                                **({} if valid else {"onset_unconfirmed":True})))
        for event in hangs_now:
            reasons.append(dict(kind="hang",first_at=event.get("first_observed_at"),
                                last_at=event.get("observed_at"),
                                observed_seconds=event.get("observed_seconds"),
                                incident_id=event.get("incident_id")))
        if (connection.get("state") in ("connected","disconnected") and
                type(connection.get("occurrences")) is int and connection["occurrences"]>=2):
            reasons.append(dict(kind="repeat",occurrences=connection["occurrences"],
                                window_seconds=86400,last_at=connection.get("last_valid")))
        if fresh_rf:
            reasons.extend(op.get("review_rf_reasons",()))
        reasons.sort(key=lambda reason: REVIEW_ORDER[reason["kind"]])
        # Missing evidence is a qualifier, never a second AP category. A
        # single watch still awaits its required second consecutive sample.
        partial = (not fresh_connection or not fresh_rf or row.get("ledger_only", False)
                   or op.get("fresh_rows",0) < op.get("scope_rows",1)
                   or not (op.get("rf_grade") or {}).get("complete", True)
                   or op.get("review_incomplete", False))
        status = ("review" if reasons else "unknown" if partial
                  or op.get("level") in ("watch", "danger") else "normal")
        representative = reasons[0]["kind"] if reasons else (
            "unknown" if status == "unknown" else "no_current_reason")
        counts[status] += 1
        counts["confirmed"] += bool(confirmed)
        if reasons:
            primary_reasons[representative] += 1
        if on_status:
            on_status(row, status, representative)
        if mode=="all" or mode==status or mode=="confirmed" and confirmed:
            # A valid current Down is stronger than an earlier Radio count.
            # Retain the dated prior total only if its own verified receipt
            # predates the confirmed Down onset; never imply zero clients.
            display=dict(row)
            display.pop("maintenance_active", None)
            if (connection.get("state")=="disconnected" or not fresh_rf) and not row.get("ledger_only"):
                from .observations_view import _withhold_current_ap_counts
                current=dict(op)
                meta=op.get("client_total") or {}
                at=meta.get("observed_at")
                onset=connection.get("down_since")
                total=op.get("total_clients")
                if (connection.get("state")=="disconnected" and meta.get("state") in ("confirmed","radio_sum") and type(total) is int
                        and type(at) is int and type(onset) is int and at<onset):
                    display["prior_client_total"]={"count":total,"observed_at":at,"basis":meta["state"]}
                _withhold_current_ap_counts(current)
                current.pop("client_reference",None)
                current.pop("client_peak_radio",None)
                display["operator_reading"]=current
                display.pop("statistics_sample",None)
            if connection.get("ref"):
                display["review_connection_ref"]=connection["ref"]
            selected.append(dict(display,review=dict(reasons=reasons,confirmed=bool(confirmed),
                status=status, partial=partial, unknown=status=="unknown", representative=representative,
                collection_state=state, last_measurement=op.get("last_measurement"),
                last_valid=connection.get("last_valid"),
                connection_reason=connection.get("reason"),
                connection_state=connection.get("state", "unavailable"),
                connection_count=connection.get("occurrences"),
                connection_partial=connection.get("partial", True),
                coverage=dict(coverage or {}),coverage_incomplete=coverage is not None and
                    coverage!={"connection":"observed","hang":"ready","incidents":"ready"})))
    if not preserve_order and mode!="all":
        selected.sort(key=lambda row:(REVIEW_ORDER.get(row["review"]["representative"],len(REVIEW_ORDER)),
                                      row["ap_name"].casefold(),row["controller"],row["id"]))
    counts["by_reason"] = dict(primary_reasons)
    return counts,selected


def project_ap_detail(detail, context, *, maintained=False):
    """Use exactly the list's decision for one authorized physical AP.

    Cases are an opaque source/controller/id triple, not a name match.
    A publication race withholds the display count and decision.
    """
    ctx = context or {}
    valid = type(detail.get("published_at")) is int and ctx.get("publication") == detail["published_at"]
    coverage = ctx.get("coverage", {}) if valid else {}
    row = dict(detail)  # The legacy display-only maintenance hint is intentionally ignored.
    if not valid:
        from .observations_view import _withhold_current_ap_counts
        reading = dict(row.get("operator_reading") or {})
        _withhold_current_ap_counts(reading)
        reading.update(fresh_rows=0)
        reading.pop("client_reference", None)
        reading.pop("client_peak_radio", None)
        row["operator_reading"] = reading
    _, rows = project_ap_review([row], connections=ctx.get("connections", ()) if valid else (),
        hangs=ctx.get("hangs", ()) if valid else (), incidents=ctx.get("incidents", ()) if valid else (), mode="all", coverage=coverage,
        collection=dict(ctx, available=valid and detail.get("available",True), paused=detail.get("paused",False)))
    projected = rows[0]
    review = projected["review"]
    # Lack of incident evidence must not be described as no service impact.
    review["service_impact"] = ("confirmed" if review["confirmed"] else
        "not_confirmed" if coverage.get("incidents") == "ready" else "unconfirmed")
    active_cases = {ident for reason in review["reasons"] for ident in reason.get("cases", ())}
    review["cases"] = [{k: item.get(k) for k in ("id","source","controller","started","updated")}
        for item in ctx.get("incidents", ()) if valid and item.get("id") in active_cases and item.get("target") == detail["id"]
        and item.get("controller") == detail["controller"] and item.get("impact")
        and not item.get("observed_recovery") and item.get("source") in ("hang","hang_v15","availability","rf")
        and isinstance(item.get("id"), str)]
    review["cases"].sort(key=lambda case: (case["source"],case["id"],case["controller"]))
    projected.pop("maintenance_active", None)
    return projected


def link_review_inventory(view, ledger):
    """Keep a service ledger identity independent when Radio has never arrived.
    Resolve cross-namespace wired MAC only with a unique retained owner; a
    conflict is not a second AP. The raw UID is removed before return.
    """
    from collections import defaultdict
    known=defaultdict(set)
    owners=defaultdict(set)
    with view.lock:
        conflicts=set(getattr(view,"outside_owner_conflicts",()))
        for item in view.rows:
            pid=view.ap_index.get(item.get("id"))
            if pid:
                known[pid.partition(":")[2]].add(pid)
                owners[pid].add(item["controller"])
        output=[]; only=[]; unresolved=0
        for item in ledger:
            row=dict(item)
            uid=row.pop("_review_uid",None)
            owner=row.get("controller")
            if not uid or not owner:
                unresolved+=1
                continue
            candidates=known.get(uid.partition(":")[2],set())
            if candidates:
                if len(candidates)!=1:
                    unresolved+=1
                    continue
                pid=next(iter(candidates))
                if owners[pid]!={owner} or pid in conflicts:
                    unresolved+=1
                    continue
                output.append(dict(row,ap_token=view.token("obs-ap\0"+pid)))
            else:
                token=view.token("availability-review\0"+uid)
                from .search_filters import maintenance_id
                linked=dict(row,ap_token=token,maintenance_id=maintenance_id(view,uid))
                output.append(linked)
                only.append(dict(linked, _wired_search=view.token("search-wired\0" +
                    uid.partition(":")[2].replace(":", ""))))
        return output,only,unresolved


def load_review_context(view, context, *, controller="", narrow=False):
    """Load existing ledgers once per scoped list read; no transport calls.

    For band/channel/area restrictions only exact AP joins survive the caller's
    existing filter, and the summary is explicitly partial. A ledger fault or
    publication change cannot silently turn missing evidence into an all-clear.
    """
    import sqlite3
    from . import ap_stability_api, hang_web
    from .incident_workspace import cases
    context = context or {}
    now = int(view.clock())
    with view.lock:
        stamp = view.meta.get("published_at")
        scope = getattr(view,"observation_scope",None)
        windows = getattr(view,"history_windows",None)
        regular = getattr(view, "regular_connections", None)
    controls = {key:context[key] for key in ("paused_controllers","stopped_at") if key in context}
    result = dict(**controls,connections=[],hangs=[],incidents=[],complete=False,publication=stamp,
                  coverage={"connection":"unavailable","hang":"unavailable","incidents":"unavailable"},
                  unlinked_connection=0,unlinked_cases=0)
    if not context.get("owner"):
        return result
    try:
        if regular is not None:
            slots = getattr(scope, "slots", context.get("registered"))
            history = windows
            if scope is not None and history is None:
                from .observation_scope import _history_windows
                history, _ = _history_windows(view, scope)
            connection = regular.project(view, now=now, slots=slots, controller=controller,
                                         windows=history, admin=context.get("admin",False))
        else:
            led = ap_stability_api.query(view.store.stability,
                {"view":"overview","controller":controller},admin=context.get("admin",False),
                now=now,allowed_slots=getattr(scope,"slots",None),
                history_windows=windows,review_inventory=True)
            connection=led.get("connection") or {}
        rows,only,unresolved=link_review_inventory(view,connection.get("rows",[]))
        result["connections"]=rows
        result["ledger_only"]=only
        result["unlinked_connection"]=unresolved
        result["coverage"]["connection"]=connection.get("coverage","unavailable")
        result["connection_counts"]=connection.get("counts")
    except (OSError,sqlite3.Error,ValueError,RuntimeError,AttributeError):
        pass
    try:
        owners={slot:ip for ip,slot in context.get("owners",{}).items()}
        info=hang_web.noc_current(view,context["root"],{"noc_current":"1","controller":controller},
                                 owners=owners,admin=context.get("admin",False),review=True).get("hang_noc",{})
        result["hangs"]=info.get("rows",[])
        result["coverage"]["hang"]=info.get("state","unavailable")
    except (KeyError,ValueError,RuntimeError,AttributeError):
        pass
    try:
        # Same source limits and permission projection as the current case index.
        info=cases(view,context,section="current",start=max(0,now+1-366*86400),
                   end=now+1,page=1,size=1,controller=controller,workflow="all",_all_rows=True)
        matched_refs={(row["ref"],row["controller"]):row["ap_token"]
                      for row in result.get("ledger_only",())}
        conflict_tokens={view.token("obs-ap\0"+pid) for pid in getattr(view,"outside_owner_conflicts",())}
        case_rows=[]
        for row in info["rows"]:
            target=row.get("target")
            if target in conflict_tokens:
                target=None
            elif row["source"]=="availability":
                target=matched_refs.get((row.get("ref"),row["controller"]),target)
            case_rows.append(dict(row,target=target))
        result["case_rows"]=case_rows
        result["incidents"]=[row for row in case_rows if row["target"]]
        result["unlinked_cases"]=sum(row.get("impact") and not row.get("target") for row in case_rows)
        result["coverage"]["incidents"]="ready" if info["complete"] else "partial"
    except (OSError,sqlite3.Error,ValueError,RuntimeError,AttributeError):
        pass
    with view.lock:
        scope_changed=(scope!=getattr(view,"observation_scope",None) or
                       windows!=getattr(view,"history_windows",None))
        if scope_changed:
            # A permission or membership change invalidates even the
            # previously read case list. Never surface an older scope.
            return dict(**controls,connections=[],hangs=[],incidents=[],case_rows=[],complete=False,
                        coverage={"connection":"changed","hang":"changed","incidents":"changed"},
                        unlinked_connection=0,unlinked_cases=0)
        if (stamp!=view.meta.get("published_at") or view.meta.get("paused")
                or regular is not getattr(view, "regular_connections", None)):
            # An accepted open case is retained independently from a
            # collector gap. Its current AP association is not proven by a
            # changed/paused publication; keep only the already-authorized
            # case record and withhold current AP/connection projections.
            case_rows=[dict(case,target=None,can_open=False) for case in result.get("case_rows",())]
            return dict(**controls,connections=[],hangs=[],incidents=[],case_rows=case_rows,complete=False,
                        publication=stamp,coverage={"connection":"changed","hang":"changed",
                        "incidents":result["coverage"]["incidents"]},unlinked_connection=None,
                        unlinked_cases=None if narrow else sum(bool(r.get("impact")) for r in case_rows))
    if narrow:
        result["unlinked_connection"]=None
        result["unlinked_cases"]=None
    result["complete"]=(not narrow and not result["unlinked_connection"] and not result["unlinked_cases"]
        and result["coverage"]=={"connection":"observed","hang":"ready","incidents":"ready"})
    return result


def compact_noc_review(rows, summary, cases, *, narrow, at, _include_case_keys=False):
    """The NOC shares the AP cohort and case index, not independent RF totals."""
    from collections import Counter, defaultdict
    targets={(row["id"],row["controller"]) for row in rows}
    public_cases=[]
    for case in cases:
        linked=(case.get("target"),case.get("controller")) in targets
        if narrow and not linked:
            continue
        # A broad case stays visible even when current AP membership is
        # unproved. Never make that case an extra identified AP.
        public={key:case.get(key) for key in (
            "id","source","kind","name","controller","target","impact","reason",
            "started","updated","impact_at","observed_recovery","assignee","workflow","ref","can_open")}
        if not linked:
            public.update(target=None,can_open=False)
        public_cases.append(public)
    stages=Counter((row.get("workflow") or {}).get("stage") for row in public_cases)
    case_summary=dict(total=len(public_cases),impact_confirmed=sum(bool(row["impact"]) for row in public_cases),
        action_needed=stages["action_needed"],working=stages["working"],
        recovery_pending=stages["recovery_pending"],held=stages["held"],
        complete=not narrow and (summary.get("coverage") or {}).get("incidents")=="ready")
    joined=defaultdict(list)
    for case in public_cases:
        joined[case["target"],case["controller"]].append(case)
    items=[]
    for row in rows:
        review=row["review"]
        if not review["reasons"]:
            continue
        reading=row.get("operator_reading") or {}
        items.append({key:row.get(key) for key in ("id","ap_name","controller","ledger_ref",
            "ledger_only","prior_client_total","review_connection_ref")}|{"review":review,
            "operator_reading":{key:reading.get(key) for key in ("total_clients","client_total")},
            "cases":joined[row["id"],row["controller"]]})
    items.sort(key=lambda row:(REVIEW_ORDER.get(row["review"]["representative"],len(REVIEW_ORDER)),
                               row["ap_name"].casefold(),row["controller"],row["id"]))
    result={"schema":1,"at":at,"rows":items,"summary":summary,"cases":case_summary,
            "confirmed_cases":[row for row in public_cases if row["impact"]]}
    if _include_case_keys:
        # Internal current-cohort constraint, never included in NOC JSON.
        result["_case_keys"]={(row["source"],row["id"],row["controller"]) for row in public_cases}
    return result


def noc_review_frame(view, context, filters, *, source, rf_list_reference, desktop_cache=None, _include_case_keys=False):
    """Single local projection for compact NOC; no I/O to network/collector."""
    from .observations_view import summarize_aps
    controller=filters.get("controller","")
    narrow=any(filters.get(k) for k in ("q","band","rf_band","freshness","risk_status"))
    context=load_review_context(view,context,controller=controller,narrow=narrow)
    data=summarize_aps(view,source=source,query=filters.get("q",""),controller=controller,
        band=filters.get("band") or filters.get("rf_band",""),freshness=filters.get("freshness",""),
        risk_status=filters.get("risk_status",""),maintenance=filters.get("maintenance",""),
        rf_list_reference=rf_list_reference,desktop_cache=desktop_cache,
        review_mode="all",review_context=context,_all_review_rows=True)
    result=compact_noc_review(data["rows"],data["review_summary"],context.get("case_rows",()),
                              narrow=narrow,at=data["published_at"],_include_case_keys=_include_case_keys)
    result["generated_at"]=int(view.clock())
    return result
