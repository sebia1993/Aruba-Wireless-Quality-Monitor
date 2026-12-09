"""Bounded, privacy-minimized incident reports. No service-outage assertion."""
import csv,io,html
from datetime import datetime
from .reporting import KST,timestamp,cell
from .incidents import IDENT

STATES={"DETECTED":"최초 위험 관측","PERSISTENT":"지속 위험 관측","RECOVERING":"회복 관측 중",
    "RESOLVED":"RF 정책 정상화","TRANSIENT":"일시 위험","UNCONFIRMED":"현재 확인 불가",
    "CONTEXT_LOST":"관측 조건 변경 (정상화 아님)"}
CANDIDATES={"RF01":"단말 과점유/고부하","RF02":"저속 단말 영향","RF03":"재시도·동시 품질 저하 후보(과거 근거)",
    "RF04":"Radio 혼잡 관측","RF05":"동일 채널 경합 후보","RF06":"중첩 채널 경합 후보",
    "RF07":"외부 RF 간섭 의심","RF08":"관리 프레임 과다","AP01":"AP Radio 이상",
    "AP02":"AP 업링크 이상","CL01":"컨트롤러 부하","CL02":"클러스터 전환 영향","UNKNOWN":"원인 미확인"}
VERDICTS={"supported":"근거 지지","not_supported":"근거 반대/불충분","inconclusive":"판단 보류"}
REASONS={"radio_evidence":"Radio 관측 근거","other_evidence":"별도 운영자 확인","insufficient_evidence":"자료 부족","conflicting_evidence":"상충 자료"}
WITHHOLD_REASONS={
    "missing_input":"필수 입력 누락",
    "radio_not_in_risk":"Radio 위험 상태 아님",
    "radio_identity_mismatch":"대상 Radio 불일치",
    "epoch_or_source_mismatch":"Epoch 또는 출처 불일치",
    "epoch_or_source_unverified":"Counter Epoch 또는 출처 미검증",
    "missing_time_or_window":"관측 시각 또는 구간 겹침 정보 누락",
    "time_alignment_exceeded":"관측 시각 정렬 기준(30초) 초과",
    "counter_overlap_below_80pct":"카운터 구간 겹침 80% 미만",
    "inactive_or_contradictory_traffic":"활성 트래픽 미확인 또는 입력 모순",
    "unvalidated_airtime_semantics":"Airtime 필드 의미 현장 미검증",
    "missing_airtime_value":"Airtime 값 누락",
    "insufficient_peer_impact":"동일 Radio 비교 단말 영향 기준 미달",
    "below_occupancy_candidate_floor":"과점유 후보 기준 미달",
    "unaligned_indirect_comparison_cohort":"간접 비교 구간·집단 불일치",
    "insufficient_indirect_activity_evidence":"간접 활동·점유 정성 근거 부족",
    "no_sustained_low_rate":"지속 저속 전송 미확인",
    "idle_low_rate_client":"유휴 저속 단말(활성 트래픽 없음)",
    "missing_occupancy_or_indirect_evidence":"점유 또는 간접 근거 부족",
    "unverified_management_counter":"관리 프레임 카운터 미검증",
    "invalid_observation_interval":"유효하지 않은 관측 구간",
    "missing_management_counter":"관리 프레임 카운터 값 누락",
    "counter_reset_or_decrease":"카운터 초기화 또는 감소 감지",
    "no_excessive_management_frames":"과다 관리 프레임 기준 미달",
    "unvalidated_radio_stats_semantics":"D03 Radio 통계 필드 의미 미검증",
    "missing_radio_error_evidence":"AP Radio 오류 증가 근거 없음",
    "unvalidated_rf_semantics":"RF 간섭 관측 필드 현장 미검증",
    "no_interference_or_noise_anomaly":"RF 간섭/노이즈 이상 기준 미달",
    "neighbor_evidence_unverified":"인접 Wi-Fi 관측 미확인",
    "neighbor_context_mismatch":"인접 Wi-Fi 관측 문맥 불일치",
    "neighbor_observation_expired":"인접 Wi-Fi 관측 만료 또는 지연",
    "neighbor_evidence_incomplete":"인접 Wi-Fi 관측 상한 초과(일부 누락)",
    "neighbor_explanation_unclear":"인접 Wi-Fi 설명 여부 불명확",
    "explained_by_wifi_neighbors":"인접 Wi-Fi 경합으로 설명됨",
    "approval_expired_or_revoked":"승인 만료 또는 철회",
    "unvalidated_ap_port_semantics":"AP 포트 업링크 필드 현장 미검증",
    "no_ap_port_anomaly_observed":"AP 포트 이상 미관측",
}

def line(value):
    if value is None:return "미확인"
    return " ".join(str(value).split())[:250] or "미확인"

def time_label(value):
    return timestamp(value) if value is not None else "미확인"

def metric(value,unit):
    return "미확인" if value is None else line(value)+unit

def names(evidence):
    parts=[]
    raw=evidence.get("candidates")
    if not isinstance(raw,(list,tuple)):raw=()
    for c in raw:
        if not isinstance(c,dict):continue
        code=c.get("code")
        label=CANDIDATES.get(code,"미확인 후보")
        if code in ("RF01","RF02") and c.get("method")=="indirect":
            label+=" (간접 정성 후보 · 수치 Airtime 아님)"
        parts.append(label)
    return ", ".join(parts) or "원인 미확인"

def _format_contrary(token, item):
    text=line(token)
    if text.lower().startswith("airtime_percent="):
        method=item.get("method")
        if method in ("measured","estimated"):
            return text
        if method=="indirect":
            return "legacy_indirect_ratio_not_airtime"
        return "legacy_unverified_method_ratio(측정 방식 미확인 과거 기록)"
    return text

def _withheld_entries(evidence):
    ce=evidence.get("cause_evaluation")
    if not isinstance(ce,dict):return []
    raw=ce.get("withheld")
    if not isinstance(raw,list):return []
    out=[]
    for item in raw:
        if not isinstance(item,dict):continue
        code=item.get("evaluated_for")
        reason=item.get("withhold_reason")
        if not isinstance(reason,str) or not reason.strip():continue
        raw_contrary=item.get("contrary_evidence")
        if not isinstance(raw_contrary,(list,tuple)):
            raw_contrary=()
        contrary=[_format_contrary(c, item) for c in raw_contrary if c is not None and str(c).strip()]
        out.append({"code":line(code) if code else "미지정",
                    "label":CANDIDATES.get(code,"미확인 후보") if isinstance(code,str) else "원인 미확인",
                    "reason_code":line(reason),
                    "reason_label":WITHHOLD_REASONS.get(reason,line(reason)),
                    "contrary":contrary})
    return out

def _common_group(detail):
    """Bounded privacy-minimized projection of validated historical detail."""
    group=detail.get("common_incident_lifecycle")
    if group is None:return None
    unavailable={"status":"unavailable"}
    if not isinstance(group,dict):return unavailable
    parent=group.get("parent_id")
    if not isinstance(parent,str) or not IDENT.fullmatch(parent):return unavailable
    if group.get("verified") is not False or group.get("service_impact")!="unverified":return unavailable
    members=group.get("members")
    status=group.get("status")
    if (status not in ("not_all_resolved_observed","all_children_resolved_observed")
            or not isinstance(members,list) or not 2<=len(members)<=201
            or type(group.get("child_count")) is not int or group["child_count"]!=len(members)):
        return unavailable
    ids=set();resolved=[];projected=[]
    def valid_time(value):
        if type(value) is not int or value<0:return False
        try:timestamp(value)
        except (ValueError,OverflowError,OSError):return False
        return True
    for member in members:
        if not isinstance(member,dict):return unavailable
        ident,rev,at=(member.get(k) for k in ("incident_id","initial_revision","resolved_at"))
        if (not isinstance(ident,str) or not IDENT.fullmatch(ident) or ident in ids
                or ident==parent or type(rev) is not int or not 1<=rev<=2**63-1
                or (at is not None and not valid_time(at))):return unavailable
        ids.add(ident)
        if at is not None:resolved.append(at)
        projected.append({"incident_id":ident,"initial_revision":rev,"resolved_at":at})
    first=min(resolved) if resolved else None
    last=max(resolved) if resolved else None
    if (detail.get("incident_id") not in ids or type(group.get("resolved_count")) is not int
            or group["resolved_count"]!=len(resolved)
            or group.get("first_resolved_at")!=first or group.get("last_resolved_at")!=last
            or (status=="all_children_resolved_observed")!=(len(resolved)==len(members))):
        return unavailable
    terminal=group.get("terminal_observation")
    closed=lost=last_closed=None
    if isinstance(terminal,dict):
        n,l,at=(terminal.get(k) for k in ("closed_count","context_lost_count","last_closed_at"))
        if (type(n) is int and type(l) is int and len(resolved)<=n<=len(members)
                and l==n-len(resolved) and 0<=l<=n
                and ((n==0 and at is None) or (n>0 and valid_time(at)
                    and (last is None or at>=last)))):
            closed,lost,last_closed=n,l,at
    elif "terminal_observation" not in group and len(resolved)==len(members):
        # Older report detail had only explicit resolution evidence.
        closed,lost,last_closed=len(resolved),0,last
    retention=group.get("retention")
    recheck=retention.get("recheck_not_before") if isinstance(retention,dict) and retention.get("status")=="held" else None
    if recheck is not None and (not valid_time(recheck) or closed!=len(members)
            or last_closed is None or recheck<=last_closed):
        recheck=None
    return {"status":status,"parent_id":parent,"members":projected,
            "child_count":len(members),"resolved_count":len(resolved),
            "first_resolved_at":first,"last_resolved_at":last,"recheck_not_before":recheck,
            "closed_count":closed,"context_lost_count":lost,"last_closed_at":last_closed}

def _cl01_comparisons(detail,group):
    """Report only bounded historical CL01 projections, never live measurements.

    The authenticated detail already validates the immutable parent and ledger.
    Reuse its projection contracts here; export no terminal IDs or raw payload.
    """
    from .common_incidents import project_initial_observation,project_pre_risk,project_post_recovery
    lifecycle=detail["common_incident_lifecycle"]
    ids={m["incident_id"]:m for m in group["members"]}
    metrics=("cpu_percent","datapath_max_1s_percent","datapath_max_4s_percent")
    def project(stage,resource,radio_at,count=None,positive=None,normal=None):
        times=(resource["cpu_at"],resource["datapath_at"],radio_at)
        try:
            labels=[timestamp(t) for t in times]
        except (ValueError,OverflowError,OSError):
            return {"common_cl01_stage":stage,"common_cl01_status":"unavailable"}
        return dict(common_cl01_stage=stage,common_cl01_status="historical_observation",
            common_cpu_at_kst=labels[0],common_datapath_at_kst=labels[1],
            common_radio_at_kst=labels[2],common_cpu_percent=resource[metrics[0]],
            common_datapath_max_1s_percent=resource[metrics[1]],
            common_datapath_max_4s_percent=resource[metrics[2]],
            common_radio_count=count,common_positive_risk_radio_count=positive,
            common_policy_normal_radio_count=normal)
    initial=project_initial_observation(lifecycle.get("initial_observation"),ids)
    unavailable=lambda stage:{"common_cl01_stage":stage,"common_cl01_status":"unavailable"}
    if initial is None:
        return [unavailable(stage) for stage in ("pre_risk","initial","post_recovery")]
    prior=lifecycle.get("pre_risk_observation")
    before=None
    if isinstance(prior,dict) and isinstance(prior.get("resource"),dict):
        resource=prior["resource"]
        first=resource.get("risk_first_at")
        if type(first) is int and first<=initial["radio_at"]:
            before=project_pre_risk(resource,prior.get("rf"),first,len(ids))
    post=lifecycle.get("post_recovery_observation")
    after=None
    if isinstance(post,dict) and group["status"]=="all_children_resolved_observed":
        terminal=post.get("terminal")
        if isinstance(terminal,list) and len(terminal)==len(ids):
            seen=set()
            for entry in terminal:
                if not isinstance(entry,list) or len(entry)!=3:break
                ident,rev,at=entry
                if (not isinstance(ident,str) or ident not in ids or ident in seen
                        or type(rev) is not int or not ids[ident]["initial_revision"]<rev<=2**63-1
                        or type(at) is not int or at!=ids[ident]["resolved_at"]):break
                seen.add(ident)
            else:
                after=project_post_recovery(post,terminal,initial["radio_at"],len(ids))
    result=[]
    if before is None:result.append(unavailable("pre_risk"))
    else:
        rf=before["rf"]
        result.append(project("pre_risk",before["resource"],rf["radio_at"],rf["radio_count"],
                              rf["prior_positive_risk_radio_count"],rf["prior_policy_normal_radio_count"]))
    result.append(project("initial",initial,initial["radio_at"],len(ids),len(ids)))
    result.append(project("post_recovery",after,after["radio_at"],after["radio_count"])
                  if after is not None else unavailable("post_recovery"))
    return result


def _recurrence_rows(detail):
    """Export two distinct historical assessments; no live/causal inference.

    The retained 30-day lookup can change as evidence expires. The initial
    30-minute assessment is immutable and may outlive the prior incident.
    Neither a missing retained row nor an absent legacy assessment is proof
    that no earlier incident occurred.
    """
    first=detail.get("first_at")
    ident=detail.get("incident_id")
    def valid_time(value):
        if type(value) is not int or value<0:return False
        try:timestamp(value)
        except (ValueError,OverflowError,OSError):return False
        return True
    def prior_id(value):
        return isinstance(value,str) and IDENT.fullmatch(value) and value!=ident
    def relation_row(kind,status,window):
        return {"record_type":kind,"relation_status":status,
                "relation_window_seconds":window}
    def observed(kind,window,prior,end,gap,**extra):
        return dict(relation_row(kind,"historical_observation",window),
            related_incident_id=prior,related_ended_at_kst=timestamp(end),
            relation_gap_seconds=gap,**extra)

    from .incidents import PRIOR_OBSERVATION_DAYS,REPEAT_OBSERVATION_SECONDS
    window=PRIOR_OBSERVATION_DAYS*86400
    prior=detail.get("prior_resolved_observation")
    if (type(detail.get("prior_observation_window_days")) is not int
            or detail["prior_observation_window_days"]!=PRIOR_OBSERVATION_DAYS
            or not valid_time(first) or "prior_resolved_observation" not in detail):
        yield relation_row("prior_resolved_observation","unavailable",window)
    elif prior is None:
        yield relation_row("prior_resolved_observation","not_found_in_retained_window",window)
    elif (isinstance(prior,dict) and prior_id(prior.get("incident_id"))
            and prior.get("relation")=="same_observation_context"
            and prior.get("service_impact")=="unverified"
            and all(valid_time(prior.get(k)) for k in ("first_at","persistent_at","ended_at"))
            and prior["first_at"]<=prior["persistent_at"]<=prior["ended_at"]<first
            and type(prior.get("gap_seconds")) is int
            and 0<prior["gap_seconds"]==first-prior["ended_at"]<=window):
        yield observed("prior_resolved_observation",window,prior["incident_id"],
            prior["ended_at"],prior["gap_seconds"],
            related_first_at_kst=timestamp(prior["first_at"]),
            related_persistent_at_kst=timestamp(prior["persistent_at"]))
    else:
        yield relation_row("prior_resolved_observation","unavailable",window)

    window=REPEAT_OBSERVATION_SECONDS
    repeat=detail.get("repeat_observation")
    assessed=detail.get("repeat_observation_assessed")
    if (type(detail.get("repeat_observation_window_seconds")) is not int
            or detail["repeat_observation_window_seconds"]!=window
            or not valid_time(first) or "repeat_observation" not in detail):
        yield relation_row("repeat_observation","unavailable",window)
    elif assessed is False and repeat is None:
        yield relation_row("repeat_observation","not_recorded",window)
    elif assessed is True and repeat is None:
        yield relation_row("repeat_observation","no_repeat_recorded_at_creation",window)
    elif (assessed is True and isinstance(repeat,dict)
            and prior_id(repeat.get("prior_incident_id"))
            and repeat.get("relation")=="repeat_rf_observation"
            and repeat.get("service_impact")=="unverified"
            and valid_time(repeat.get("prior_ended_at"))
            and type(repeat.get("gap_seconds")) is int
            and 0<repeat["gap_seconds"]==first-repeat["prior_ended_at"]<=window):
        yield observed("repeat_observation",window,repeat["prior_incident_id"],
            repeat["prior_ended_at"],repeat["gap_seconds"])
    else:
        yield relation_row("repeat_observation","unavailable",window)


def summary(detail):
    first=datetime.fromtimestamp(detail["first_at"],KST)
    weekday="월화수목금토일"[first.weekday()]
    e=detail["evidence"]
    state=STATES.get(detail.get("display_state",detail["state"]),"미확인")
    lines=[f'□ {first.month}/{first.day}({weekday}) {line(detail["ap_name"])} {line(detail["band"])} Radio 위험 관측',
        f'- 관측시간 : {time_label(detail["first_at"])} ~ {time_label(detail["last_at"])} (실제 서비스 영향 미확인)',
        '- 내용',f'  * 관측 상태 : {state}',
        f'  * 판단 근거 #{detail["revision"]} ({time_label(e.get("observed_at"))}) : 채널 사용률 {metric(e.get("utilization"),"%")}, 간섭률 {metric(e.get("interference"),"%")}, NF {metric(e.get("noise")," dBm")}',
        f'  * 원인 후보 : {names(e)} (확정 원인 아님)',
        '- 조치내용']
    if any(n.get("confidence")=="low" for n in e.get("neighbor_evidence",[])):
        lines.insert(-1,"  * 인접 채널 중첩은 장비 관측값에 근거한 추정입니다 (낮은 신뢰도).")
    if e.get("client_correlation"):
        a=e["client_correlation"]
        lines.insert(-1,f'  * RF03 과거 집계 근거 : {time_label(a["interval_end"])} / 후보 단말 {a["candidate_count"]}대, 비교 단말 최소 {a["min_comparable"]}대 / 저하 단말 최소 {a["min_degraded"]}대 (낮은 신뢰도, 단말 원인 미확정)')
    prior,repeat=_recurrence_rows(detail)
    if prior["relation_status"]=="historical_observation":
        lines.insert(-1,f'  * 동일 관측 문맥 이전 RF 정책 정상화 : {prior["related_ended_at_kst"]} / 이번 최초 관측까지 {prior["relation_gap_seconds"]}초 (동일 원인 및 서비스 영향 미확인)')
    elif prior["relation_status"]=="not_found_in_retained_window":
        lines.insert(-1,"  * 보존된 30일 범위 내 이전 RF 정책 정상화 기록 미발견 (이전 장애 없음으로 판정하지 않음)")
    else:
        lines.insert(-1,"  * 이전 RF 정책 정상화 이력 확인 불가")
    if repeat["relation_status"]=="historical_observation":
        lines.insert(-1,f'  * 30분 이내 반복 RF 위험 관측 : 이전 RF 정책 정상화 후 {repeat["relation_gap_seconds"]}초 (별도 관측 사건, 동일 원인 및 서비스 장애 미확인)')
    elif repeat["relation_status"]=="no_repeat_recorded_at_creation":
        lines.insert(-1,"  * 최초 관측 시 30분 이내 반복 RF 위험 근거 미기록 (서비스 장애 여부 미확인)")
    else:
        lines.insert(-1,"  * 최초 반복 RF 위험 평가 기록 확인 불가")
    group=_common_group(detail)
    if group is not None:
        if group["status"]=="unavailable":
            lines.insert(-1,"  * 공통 Incident 최초 집단 근거 확인 불가 (구성원 및 정상화 이력 미표시)")
        else:
            lines.insert(-1,f'  * 공통 Incident {group["parent_id"]} : 최초 집단 {group["child_count"]}개 / 명시적 RF 정상화 기록 {group["resolved_count"]}개 (현재 정상 및 서비스 영향 미확인)')
            lines.insert(-1,f'  * 집단 최초/마지막 RF 정상화 기록 : {time_label(group["first_resolved_at"])} / {time_label(group["last_resolved_at"])}')
            if group["closed_count"] is not None:
                lines.insert(-1,f'  * 하위 이력 종료 기록 : {group["closed_count"]}/{group["child_count"]}개 / 관측 조건 변경 {group["context_lost_count"]}개 (정상화 아님) / 마지막 종료 {time_label(group["last_closed_at"])}')
            lines.insert(-1,f'  * 최소 보존기간 재검토 가능 시각 : {time_label(group["recheck_not_before"])} (삭제 승인 아님)')
            labels={"pre_risk":"장애 전","initial":"최초 위험","post_recovery":"RF 정상화 이후"}
            for row in _cl01_comparisons(detail,group):
                stage=labels[row["common_cl01_stage"]]
                if row["common_cl01_status"]!="historical_observation":
                    lines.insert(-1,f'  * CL01 {stage} 비교 : 미확인')
                    continue
                lines.insert(-1,f'  * CL01 {stage} 과거 관측 : CPU {metric(row["common_cpu_percent"],"%")} ({row["common_cpu_at_kst"]}), Datapath 1초/4초 {metric(row["common_datapath_max_1s_percent"],"%")}/{metric(row["common_datapath_max_4s_percent"],"%")} ({row["common_datapath_at_kst"]}), Radio 관측 {row["common_radio_at_kst"]} (원인·서비스 영향 미확정)')
    reviews=detail.get("reviews",[])
    distinct_codes=sorted({c["code"] for c in detail.get("evidence",{}).get("candidates",[])
                           if isinstance(c,dict) and isinstance(c.get("code"),str) and c["code"]!="UNKNOWN"})
    if len(distinct_codes)>=2:
        lines.append(f'  * 복합 원인 후보 관측 : {", ".join(distinct_codes)} (단일 원인 확정 불가)')
    withheld_entries=_withheld_entries(e)
    if withheld_entries:
        parts=[]
        for w in withheld_entries:
            part=f'{w["code"]}({w["label"]}): {w["reason_label"]} [{w["reason_code"]}]'
            if w["contrary"]:
                part+=f' / 반대 근거: {", ".join(w["contrary"])}'
            parts.append(part)
        lines.append("  * 원인 후보 보류 사유 : "+"; ".join(parts))
    if reviews:
        r=reviews[0]
        current="현재 근거" if r["revision"]==detail["revision"] else "이전 근거"
        lines.append(f'  * 운영자 검증 : {VERDICTS.get(r["verdict"],"미확인")} / {REASONS.get(r["reason"],"미확인")} / {CANDIDATES.get(r["candidate"],"미확인")} ({current} #{r["revision"]}, {time_label(r["at"])})')
        if any(x.get("reason")=="conflicting_evidence" for x in reviews):
            lines.append("  * 상충 증거 기록 존재 (원인 후보 재검토 필요)")
        if any(x.get("reason")=="insufficient_evidence" for x in reviews):
            lines.append("  * 자료 부족 검토 기록 존재 (추가 근거 확인 필요)")
    else:lines.append("  * 운영자 검증 기록 없음")
    lines.append("  * 실제 장비 조치 및 서비스 정상화 여부는 기록되지 않음")
    if detail.get("timeline_truncated") or detail.get("reviews_truncated"):
        lines.append("  * 보고서 조회 상한으로 일부 과거 이력은 생략됨")
    return "\n".join(lines)+"\n"

HEADERS=("record_type","incident_id","ap_name","controller","band","revision","observed_at_kst",
    "state","utilization_percent","interference_percent","noise_dbm","quality_score","candidates",
    "neighbor_evidence","client_correlation_evidence","review_verdict","review_reason","review_candidate","service_impact","truncated",
    "event_at_kst","common_parent_id","common_status","common_child_count","common_resolved_count",
    "common_first_resolved_at_kst","common_last_resolved_at_kst","common_recheck_not_before_kst",
    "common_member_id","common_initial_revision","common_member_resolved_at_kst",
    "common_cl01_stage","common_cl01_status","common_cpu_at_kst","common_datapath_at_kst",
    "common_radio_at_kst","common_cpu_percent","common_datapath_max_1s_percent",
    "common_datapath_max_4s_percent","common_radio_count","common_positive_risk_radio_count",
    "common_policy_normal_radio_count","relation_status","relation_window_seconds",
    "related_incident_id","related_first_at_kst","related_persistent_at_kst",
    "related_ended_at_kst","relation_gap_seconds",
    "common_closed_count","common_context_lost_count","common_last_closed_at_kst",
    "cause_withheld_reasons","cause_contrary_evidence")

def rows(detail):
    common={"incident_id":detail["incident_id"],"ap_name":detail["ap_name"],"controller":detail["controller"],
        "band":detail["band"],"service_impact":"unverified",
        "truncated":bool(detail.get("timeline_truncated") or detail.get("reviews_truncated"))}
    def observation(kind,revision,state,e,event_at=None):
        wh=_withheld_entries(e)
        wh_reasons="; ".join(f'{w["code"]}:{w["reason_code"]}({w["reason_label"]})' for w in wh)
        wh_contrary="; ".join(f'{w["code"]}:{",".join(w["contrary"])}' for w in wh if w["contrary"])
        return dict(common,record_type=kind,revision=revision,observed_at_kst=time_label(e.get("observed_at")),
            event_at_kst=time_label(event_at) if event_at is not None else None,state=state,
            utilization_percent=e.get("utilization"),interference_percent=e.get("interference"),
            noise_dbm=e.get("noise"),quality_score=e.get("quality_score"),
            candidates=",".join(line(c.get("code")) for c in (e.get("candidates") if isinstance(e.get("candidates"),(list,tuple)) else ()) if isinstance(c,dict) and isinstance(c.get("code"),str)),
            client_correlation_evidence=("historical aggregate / "+time_label(e["client_correlation"]["interval_end"])+
                " / candidate count "+str(e["client_correlation"]["candidate_count"])+
                " / min comparable "+str(e["client_correlation"]["min_comparable"])+
                " / min degraded "+str(e["client_correlation"]["min_degraded"])+" / low confidence" if e.get("client_correlation") else ""),
            neighbor_evidence="; ".join(line(n.get("ap_name"))+" "+line(n.get("candidate"))+" CH "+line(n.get("channel"))+
                " / overlap "+line(n.get("overlap_mhz"))+" MHz / OTA "+time_label(n.get("neighbor_at"))+
                (" / observed overlap, low confidence" if n.get("confidence")=="low" else "") for n in e.get("neighbor_evidence",[])),
            cause_withheld_reasons=wh_reasons,
            cause_contrary_evidence=wh_contrary)
    yield observation("summary",detail["revision"],detail.get("display_state",detail["state"]),detail["evidence"])
    for relation in _recurrence_rows(detail):
        yield dict(incident_id=detail["incident_id"],service_impact="unverified",**relation)
    for x in detail["timeline"]:
        yield observation("evidence",x["revision"],x["state"],x["evidence"],x["at"])
    for x in detail["reviews"]:
        yield dict(common,record_type="review",revision=x["revision"],event_at_kst=time_label(x["at"]),
            review_verdict=x["verdict"],review_reason=x["reason"],review_candidate=x["candidate"])

    group=_common_group(detail)
    if group is not None:
        # Keep parent/member rows separate from per-Radio metrics and reviews.
        # Only explicitly projected opaque identifiers and historical times.
        context={"incident_id":detail["incident_id"],"service_impact":"unverified",
                 "common_status":group["status"]}
        if group["status"]=="unavailable":
            yield dict(context,record_type="common_group")
        else:
            context["common_parent_id"]=group["parent_id"]
            yield dict(context,record_type="common_group",
                common_child_count=group["child_count"],common_resolved_count=group["resolved_count"],
                common_first_resolved_at_kst=time_label(group["first_resolved_at"]),
                common_last_resolved_at_kst=time_label(group["last_resolved_at"]),
                common_recheck_not_before_kst=time_label(group["recheck_not_before"]),
                common_closed_count=group["closed_count"],common_context_lost_count=group["context_lost_count"],
                common_last_closed_at_kst=time_label(group["last_closed_at"]))
            for member in group["members"]:
                yield dict(context,record_type="common_member",
                    common_member_id=member["incident_id"],common_initial_revision=member["initial_revision"],
                    common_member_resolved_at_kst=time_label(member["resolved_at"]))
            for comparison in _cl01_comparisons(detail,group):
                yield dict(context,record_type="common_cl01_comparison",**comparison)

def incident_csv(detail):
    out=io.StringIO(newline="")
    w=csv.writer(out);w.writerow(HEADERS)
    for row in rows(detail):w.writerow([cell(row.get(k)) for k in HEADERS])
    return ("\ufeff"+out.getvalue()).encode("utf-8")

def incident_html(detail):
    esc=lambda x:html.escape("" if x is None else str(x),quote=True)
    header="".join("<th>"+esc(k)+"</th>" for k in HEADERS)
    body="".join("<tr>"+"".join("<td>"+esc(r.get(k))+"</td>" for k in HEADERS)+"</tr>" for r in rows(detail))
    return ("<!doctype html><html lang='ko'><head><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>"
        "<title>AWQM Radio 위험 관측 보고서</title><style>body{font:14px system-ui,sans-serif;color:#182331;margin:28px}"
        "pre{white-space:pre-wrap;font:inherit;background:#f5f7fa;padding:16px}table{border-collapse:collapse;width:100%}"
        "th,td{border:1px solid #d5dce5;padding:7px;text-align:left}th{background:#edf1f6}.scroll{overflow:auto}</style></head>"
        "<body><h1>Radio 위험 관측 보고서</h1><p>Radio 지표의 정책 관측 · 실제 서비스 영향 및 원인 미확인</p>"
        "<pre>"+esc(summary(detail))+"</pre><h2>근거 및 검증 이력</h2><div class='scroll'><table><thead><tr>"+header+"</tr></thead><tbody>"+body+
        "</tbody></table></div></body></html>").encode("utf-8")
