"""CL02: bounded observation of an AAC change and RF quality difference.

The existing physical Radio merger and committed, context-matched quality
ledger are the sole inputs. Two non-overlapping complete cluster windows
are required. An AAC change breaks the Radio epoch: compare separately
observed gauge states only, never counter continuity, outage, failover
cause, or a verified root cause. Optional aggregate receipt archival never
restores the live baseline. No new CLI or raw IDs.
"""
import re
from .quality_ledger import quality_scope
from collections import defaultdict
from copy import deepcopy
from .controller_load_review import AP_ID
from .cluster import MEMBERSHIP


class ClusterTransitionReview:
    MAX_RADIOS=4096

    def __init__(self,controllers,archive=None):
        self.controllers=frozenset(controllers)
        self.archive=archive
        self.clear()

    def clear(self):
        self.previous=None
        self.result=None
        self.blocked_through=None
        self.last_now=None
        # Keep a high-water mark even when an incomplete/conflicting
        # observation invalidates the comparison baseline.
        self.window_end=None

    @staticmethod
    def withheld(reason):
        return {"status":"not_evaluated","reason":reason}

    def _membership_frame(self,frames,targets,lo,hi,now):
        """Existing C03 observations only; no field validation or cause claim."""
        if not targets or set(targets)!=self.controllers or len(set(targets.values()))!=len(targets):
            return None
        reverse={v:k for k,v in targets.items()}
        times=[];states={}
        for source,address in sorted(targets.items()):
            reading=(frames.get(source) or {}).get("readings",{}).get(MEMBERSHIP)
            if not reading or reading.status!="success" or not 0<=now-reading.observed_at<=120:
                return None
            rows={r["address"]:r for r in reading.data}
            if len(rows)!=len(reading.data) or set(rows)!=set(reverse):
                return None
            for addr,row in rows.items():
                if row["type"]!=("self" if addr==address else "peer") or row["state"]=="UNKNOWN":
                    return None
                states[(source,reverse[addr])]=row["state"]
            times.append(reading.observed_at)
        if max(hi,*times)-min(lo,*times)>30:
            return None
        return (tuple(times),states,tuple(sorted(targets.items())))

    @staticmethod
    def _membership_comparison(previous,current):
        old,new=previous[6],current[6]
        if (old is None or new is None or old[2]!=new[2]
                or max(previous[1],*old[0])>=min(current[0],*new[0])):
            return {"status":"not_evaluated","reason":"complete_aligned_membership_required"}
        changes=sum(old[1][key]!=value for key,value in new[1].items())
        # Compare the same directional peer/self claims in both complete
        # windows. A disagreement ceasing is not evidence of recovery.
        def disagreements(states):
            return {(source,target) for (source,target),state in states.items()
                    if source!=target and state!=states[(target,target)]}
        prior_disagreements=disagreements(old[1])
        current_disagreements=disagreements(new[1])
        return {"status":"observed","scope":"field_unvalidated_cluster_observations",
                "prior_start":min(old[0]),"prior_end":max(old[0]),
                "current_start":min(new[0]),"current_end":max(new[0]),
                "directional_observations":len(new[1]),"changed_observations":changes,
                "prior_peer_self_disagreements":len(prior_disagreements),
                "current_peer_self_disagreements":len(current_disagreements),
                "new_peer_self_disagreements":len(current_disagreements-prior_disagreements),
                "ceased_peer_self_disagreements":len(prior_disagreements-current_disagreements),
                "persistent_peer_self_disagreements":len(prior_disagreements&current_disagreements)}

    @staticmethod
    def _gauge_ranges(pairs):
        """Ranges of the same matched Radios, not deltas or all-AP averages.

        The caller supplies only accepted valid gauge records. Preserve each
        phase's independent extrema; never imply continuity across AAC epochs.
        """
        metrics = ("utilization", "interference", "noise")
        return {
            phase: {
                metric: {"min": min(pair[index][offset] for pair in pairs),
                         "max": max(pair[index][offset] for pair in pairs)}
                for offset, metric in enumerate(metrics, 6)
            }
            for index, phase in enumerate(("prior", "current"))
        }

    @staticmethod
    def _gauge_state(record):
        """Only explicit, policy-aligned normal or positive risk observations."""
        if record[9]=="NORMAL" and record[6]<50 and record[7]<10 and record[8]<=-90:
            return "normal"
        if record[9] in ("DETECTED","PERSISTENT") and (
                record[6]>=75 or record[7]>=30 or record[8]>-80):
            return "risk"
        return None

    @classmethod
    def _pair_states(cls,old,new):
        """Classify an already identity-matched pair without assuming continuity."""
        if old[0]!=new[0] or old[2:5]!=new[2:5] or old[5]>=new[5]:
            return "incompatible",None,None
        prior_state,state=cls._gauge_state(old),cls._gauge_state(new)
        if prior_state is None or state is None:
            return "ambiguous",None,None
        return "comparable",prior_state,state

    def observe(self,snapshots,frames,radios,quality,now,targets=None):
        result=self._observe(snapshots,frames,radios,quality,now,targets)
        if self.archive is not None and result.get("status") in ("transition_observation", "comparison_observation"):
            result["archive_status"]=self.archive.record(result,now)
        return result

    def _observe(self,snapshots,frames,radios,quality,now,targets=None):
        def reset(reason):
            self.previous=None
            self.result=None
            return self.withheld(reason)
        if self.last_now is not None and now<self.last_now:
            # A wall-clock rollback is not a new observation epoch.
            # Preserve the temporal watermark and wait for fresh evidence.
            return reset("window_replay_or_overlap")
        self.last_now=now
        by={s.controller:s for s in snapshots}
        if len(self.controllers)<2 or len(by)!=len(snapshots) or set(by)!=self.controllers:
            return reset("complete_cluster_required")
        times=[];context=[];untils=[];gaps=[];source_times=[]
        for name,s in sorted(by.items()):
            frame=frames.get(name) or {}
            if (not frame.get("connected") or not s.field_tag or not s.field_connection
                or frame.get("_field_connection")!=s.field_connection
                or not s.field_until or now>=s.field_until
                or s.anchor_at is None or s.inventory_at is None
                or not 0<=now-s.inventory_at<=660):
                return reset("matching_attestation_required")
            times.extend((s.observed_at,s.anchor_at))
            source_times.append((name,s.observed_at,s.anchor_at))
            context.append((name,s.field_tag,s.field_connection,s.field_profile))
            untils.append(s.field_until)
            gaps.append(270 if s.field_profile=="safe" else 90)
        lo,hi=min(times),max(times)
        if not 0<=now-hi or now-lo>90 or hi-lo>30:
            return reset("time_unaligned")
        if self.blocked_through is not None and lo<=self.blocked_through:
            return reset("radio_observation_unusable")
        same_window=self.previous is not None and self.previous[:2]==(lo,hi)
        if not same_window and self.window_end is not None and lo<=self.window_end:
            # Do not promote overlapping or older observations to a baseline.
            # A partially newer window also cannot be replayed after rejection.
            self.window_end=max(self.window_end,hi)
            return reset("window_replay_or_overlap")
        self.window_end=hi if self.window_end is None else max(self.window_end,hi)
        context=tuple(context)
        records={}
        for r in radios:
            s=by.get(r.controller)
            q=quality.get(r.radio_id,{})
            if (s is None or r.observed_at!=s.observed_at
                or r.source!="aos8-cli-unvalidated" or not r.valid
                or not AP_ID.fullmatch(r.ap_id) or not r.radio_id.startswith(r.ap_id+":")
                or not re.fullmatch(r"[0-9]+",r.radio_id[len(r.ap_id)+1:],re.ASCII)
                or q.get("scope")!=quality_scope(s.field_tag)
                or q.get("observed_at")!=r.observed_at or q.get("approval")!=s.field_tag[:12]
                or not now<q.get("valid_until",0)):
                continue
            # The merger's epoch is AAC:band:mode. Require the same
            # band/mode/channel, without claiming epoch continuity.
            prefix=r.controller+":"
            if not r.epoch.startswith(prefix):
                continue
            record=(r.ap_id,r.controller,r.band,r.channel,r.epoch[len(prefix):],
                    r.observed_at,r.utilization,r.interference,r.noise,q.get("status"))
            if r.radio_id in records and records[r.radio_id]!=record:
                self.blocked_through=hi
                return reset("radio_observation_unusable")
            records[r.radio_id]=record
            untils.append(q["valid_until"])
            if len(records)>self.MAX_RADIOS:
                self.blocked_through=hi
                return reset("radio_observation_unusable")
        membership=self._membership_frame(frames,targets,lo,hi,now)
        current=(lo,hi,context,records,min(untils),tuple(source_times),membership)
        previous=self.previous
        if previous is not None and previous[:2]==current[:2]:
            if previous[2]!=context:
                return reset("matching_attestation_required")
            if previous[5]!=current[5]:
                return reset("window_replay_or_overlap")
            if previous[3]!=records:
                self.blocked_through=hi
                return reset("radio_observation_unusable")
            # A cached window is not fresh evidence. Its accepted deadline
            # can only shorten, including before it becomes a baseline.
            # Renewed approval metadata cannot extend an old observation.
            self.previous=previous[:4]+(min(previous[4],current[4]),)+previous[5:]
            if previous[6]!=membership:
                # Do not replace a same-window membership observation.
                # Keep the independently valid RF observation.
                self.previous=self.previous[:6]+(None,)
                if self.result:
                    self.result=dict(self.result,membership_context={
                        "status":"not_evaluated","reason":"membership_observation_changed"})
            if self.result:
                self.result["valid_until"]=min(self.result["valid_until"],self.previous[4])
                if now<self.result["valid_until"]:
                    return deepcopy(self.result)
            return self.withheld("new_window_required")
        self.previous=current
        self.result=None
        if (previous is None or previous[2]!=context or now>=previous[4]
            or lo<=previous[1] or hi-previous[0]>min(gaps)):
            return self.withheld("new_window_required")
        groups=defaultdict(lambda:{"aps":set(),"radios":0,"pairs":[]})
        unchanged=defaultdict(lambda:{"normal":0,"risk":0})
        moved_normal=defaultdict(int)
        prior_risk=defaultdict(lambda:{"normal":0,"risk":0})
        # Coverage is limited to records accepted into the two private
        # frames, never the registered inventory or the actual AP population.
        # The shared pairs are mutually exclusive: incompatible context,
        # ambiguous policy/gauge, or comparable explicit states.
        prior_records=previous[3]
        coverage={
            "scope":"accepted_radio_records_only",
            "prior_accepted_radio_count":len(prior_records),
            "current_accepted_radio_count":len(records),
            "prior_only_radio_count":len(prior_records.keys()-records.keys()),
            "current_only_radio_count":len(records.keys()-prior_records.keys()),
            "incompatible_radio_count":0,
            "ambiguous_radio_count":0,
            "comparable_radio_count":0,
        }
        # All comparable pairs, including those outside a new-risk group.
        def empty_outcomes():
            return {prior+"_to_"+after:0 for prior in ("normal","risk")
                    for after in ("normal","risk")}
        outcomes={kind:empty_outcomes() for kind in ("aac_changed","aac_unchanged")}
        # Direction-specific partitions use exactly the same comparable pairs.
        # A diagonal row is an unchanged AAC, not proof of uninterrupted service.
        directional=defaultdict(empty_outcomes)
        for rid,new in records.items():
            old=prior_records.get(rid)
            if old is None:
                continue
            category,prior_state,state=self._pair_states(old,new)
            coverage[category+"_radio_count"]+=1
            # Explicitly risky baselines are a separate counter-evidence
            # cohort. Missing or ambiguous gauges are not evidence.
            if category!="comparable":
                continue
            kind="aac_changed" if old[1]!=new[1] else "aac_unchanged"
            outcome=prior_state+"_to_"+state
            outcomes[kind][outcome]+=1
            directional[(old[1],new[1])][outcome]+=1
            if prior_state=="risk":
                if old[1]!=new[1]:
                    prior_risk[(old[1],new[1])][state]+=1
                continue
            if old[1]==new[1]:
                unchanged[new[1]][state]+=1
                continue
            if state=="normal":
                moved_normal[(old[1],new[1])]+=1
                continue
            group=groups[(old[1],new[1])]
            group["aps"].add(new[0]);group["radios"]+=1
            group["pairs"].append((old,new))
        # A valid comparison with no new-risk AAC group is still evidence
        # of the observed comparison scope, never a negative cause finding.
        status="transition_observation" if groups else "comparison_observation"
        self.result={"status":status,"code":"CL02",
            "prior_start":previous[0],"prior_end":previous[1],
            "current_start":lo,"current_end":hi,
            "comparison_coverage":coverage,
            "comparison_outcomes":outcomes,
            # Only nonempty observed directions, bounded by the configured
            # controller pairs. No zero-filled directions imply missing data.
            "directional_outcomes":[{"from":a,"to":b,"radio_count":sum(counts.values()),
                                     **counts}
                                    for (a,b),counts in sorted(directional.items())],
            "rows":[{"from":a,"to":b,"ap_count":len(g["aps"]),"radio_count":g["radios"]}
                    for (a,b),g in sorted(groups.items())],
            "gauge_comparisons":[{"from":a,"to":b,"radio_count":g["radios"],
                                  **self._gauge_ranges(g["pairs"])}
                                 for (a,b),g in sorted(groups.items())],
            # The controls are disjoint from the moved-risk cohort. They
            # are observed matched Radios only, not an inventory denominator.
            "comparison_context":[{
                "from":a,"to":b,
                "moved_normal_radio_count":moved_normal[(a,b)],
                "source_unchanged_normal_radio_count":unchanged[a]["normal"],
                "source_unchanged_risk_radio_count":unchanged[a]["risk"],
                "destination_unchanged_normal_radio_count":unchanged[b]["normal"],
                "destination_unchanged_risk_radio_count":unchanged[b]["risk"],
            } for a,b in sorted(groups)],
            # Previously risky moved Radios are separate from all
            # normal-baseline groups; a normal later gauge is not recovery.
            "prior_risk_context":[{
                "from":a,"to":b,
                "moved_prior_risk_current_risk_radio_count":prior_risk[(a,b)]["risk"],
                "moved_prior_risk_current_normal_radio_count":prior_risk[(a,b)]["normal"],
            } for a,b in sorted(groups)],
            "valid_until":min(previous[4],current[4],lo+91),
            "membership_context":self._membership_comparison(previous,current),
            "cause_assessment":"withheld_epoch_change",
            "service_impact":"unverified","verified":False}
        if not groups:
            self.result["reason"]="no_matched_change_observed"
        return deepcopy(self.result)
