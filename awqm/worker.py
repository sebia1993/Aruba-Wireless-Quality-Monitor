"""Independent controller worker, dependency-injected for safe simulation.

No live connection is created by the current launcher. Session factories are
provided by tests; a future approved service will inject the pinned SSH session.
Only commands with a parser are enabled in this increment.
"""
from contextlib import nullcontext
from dataclasses import dataclass, replace
from math import isfinite
from threading import Lock
from typing import NamedTuple
import time
from uuid import uuid4
from .aos8 import (radio_summary,inventory,active_details,associations,cpu_load,
                   ControllerSnapshot,ParseError,merge_radios,merge_associations)
from .scheduler import Scheduler,DEFAULT_POLLS,Poll
from .collector import DENIED, UNSUPPORTED
from .controller_maintenance import ControllerMaintenance
from .ap_owner_transition import OWNER_FRAME_BUSY, OwnerFrame
from .ap_client_surge import APClientSurgeHistory, SurgeSource, compare_surge_sources, current_surge_scopes
from .ap_loss_impact import APPreLossCounts
from .collection_success import (
    CollectionFailureWindow, CollectionSuccessWindow, CommandDelayTracker, ScheduledCollectionTracker,
)
from .daily_cpu_peak import DailyCPUPeak
from .operator_event_timeline import FirmwareChangeTracker, WLCCommandHistory
from .daily_collection import DailyCollection
from .jobs import Jobs
from .durable_jobs import JobJournalError
from .client import client_table,station_stats,bss_table
from .field_validation import version_identity,fingerprint,pin_frame
from .hang_roles import RoleHeld
from .station_validation import collect as collect_station,StationUnavailable,station_target_binding
from .cluster import (
    MEMBERSHIP,AP_LOAD,CLIENT_LOAD,LOAD_COMMANDS,CLUSTER_COMMANDS,
    group_membership,ap_load,client_load,classify_cluster_parse_error,
)
from .live_neighbors import COMMAND as NEIGHBOR,width_value
from .rf_neighbors import arm_neighbors
from .association_history import COMMANDS as USER_TABLES,user_table
from .ap_detail_target import current_ap_binding
from .controller_resources import COMMANDS as RESOURCE_COMMANDS,MEMORY,DATAPATH,memory,datapath
from .ap_anchors import COMMANDS as ANCHOR_COMMANDS,STANDBY,UAC,standby,uac_database
from .cli_capabilities import DetailObservation, matrix as capability_matrix
from .ap_port_status import COMMAND as AP_PORT, port_status
from .live_ap_ports import ApPorts
from .arm_rf_summary import COMMAND as RF_SUMMARY, rf_summary
from .live_rf_summary import RFSummary
from .arm_history import arm_history
from .live_arm_history import ARMHistory, COMMAND as ARM_HISTORY
from .radio_stats import radio_stats
from .live_radio_stats import RadioStats, COMMAND as RADIO_STATS
from .monitor_ap_list import monitor_ap_list
from .live_monitor_ap import MonitorApList, COMMAND as MONITOR_AP_LIST
from .cluster_history import COMMAND as CLUSTER_HISTORY, cluster_history
from .cluster_peer_observations import HEARTBEAT as CLUSTER_HEARTBEAT, VLAN_PROBE as CLUSTER_VLAN_PROBE, heartbeat_counters, vlan_probe_status
from .live_cluster_peer import ClusterPeerObservations, TARGET_TOKEN as CLUSTER_TARGET_TOKEN
from .client_trail import COMMAND as CLIENT_TRAIL, client_trail
from .live_client_trail import ClientTrailObservations
from .cli_response import (
    PARSE_REASON_LABELS,
    ParseContext,
    ParseDiagnostics,
    receive_reply,
    sanitize_diagnostics,
)
from .ssh_shell import ShellSession
from .selected_history import capture as capture_selected_history, Receipt
from .radio_observation_status import (
    ACTIVE_COMMAND, DISPLAY_GRACE_SECONDS, INVENTORY_COMMAND, RADIO_COMMAND, RADIO_PIPELINE_COMMANDS,
)
from .client_count_aggregation import ASSOCIATION_COMMAND

TRACKED_PIPELINE_COMMANDS = RADIO_PIPELINE_COMMANDS + (ASSOCIATION_COMMAND, "show ap bss-table", MEMORY) + CLUSTER_COMMANDS
_AP_SURGE_INVENTORY = "show ap database long"
_AP_SURGE_ACTIVE = "show ap active details"
_AP_SURGE_TRACKED = frozenset(("show cpuload", _AP_SURGE_INVENTORY, _AP_SURGE_ACTIVE, ASSOCIATION_COMMAND))

DIAGNOSTIC_COMMANDS = frozenset((
    "show cpuload",
    "show ap radio-summary",
    "show ap active details",
    "show ap database long",
    "show ap association",
    "show ap bss-table",
))

PARSERS={
    "show cpuload":cpu_load,
    "show version":version_identity,
    "show ap radio-summary":radio_summary,
    "show ap active details":active_details,
    "show ap database long":inventory,
    "show ap association":associations,
    "show ap bss-table":bss_table,
    MEMBERSHIP:group_membership,AP_LOAD:ap_load,CLIENT_LOAD:client_load,
    **{cmd:user_table for cmd in USER_TABLES},
    MEMORY:memory,DATAPATH:datapath,STANDBY:standby,UAC:uac_database,
}
DETAIL_PARSERS={"show ap debug client-table":client_table,"show ap debug client-stats":station_stats,NEIGHBOR:arm_neighbors}
DETAIL_TABLES = frozenset(("show ap debug client-table", NEIGHBOR))
AUTH_ERRORS={"AuthenticationException","BadAuthenticationType","PasswordRequiredException","BadHostKeyException","HostKeyUnapproved","IncompatiblePeer","SharedCredentialRejected","CredentialUnavailable"}
BACKOFF=(15,30,60,120,300)


def _transport_failure(command, exc, attempt_at, last_success_at, was_ssh):
    diag = getattr(exc, "diagnostics", None)
    reasons = (getattr(exc, "reason_code", None), getattr(diag, "reason_code", None))
    code = next((reason for reason in reasons if isinstance(reason, str) and reason in PARSE_REASON_LABELS), None)
    if not isinstance(diag, ParseDiagnostics):
        if command not in DIAGNOSTIC_COMMANDS and command not in DETAIL_TABLES:
            return code, None
        diag = ParseDiagnostics(prompt_status="lost", source_kind="ssh" if was_ssh else "legacy")
    # Some detail queries include a target in the wire command. Only the fixed
    # catalog command is allowed outside the session, including on failures.
    safe = replace(diag, command_key=command, reason_code=code, attempt_at=attempt_at,
                   last_success_at=last_success_at)
    return code, safe.to_dict()

@dataclass(frozen=True)
class Reading:
    command: str
    status: str
    observed_at: int
    data: object=None
    reason: str=""
    generation: int=0
    target: str|None=None
    selected_receipt: Receipt|None=None
    diagnostics: dict|None=None
    run_id: str|None=None
    received_mono: float|None=None
    hang_scope: tuple|None=None


class _IdentityFrame(NamedTuple):
    observed_at: int
    rows: tuple
    generation: int


CLUSTER_LOAD_POLLS = (Poll(AP_LOAD,120,20,2),Poll(CLIENT_LOAD,120,20,2))
CLUSTER_PERIOD_POLLS = tuple(p for p in DEFAULT_POLLS if p.name==MEMBERSHIP) + CLUSTER_LOAD_POLLS


class ControllerWorker:
    def __init__(self,controller,session_factory,clock=time.monotonic,wall=time.time,mode="safe",offset=0,enable_bss=False,field_approval=None,live_detail=False,client_approval=None,station_approval=None,enable_cluster=False,neighbor_approval=None,history_approval=None,manual_detail=False,resource_approval=None,anchor_approval=None,port_approval=None,rf_approval=None,arm_approval=None,stats_approval=None,monitor_approval=None,cluster_peer_approval=None,client_trail_approval=None,*,core_only=False,cluster_in_core=False,collection_policy=None,maintenance_store=None,ap_surge_host=None):
        self.core_only=bool(core_only)
        self.cluster_in_core=bool(cluster_in_core)
        self.hang_optional = None
        if self.core_only:
            if not self.cluster_in_core:
                enable_cluster=False
            live_detail=manual_detail=False
            client_approval=station_approval=neighbor_approval=resource_approval=anchor_approval=None
            port_approval=rf_approval=arm_approval=stats_approval=monitor_approval=None
            cluster_peer_approval=client_trail_approval=None
            if field_approval is None:
                history_approval=None
        self.controller=controller;self.session_factory=session_factory
        self.role_gate = self.role_ip = self.role_connect = None
        self.role_key_writer = None
        self._role_recheck_lock = Lock()
        self._role_recheck_pending = False
        self.clock=clock;self.wall=wall
        self._collection_success=CollectionSuccessWindow()
        self._scheduled_collection=ScheduledCollectionTracker()
        self._collection_delays=CommandDelayTracker()
        self._command_timeline=WLCCommandHistory()
        self._observed_firmware=FirmwareChangeTracker()
        self._planned_maintenance=ControllerMaintenance(persist_store=maintenance_store,wlc_id=controller,wall=wall,mono=clock)
        self._collection_failures=CollectionFailureWindow()
        self._daily_cpu_peak=DailyCPUPeak()
        self._daily_cpu_key=None
        self._daily_cpu_current=None
        self._ap_surge_host=ap_surge_host
        self._ap_surge_history=APClientSurgeHistory() if ap_surge_host else None
        self._ap_pre_loss=APPreLossCounts() if ap_surge_host else None
        self._ap_loss_inventory=None
        self._ap_surge_sources={}
        self._ap_surge_marker=None
        self._ap_surge_cutoff=float("-inf")
        self.field_approval=field_approval;self.enable_cluster=enable_cluster;self.neighbor_approval=neighbor_approval;self.history_approval=history_approval;self.manual_detail=bool(manual_detail);self.resource_approval=resource_approval;self.anchor_approval=anchor_approval
        self.live_detail=live_detail;self.client_approval=client_approval;self.station_approval=station_approval
        self.ap_ports=ApPorts(port_approval) if live_detail and port_approval is not None else None
        self.rf_summary=RFSummary(rf_approval) if live_detail and rf_approval is not None else None
        self.arm_history=ARMHistory(arm_approval) if live_detail and arm_approval is not None else None
        self.radio_stats=RadioStats(stats_approval) if live_detail and stats_approval is not None else None
        self.monitor_ap_list=MonitorApList(monitor_approval) if live_detail and monitor_approval is not None else None
        self.cluster_peer_obs=ClusterPeerObservations(cluster_peer_approval) if live_detail and enable_cluster and cluster_peer_approval is not None else None
        self.client_trail_obs=ClientTrailObservations(client_trail_approval) if live_detail and client_trail_approval is not None else None
        self.selected_detail_next=float("-inf")
        self._selected_last_run={}
        self._selected_pair = None
        self.selected_detail_deferred=0
        self.retain_selected_history=False
        polls=tuple(p for p in DEFAULT_POLLS if p.name in PARSERS and p.name!="show version" and (enable_bss or p.name!="show ap bss-table") and (enable_cluster or p.name!=MEMBERSHIP) and (history_approval is not None or p.name not in USER_TABLES) and (resource_approval is not None or p.name not in RESOURCE_COMMANDS) and (enable_cluster and anchor_approval is not None or p.name not in ANCHOR_COMMANDS))
        if self.core_only:
            # The version check below is metadata for the existing attestation.
            # Keep the established user-table path and approved base cluster membership.
            allowed_core = set(DIAGNOSTIC_COMMANDS) | {"show user-table"}
            if enable_cluster:
                allowed_core.add(MEMBERSHIP)
            polls=tuple(p for p in polls if p.name in allowed_core)
        if enable_cluster:polls=polls+CLUSTER_LOAD_POLLS
        if field_approval is not None:polls=polls+(Poll("show version",600,30,0),)
        self.schedule=Scheduler(start=clock(),offset=offset,polls=polls,mode=mode,wall=wall,policy=collection_policy)
        self._daily_collection_commands=tuple(dict.fromkeys(p.name for p in polls))
        self._daily_collection=DailyCollection(self._daily_collection_commands)
        self.session=None;self.next_connect=clock()+offset;self.failures=0
        self.blocked=None;self.disabled=set();self.latest={};self.outcomes={}
        self.cluster_capture_runs = {}
        self.generation=0
        self.instance_id=uuid4().hex
        self.lock=Lock()
        self.jobs=Jobs()
        self.detail_latest={}
        self.detail_disabled=set()
        self.detail_outcomes={}
        self.last_heartbeat=self.clock()
        self.service_collection_watch = None
        self.maintenance_requested=False
        # Private, immutable last-success identity frames. Readers never
        # acquire another worker's lock while a CLI is running.
        self.identity_frame=(None,None)
        self.identity_peers=()
        self.command_attempts={}
        self.protection_skips={}
        self.desktop_schedule={}
        self._desktop_history_only = None
        self._first_command_due = {}
        self._command_time_errors = set()
        self.radio_sample_interval=None
        self.radio_previous_success_at=None
        self._radio_repeated_wall_second=False
        self.radio_pipeline_snapshot=self._build_radio_pipeline_locked()
        self.association_snapshot=self._build_association_snapshot_locked()
    def _close(self):
        self._reset_ap_client_surge()
        self._selected_pair = None
        self.identity_frame=(None,None)
        if self.ap_ports:self.ap_ports.clear()
        if self.rf_summary:self.rf_summary.clear()
        if self.arm_history:self.arm_history.clear()
        if self.radio_stats:self.radio_stats.clear()
        if self.monitor_ap_list:self.monitor_ap_list.clear()
        if self.cluster_peer_obs:self.cluster_peer_obs.clear()
        if self.client_trail_obs:self.client_trail_obs.clear()
        if self.session is not None:
            try:self.session.close()
            finally:self.session=None
    def _failed(self,reason):
        self._close()
        self.detail_latest.clear()
        now=self.clock();self.failures+=1
        self.next_connect=now+BACKOFF[min(self.failures-1,len(BACKOFF)-1)]
        self.schedule.reconnect(now)
        # Reconnect must not reactivate permanently denied commands.
        self.schedule.due={k:(float("inf") if k in self.disabled else v) for k,v in self.schedule.due.items()}
        self.radio_pipeline_snapshot=self._build_radio_pipeline_locked()
        self.association_snapshot=self._build_association_snapshot_locked()
        return reason
    def reset_block(self):
        """Explicit administrator action only."""
        with self.lock:
            self.blocked=None;self.failures=0;self.next_connect=self.clock()
            self.radio_pipeline_snapshot=self._build_radio_pipeline_locked()
            self.association_snapshot=self._build_association_snapshot_locked()

    def _cancel_role_jobs(self):
        now = self.wall()
        for job in self.jobs.pending(now):
            self.jobs.cancel(job.job_id, now)

    def recheck_role(self):
        if self.role_gate is None:
            raise ValueError("AP 행 탐지 파일럿이 꺼져 있습니다.")
        # Revoke before waiting for a current command to finish. Its late
        # result cannot grant the new role or authorize the next command.
        with self._role_recheck_lock:
            if self._role_recheck_pending:
                return self.role_gate.status(self.controller,self.role_ip)
            self.role_gate.invalidate(self.controller, self.role_ip)
            self._role_recheck_pending = True
        with self.lock:
            self._close()
            self._cancel_role_jobs()
            self.blocked = None
            self.failures = 0
            self.next_connect = self.clock()
        return self.role_gate.status(self.controller, self.role_ip)

    def request_connection_probe(self):
        if self.role_gate is None:
            return {"connection": "role_gate_unavailable"}
        role = self.role_gate.status(self.controller,self.role_ip)
        if not self.lock.acquire(blocking=False):
            return {**role, "connection": "busy"}
        try:
            from .hang_roles import confirmed_md
            if confirmed_md(self.session):
                return {**role, "connection": "authenticated"}
            if self.blocked or self.maintenance_requested or self.schedule.paused or role["role"] not in ("MD_CONFIRMED","ROLE_PENDING"):
                return {**role, "connection": "held"}
            self.next_connect = self.clock()
            return {**role, "connection": "queued"}
        finally:
            self.lock.release()

    def approve_role_key(self, public_key, expected):
        from .hang_trust import approved_key
        if self.role_gate is None or self.role_key_writer is None:
            raise ValueError("역할 확인 대상을 확인하세요.")
        approved_key(public_key,expected)
        self.role_gate.invalidate(self.controller,self.role_ip)
        with self.lock:
            self._close()
            self._cancel_role_jobs()
            self.blocked = "HOSTKEY_UNTRUSTED"
            self.role_key_writer(self.role_ip,public_key,expected)
            self.role_gate.invalidate(self.controller,self.role_ip)
            self.blocked = None
            self.next_connect = self.clock()
        return self.role_gate.status(self.controller,self.role_ip)
    def _command_sources_locked(self, mono, wall):
        """Redacted lock-free projection. Only configured base commands are counted."""
        labels = {"show cpuload": "CPU", RADIO_COMMAND: "Radio", "show ap active details": "활성 AP",
                  "show ap database long": "AP 목록", ASSOCIATION_COMMAND: "단말",
                  "show ap bss-table": "SSID / BSSID", MEMORY: "메모리"}
        connected = self.session is not None and not self.blocked and not self.schedule.paused
        for cmd, label in labels.items():
            poll = self.schedule.polls.get(cmd)
            if poll is None:
                yield {"command": cmd, "label": label, "status": "disabled"}
                continue
            out, good = self.outcomes.get(cmd), self.latest.get(cmd)
            current = out is not None and out.generation == self.generation
            last_ok = good is not None and good.generation == self.generation
            status = out.status if current or (cmd in self.disabled and out is not None) else "not_run"
            if status == "success":
                status = "parsed"
            skip = self.protection_skips.get(cmd)
            if (skip and skip[2] == self.generation and status in ("not_run", "parsed")
                    and skip[1] in ("cpu_protection", "budget_deferred")):
                status = skip[1]
            attempt = self.command_attempts.get(cmd)
            period = self.schedule.interval(poll, mono)
            due = self.schedule.due.get(cmd)
            due = wall + due - mono if connected and due is not None and isfinite(due) else None
            # Service initially assigns every command to the same tick. A first
            # slot has one effective period to complete serially. Do not roll it
            # forward when a protection or budget rule defers the assignment.
            deadline = due if last_ok else self._first_command_due.get(cmd)
            reason = (out.diagnostics or {}).get("reason_code") if current else None
            yield {"command": cmd, "label": label, "status": status,
                   "reason_code": reason if reason in PARSE_REASON_LABELS else None,
                   "last_attempt_at": attempt[0] if attempt else None,
                   "last_success_at": good.observed_at if good else None,
                   "attempted_in_run": bool(attempt and attempt[1] == self.generation),
                   "success_in_run": last_ok, "clock_regressed": cmd in self._command_time_errors,
                   "next_due_at": due, "scheduled_at": deadline, "period_seconds": period,
                   "blocked_by_transport": not connected and bool(self.failures)}

    def _desktop_assignment(self, command, reading):
        """Only a fixed assignment for this session, never a rolling retry time."""
        assigned = self.desktop_schedule.get(command, {}).get("scheduled_at")
        if (reading is not None and reading.generation == self.generation
                and type(assigned) is int and 0 < assigned - reading.observed_at <= 24 * 3600):
            return assigned
        return None

    def _desktop_timing(self, command, latest):
        assigned = self._desktop_assignment(command, latest)
        if assigned is not None:
            return assigned - latest.observed_at, assigned
        schedule = self.desktop_schedule[command]
        return schedule.get("interval"), schedule.get("next_due_at")

    def _build_radio_pipeline_locked(self):
        """Build an immutable snapshot of Radio pipeline tracking for lock-free engine reads."""
        now_mono=self.clock()
        now_wall=int(self.wall())
        self.collection_sources = tuple(self._command_sources_locked(now_mono, now_wall))
        commands={}
        for cmd in RADIO_PIPELINE_COMMANDS:
            outcome=self.outcomes.get(cmd)
            latest=self.latest.get(cmd)
            attempt=self.command_attempts.get(cmd)
            attempt_at=attempt[0] if attempt is not None else (outcome.observed_at if outcome is not None else None)
            attempt_gen=attempt[1] if attempt is not None else (outcome.generation if outcome is not None else None)
            d_sched=self.desktop_schedule.get(cmd)
            poll=self.schedule.polls.get(cmd)
            if d_sched is not None:
                sched_interval, next_due_at = self._desktop_timing(cmd, latest)
            elif poll is not None:
                sched_interval=self.schedule.interval(poll,now_mono)
                due_mono=self.schedule.due.get(cmd)
                if (self.session is not None and not self.blocked and not self.maintenance_requested
                        and not self.schedule.paused and due_mono is not None and isfinite(due_mono)):
                    next_due_at=int(now_wall + max(0, due_mono - now_mono))
                else:
                    next_due_at=None
            else:
                sched_interval=None
                next_due_at=None
            skip_info=self.protection_skips.get(cmd)
            skip_at=skip_info[0] if skip_info and skip_info[2]==self.generation else None
            skip_reason=skip_info[1] if skip_info and skip_info[2]==self.generation else None
            reason_code=None
            if outcome is not None:
                if outcome.reason:
                    reason_code=outcome.reason
                elif isinstance(outcome.diagnostics,dict) and outcome.diagnostics.get("reason_code"):
                    reason_code=outcome.diagnostics.get("reason_code")
            commands[cmd]={
                "status":outcome.status if outcome is not None else "not_run",
                "reason_code":reason_code,
                "attempt_at":attempt_at,
                "attempt_generation":attempt_gen,
                "last_success_at":latest.observed_at if latest is not None else None,
                "last_success_generation":latest.generation if latest is not None else None,
                "scheduled_interval":sched_interval,
                "sample_interval":self.radio_sample_interval if cmd==RADIO_COMMAND else None,
                "previous_success_at":self.radio_previous_success_at if cmd==RADIO_COMMAND else None,
                "next_due_at":next_due_at,
                "protection_skip_reason":skip_reason,
                "protection_skip_at":skip_at,
            }
        raw_radio_at=None
        raw_radios=()
        latest_radio=self.latest.get(RADIO_COMMAND)
        if (latest_radio is not None and latest_radio.status=="success"
                and latest_radio.generation==self.generation
                and self.outcomes.get(RADIO_COMMAND) is not None
                and self.outcomes[RADIO_COMMAND].status=="success"
                and isinstance(latest_radio.data,list)):
            raw_radio_at=latest_radio.observed_at
            raw_radios=tuple(
                {
                    "controller":self.controller,
                    "ap_name":r.get("name"),
                    "band":r.get("band"),
                    "channel":r.get("channel"),
                    "mode":r.get("mode"),
                    "utilization":r.get("utilization"),
                    "interference":r.get("interference"),
                    "noise":r.get("noise"),
                    "clients":r.get("clients"),
                    "observed_at":raw_radio_at,
                }
                for r in latest_radio.data
                if isinstance(r,dict) and r.get("service")
            )
        conn_outcome=self.outcomes.get("connection")
        conn_error=(conn_outcome.reason or "transport_error") if conn_outcome and conn_outcome.status!="success" else None
        return {
            "controller":self.controller,
            "mode":self.schedule.mode,
            "connected":self.session is not None and not self.blocked,
            "blocked":self.blocked,
            "paused":bool(self.schedule.paused),
            "maintenance":bool(self.maintenance_requested),
            "generation":self.generation,
            "retry_after_seconds":round(max(0,self.next_connect-now_mono),1),
            "disabled":tuple(sorted(self.disabled)),
            "connection_error":conn_error,
            "commands":commands,
            "radio_worker_instance":self.instance_id,
            "raw_radio_at":raw_radio_at,
            "_raw_radio_repeated_wall_second":self._radio_repeated_wall_second,
            "raw_radios":raw_radios,
        }
    def _build_association_snapshot_locked(self):
        """Build an immutable snapshot of show ap association tracking for lock-free engine reads."""
        now_mono=self.clock()
        now_wall=int(self.wall())
        cmd=ASSOCIATION_COMMAND
        outcome=self.outcomes.get(cmd)
        latest=self.latest.get(cmd)
        attempt=self.command_attempts.get(cmd)
        attempt_at=attempt[0] if attempt is not None else (outcome.observed_at if outcome is not None else None)
        d_sched=self.desktop_schedule.get(cmd)
        poll=self.schedule.polls.get(cmd)
        if d_sched is not None:
            sched_interval, next_due_at = self._desktop_timing(cmd, latest)
        elif poll is not None:
            sched_interval=self.schedule.interval(poll,now_mono)
            due_mono=self.schedule.due.get(cmd)
            if (self.session is not None and not self.blocked and not self.maintenance_requested
                    and not self.schedule.paused and due_mono is not None and isfinite(due_mono)):
                next_due_at=int(now_wall + max(0, due_mono - now_mono))
            else:
                next_due_at=None
        else:
            sched_interval=None
            next_due_at=None
        skip_info=self.protection_skips.get(cmd)
        skip_at=skip_info[0] if skip_info and skip_info[2]==self.generation else None
        skip_reason=skip_info[1] if skip_info and skip_info[2]==self.generation else None
        reason_code=None
        if outcome is not None:
            if outcome.reason:
                reason_code=outcome.reason
            elif isinstance(outcome.diagnostics,dict) and outcome.diagnostics.get("reason_code"):
                reason_code=outcome.diagnostics.get("reason_code")
        return {
            "controller":self.controller,
            "mode":self.schedule.mode,
            "connected":self.session is not None and not self.blocked,
            "blocked":self.blocked,
            "paused":bool(self.schedule.paused),
            "maintenance":bool(self.maintenance_requested),
            "generation":self.generation,
            "retry_after_seconds":round(max(0,self.next_connect-now_mono),1),
            "disabled":tuple(sorted(self.disabled)),
            "status":outcome.status if outcome is not None else "not_run",
            "reason_code":reason_code,
            "attempt_at":attempt_at,
            "last_success_at":latest.observed_at if latest is not None else None,
            "last_success_generation":latest.generation if latest is not None else None,
            "scheduled_interval":sched_interval,
            "next_due_at":next_due_at,
            "protection_skip_reason":skip_reason,
            "protection_skip_at":skip_at,
        }
    def association_schedule_policy(self):
        """Return (scheduled_interval, next_due_at, mode) for association display freshness."""
        snap=self.association_snapshot
        if isinstance(snap,dict):
            return snap.get("scheduled_interval"), snap.get("next_due_at"), snap.get("mode", self.schedule.mode)
        return None, None, self.schedule.mode
    def sync_desktop_observation(self,*,schedule=None,attempts=None,visible_outcomes=None):
        """Mirror desktop DeviceMonitor schedule and protection/hold outcomes without loosening snapshot()."""
        with self.lock:
            if isinstance(schedule,dict):
                self.desktop_schedule={
                    cmd:dict(info) for cmd,info in schedule.items()
                    if cmd in TRACKED_PIPELINE_COMMANDS and isinstance(info,dict)
                }
            if isinstance(attempts,dict):
                for cmd,ts in attempts.items():
                    if cmd in TRACKED_PIPELINE_COMMANDS and isinstance(ts,(int,float)):
                        self.command_attempts[cmd]=(int(ts),self.generation)
            if isinstance(visible_outcomes,dict):
                now_wall=int(self.wall())
                for cmd in TRACKED_PIPELINE_COMMANDS:
                    item=visible_outcomes.get(cmd)
                    if not isinstance(item,dict):
                        continue
                    status=item.get("status")
                    if status in ("cpu_protection","budget_deferred"):
                        self.outcomes[cmd]=Reading(cmd,status,now_wall,reason=status,generation=self.generation)
                        self.protection_skips[cmd]=(now_wall,status,self.generation)
                    elif status=="parsed":
                        self.protection_skips.pop(cmd,None)
            self.radio_pipeline_snapshot=self._build_radio_pipeline_locked()
            self.association_snapshot=self._build_association_snapshot_locked()
    def _record(self,name,status,data=None,reason="",diagnostics=None,*,observed_at=None,sample_interval=None,run_id=None):
        wall_now=int(self.wall()) if observed_at is None else observed_at
        if name in (ACTIVE_COMMAND, INVENTORY_COMMAND) and status != "success":
            self.schedule.cancel_inventory_advance()
        if self.service_collection_watch is not None and name in ("connection", "show cpuload", RADIO_COMMAND):
            poll = self.schedule.polls.get(name)
            period = self.schedule.interval(poll, self.clock()) if poll is not None else 0
            self.service_collection_watch.cycle(name, status, period)
        r=Reading(name,status,wall_now,data,reason,self.generation,
                  diagnostics=sanitize_diagnostics(diagnostics), run_id=run_id,
                  received_mono=self.clock() if run_id else None)
        if name == RADIO_COMMAND:
            prior = self.outcomes.get(name)
            skipped = self.protection_skips.get(name)
            # UTC timestamps are only whole seconds. A new response in the
            # same second is a distinct capture, not proof of the old DB row.
            self._radio_repeated_wall_second = bool(
                status == "success" and prior is not None and prior.status == "success"
                and prior.generation == r.generation and prior.observed_at == r.observed_at)
            self.radio_previous_success_at = (
                prior.observed_at if status == "success" and prior is not None
                and prior.status == "success" and prior.generation == r.generation
                and prior.observed_at < r.observed_at
                and not (skipped and skipped[2] == r.generation and skipped[0] >= prior.observed_at)
                else None
            )
        prior = self.outcomes.get(name)
        if name in TRACKED_PIPELINE_COMMANDS:
            if prior is not None and prior.observed_at > wall_now:
                self._command_time_errors.add(name)
            else:
                self._command_time_errors.discard(name)
        self.outcomes[name]=r
        self.cluster_capture_runs.pop(name, None)
        if name in TRACKED_PIPELINE_COMMANDS:
            attempt_at=(r.diagnostics or {}).get("attempt_at") if isinstance(r.diagnostics,dict) else None
            self.command_attempts[name]=(int(attempt_at) if attempt_at is not None else wall_now,self.generation)
            if status in ("cpu_protection","budget_deferred","withheld"):
                self.protection_skips[name]=(wall_now,reason or status,self.generation)
            else:
                self.protection_skips.pop(name,None)
        if status=="success":
            self.latest[name]=r
            if name==RADIO_COMMAND:
                poll=self.schedule.polls.get(name)
                self.radio_sample_interval = (sample_interval if sample_interval is not None else
                                              (self.schedule.interval(poll,self.clock()) if poll is not None else None))
        inv,active=self.identity_frame
        if name=="show ap database long":
            inv=(_IdentityFrame(r.observed_at,tuple((a["name"],a["ip"],a["mac"]) for a in data),r.generation)
                 if status=="success" else None)
            self.identity_frame=(inv,active)
        elif name=="show ap active details":
            active=(_IdentityFrame(r.observed_at,tuple((a["name"],a["ip"],"A" in a["roles"]) for a in data),r.generation)
                    if status=="success" else None)
            self.identity_frame=(inv,active)
        self.radio_pipeline_snapshot=self._build_radio_pipeline_locked()
        self.association_snapshot=self._build_association_snapshot_locked()
        return r
    def collection_period_plan(self):
        """Read the active scheduler without starting or waiting on an SSH poll."""
        if not self.lock.acquire(blocking=False):
            return None
        try:
            schedule, now = self.schedule, self.clock()
            protection = schedule.protection.effective(now)
            rows = []
            for command, poll in schedule.polls.items():
                skip = self.protection_skips.get(command)
                if command in self.disabled:
                    status = "disabled"
                elif schedule.paused or self.maintenance_requested:
                    status = "paused"
                elif self.blocked or self.session is None:
                    status = "waiting"
                elif protection == "critical" and command not in ("show cpuload", MEMBERSHIP):
                    status = "cpu_protection"
                elif skip and len(skip) == 3 and skip[2] == self.generation:
                    status = skip[1]
                else:
                    status = "scheduled"
                rows.append({"command": command, "target_seconds": poll.interval,
                             "effective_seconds": schedule.interval(poll, now), "status": status,
                             "representative": command in LOAD_COMMANDS})
            return {"mode": schedule.mode, "cpu_protection": protection, "commands": rows}
        finally:
            self.lock.release()

    def has_due_cluster_load(self):
        """Return tuple of currently due cluster load commands on this worker."""
        with self.lock:
            if not self.enable_cluster or self.session is None or self.blocked or self.maintenance_requested or self.schedule.paused:
                return ()
            now=self.clock()
            return tuple(
                cmd for cmd in LOAD_COMMANDS
                if cmd not in self.disabled and self.schedule.due.get(cmd,float("inf"))<=now
            )

    def record_cluster_deferred(self,commands,reason="budget_deferred",next_due_at=None):
        """Annotate due cluster commands deferred by CPU protection or desktop time budget."""
        with self.lock:
            now_wall=int(self.wall())
            for cmd in commands:
                if cmd not in CLUSTER_COMMANDS or cmd in self.disabled:
                    continue
                self.protection_skips[cmd]=(now_wall,reason,self.generation)
                if next_due_at is not None:
                    self.desktop_schedule[cmd]={"interval":120,"next_due_at":int(next_due_at)}

    def _refresh_maintenance_projection(self, now):
        self._ap_surge_cutoff = now
        if self._ap_pre_loss is not None:
            self._ap_pre_loss.reset()

    def set_planned_maintenance(self, choice, *, undo_owner=None):
        """Change only this worker's process-local notification/rate mute."""
        now = self.clock()
        plan = self._planned_maintenance
        receipt = plan.set_with_undo(choice,now,undo_owner) if undo_owner else None
        if not undo_owner:
            plan.set(choice, now)
        self._refresh_maintenance_projection(now)
        remaining=plan.remaining_at(now)
        return (remaining,receipt) if undo_owner else remaining

    def undo_planned_maintenance(self, receipt, undo_owner, before_restore):
        now=self.clock()
        if not self._planned_maintenance.undo(receipt,now,undo_owner,before_restore=before_restore):
            return None
        self._refresh_maintenance_projection(now)
        return self._planned_maintenance.remaining_at(now)

    def planned_maintenance_remaining(self):
        return self._planned_maintenance.remaining_at(self.clock())

    def planned_maintenance_status(self):
        return self._planned_maintenance.status_at(self.clock(), wall_now=int(self.wall()))

    def collection_timeline(self):
        return self._collection_success.timeline(self.clock())

    def collection_success(self):
        return self._collection_success.snapshot(self.clock())

    def service_cadence_readback(self, *, slot, host, saved_version, saved_at, now):
        """Read current Service schedule and one recent routine Radio completion only."""
        if self.controller != slot or self._ap_surge_host != host or not self.lock.acquire(blocking=False):
            return None
        try:
            policy = self.schedule.policy
            if policy is None:
                return None
            matching = policy.policy_version == saved_version
            checked, completed = False, None
            if matching and self.session is not None and not self.blocked and not self.maintenance_requested and not self.schedule.paused:
                checked, completed = self._scheduled_collection.latest_routine_policy_run(
                    owner=self.controller, generation=self.generation, command="show ap radio-summary",
                    version=saved_version, since=saved_at, now=now)
            return matching, checked, completed
        finally:
            self.lock.release()

    def collection_schedule_summary(self):
        return self._scheduled_collection.summary(self.wall())

    def collection_schedule_bins(self):
        return self._scheduled_collection.bins(self.wall())

    def collection_failures(self):
        return self._collection_failures.snapshot(self.clock())

    def daily_collection_snapshot(self, *, days=1):
        """Read one established owner without waiting on any CLI work."""
        if not self.lock.acquire(blocking=False):
            return None
        try:
            if not self._daily_cpu_key or self.blocked:
                return None
            rollup = self._daily_collection
            return (rollup.weekly_snapshot if days==7 else rollup.snapshot)(int(self.wall()))
        finally:
            self.lock.release()

    def _reset_ap_client_surge(self):
        if self._ap_surge_history is not None:
            self._ap_surge_history.reset()
            self._ap_pre_loss.reset()
            self._ap_loss_inventory = None
            self._ap_surge_sources.clear()
            self._ap_surge_marker = None

    def _ap_surge_ready(self, now):
        cpu = self.outcomes.get("show cpuload")
        guard = self.schedule.protection
        return (self._ap_surge_history is not None and self._daily_cpu_key and self.session is not None
                and not self.blocked and not self.maintenance_requested and not self.schedule.paused
                and not self._planned_maintenance.active_at(now) and guard.effective(now) == "normal"
                and cpu is not None and cpu.status == "success" and cpu.generation == self.generation
                and type(cpu.data) in (int, float) and 0 <= cpu.data < 70)

    def _update_ap_client_surge(self, reading, started, planned):
        if self._ap_surge_history is None or reading.command not in _AP_SURGE_TRACKED:
            return
        now = self.clock()
        cutoff = self._ap_surge_cutoff
        if (self._ap_surge_marker is not None and self._ap_surge_marker[2] != cutoff
                or any(src.at <= cutoff for src in self._ap_surge_sources.values())):
            self._reset_ap_client_surge()
        if (planned or started <= cutoff or reading.status != "success" or not self._ap_surge_ready(now)):
            self._reset_ap_client_surge()
            return
        command = reading.command
        if command == "show cpuload":
            return
        source = SurgeSource(started, reading.data, reading.diagnostics)
        if command == _AP_SURGE_INVENTORY:
            scope = (self._daily_cpu_key, self.generation, cutoff)
            self._ap_loss_inventory = (reading, scope, self._ap_pre_loss.freeze(started, scope))
        if command in (_AP_SURGE_INVENTORY, _AP_SURGE_ACTIVE):
            self._ap_surge_sources[command] = source
        inv = self._ap_surge_sources.get(_AP_SURGE_INVENTORY)
        active = self._ap_surge_sources.get(_AP_SURGE_ACTIVE)
        if not inv or not active:
            return  # Initial sources may arrive in either order.
        if min(inv.at, active.at) <= cutoff:
            self._reset_ap_client_surge()
            return
        if command == _AP_SURGE_ACTIVE:
            self._ap_surge_history.observe_weekly_status(inv,active,self._ap_surge_host,now,self.wall())
        if command == ASSOCIATION_COMMAND:
            samples = compare_surge_sources(inv, active, source, self._ap_surge_host, now)
            if samples is None:
                self._reset_ap_client_surge()
                return
            self._ap_surge_history.record(samples, started, observed_at=int(self.wall()-(now-started)),
                                          inventory=inv.rows, owner=self._ap_surge_host)
            if self._ap_surge_cutoff == cutoff and (
                self._ap_surge_marker is None or self._ap_surge_marker[0] < started
            ):
                self._ap_pre_loss.record({mac: sample[1] for mac, sample in samples.items()},
                                         now, (self._daily_cpu_key, self.generation, cutoff))
            self._ap_surge_marker = (started, self.wall() - now, cutoff)
        elif self._ap_surge_marker is not None:
            scopes = current_surge_scopes(inv, active, self._ap_surge_host, now)
            if scopes is None:
                # Keep the new source for the next aligned pair, but never
                # compare a future observation across the proven coverage gap.
                self._ap_surge_history.reset()
                self._ap_pre_loss.reset()
                self._ap_loss_inventory = None
                self._ap_surge_marker = None
                return
            self._ap_surge_history.retain_confirmable(scopes, inventory=inv.rows, owner=self._ap_surge_host)

    def ap_client_surge_reference(self, wired_mac):
        """Nonblocking, fixed-field read for a known physical AP; never starts SSH."""
        if not self.lock.acquire(blocking=False):
            return None
        try:
            now = self.clock()
            marker = self._ap_surge_marker
            if not marker or not self._ap_surge_ready(now) or marker[2] != self._ap_surge_cutoff:
                return None
            inv = self._ap_surge_sources.get(_AP_SURGE_INVENTORY)
            active = self._ap_surge_sources.get(_AP_SURGE_ACTIVE)
            if not inv or not active or not 0 <= now-inv.at <= 660 or not 0 <= now-active.at <= 150:
                return None
            alert = self._ap_surge_history.alert(wired_mac, now)
            if not alert or alert[3] != marker[0]:
                return None
            before, count, old_at, new_at = alert
            return before, count, int(old_at + marker[1]), int(new_at + marker[1])
        finally:
            self.lock.release()

    def ap_weekday_clients(self,wired_mac):
        return self._ap_client_history_read(wired_mac)

    def ap_floor_clients(self,label,members):
        return self._ap_client_history_read(label,members=members)

    def ap_floor_client_week(self,cohorts):
        return self._ap_client_history_read(cohorts,weekly=True)

    def ap_capacity_candidates(self,allowed,threshold):
        return self._ap_client_history_read(allowed,threshold=threshold)

    def ap_weekly_stability_sources(self,allowed):
        return self._ap_client_history_read(allowed,stability=True)

    def _ap_client_history_read(self,target,*,members=None,weekly=False,threshold=None,stability=False):
        if not self.lock.acquire(blocking=False):
            return None
        try:
            now=self.clock()
            marker=self._ap_surge_marker
            if not marker or not self._ap_surge_ready(now) or marker[2]!=self._ap_surge_cutoff:
                return None
            inv,active=(self._ap_surge_sources.get(cmd) for cmd in (_AP_SURGE_INVENTORY,_AP_SURGE_ACTIVE))
            if not inv or not active or not 0<=now-inv.at<=660 or not 0<=now-active.at<=150:
                return None
            if stability:
                return self._ap_surge_history.weekly_stability_sources(target,int(self.wall()))
            if threshold is not None:
                return self._ap_surge_history.capacity_candidates(target,int(self.wall()),threshold)
            if weekly:
                return self._ap_surge_history.floor_client_week(target,int(self.wall()))
            if members is not None:
                return self._ap_surge_history.floor_clients(target,int(self.wall()),expected_members=members)
            return self._ap_surge_history.weekday_clients(target,int(self.wall()))
        finally:
            self.lock.release()

    def cpu_display_snapshot(self):
        """Read a confirmed peak plus current routine sample without waiting for CLI."""
        if not self.lock.acquire(blocking=False):
            return None, None
        try:
            if not self._daily_cpu_key or self.blocked:
                return None, None
            peak = self._daily_cpu_peak.snapshot(int(self.wall()))
            last = self._daily_cpu_current
            current = ((last.data, last.observed_at)
                       if peak and last and self.session is not None and not self.schedule.paused
                       and not self.maintenance_requested and last.generation == self.generation
                       and self.outcomes.get("show cpuload") is last else None)
            return peak, current
        finally:
            self.lock.release()

    def command_timeline_source(self, *, now=None):
        """Read verified routine facts without waiting on the collector."""
        if not self.lock.acquire(blocking=False):
            return None
        try:
            if (not self._daily_cpu_key or self.blocked or self.schedule.paused
                    or self.maintenance_requested):
                return None
            return self._command_timeline.source(self.controller, now=int(self.wall()) if now is None else now)
        finally:
            self.lock.release()

    def tick(self,cluster_load=False,*,prefer_manual=False,capture_cluster=None,detail_only=False):
        """At most one command. No backlog replay or concurrent CLI."""
        if not self.lock.acquire(blocking=False):return None
        try:
            now=self.clock()
            if self.maintenance_requested or self.schedule.paused or self.blocked or now<self.next_connect:
                self.schedule.cancel_inventory_advance()
                return None
            if self.session is None:
                if detail_only:
                    return None
                try:
                    ticket = None
                    watch = self.service_collection_watch
                    with watch.stage("connect", None) if watch is not None else nullcontext():
                        ticket = (self.role_gate.prepare(self.controller,self.role_ip)
                                  if self.role_gate is not None else None)
                        self.session = self.role_connect(ticket.keys) if ticket is not None else self.session_factory()
                    with watch.stage("shell_open", self.session) if watch is not None else nullcontext():
                        self.session.open()
                        if ticket is not None:
                            self.session = self.role_gate.admit(self.session,ticket)
                except RoleHeld as exc:
                    self._failed(exc.role)
                    self.blocked = exc.role
                    self._cancel_role_jobs()
                    return self._record("connection","failed",reason=exc.role)
                except Exception as exc:
                    label=type(exc).__name__
                    self._failed(label)
                    if self.role_gate is not None and label in ("BadHostKeyException","HostKeyMismatch"):
                        self.role_gate.reject_key(self.controller,self.role_ip,ticket.epoch if ticket else None)
                        self._cancel_role_jobs()
                        self.blocked="HOSTKEY_UNTRUSTED"
                    if label in AUTH_ERRORS:self.blocked=label
                    return self._record("connection","failed",reason=label)
                finally:
                    with self._role_recheck_lock:
                        self._role_recheck_pending = False
                key=fingerprint(self.session)
                self._daily_cpu_current=None
                self._reset_ap_client_surge()
                if key != self._daily_cpu_key:
                    if self._ap_surge_history is not None:
                        self._ap_surge_history.clear_weekday_clients()
                        self._ap_surge_history.clear_floor_clients()
                        self._ap_surge_history.clear_status_week()
                    self._daily_cpu_peak=DailyCPUPeak()
                    self._daily_collection=DailyCollection(self._daily_collection_commands)
                    self._collection_success=CollectionSuccessWindow()
                    self._collection_delays=CommandDelayTracker()
                    self._observed_firmware=FirmwareChangeTracker()
                    self._command_timeline=WLCCommandHistory()
                    self._daily_cpu_key=key
                self.generation+=1
                self.schedule.reconnect(self.clock())
                connected_at = int(self.wall())
                self._first_command_due = {
                    command: connected_at + self.schedule.interval(poll, self.schedule.due[command])
                    for command, poll in self.schedule.polls.items() if command not in self.disabled
                }
                for k in self.disabled:self.schedule.due[k]=float("inf")
            if self.enable_cluster:
                # Only the coordinator-selected representative may execute
                # cluster-wide AP/client load polls.
                now_mono=self.clock()
                now_wall=int(self.wall())
                for cmd in LOAD_COMMANDS:
                    if cmd in self.disabled or MEMBERSHIP in self.disabled or not cluster_load:self.schedule.due[cmd]=float("inf")
                    elif self.schedule.due[cmd]==float("inf"):self.schedule.due[cmd]=now_mono
                # Paired membership-before-load: if a load poll is due on a
                # representative and latest membership is older than 15s (or
                # missing), schedule membership immediately ahead of the load
                # command so both satisfy the strict 30s alignment window.
                if cluster_load and MEMBERSHIP not in self.disabled:
                    due_loads=[
                        self.schedule.due[cmd] for cmd in LOAD_COMMANDS
                        if cmd not in self.disabled and self.schedule.due.get(cmd,float("inf"))<=now_mono
                    ]
                    if due_loads:
                        mem_latest=self.latest.get(MEMBERSHIP)
                        mem_out=self.outcomes.get(MEMBERSHIP)
                        mem_fresh_for_load=bool(
                            mem_latest is not None and mem_latest.generation==self.generation
                            and mem_out is not None and mem_out.status=="success"
                            and 0<=now_wall-mem_latest.observed_at<=15
                        )
                        mem_attempt=self.command_attempts.get(MEMBERSHIP)
                        recent_mem_attempt=bool(
                            mem_attempt is not None and mem_attempt[1]==self.generation
                            and 0<=now_wall-mem_attempt[0]<=15
                        )
                        if not mem_fresh_for_load and not recent_mem_attempt:
                            earliest_load=min(due_loads)
                            self.schedule.due[MEMBERSHIP]=min(self.schedule.due.get(MEMBERSHIP,now_mono),earliest_load-1)
            # The desktop has already completed its CPU-first base round on this
            # session. Share its single remaining slot with explicitly queued work.
            priority = prefer_manual and self.manual_detail and any(
                job.request_id.startswith("manual-") for job in self.jobs.pending(self.wall()))
            reading = self._detail_tick() if priority else None
            if self.schedule.inventory_advance:
                from .hang_roles import confirmed_md_strict
                if (not confirmed_md_strict(self.session) or self.desktop_schedule
                        or INVENTORY_COMMAND in self.disabled):
                    self.schedule.cancel_inventory_advance()
            p = self.schedule.next(self.clock()) if reading is None and not detail_only else None
            if self.schedule.last_skipped:
                now_wall=int(self.wall())
                pol_ver = self.schedule.policy.policy_version if self.schedule.policy is not None else ""
                for cmd,(_skip_mono,skip_reason) in list(self.schedule.last_skipped.items()):
                    if cmd in TRACKED_PIPELINE_COMMANDS:
                        self.protection_skips[cmd]=(now_wall,skip_reason,self.generation)
                    self._scheduled_collection.record_outcome(
                        f"{self.controller}:{cmd}:{now_wall}",
                        command=cmd,
                        scheduled_at=now_wall,
                        status=skip_reason,
                        reason=skip_reason,
                        policy_version=pol_ver,
                        planned_maintenance=self._planned_maintenance.active_at(self.clock()),
                    )
                self.schedule.last_skipped.clear()
                self.radio_pipeline_snapshot=self._build_radio_pipeline_locked()
                self.association_snapshot=self._build_association_snapshot_locked()
            if p is None:
                if not priority:
                    reading=self._detail_tick()
                # Existing detail reservations take priority over selected investigations.
                if reading is None and (self.ap_ports or self.rf_summary or self.arm_history or self.radio_stats or self.monitor_ap_list or self.cluster_peer_obs or self.client_trail_obs) and not self.jobs.pending(self.wall()):
                    reading=self._selected_detail_tick()
                if reading is None and self.hang_optional is not None:
                    try:
                        reading = self.hang_optional.idle_turn(self)
                    except (ValueError, OSError, RuntimeError) as exc:
                        from .internal_diagnostics import record_suppressed_exception
                        record_suppressed_exception("hang.optional_evidence_unavailable", exc)
                if reading is not None and (reading.command in DETAIL_PARSERS or reading.command in (AP_PORT,RF_SUMMARY,ARM_HISTORY,RADIO_STATS,MONITOR_AP_LIST,CLUSTER_HISTORY,CLUSTER_HEARTBEAT,CLUSTER_VLAN_PROBE,CLIENT_TRAIL)):
                    # Do not retain AP/client targets, payloads or exception text.
                    outcome = (reading.status, reading.observed_at, reading.generation)
                    if reading.command in DETAIL_TABLES:
                        outcome = DetailObservation(*outcome, sanitize_diagnostics(reading.diagnostics))
                    self.detail_outcomes[reading.command] = outcome
                return reading
            if p.name in RESOURCE_COMMANDS or p.name in ANCHOR_COMMANDS:
                at=int(self.wall());a=self.resource_approval if p.name in RESOURCE_COMMANDS else self.anchor_approval;r=self.field_approval;v=self.latest.get("show version")
                protection=self.schedule.protection
                if not (a and r and v and v.generation==self.generation and self.outcomes[v.command].status=="success"
                    and protection.effective(self.clock())=="normal" and protection.last_cpu is not None and protection.last_cpu<70
                    and r.permits(v.data,fingerprint(self.session),at,at,v.observed_at) and a.permits(r.tag,at,at)):
                    self.schedule.finish(self.clock());self.latest.pop(p.name,None)
                    return self._record(p.name,"withheld",reason="resource_authorization_or_protection" if p.name in RESOURCE_COMMANDS else "anchor_authorization_or_protection")
            if p.name in USER_TABLES:
                at=int(self.wall());a=self.history_approval;r=self.field_approval;v=self.latest.get("show version")
                if not (self.schedule.protection.effective(self.clock())=="normal" and a and r and v and v.generation==self.generation and self.outcomes[v.command].status=="success"
                    and r.permits(v.data,fingerprint(self.session),at,at,v.observed_at) and a.permits(r.tag,at,at)):
                    self.schedule.finish(self.clock());self.latest.pop(p.name,None)
                    return self._record(p.name,"withheld",reason="history_authorization_unavailable")
            attempt_at=int(self.wall())
            prev_success=self.latest.get(p.name)
            prev_success_at=prev_success.observed_at if prev_success is not None else None
            if prev_success is not None and prev_success.status != "success":
                prev_success_at = (prev_success.diagnostics or {}).get("last_success_at")
            was_ssh=isinstance(self.session, ShellSession)
            started_mono=self.clock()
            planned=self._planned_maintenance.active_at(started_mono)
            pol_ver=self.schedule.policy.policy_version if self.schedule.policy is not None else ""
            sched_id=f"{self.controller}:{p.name}:{attempt_at}:{self.generation}"
            self.schedule.record_inventory_read_start()
            try:
                if self.service_collection_watch is None:
                    reply=receive_reply(self.session,p.name,timeout=p.timeout)
                else:
                    period = self.schedule.interval(p, self.clock())
                    with self.service_collection_watch.command(self.session, p.timeout, period):
                        reply=receive_reply(self.session,p.name,timeout=p.timeout)
            except Exception as exc:
                self.schedule.finish(self.clock())
                self._failed(type(exc).__name__)
                reason_code, diag_dict = _transport_failure(p.name, exc, attempt_at, prev_success_at, was_ssh)
                result=self._record(p.name,"transport_error",reason=reason_code or type(exc).__name__,diagnostics=diag_dict)
                if not planned:
                    self._collection_delays.record(p.name, {"status": result.status})
                self._collection_success.record(started_mono,result.status,planned_maintenance=planned)
                self._scheduled_collection.record_outcome(
                    sched_id, command=p.name, scheduled_at=attempt_at,
                    started_at=attempt_at, finished_at=int(self.wall()),
                    last_success_at=prev_success_at,
                    status="timeout" if type(exc).__name__ in ("ShellPromptTimeout", "TimeoutError") else "transport_error",
                    reason=result.reason, policy_version=pol_ver, planned_maintenance=planned,
                )
                self._collection_failures.record(started_mono,result.status,type(exc).__name__)
                if self._daily_cpu_key:
                    self._daily_collection.record(attempt_at,p.name,result.status)
                return result
            raw=reply.text
            try:
                if DENIED.search(raw) or UNSUPPORTED.search(raw):
                    status="permission_denied" if DENIED.search(raw) else "unsupported"
                    self.disabled.add(p.name)
                    if p.name=="show cpuload":
                        self.schedule.protection.cpu(None,self.clock())
                    diag_dict=(
                        ParseContext.from_reply(reply,attempt_at=attempt_at,last_success_at=prev_success_at).diagnostics.to_dict()
                        if (p.name in DIAGNOSTIC_COMMANDS or p.name in CLUSTER_COMMANDS) else None
                    )
                    r=self._record(p.name,status,diagnostics=diag_dict)
                    if capture_cluster is not None and p.name in CLUSTER_COMMANDS:
                        self.cluster_capture_runs[p.name] = capture_cluster(
                            p.name, reply, status=status, parsed=None, diagnostics=r.diagnostics)
                elif p.name in DIAGNOSTIC_COMMANDS:
                    ctx=ParseContext.from_reply(reply,attempt_at=attempt_at,last_success_at=prev_success_at)
                    try:
                        result=PARSERS[p.name](raw,context=ctx)
                        if p.name=="show cpuload":
                            self.schedule.protection.cpu(result,self.clock())
                        status="partial" if ctx.diagnostics.dropped_row_count or ctx.diagnostics.batch_complete is False else "success"
                        if status == "success":
                            ctx.diagnostics.last_success_at = int(self.wall())
                        sequence = reply.evidence.sequence
                        run_id = f"{self.instance_id}:{self.generation}:{sequence}" if sequence is not None else None
                        r=self._record(p.name,status,result,diagnostics=ctx.diagnostics.to_dict(),run_id=run_id)
                        if p.name=="show cpuload" and status=="success" and self._daily_cpu_key:
                            if self._daily_cpu_peak.record(result, r.observed_at, int(self.wall())):
                                self._daily_cpu_current=r
                        # Only successful CLI execution resets the retry streak.
                        self.failures=0
                    except (ParseError,ValueError,TypeError) as exc:
                        if p.name=="show cpuload":
                            self.schedule.protection.cpu(None,self.clock())
                        code=exc.code if isinstance(exc,ParseError) and exc.code in PARSE_REASON_LABELS else "FIELD_INVALID"
                        diag=exc.diagnostics if isinstance(exc,ParseError) and isinstance(exc.diagnostics,ParseDiagnostics) else ctx.diagnostics
                        diag.reason_code=code
                        diag.attempt_at=attempt_at
                        diag.last_success_at=prev_success_at
                        r=self._record(p.name,"parse_error",reason=code,diagnostics=diag.to_dict())
                elif p.name in CLUSTER_COMMANDS:
                    ctx=ParseContext.from_reply(reply,attempt_at=attempt_at,last_success_at=prev_success_at)
                    try:
                        result=PARSERS[p.name](raw)
                        ctx.diagnostics.last_success_at=int(self.wall())
                        ctx.diagnostics.received_row_count=len(result)
                        r=self._record(p.name,"success",result,diagnostics=ctx.diagnostics.to_dict())
                        self.failures=0
                        if capture_cluster is not None:
                            self.cluster_capture_runs[p.name] = capture_cluster(
                                p.name, reply, status="parsed", parsed=result, diagnostics=r.diagnostics)
                    except (ParseError,ValueError,TypeError) as exc:
                        cluster_reason,diag_code=classify_cluster_parse_error(exc)
                        ctx.diagnostics.reason_code=diag_code if diag_code in PARSE_REASON_LABELS else "FIELD_INVALID"
                        r=self._record(p.name,"parse_error",reason=cluster_reason,diagnostics=ctx.diagnostics.to_dict())
                        if capture_cluster is not None:
                            self.cluster_capture_runs[p.name] = capture_cluster(
                                p.name, reply, status="parse_error", parsed=None, diagnostics=r.diagnostics)
                else:
                    try:
                        result=PARSERS[p.name](raw)
                        r=self._record(p.name,"success",result)
                        # Only successful CLI execution resets the retry streak.
                        self.failures=0
                    except (ParseError,ValueError,TypeError) as exc:
                        code=exc.code if isinstance(exc,ParseError) and exc.code in PARSE_REASON_LABELS else "FIELD_INVALID"
                        r=self._record(p.name,"parse_error",reason=code)
            finally:
                self.schedule.finish(self.clock())
                if p.name in self.disabled:
                    self.schedule.due[p.name]=float("inf")
                self.radio_pipeline_snapshot=self._build_radio_pipeline_locked()
                self.association_snapshot=self._build_association_snapshot_locked()
            delayed = not planned and self._collection_delays.record(
                p.name, {"status": r.status, "diagnostics": r.diagnostics})
            self._collection_success.record(started_mono,r.status,planned_maintenance=planned,delayed=delayed)
            next_due_mono = self.schedule.due.get(p.name)
            now_mono_end = self.clock()
            now_wall_end = int(self.wall())
            next_due_wall = (int(now_wall_end + max(0.0, next_due_mono - now_mono_end))
                             if next_due_mono is not None and isfinite(next_due_mono) else None)
            self._scheduled_collection.record_outcome(
                sched_id, command=p.name, scheduled_at=attempt_at,
                started_at=attempt_at, finished_at=now_wall_end,
                last_success_at=r.observed_at if r.status == "success" else prev_success_at,
                next_due_at=next_due_wall,
                status=r.status, reason=r.reason, policy_version=pol_ver,
                planned_maintenance=planned,
            )
            self._collection_failures.record(started_mono,r.status)
            if self._daily_cpu_key:
                evidence = reply.evidence
                elapsed = (evidence.elapsed_ms if evidence.source == "ssh" and evidence.prompt_status == "matched"
                           and evidence.command_key == p.name else None)
                self._daily_collection.record(attempt_at,p.name,r.status,elapsed)
                verified = (not planned and evidence.source == "ssh" and evidence.prompt_status == "matched"
                            and evidence.command_key == p.name and r.status == "success"
                            and r.generation == self.generation)
                if verified and p.name in DIAGNOSTIC_COMMANDS and delayed and self._collection_delays.entered:
                    self._command_timeline.record("command_delay", r.observed_at, p.name)
                if (verified and p.name == "show version" and isinstance(r.data, tuple) and len(r.data) == 2
                        and self._observed_firmware.observe((r.data[1], r.observed_at))):
                    self._command_timeline.record("firmware_change", r.observed_at)
            self._update_ap_client_surge(r, started_mono, planned)
            if self.arm_history and p.name in ("show version","show ap radio-summary","show ap active details","show ap database long"):
                self.arm_history.observe(self,fingerprint(self.session),int(self.wall()))
            return r
        finally:
            self.last_heartbeat=self.clock()
            try:
                if self.live_detail:self.jobs.purge_station(self.wall())
            finally:self.lock.release()
    def quiesce_collection(self,paused,offset=0):
        # Only after the coordinator drains its submitted future. An
        # in-flight web authentication also owns this lock.
        if not self.lock.acquire(blocking=False):return False
        try:
            self._close()
            self.latest.clear();self.outcomes.clear();self.detail_latest.clear();self.detail_outcomes.clear()
            self.command_attempts.clear();self.protection_skips.clear()
            now=self.clock()
            self.schedule.reconnect(now)
            self.schedule.paused=bool(paused)
            for name in self.disabled:self.schedule.due[name]=float("inf")
            if not paused:self.next_connect=max(self.next_connect,now+offset)
            for job in self.jobs.pending(self.wall()):
                self.jobs.finish(job.job_id,"skipped","maintenance_context_changed",self.wall())
            if self.live_detail:self.jobs.purge_station(self.wall())
            self.maintenance_requested=bool(paused)
            self.radio_pipeline_snapshot=self._build_radio_pipeline_locked()
            self.association_snapshot=self._build_association_snapshot_locked()
            return True
        finally:self.lock.release()

    def protection_frame(self):
        if not self.lock.acquire(blocking=False):
            return {"connection":"busy","cpu":None,"protection":"unknown","profile":self.schedule.mode,"cli_capabilities":None}
        try:
            now=self.clock();p=self.schedule.protection
            return {"connection":"blocked" if self.blocked else "connected" if self.session is not None else "disconnected",
                    "block_reason":self.blocked,"cpu":p.last_cpu if p.last_at is not None and 0<=now-p.last_at<=90 else None,
                    "protection":p.effective(now),"profile":self.schedule.mode,
                    "cli_seconds_300":round(p.budget(now,300),2),"detail_seconds_60":round(p.budget(now,60,True),2),
                    "retry_after_seconds":round(max(0,self.next_connect-now),1),
                    "disabled_polls":sorted(self.disabled),"disabled_details":sorted(self.detail_disabled),
                    "cli_capabilities":capability_matrix(self),
                    "ap_port_evidence":self.ap_ports.project(self,fingerprint(self.session),int(self.wall())) if self.ap_ports else None,
                    "rf_summary_evidence":self.rf_summary.project(self,fingerprint(self.session),int(self.wall())) if self.rf_summary else None,
                    "arm_history_evidence":self.arm_history.project(self,fingerprint(self.session),int(self.wall())) if self.arm_history else None,
                    "radio_stats_evidence":self.radio_stats.project(self,fingerprint(self.session),int(self.wall())) if self.radio_stats else None,
                    "monitor_ap_list_evidence":self.monitor_ap_list.project(self,fingerprint(self.session),int(self.wall())) if self.monitor_ap_list else None,
                    "cluster_peer_evidence":self.cluster_peer_obs.project(self,fingerprint(self.session),int(self.wall())) if self.cluster_peer_obs else None,
                    "client_trail_evidence":self.client_trail_obs.project(self,fingerprint(self.session),int(self.wall())) if self.client_trail_obs else None,
                    "heartbeat_age_seconds":round(max(0,now-self.last_heartbeat),1)}
        finally:self.lock.release()
    @pin_frame()
    def validated_detail_frame(self,now=None,*,blocking=False):
        """Return context- and freshness-verified D03/D07 records without blocking coordinator pulse."""
        if not self.lock.acquire(blocking=blocking):
            return None
        try:
            if (self.session is None or self.blocked or self.maintenance_requested
                    or self.schedule.paused or not self.field_approval):
                return None
            wall_now=int(self.wall()) if now is None else int(now)
            key=fingerprint(self.session)
            d03={}
            if self.radio_stats is not None:
                for target in tuple(self.radio_stats.records):
                    obs=self.radio_stats.validated_observation(self,target,key,wall_now)
                    if obs is not None:
                        d03[target]=obs
            d07={}
            if self.ap_ports is not None:
                for target in tuple(self.ap_ports.records):
                    obs=self.ap_ports.validated_observation(self,target,key,wall_now)
                    if obs is not None:
                        d07[target]=obs
            return {
                "controller":self.controller,
                "connection":f"{self.instance_id}:{self.generation}",
                "radio_tag":self.field_approval.tag,
                "captured_at":wall_now,
                "d03":d03,
                "d07":d07,
            }
        finally:self.lock.release()
    def user_frame(self):
        with self.lock:
            return {cmd:r for cmd in USER_TABLES if (r:=self.outcomes.get(cmd)) and r.status=="success" and r.generation==self.generation and self.session is not None and 0<=self.wall()-r.observed_at<=330}
    def cluster_frame(self):
        if not self.enable_cluster:return None
        with self.lock:
            readings={}
            if self.session is not None:
                commands=("show cpuload",MEMBERSHIP,*LOAD_COMMANDS,*RESOURCE_COMMANDS)
                if self.anchor_approval:commands+=(*ANCHOR_COMMANDS,"show ap database long")
                for cmd in commands:
                    r=self.outcomes.get(cmd)
                    if r and r.generation==self.generation:readings[cmd]=r
            validation=None
            if self.resource_approval:
                a=self.resource_approval;r=self.field_approval;v=self.latest.get("show version");now=int(self.wall())
                valid=bool(self.session is not None and not self.blocked and not self.maintenance_requested and r and v
                    and v.generation==self.generation and self.outcomes[v.command].status=="success"
                    and r.permits(v.data,fingerprint(self.session),now,now,v.observed_at) and a.permits(r.tag,now,now))
                validation={"valid":valid,"approved_at":a.approved_at,
                    "until":min(a.valid_until,r.valid_until,v.observed_at+660) if valid else 0,"cpu_ids":a.cpu_ids}
            anchor_validation=None
            if self.anchor_approval:
                a=self.anchor_approval;r=self.field_approval;v=self.latest.get("show version");now=int(self.wall())
                valid=bool(self.session is not None and not self.blocked and not self.maintenance_requested and r and v
                    and v.generation==self.generation and self.outcomes[v.command].status=="success"
                    and r.permits(v.data,fingerprint(self.session),now,now,v.observed_at) and a.permits(r.tag,now,now))
                anchor_validation={"valid":valid,"approved_at":a.approved_at,
                    "until":min(a.valid_until,r.valid_until,v.observed_at+660) if valid else 0}
            successes = [r.observed_at for r in self.latest.values() if r.generation == self.generation]
            failed = max((r for r in self.outcomes.values() if r.generation == self.generation and r.status != "success"),
                         key=lambda r: r.observed_at, default=None)
            due = self.schedule.due.get("show ap radio-summary") if (self.session is not None and not self.blocked
                  and not self.maintenance_requested and not self.schedule.paused) else None
            now_mono = self.clock()
            now_wall = int(self.wall())
            timing = {"last_success_at":max(successes, default=None), "recent_error":failed.status if failed else None,
                      "next_due_at":int(now_wall + max(0, due - now_mono)) if due is not None and isfinite(due) else None}
            cpu_reading = readings.get("show cpuload")
            if cpu_reading and cpu_reading.status == "success":
                timing.update(cpu_reply_ms=(cpu_reading.diagnostics or {}).get("elapsed_ms"),
                              cpu_reply_at=cpu_reading.observed_at)
            command_status = {}
            for cmd in CLUSTER_COMMANDS:
                out = self.outcomes.get(cmd)
                if out is not None and out.generation != self.generation:
                    out = None
                lat = self.latest.get(cmd)
                att = self.command_attempts.get(cmd)
                skip = self.protection_skips.get(cmd)
                skip_reason = skip[1] if skip and skip[2] == self.generation else None
                skip_at = skip[0] if skip and skip[2] == self.generation else None
                d_sched = self.desktop_schedule.get(cmd)
                due_mono = self.schedule.due.get(cmd)
                if d_sched is not None and d_sched.get("next_due_at") is not None:
                    cmd_next_due = d_sched["next_due_at"]
                elif (self.session is not None and not self.blocked and not self.maintenance_requested
                      and not self.schedule.paused and due_mono is not None and isfinite(due_mono)):
                    cmd_next_due = int(now_wall + max(0, due_mono - now_mono))
                else:
                    cmd_next_due = None
                command_status[cmd] = {
                    "source_run_id": self.cluster_capture_runs.get(cmd) if out is not None else None,
                    "status": out.status if out is not None else ("disabled" if cmd in self.disabled else "not_run"),
                    "reason": (out.reason or (out.diagnostics or {}).get("reason_code") or "") if out is not None else "",
                    "observed_at": out.observed_at if out is not None else None,
                    "last_success_at": lat.observed_at if lat is not None else None,
                    "attempt_at": att[0] if att is not None else (out.observed_at if out is not None else None),
                    "next_due_at": cmd_next_due,
                    "protection_skip_reason": skip_reason,
                    "protection_skip_at": skip_at,
                    "disabled": cmd in self.disabled,
                    "diagnostics": out.diagnostics if out is not None else None,
                }
            return {"connected":self.session is not None and not self.blocked, "collection_timing":timing,
                    "_field_connection":self.instance_id+":"+str(self.generation),
                    "_resource_radio_tag":self.resource_approval.radio_tag if self.resource_approval else None,
                    "readings":readings,"disabled":tuple(self.disabled),"resource_validation":validation,
                    "anchor_validation":anchor_validation,"command_status":command_status}
    def submit_detail(self,request_id,name,target,ttl=300,binding=None,context=None):
        if self.core_only:
            raise ValueError("core_only")
        # Separate queue lock allows reservation even while the worker awaits SSH.
        return self.jobs.submit(request_id,name,target,self.wall(),ttl,binding=binding,context=context)
    def submit_approved_investigation(self,request_id,name,target,*,approval_id,ttl=300,binding=None,context=None):
        """Queue an explicitly operator-approved single-AP Hang investigation even when core_only is True."""
        if not isinstance(approval_id,str) or not approval_id.strip():
            raise ValueError("approval_required")
        if not isinstance(request_id,str) or not request_id.startswith("hang-approved-"):
            raise ValueError("invalid_approved_request_id")
        if name not in DETAIL_PARSERS:
            raise ValueError("unsupported_investigation_command")
        return self.jobs.submit(request_id,name,target,self.wall(),min(300,int(ttl)),binding=binding,context=context)
    def admits_automatic_detail(self,target,binding):
        """Do not reserve work against a busy, untrusted, or throttled WLC."""
        if not self.lock.acquire(blocking=False):return False
        try:
            name="show ap debug client-table"
            return bool(self.live_detail and self.client_approval and self.client_approval.automatic
                        and name not in self.detail_disabled
                        and self.schedule.protection.allowed(Poll(name,60,10,3,True),self.clock())
                        and current_ap_binding(self,target,int(self.wall()))==binding)
        finally:self.lock.release()
    def _freshness_limits(self, now: int) -> dict[str, int]:
        """Compute cadence-aware freshness windows without inflating on CPU protection."""
        nom = getattr(self.schedule, "nominal_interval", None)
        if nom is None:
            radio_iv = 180 if self.schedule.mode == "safe" else 60
            active_iv, assoc_iv, bss_iv, inv_iv, ver_iv = 120, (300 if self.schedule.mode == "safe" else 120), 300, 600, 600
        else:
            radio_iv = int(nom("show ap radio-summary", now))
            active_iv = int(nom("show ap active details", now))
            assoc_iv = int(nom("show ap association", now))
            bss_iv = int(nom("show ap bss-table", now))
            inv_iv = int(nom("show ap database long", now))
            ver_iv = int(nom("show version", now))
        return {
            "radio": max(360 if self.schedule.mode == "safe" else 90, int(radio_iv * 1.5)),
            "active": max(150, active_iv + 30),
            "assoc": max(150, assoc_iv + 30),
            "assoc_detail": 90 if assoc_iv <= 120 else max(90, assoc_iv + 30),
            "bss": max(330, bss_iv + 30),
            "inventory": max(660, inv_iv + 60),
            "version": max(660, ver_iv + 60),
            "radio_interval": radio_iv,
            "assoc_interval": assoc_iv,
            "bss_interval": bss_iv,
        }
    def _detail_target(self,job):
        now=int(self.wall())
        lims=self._freshness_limits(now)
        if job.name==NEIGHBOR:
            b=self.latest.get("show ap bss-table");a=self.latest.get("show ap active details")
            if any(not x or x.generation!=self.generation or self.outcomes[x.command].status!="success" for x in (b,a)):return False
            if not 0<=now-b.observed_at<=lims["bss"] or not 0<=now-a.observed_at<=lims["active"]:return False
            rows=[x for x in b.data if x["bssid"]==job.target and x["service"]]
            return len(rows)==1 and sum(x["name"]==rows[0]["ap_name"] and x["ip"]==rows[0]["ip"] and "A" in x["roles"] for x in a.data)==1
        if job.name.endswith("client-table"):
            r=self.latest.get("show ap active details")
            if not r or r.generation!=self.generation or self.outcomes[r.command].status!="success" or not 0<=now-r.observed_at<=lims["active"]:
                return False
            anchors=[a for a in r.data if a["name"]==job.target and "A" in a["roles"]]
            if len(anchors)!=1:return False
            if self.live_detail:
                return bool(job.binding and current_ap_binding(self,job.target,now)==job.binding)
            return True
        r=self.latest.get("show ap association")
        a=self.latest.get("show ap active details")
        if not r or not a or any(x.generation!=self.generation or self.outcomes[x.command].status!="success" for x in (r,a)):
            return False
        if not 0<=now-r.observed_at<=lims["assoc"] or not 0<=now-a.observed_at<=lims["active"]:
            return False
        claims=[x for x in r.data if x["client_mac"]==job.target and x["active"]]
        return len(claims)==1 and sum(x["name"]==claims[0]["ap_name"] and "A" in x["roles"] for x in a.data)==1
    def _live_detail_allowed(self,job):
        now=int(self.wall())
        lims=self._freshness_limits(now)
        if job.name==NEIGHBOR:
            a=self.neighbor_approval;radio=self.field_approval
            if not self.live_detail or not a or not a.automatic or not radio:return False
            readings=[self.latest.get(k) for k in ("show version","show ap radio-summary","show ap bss-table")]
            if any(not x or x.generation!=self.generation or self.outcomes[x.command].status!="success" for x in readings):return False
            v,r,b=readings
            if not (0<=now-r.observed_at<=lims["radio"] and 0<=now-b.observed_at<=lims["bss"]):return False
            if not radio.permits(v.data,fingerprint(self.session),r.observed_at,now,v.observed_at,max_version_age=lims["version"]) or not a.permits(radio.tag,r.observed_at,now):return False
            target=[x for x in b.data if x["bssid"]==job.target and x["service"]]
            if len(target)!=1:return False
            t=target[0];width=width_value(t["width"])
            matches=[x for x in r.data if x["name"]==t["ap_name"] and x["ip"]==t["ip"] and x["band"]==t["band"] and x["channel"]==t["channel"] and x["service"]]
            if len(matches)!=1 or width is None:return False
            x=matches[0]
            return bool(a.block(x["band"],x["mode"].rsplit(":",1)[-1],width) and
                       all(x[k] is not None for k in ("utilization","interference","noise")) and
                       (x["utilization"]>=75 or x["interference"]>=30 or x["noise"]>-80))
        if not self.live_detail:return True
        # Service workers explicitly opt in to the live gate. A separate
        # client approval, current version/key, and recent association/BSS
        # and RF observations are required before a CLI is sent.
        a=self.client_approval;radio=self.field_approval
        manual=self.manual_detail and job.name=="show ap debug client-table" and job.request_id.startswith("manual-")
        if job.request_id.startswith("manual-") and not manual:return False
        if not a or not (a.automatic or manual) or not radio or job.name not in ("show ap debug client-table","show ap debug client-stats"):return False
        keys=("show version","show ap radio-summary","show ap association","show ap bss-table")
        readings=[self.latest.get(k) for k in keys]
        if any(not x or x.generation!=self.generation or self.outcomes[x.command].status!="success" for x in readings):return False
        v,r,assoc,bss=readings
        if not (0<=now-r.observed_at<=lims["radio"] and 0<=now-assoc.observed_at<=lims["assoc_detail"] and 0<=now-bss.observed_at<=lims["bss"]):return False
        if not radio.permits(v.data,fingerprint(self.session),r.observed_at,now,v.observed_at,max_version_age=lims["version"]):return False
        if not a.permits(radio.tag,r.observed_at,now):return False
        target=job.target
        if job.name=="show ap debug client-table" and hasattr(self,"detail_grants"):
            _,evidence=self.detail_grants
            grant=evidence.get((target,job.context))
            if grant!=(r.observed_at,self.instance_id+":"+str(self.generation)):return False
        if job.name=="show ap debug client-stats":
            st=self.station_approval
            if not st or not st.permits(a.tag,r.observed_at,now):return False
            claims=[x for x in assoc.data if x["active"] and x["client_mac"]==job.target]
            if len(claims)!=1:return False
            connection=self.instance_id+":"+str(self.generation)
            if not job.binding or job.binding!=station_target_binding(self.controller,a,st,claims[0],connection):return False
            target=claims[0]["ap_name"]
        return any(x["name"]==target and x["service"] and x["utilization"] is not None and x["utilization"]>=75 for x in r.data)
    def _selected_detail_tick(self):
        now=self.clock()
        if now<self.selected_detail_next:return None
        protection=self.schedule.protection
        available=min(10-protection.budget(now,60,True),150-protection.budget(now,300))
        if available<1:return None
        key_fp=fingerprint(self.session)
        wall_now=int(self.wall())
        candidates=[]
        for idx,(path,parser) in enumerate(((self.ap_ports,port_status),(self.rf_summary,rf_summary),(self.arm_history,arm_history),(self.radio_stats,radio_stats),(self.monitor_ap_list,monitor_ap_list))):
            if path:candidates.append(("ap:"+path.command,"ap",path,parser,idx))
        if self.cluster_peer_obs:
            candidates.append(("cluster_peer","cluster",self.cluster_peer_obs,None,10))
        if self.client_trail_obs:
            candidates.append(("client_trail","client_trail",self.client_trail_obs,None,11))
        # Unified oldest-served candidate set across AP detail, cluster peer,
        # and client trail paths; one combined selected attempt per WLC/60s.
        # Never expand the existing detail budget.
        candidates.sort(key=lambda c:(self._selected_last_run.get(c[0],float("-inf")),c[2].next_round,c[4]))
        eligible=[]
        # A first successful automatic D03/D07 may use the next shared slot once.
        # The original context must still be current, and both receipts must fit
        # the existing comparison window. All other decisions remain oldest-first.
        pending, self._selected_pair = self._selected_pair, None
        paired = False
        with pin_frame():
            for key,kind,obj,parser,_idx in candidates:
                if kind=="ap":
                    if not protection.allowed(Poll(obj.command,obj.interval,10,5,True),now):continue
                    if pending is not None and pending[0] is obj:
                        target = pending[1]
                        previous = obj.records.get(target)
                        if (previous and obj.approval.targets is None and obj.command not in self.detail_disabled
                                and now >= obj.next_round and 0 < wall_now - previous[1] <= obj.interval
                                and obj.context(self, target, key_fp, wall_now) == previous[0]):
                            eligible.insert(0, (key, kind, obj, parser, (target, previous[0])))
                            paired = True
                            continue
                    sel=obj.select(self,key_fp,wall_now,now)
                    if sel is not None:eligible.append((key,kind,obj,parser,sel))
                elif kind=="cluster":
                    sel=obj.select(self,key_fp,wall_now,now)
                    if sel is not None and protection.allowed(Poll(sel[0],obj.interval,10,5,True),now):
                        eligible.append((key,kind,obj,parser,sel))
                else:
                    sel=obj.select(self,key_fp,wall_now,now)
                    if sel is not None and protection.allowed(Poll(CLIENT_TRAIL,obj.interval,10,5,True),now):
                        eligible.append((key,kind,obj,parser,sel))
        if not eligible:
            # The service loop runs every 250 ms. Avoid rescanning the full
            # inventory between polls when no automatic target is eligible.
            if getattr(self.field_approval, "tag", "").startswith("auto:"):
                self.selected_detail_next = now + 5
            self.selected_detail_deferred=0
            return None
        self.selected_detail_deferred=len(eligible)-1
        key,kind,obj,parser,selected=eligible[0]
        self._selected_last_run[key]=now
        if kind=="cluster":
            return self._cluster_peer_tick(now,available,selected=selected)
        if kind=="client_trail":
            return self._client_trail_tick(now,available,selected=selected)
        path=obj
        cmd=path.command
        target,context=selected
        self.selected_detail_next=now+60
        path.begin(target,now)
        started=int(self.wall())
        receipt=None
        try:
            cli_target=(target[0],target[2]) if cmd==RADIO_STATS else target[0]
            raw=self.session.run(cmd,target=cli_target,timeout=min(10,available),idle_timeout=min(10,available))
            if DENIED.search(raw) or UNSUPPORTED.search(raw):
                self.detail_disabled.add(cmd)
                path.clear()
                status="permission_denied" if DENIED.search(raw) else "unsupported"
            else:
                try:value=parser(raw,target[0],target[2]) if cmd==RADIO_STATS else parser(raw,target[0])
                except (ValueError,TypeError):status="parse_error"
                else:
                    at=int(self.wall())
                    if path.context(self,target,fingerprint(self.session),at)!=context:
                        status="withheld"
                    else:
                        path.record(target,context,at,value)
                        status="success"
                        if self.retain_selected_history and cmd in (AP_PORT,RF_SUMMARY,ARM_HISTORY,RADIO_STATS):
                            receipt=capture_selected_history(self,path,target,fingerprint(self.session),started,at)
                            if receipt is None:status="withheld"
                        if (status == "success" and not paired and cmd in (AP_PORT, RADIO_STATS)
                                and getattr(getattr(path, "approval", None), "targets", ()) is None):
                            self._selected_pair = (path, target)
            # Generic engine ingestion must never treat these as client data.
            return Reading(cmd,status,at if status=="success" else int(self.wall()),
                           generation=self.generation,selected_receipt=receipt,
                           run_id=uuid4().hex if status=="success" else None,
                           received_mono=self.clock() if status=="success" else None)
        except Exception as exc:
            self._failed(type(exc).__name__)
            return Reading(cmd,"transport_error",int(self.wall()),generation=self.generation)
        finally:
            self.schedule.protection.account(now,self.clock(),True)
    def _client_trail_tick(self,now,available,selected=None):
        protection=self.schedule.protection
        if selected is None:
            selected=self.client_trail_obs.select(self,fingerprint(self.session),int(self.wall()),now)
            if selected is None:return None
            if not protection.allowed(Poll(CLIENT_TRAIL,self.client_trail_obs.interval,10,5,True),now):return None
        target,context=selected
        self.selected_detail_next=now+60
        self.client_trail_obs.begin(target,now)
        try:
            raw=self.session.run(CLIENT_TRAIL,target=target,timeout=min(10,available),idle_timeout=min(10,available))
            if DENIED.search(raw) or UNSUPPORTED.search(raw):
                self.detail_disabled.add(CLIENT_TRAIL)
                self.client_trail_obs.clear()
                status="permission_denied" if DENIED.search(raw) else "unsupported"
            else:
                try:value=client_trail(raw,target)
                except (ValueError,TypeError):status="parse_error"
                else:
                    at=int(self.wall())
                    if self.client_trail_obs.context(self,target,fingerprint(self.session),at)!=context:
                        status="withheld"
                    else:
                        self.client_trail_obs.record(target,context,at,value)
                        status="success"
            return Reading(CLIENT_TRAIL,status,int(self.wall()),generation=self.generation)
        except Exception as exc:
            self._failed(type(exc).__name__)
            return Reading(CLIENT_TRAIL,"transport_error",int(self.wall()),generation=self.generation)
        finally:
            protection.account(now,self.clock(),True)
    def _cluster_peer_tick(self,now,available,selected=None):
        protection=self.schedule.protection
        if selected is None:
            selected=self.cluster_peer_obs.select(self,fingerprint(self.session),int(self.wall()),now)
            if selected is None:return None
            if not protection.allowed(Poll(selected[0],self.cluster_peer_obs.interval,10,5,True),now):return None
        cmd,context=selected
        parsers={CLUSTER_HISTORY:cluster_history,CLUSTER_HEARTBEAT:heartbeat_counters,CLUSTER_VLAN_PROBE:vlan_probe_status}
        self.selected_detail_next=now+60
        self.cluster_peer_obs.begin(cmd,now)
        try:
            raw=self.session.run(cmd,target=CLUSTER_TARGET_TOKEN,timeout=min(10,available),idle_timeout=min(10,available))
            if DENIED.search(raw) or UNSUPPORTED.search(raw):
                self.detail_disabled.add(cmd)
                self.cluster_peer_obs.records.pop(cmd,None)
                status="permission_denied" if DENIED.search(raw) else "unsupported"
            else:
                try:value=parsers[cmd](raw)
                except (ValueError,TypeError):status="parse_error"
                else:
                    at=int(self.wall())
                    if self.cluster_peer_obs.context(self,cmd,fingerprint(self.session),at)!=context:
                        status="withheld"
                    else:
                        self.cluster_peer_obs.record(cmd,context,at,value)
                        status="success"
            return Reading(cmd,status,int(self.wall()),generation=self.generation)
        except Exception as exc:
            self._failed(type(exc).__name__)
            return Reading(cmd,"transport_error",int(self.wall()),generation=self.generation)
        finally:
            protection.account(now,self.clock(),True)
    def _detail_tick(self):
        if self.core_only:
            return None
        now=self.clock()
        for job in self.jobs.pending(self.wall()):
            if job.name in self.detail_disabled:
                self.jobs.finish(job.job_id,"skipped","command_unavailable",self.wall());continue
            if not self._live_detail_allowed(job):
                self.jobs.defer(job.job_id,"neighbor_validation_or_freshness_required" if job.name==NEIGHBOR else "client_validation_or_freshness_required");continue
            if not self._detail_target(job):
                self.jobs.defer(job.job_id,"target_anchor_unverified");continue
            poll=Poll(job.name,60,10,3,True)
            available=min(10-self.schedule.protection.budget(now,60,True),150-self.schedule.protection.budget(now,300))
            if not self.schedule.protection.allowed(poll,now) or available<1:
                self.jobs.defer(job.job_id,"controller_protection");continue
            guard=getattr(self,"detail_policy_current",None)
            if guard is not None and not guard(self,job):
                self.jobs.finish(job.job_id,"skipped","approval_changed",self.wall());continue
            if not self.jobs.start(job.job_id,self.wall()):continue
            if guard is not None:
                # A verified backup or competing writer can delay the durable
                # running transition. Re-evaluate at the moment of dispatch.
                now=self.clock()
                available=min(10-self.schedule.protection.budget(now,60,True),150-self.schedule.protection.budget(now,300))
                if self.wall()>=job.deadline:
                    self.jobs.finish(job.job_id,"expired","deadline_elapsed",self.wall());continue
                if (self.maintenance_requested or self.schedule.paused or not self.schedule.protection.allowed(poll,now)
                    or available<1 or not self._live_detail_allowed(job) or not self._detail_target(job)
                    or not guard(self,job)):
                    self.jobs.finish(job.job_id,"skipped","dispatch_context_changed",self.wall());continue
            ctx = None
            attempt_at = int(self.wall())
            last_success = None
            was_ssh = isinstance(self.session, ShellSession)
            try:
                if self.live_detail and job.name=="show ap debug client-stats":
                    try:
                        claim=next(x for x in self.latest["show ap association"].data
                                   if x["active"] and x["client_mac"]==job.target)
                        expected=(claim["ap_name"],claim["bssid"],claim["ssid"])
                        value=collect_station(self.session,job.target,self.clock,self.wall,min(10,available),
                                              expected_association=expected)
                    except StationUnavailable:
                        self.detail_disabled.add(job.name)
                        self.jobs.finish(job.job_id,"skipped","station_or_association_unavailable",self.wall())
                        return Reading(job.name,"unsupported",int(self.wall()),generation=self.generation,target=job.target)
                    except (ValueError,TypeError):
                        self.jobs.finish(job.job_id,"failed","station_validation_failed",self.wall())
                        return Reading(job.name,"parse_error",int(self.wall()),generation=self.generation,target=job.target)
                else:
                    options = dict(target=job.target, timeout=min(10,available), idle_timeout=min(10,available))
                    if job.name in DETAIL_TABLES:
                        previous = self.detail_outcomes.get(job.name)
                        if previous is not None and previous[2] == self.generation:
                            if previous[0] == "success":
                                last_success = previous[1]
                            elif isinstance(previous, DetailObservation) and previous.diagnostics:
                                last_success = previous.diagnostics.get("last_success_at")
                        reply = receive_reply(self.session, job.name, **options)
                        ctx = ParseContext.from_reply(reply, attempt_at=attempt_at, last_success_at=last_success)
                        ctx.diagnostics.command_key = job.name
                        raw = reply.text
                    else:
                        raw = self.session.run(job.name, **options)
                    if DENIED.search(raw) or UNSUPPORTED.search(raw):
                        self.detail_disabled.add(job.name)
                        self.jobs.finish(job.job_id,"skipped","permission_denied_or_unsupported",self.wall())
                        return Reading(job.name,"unsupported",int(self.wall()),generation=self.generation,
                                       target=job.target if self.live_detail and ctx is not None else None,
                                       diagnostics=ctx.diagnostics.to_dict() if ctx is not None else None)
                    try:
                        if ctx is None:
                            value = DETAIL_PARSERS[job.name](raw)
                        else:
                            value = DETAIL_PARSERS[job.name](raw, context=ctx)
                            if not ctx.diagnostics.dropped_row_count:
                                ctx.diagnostics.last_success_at = int(self.wall())
                    except (ValueError,TypeError) as exc:
                        code = ""
                        if ctx is not None:
                            code = exc.code if isinstance(exc, ParseError) and exc.code in PARSE_REASON_LABELS else "FIELD_INVALID"
                            ctx.diagnostics.reason_code = code
                        self.jobs.finish(job.job_id,"failed","parse_error",self.wall())
                        return Reading(job.name,"parse_error",int(self.wall()),reason=code,generation=self.generation,
                                       target=job.target if self.live_detail and ctx is not None else None,
                                       diagnostics=ctx.diagnostics.to_dict() if ctx is not None else None)
                status="partial" if ctx is not None and ctx.diagnostics.dropped_row_count else "success"
                reading=Reading(job.name,status,int(self.wall()),value,generation=self.generation,target=job.target,
                                diagnostics=ctx.diagnostics.to_dict() if ctx is not None else None)
                # Bounded cache; full historical client persistence is not yet enabled.
                key=(job.name,job.target)
                if not self.live_detail:
                    self.detail_latest.pop(key,None);self.detail_latest[key]=reading
                    while len(self.detail_latest)>100:self.detail_latest.pop(next(iter(self.detail_latest)))
                self.jobs.finish(job.job_id,"completed","collection_completed",self.wall())
                return reading
            except JobJournalError:
                # Retry the receipt commit on explicit storage recovery. The
                # CLI already ran, so neither reconnect nor retry the command.
                raise
            except Exception as exc:
                code, diagnostics = (None, None)
                if job.name in DETAIL_TABLES:
                    code, diagnostics = _transport_failure(job.name, exc, attempt_at, last_success, was_ssh)
                self.jobs.finish(job.job_id,"failed",code or type(exc).__name__,self.wall())
                self._failed(type(exc).__name__)
                return Reading(job.name,"transport_error",int(self.wall()),reason=code or "",
                               generation=self.generation,diagnostics=diagnostics,
                               target=job.target if self.live_detail and job.name in DETAIL_PARSERS else None)
            finally:
                self.schedule.protection.account(now,self.clock(),True)
        return None
    def close(self):
        with self.lock:
            self._close()
            self.radio_pipeline_snapshot=self._build_radio_pipeline_locked()
            self.association_snapshot=self._build_association_snapshot_locked()

    def ap_owner_frame(self, now):
        """Lightweight private read; never wait for a running collector command."""
        if not self.lock.acquire(blocking=False):
            return OWNER_FRAME_BUSY
        try:
            if (self.session is None or self.blocked or self.maintenance_requested
                    or self.schedule.paused):
                return None
            commands = (("show cpuload", 90), ("show ap database long", 660), ("show ap active details", 150))
            readings = []
            for cmd, max_age in commands:
                reading = self.outcomes.get(cmd)
                if (cmd in self.disabled or reading is None or reading.status != "success"
                        or reading.generation != self.generation or type(reading.observed_at) is not int
                        or not 0 <= now - reading.observed_at <= max_age):
                    return None
                readings.append(reading)
            cpu, inventory, active = readings
            if type(cpu.data) not in (int, float) or not 0 <= cpu.data < 70:
                return None
            # Published Reading.data is replaced atomically rather than
            # mutated by the worker; these references stay within the engine.
            captured = self._ap_loss_inventory
            loss_scope = (self._daily_cpu_key, self.generation, self._ap_surge_cutoff)
            pre_loss = (captured[2] if captured and captured[0] is inventory
                        and captured[1] == loss_scope and self._ap_surge_ready(self.clock()) else None)
            return OwnerFrame(f"{self.instance_id}:{self.generation}", inventory.observed_at,
                              active.observed_at, inventory.data, active.data,
                              inventory.diagnostics, active.diagnostics, pre_loss)
        finally:
            self.lock.release()

    def _history_identity_limits(self, now, *, peer=False):
        # Only signed-in desktop collection can assign a sample-specific slot.
        # Keep detail, attestation, alarm and RF correlation windows independent.
        limits = self._freshness_limits(int(now))
        for command, key in ((INVENTORY_COMMAND, "inventory"), (ACTIVE_COMMAND, "active")):
            reading = self.latest.get(command)
            deadline = self._desktop_assignment(command, reading)
            if deadline is not None:
                assigned = deadline - reading.observed_at + DISPLAY_GRACE_SECONDS
                # Never discard a peer's conflicting claim earlier than before.
                limits[key] = max(limits[key], assigned) if peer else assigned
        return limits

    def desktop_history_snapshot(self, radio_at):
        """A just-received Radio may use scheduled AP identity for raw storage only."""
        now = int(self.wall())
        if (self.session is None or self.blocked or self.maintenance_requested or self.schedule.paused
                or self._desktop_history_only == (self.generation, radio_at)
                or not 0 <= now - radio_at <= self._freshness_limits(now)["radio"]):
            return None
        limits = self._history_identity_limits(now)
        for cmd in (RADIO_COMMAND, ACTIVE_COMMAND, INVENTORY_COMMAND):
            value = self.latest.get(cmd)
            if (self._desktop_assignment(cmd, value) is None or self.outcomes.get(cmd) is not value
                    or value.status != "success" or cmd in self._command_time_errors):
                return None
        radio = self.latest[RADIO_COMMAND]
        inventory, active = self.latest[INVENTORY_COMMAND], self.latest[ACTIVE_COMMAND]
        if (radio.observed_at != radio_at
                or not 0 <= now - inventory.observed_at <= limits["inventory"]
                or not 0 <= now - active.observed_at <= limits["active"]):
            return None
        # Keep this sample history-only. A subsequent inventory/active refresh
        # cannot retroactively attach it to a different physical AP or score it.
        self._desktop_history_only = (self.generation, radio_at)
        return ControllerSnapshot(self.controller, radio_at, inventory.data, active.data, radio.data, None,
                                  inventory_at=inventory.observed_at, anchor_at=active.observed_at)

    def identity_only_snapshot(self, now, *, desktop=False):
        """Read atomically published claims without waiting on an in-flight poll."""
        inv, active = self.identity_frame
        generation = self.generation
        if self.session is None or self.blocked or self.maintenance_requested or self.schedule.paused:
            return None
        lims = self._history_identity_limits(now, peer=True) if desktop else self._freshness_limits(int(now))
        if inv and (inv.generation != generation or not 0 <= now - inv.observed_at <= lims["inventory"]):
            inv = None
        if active and (active.generation != generation or not 0 <= now - active.observed_at <= lims["active"]):
            active = None
        if not (inv or active):
            return None
        inventory = [dict(name=name, ip=ip, mac=mac) for name, ip, mac in inv.rows] if inv else []
        anchors = [dict(name=name, ip=ip, roles=("A",) if aac else ())
                   for name, ip, aac in active.rows] if active else []
        return ControllerSnapshot(self.controller, max(f.observed_at for f in (inv, active) if f),
                                  inventory, anchors, [], inventory_at=inv.observed_at if inv else None,
                                  anchor_at=active.observed_at if active else None,
                                  radio_interval=lims["radio_interval"],
                                  assoc_interval=lims["assoc_interval"],
                                  bss_interval=lims["bss_interval"])

    def snapshot(self,max_skew=45):
        """Each command has its own freshness contract; anchor identity is rechecked.
        The Radio measurement timestamp is not changed to the inventory timestamp.
        A slow inventory poll must not suppress every subsequent Radio sample.
        """
        with self.lock:
            keys=("show ap database long","show ap active details","show ap radio-summary")
            readings=[self.latest.get(k) for k in keys]
            if self.session is None or any(r is None or r.generation!=self.generation for r in readings):return None
            if any(self.outcomes[k].status!="success" for k in keys[:2]):return None
            radio_status=self.outcomes[keys[2]].status
            if radio_status!="success":return None
            times=[r.observed_at for r in readings]
            now=int(self.wall())
            radio_t=times[2]
            if self._desktop_history_only == (self.generation, radio_t):
                return None
            # Inventory and physical anchor metadata have slower approved poll periods.
            # Never use future data or a failed refresh as authoritative current data.
            ages=[now-t for t in times]
            lims=self._freshness_limits(now)
            # Safe mode and off-hours policy intentionally poll radio/association more slowly.
            radio_limit=max(lims["radio"], max_skew+45) if self.schedule.mode!="safe" else lims["radio"]
            limits=(lims["inventory"],lims["active"],radio_limit)
            if any(age<0 or age>limit for age,limit in zip(ages,limits)):return None
            if abs(times[0]-radio_t)>lims["inventory"] or abs(times[1]-radio_t)>lims["active"]:return None
            a=self.latest.get("show ap association")
            assoc=a.data if a and a.generation==self.generation and self.outcomes[a.command].status=="success" and 0<=now-a.observed_at<=lims["assoc"] and abs(a.observed_at-radio_t)<=max_skew else None
            approval=self.field_approval;tag=None;until=None
            v=self.latest.get("show version")
            if (approval and v and v.generation==self.generation and self.outcomes[v.command].status=="success"
                and approval.permits(v.data,fingerprint(self.session),radio_t,now,v.observed_at,max_version_age=lims["version"])):
                tag=approval.tag;until=min(approval.valid_until,v.observed_at+lims["version"])
            return ControllerSnapshot(self.controller,radio_t,readings[0].data,readings[1].data,readings[2].data,assoc,
                inventory_at=times[0],anchor_at=times[1],association_at=a.observed_at if assoc is not None else None,
                field_tag=tag,field_until=until,field_connection=self.instance_id+":"+str(self.generation),
                field_profile=self.schedule.mode,radio_interval=lims["radio_interval"],
                assoc_interval=lims["assoc_interval"],bss_interval=lims["bss_interval"])

class ClusterWorkers:
    def __init__(self,workers):
        self.workers=tuple(workers)
        if len({w.controller for w in self.workers})!=len(self.workers):
            raise ValueError("unique controller identifiers required")
    def coherent(self,site="default"):
        snapshots=[s for w in self.workers if (s:=w.snapshot()) is not None]
        newest=max((s.observed_at for s in snapshots), default=0)
        snapshots=[s for s in snapshots if newest-s.observed_at<=45]
        coherent={s.controller for s in snapshots}
        identities=(s for w in self.workers if w.controller not in coherent
                    and (s:=w.identity_only_snapshot(int(w.wall()))) is not None)
        radios,unresolved=merge_radios(snapshots,site,max_skew=None,identity_only=identities)
        clients,conflicts=merge_associations(snapshots,max_skew=None)
        return {"radios":radios,"unresolved":unresolved,"clients":clients,
                "client_conflicts":conflicts,"coverage":len(snapshots),"expected":len(self.workers)}
