"""Explicit local, read-only collection trial. Not an always-on service.

The operator alone supplies authorized device addresses, trusted known_hosts,
and credentials in a local console. This mode never starts a web listener.
No credentials or raw CLI responses are stored or printed.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from getpass import getpass,GetPassWarning
import ipaddress
import json
from pathlib import Path
import shutil
import sys
import time
import warnings

from .cli_observation import LocalTable, new_run_id
from .collector import AP, PinnedSSH
from .controller_resources import MEMORY, local_memory
from .cli_response import (
    PARSE_REASON_LABELS,
    ParseContext,
    ParseDiagnostics,
    receive_reply,
)
from .ssh_shell import ShellSession,is_ssh_disconnect
from .aos8 import ControllerSnapshot,ParseError,radio_summary,inventory,active_details,associations,cpu_load,merge_radios,merge_association_tables
from .client import bss_table, client_table
from .rf_neighbors import arm_neighbors
from .worker import DENIED,UNSUPPORTED
from .internal_diagnostics import record_suppressed_exception
from .storage import Store,collection_disk_level

# A short, fixed allowlist. One attempt per command and no debug commands.
COMMANDS=(
    ("show cpuload",cpu_load,10),
    ("show ap radio-summary",radio_summary,30),
    ("show ap active details",active_details,60),
    ("show ap database long",inventory,60),
    ("show ap association",associations,60),
    ("show ap bss-table",bss_table,60),
)
LOCAL_MEMORY_POLL = (MEMORY, local_memory, 5)
LOCAL_DETAIL = {"show ap debug client-table": client_table, "show ap arm neighbors": arm_neighbors}


def _detail_ready(readings, outcomes, name):
    commands = ("show ap database long", "show ap active details")
    complete = {r["command"] for r in outcomes if r["status"] == "parsed"}
    if not set(commands).issubset(complete):
        return False
    groups = [[row for row in readings[cmd] if row["name"] == name] for cmd in commands]
    return all(len(group) == 1 for group in groups) and bool(groups[0][0]["ip"]) and (
        groups[0][0]["ip"] == groups[1][0]["ip"])


# Use a separate limit from the continuous scheduler. No retry/backfill.
AUTH_FAILURES={"AuthenticationException","BadAuthenticationType","PasswordRequiredException"}

@dataclass
class Result:
    controller:str
    commands:list
    snapshot:ControllerSnapshot | None
    bsses:list | None=None
    associations:list | None=None
    association_at:int | None=None
    bss_at:int | None=None
    identity_tables:dict=field(default_factory=dict)

def collect_readings(session,clock=time.monotonic,wall=time.time,budget=90,*,
                     commands=COMMANDS,continue_on_denied=False,stopped=None,on_command_start=None,
                     capture=None,detail=None,wan_slow_link=False,on_command_result=None):
    """One CPU-gated, bounded round. Each successful command is independent evidence."""
    if not commands or commands[0] != COMMANDS[0] or any(cmd not in (*COMMANDS,LOCAL_MEMORY_POLL) for cmd in commands):
        raise ValueError("CPU must precede supported read-only commands")
    timeout_scale=1.5 if wan_slow_link is True else 1
    start=clock()
    results={};at={};out=[]
    run_id = capture.run_id if capture is not None else new_run_id()
    passive_capture = bool(getattr(capture, "passive", False))
    if detail is not None:
        if (capture is None or passive_capture or not isinstance(detail, tuple) or len(detail) != 2 or
                detail[0] not in LOCAL_DETAIL or not isinstance(detail[1], str) or not AP.fullmatch(detail[1])):
            raise ValueError("invalid local diagnostic selection")
        commands = (*commands, (detail[0], LOCAL_DETAIL[detail[0]], 10))
    for name,parse,maximum in commands:
        target = detail[1] if detail is not None and name == detail[0] else None
        if target is not None and not _detail_ready(results, out, target):
            out.append({"command": name, "status": "target_unverified"})
            continue
        if stopped is not None and stopped.is_set():
            break
        remaining=budget-(clock()-start)
        if remaining<1:
            out.append({"command":name,"status":"budget_deferred"})
            if on_command_result is not None:
                on_command_result(name, "budget_deferred")
            continue
        if on_command_start is not None:
            on_command_start(name)
        attempt_at=int(wall())
        local_table = None
        if capture is not None:
            if passive_capture:
                try:
                    local_table = LocalTable(capture)
                except Exception as exc:
                    record_suppressed_exception("diagnostic.passive_local_table_init", exc)
                    local_table = None
            else:
                local_table = LocalTable(capture)

        def record(entry, normalized=None, *, bss_client_totals=None):
            entry["run_id"] = run_id
            safe = entry.get("diagnostics") or {}
            structure = safe.get("structure")
            if structure is not None:
                structure["trace"]["run_id"] = run_id
            out.append(entry)
            if on_command_result is not None:
                on_command_result(name, entry["status"])
            if capture is not None:
                if passive_capture:
                    try:
                        table_view = local_table.view() if local_table is not None else None
                        preview = local_table.preview_rows if local_table is not None else None
                        capture.finish(name, normalized, table_view, safe, status=entry["status"],
                                       preview_rows=preview, bss_client_totals=bss_client_totals)
                    except Exception as exc:
                        record_suppressed_exception("diagnostic.passive_capture_finish", exc)
                    finally:
                        if local_table is not None:
                            try:
                                capture.remove_discard_callback(local_table.discard)
                            except Exception as exc:
                                record_suppressed_exception("diagnostic.passive_remove_callback", exc)
                            try:
                                local_table.discard()
                            except Exception as exc:
                                record_suppressed_exception("diagnostic.passive_table_discard", exc)
                else:
                    try:
                        capture.finish(name, normalized, local_table.view(), safe, status=entry["status"],
                                       preview_rows=local_table.preview_rows, bss_client_totals=bss_client_totals)
                    finally:
                        capture.remove_discard_callback(local_table.discard)
                        local_table.discard()

        try:
            # Preparation time also counts toward the round's absolute budget.
            remaining=budget-(clock()-start)
            if remaining<1:
                record({"command":name,"status":"budget_deferred"})
                continue
            reply=receive_reply(session,name,target=target,timeout=min(maximum*timeout_scale,remaining),
                                idle_timeout=min(15*timeout_scale,remaining),capture=capture)
        except Exception as exc:
            # session.run performs I/O only on the already-open channel. Size,
            # decoder, pager and local validation errors should not prompt a new login.
            retryable = (is_ssh_disconnect(exc)
                         and (stopped is None or not stopped.is_set()))
            reason_code = getattr(exc, "reason_code", None)
            if reason_code not in PARSE_REASON_LABELS:
                reason_code = None
            raw_diag = getattr(exc, "diagnostics", None)
            if isinstance(raw_diag, ParseDiagnostics):
                raw_diag.attempt_at = attempt_at
                diag_dict = raw_diag.to_dict()
            else:
                diag_dict = ParseDiagnostics(
                    command_key=name,
                    reason_code=reason_code,
                    prompt_status="lost" if is_ssh_disconnect(exc) else "absent",
                    attempt_at=attempt_at,
                    source_kind="ssh" if isinstance(session, ShellSession) else "legacy",
                ).to_dict()
            entry={"command":name,"status":"transport_error","error":type(exc).__name__,
                   "retryable_disconnect":retryable,"diagnostics":diag_dict}
            if reason_code is not None:
                entry["reason_code"]=reason_code
            record(entry)
            break
        raw=reply.text
        ctx=ParseContext.from_reply(reply,attempt_at=attempt_at)
        ctx.local_table=local_table
        try:
            if DENIED.search(raw):
                record({"command":name,"status":"permission_denied","diagnostics":ctx.diagnostics.to_dict()})
                if name=="show cpuload" or not continue_on_denied:break
                continue
            if UNSUPPORTED.search(raw):
                record({"command":name,"status":"unsupported","diagnostics":ctx.diagnostics.to_dict()})
                if name=="show cpuload":break
                continue
            value=parse(raw,context=ctx)
            done_at=int(wall())
            results[name]=value;at[name]=done_at
            status="partial" if ctx.diagnostics.dropped_row_count or ctx.diagnostics.batch_complete is False else "parsed"
            if status=="parsed":
                ctx.diagnostics.last_success_at=done_at
            if local_table is not None and name == "show cpuload":
                if passive_capture:
                    try:
                        local_table.start_block(("CPU (%)",))
                        local_table.row((str(value),))
                    except Exception as exc:
                        record_suppressed_exception("diagnostic.passive_cpu_table", exc)
                else:
                    local_table.start_block(("CPU (%)",))
                    local_table.row((str(value),))
            record({"command":name,"status":status,
                        "rows":len(value) if isinstance(value,list) else None,
                        "diagnostics":ctx.diagnostics.to_dict()},
                   raw if ctx.local_bss_totals is not None else None, bss_client_totals=ctx.local_bss_totals)
        except (ValueError,TypeError) as exc:
            code=exc.code if isinstance(exc,ParseError) and exc.code in PARSE_REASON_LABELS else "FIELD_INVALID"
            diag=exc.diagnostics if isinstance(exc,ParseError) and isinstance(exc.diagnostics,ParseDiagnostics) else ctx.diagnostics
            diag.reason_code=code
            diag.attempt_at=attempt_at
            result={"command":name,"status":"parse_error","reason_code":code,"diagnostics":diag.to_dict()}
            if isinstance(exc, ParseError):
                for key,count in (("received_rows",exc.rows),("header_columns",exc.columns)):
                    if type(count) is int and count>=0:
                        result[key]=count
            record(result)
            if name=="show cpuload":break
            continue
        if name=="show cpuload" and (value is None or value>=70):
            out.append({"command":"remaining","status":"cpu_protection"})
            if on_command_result is not None:
                on_command_result("remaining", "cpu_protection")
            break
    return results,at,out

def collect_controller(controller,session,clock=time.monotonic,wall=time.time,budget=90):
    results,at,out=collect_readings(session,clock,wall,budget,continue_on_denied=True)
    return _controller_result(controller, results, at, out)


def _controller_result(controller, results, at, out):
    complete = {entry["command"]: results[entry["command"]] for entry in out if entry["status"] == "parsed"}
    assoc = complete.get("show ap association")
    bsses = complete.get("show ap bss-table")
    result = Result(controller, out, None, bsses=bsses, associations=assoc,
                    association_at=at.get("show ap association"), bss_at=at.get("show ap bss-table"))
    required = ("show ap database long", "show ap active details", "show ap radio-summary")
    result.identity_tables = {cmd: (at[cmd], complete[cmd]) for cmd in required[:2] if cmd in complete}
    if all(k in complete for k in required) and max(at[k] for k in required) - min(at[k] for k in required) <= 45:
        inv, active, radio = required
        result.snapshot = ControllerSnapshot(controller, at[radio], complete[inv], complete[active],
            complete[radio], assoc, inventory_at=at[inv], anchor_at=at[active], association_at=result.association_at)
    return result


def _aligned(timed_values):
    """Each independent observation scope uses its own newest complete table."""
    pairs = [(ts, value) for ts, value in timed_values if ts is not None and value is not None]
    newest = max((ts for ts, _ in pairs), default=0)
    return [value for ts, value in pairs if newest - ts <= 45]


def _coverage(observed, expected, *, unresolved=False, **counts):
    if not observed:
        return {"status": "unavailable", "observed_controllers": 0, **dict.fromkeys(counts)}
    status = "partial" if observed < expected or unresolved else "complete"
    return {"status": status, "observed_controllers": observed, **counts}


def _identity_peers(results, snapshots):
    if not snapshots:
        return
    complete = {s.controller for s in snapshots}
    newest = max(s.observed_at for s in snapshots)
    for result in results:
        if result.controller in complete:
            continue
        tables = {cmd: rows for cmd, (ts, rows) in result.identity_tables.items() if abs(newest - ts) <= 45}
        if tables:
            yield ControllerSnapshot(result.controller, newest, tables.get("show ap database long", []),
                                     tables.get("show ap active details", []), [])

def run_trial(targets,session_factory,store,clock=time.monotonic,wall=time.time):
    """Sequential initial logins, parallel independent bounded command rounds.

    A rejected shared login stops new attempts to avoid account lockouts.
    Missing/failed controllers are reported; their APs are never marked Down.
    """
    if not targets or len({name for name,_ in targets})!=len(targets) or len({host for _,host in targets})!=len(targets):
        raise ValueError("distinct controllers required")
    sessions=[];connection={};blocked=False
    try:
        for name,host in targets:
            if blocked:
                connection[name]="authentication_attempts_stopped"
                continue
            session=None
            try:
                session=session_factory(host)
                session.open()
                sessions.append((name,session))
                connection[name]="connected"
            except Exception as exc:
                connection[name]=type(exc).__name__
                if session is not None:
                    try:session.close()
                    except Exception as exc:record_suppressed_exception("diagnostic.trial_failed_session_close", exc)
                if type(exc).__name__ in AUTH_FAILURES:
                    blocked=True
        # An authentication rejection is a stop condition for this trial.
        results = []
        if sessions and not blocked:
            with ThreadPoolExecutor(max_workers=min(4,len(sessions))) as pool:
                jobs=[pool.submit(collect_controller,n,s,clock,wall) for n,s in sessions]
                results=[f.result() for f in jobs]
        snapshots = _aligned((r.snapshot.observed_at, r.snapshot) for r in results if r.snapshot is not None)
        assoc_tables = _aligned((r.association_at, r.associations) for r in results)
        bss_tables = _aligned((r.bss_at, r.bsses) for r in results)
        radios,unresolved=merge_radios(snapshots,site="local-trial",max_skew=None,
                                       identity_only=_identity_peers(results, snapshots))
        clients,conflicts=merge_association_tables(assoc_tables)
        expected = len(targets)
        scopes = {
            "radio": _coverage(len(snapshots), expected, unresolved=bool(unresolved), accepted_radios=len(radios)),
            "association": _coverage(len(assoc_tables), expected, unresolved=bool(conflicts),
                                     observed_clients=len(clients), observed_conflicts=len(conflicts)),
            "bss": _coverage(len(bss_tables), expected, observed_rows=sum(map(len, bss_tables))),
        }
        written=0
        for i in range(0,len(radios),1000):
            written+=store.save_batch(radios[i:i+1000])
        # Successful idempotent samples also exist in the raw partition, even
        # when save_batch reports no advance to the latest state.
        persisted = {}
        for radio in radios:
            persisted[radio.controller] = persisted.get(radio.controller, 0) + 1
        for result in results:
            for item in result.commands:
                if item["command"] == "show ap radio-summary":
                    trace = (item.get("diagnostics") or {}).get("structure", {}).get("trace")
                    if trace is not None:
                        trace.update(storage_kind="sqlite", stored_rows=persisted.get(result.controller, 0))
        status = "observations_available" if radios else "no_coherent_radio_data"
        return {"mode":"diagnostic","field_validated":False,
            "status":"authentication_rejected" if blocked else status,
            "connections":connection,"coherent_controllers":len(snapshots),
            "expected_controllers":expected,"scopes":scopes,"merged_radios":len(radios),
            "merged_clients":len(clients) if scopes["association"]["status"]=="complete" else None,
            "unresolved_radios":len(unresolved),"client_conflicts":len(conflicts) if len(assoc_tables)==expected else None,"written":written,
            "controllers":[{"controller":r.controller,"commands":r.commands,
                            "association_rows":None if r.associations is None else len(r.associations),
                            "coherent":r.snapshot is not None,"bss_rows":None if r.bsses is None else len(r.bsses)} for r in results],
            "quality_assessment":"not_field_validated","continuous_collection":False}
    finally:
        for _,session in sessions:
            try:session.close()
            except Exception as exc:record_suppressed_exception("diagnostic.trial_finally_session_close", exc)

def main():
    p=argparse.ArgumentParser(description="AWQM local read-only diagnostic trial; no web access")
    p.add_argument("--host",action="append",required=True,help="approved controller management IP, repeat for each registered controller")
    p.add_argument("--known-hosts",type=Path,required=True,help="existing trusted OpenSSH known_hosts; unknown keys rejected")
    p.add_argument("--data-dir",type=Path,required=True,help="approved protected local directory for diagnostic DB")
    p.add_argument("--authorized",action="store_true",help=argparse.SUPPRESS)
    a=p.parse_args()
    try:hosts=[str(ipaddress.ip_address(x)) for x in a.host]
    except ValueError:p.error("management IP literals only")
    if not hosts or len(set(hosts))!=len(hosts):p.error("unique hosts required")
    if not a.known_hosts.is_file():p.error("trusted known_hosts file required")
    if not sys.stdin.isatty():p.error("interactive console required")
    # No remote shares; the operator must protect the selected local directory.
    if str(a.data_dir.resolve()).startswith(("\\\\","//")):p.error("local directory required")
    try:
        a.data_dir.mkdir(parents=True,exist_ok=True)
        usage=shutil.disk_usage(a.data_dir)
        if collection_disk_level(usage.free,usage.total) in ("critical","unknown"):p.error("insufficient local disk capacity")
        store=Store(a.data_dir,mode="diagnostic",pooled=True)
    except (OSError,ValueError,RuntimeError):
        p.error("protected diagnostic data directory unavailable")
    print("Local diagnostic only; no web listener or continuous collection.",flush=True)
    user=input("Approved controller username: ").strip()
    if not user:p.error("username required")
    with warnings.catch_warnings():
        warnings.simplefilter("error",GetPassWarning)
        try:password=getpass("Controller password (not stored): ")
        except GetPassWarning:p.error("secure password input unavailable")
    if not password:p.error("password required")
    def factory(host):
        ssh=PinnedSSH(host,str(a.known_hosts.resolve()))
        ssh.connect(user,password)
        return ShellSession(ssh)
    try:
        result=run_trial([(f"WLC-{i+1}",host) for i,host in enumerate(hosts)],factory,store)
        print(json.dumps(result,ensure_ascii=False,indent=2))
        if result["status"]=="authentication_rejected" or not result["merged_radios"]:
            raise SystemExit(2)
    finally:
        store.close()
        del password

if __name__=="__main__":main()
