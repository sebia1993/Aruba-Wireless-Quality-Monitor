"""Private Desktop T06 proof contract and bounded current-round projection.

Only a trusted, current collector/commit adapter may supply these inputs. The
retained CLI viewer's latest metadata and a matching wall clock are not that
adapter. No input or station row is stored, returned, or logged here.
"""
from collections import Counter, defaultdict
from dataclasses import dataclass
import json
import re

from .aos8 import MAC, merge_association_tables
from .ap_client_count_evidence import Receipt
from .ap_client_surge import SurgeSource, comparable_count_sources
from .ap_stability import _verified_inventory_membership, comparable_active_scopes
from .local_capture import CaptureMetadata, CaptureStore, RecentCaptureRun
from .service_ap_scope import is_service_radio

ACTIVE = "show ap active details"
ASSOCIATION = "show ap association"
RADIO = "show ap radio-summary"
INVENTORY = "show ap database long"
_REQUIRED = frozenset((ACTIVE, ASSOCIATION, RADIO))
_HEX = re.compile(r"[a-f0-9]{32}")
_FRESH = 150
INCOMPATIBLE_MEASUREMENT = frozenset((
    "association_stale", "association_different_round", "association_different_owner",
    "association_unverified", "association_time_mismatch",
))


@dataclass(frozen=True)
class DesktopScope:
    # Controller slot, authenticated host, session identity, login generation.
    owner: tuple[str, str, str, int]
    identity_epoch: int
    request_token: str
    run_id: str
    ap_id: str  # Site-qualified physical identity from trusted inventory.


@dataclass(frozen=True)
class DesktopAttempt:
    scope: DesktopScope
    meta: CaptureMetadata
    source: SurgeSource  # Accepted parser output bound to this run by its producer.


def _complete_radio(source):
    if not isinstance(source.rows, (list, tuple)) or len(source.rows) > 50_000:
        return False
    diag = source.diagnostics
    if not isinstance(diag, dict) or diag.get("parser_contract") != "aos8_radio_summary_v2":
        return False
    tree = diag.get("structure")
    stage = tree.get("stage2") if isinstance(tree, dict) else None
    return (isinstance(stage, dict) and stage.get("batch_complete") is True
            and all(type(obj.get(key)) is int and obj[key] == expected for obj, key, expected in (
                (diag, "primary_footer_count", 1), (diag, "declared_row_count", len(source.rows)),
                (stage, "parsed_record_count", len(source.rows)), (stage, "dropped_row_count", 0),
            )))


def _token(value):
    return isinstance(value, str) and _HEX.fullmatch(value) is not None


@dataclass(frozen=True)
class DesktopInventoryIdentity:
    owner: tuple[str,str,str,int]
    identity_epoch: int
    round_id: str
    source: SurgeSource

    def current_receipt(self, scope, now):
        if (not isinstance(scope,DesktopScope) or self.owner!=scope.owner
                or self.identity_epoch!=scope.identity_epoch or type(now) is not int
                or not 0 <= now-self.source.at <= 660):
            return None
        return Receipt(self.owner,self.round_id,self.source)


def desktop_inventory_identity(owner,current_owner,store,run,installed,rows,at,diag,*,now):
    """Keep a bounded identity-only copy of a proved Inventory capture for this login."""
    if (not isinstance(owner,tuple) or len(owner)!=4 or owner!=current_owner
            or not isinstance(store,CaptureStore) or not isinstance(run,RecentCaptureRun)
            or run.owner!=owner[0] or type(at) is not int or type(now) is not int
            or not 0 <= now-at <= 660 or not isinstance(diag,dict)
            or diag.get("source_kind")!="ssh" or diag.get("prompt_status")!="matched"
            or diag.get("command_key")!=INVENTORY or diag.get("echo_status")=="mismatch"
            or _verified_inventory_membership(rows,diag) is None
            or not store.matches_routine_receipt(run,installed,(INVENTORY,))):
        return None
    meta=installed[INVENTORY]
    if type(meta.captured_at) is not int or not at<=meta.captured_at<=now:
        return None
    identities=tuple({key:r.get(key) for key in ("mac","name","ip","switch_ip","model","status")} for r in rows)
    tree=diag["structure"]["stage2"]
    proof={key:diag[key] for key in ("parser_contract","primary_footer_count","declared_row_count")}
    proof["structure"]={"stage2":{key:tree[key] for key in ("batch_complete","parsed_record_count","dropped_row_count")}}
    return DesktopInventoryIdentity(owner,run.identity_epoch,run.run_id,SurgeSource(at,identities,proof))


def desktop_round_attempts(scope, current_scope, store, run, installed, readings, stamps, attempted):
    """Bind current collector parser rows to its exact, still-current captures.

    Only a collector may pass its local attempt data and session-bound scope.
    All references live in the caller's current round. Nothing is cached here.
    """
    if (not isinstance(scope, DesktopScope) or current_scope != scope
            or not isinstance(store,CaptureStore) or not isinstance(run,RecentCaptureRun)
            or not isinstance(scope.owner,tuple) or len(scope.owner)!=4
            or (run.owner,run.identity_epoch,run.request_token,run.run_id) !=
               (scope.owner[0],scope.identity_epoch,scope.request_token,scope.run_id)
            or type(readings) is not dict or type(stamps) is not dict
            or not isinstance(attempted,(tuple,list)) or len(attempted)>64
            or not store.matches_routine_parser_stamps(run,installed,(RADIO,ACTIVE,ASSOCIATION),stamps)):
        return None
    found={}
    for result in attempted:
        if not isinstance(result,dict):
            return None
        command=result.get("command")
        if not isinstance(command,str) or command not in _REQUIRED:
            continue
        diag=result.get("diagnostics")
        at=stamps.get(command)
        capture=installed[command]
        rows=readings.get(command)
        if (command in found or result.get("status")!="parsed" or not isinstance(diag,dict)
                or diag.get("source_kind")!="ssh" or diag.get("command_key")!=command
                or diag.get("prompt_status")!="matched" or diag.get("echo_status")=="mismatch"
                or type(at) is not int or diag.get("last_success_at")!=at
                or type(capture.captured_at) is not int
                or not 0 <= at <= capture.captured_at
                or not isinstance(rows,(list,tuple)) or len(rows)>50000):
            return None
        found[command]=DesktopAttempt(scope,capture,SurgeSource(at,rows,diag))
    return tuple(found.values()) if found.keys()==_REQUIRED else None


def routine_parser_times_mismatch(attempts):
    """Compare only authenticated same-run parser completion clock records."""
    stamps={attempt.meta.command:attempt.source.at for attempt in attempts}
    return (stamps.keys()==_REQUIRED
            and abs(stamps[ACTIVE]-stamps[ASSOCIATION])>_FRESH)


def verify_desktop_cohort(scope, current_scope, inventory, attempts, *, accepted, committed, pending_writes, now):
    """Return sanitized proof, or None to preserve the existing Radio fallback.

    The projection adapter must read the entire current AP Radio set and queue
    state atomically, bind it to the current owner/epoch/request, and pass the
    exact durable payloads (not reconstructed rows or a current-list subset).
    Accepted is the same cohort's canonical writer payloads before the commit.
    Inventory may be older only if independently accepted under this owner.
    """
    if (not isinstance(scope, DesktopScope) or current_scope != scope
            or not isinstance(scope.owner, tuple) or len(scope.owner) != 4
            or any(not isinstance(v, str) or not v for v in scope.owner[:3])
            or type(scope.owner[3]) is not int or scope.owner[3] < 0
            or type(scope.identity_epoch) is not int or scope.identity_epoch < 0
            or not _token(scope.request_token) or not _token(scope.run_id)
            or not isinstance(scope.ap_id, str) or not isinstance(inventory, Receipt)
            or inventory.owner != scope.owner or not isinstance(inventory.source, SurgeSource)
            or type(now) is not int or type(pending_writes) is not int or pending_writes != 0
            or not isinstance(attempts, tuple) or len(attempts) != len(_REQUIRED)
            or not isinstance(accepted, tuple) or not 0 < len(accepted) <= 32
            or not isinstance(committed, tuple) or len(committed) != len(accepted)
            or any(not isinstance(p, str) or len(p) > 8192 for p in accepted + committed)
            or Counter(accepted) != Counter(committed)):
        return None
    site, _, mac = scope.ap_id.partition(":")
    if not site or not MAC.fullmatch(mac) or mac != mac.lower():
        return None
    proof = verify_corroborated_batch(scope, inventory, attempts, {scope.ap_id: committed},
                                      site=site, now=now).get(scope.ap_id)
    if proof is None or proof[0] in INCOMPATIBLE_MEASUREMENT:
        return None
    state, expected, clients, at = proof
    return {"state":state, "expected_radios":expected, "total_clients":clients, "observed_at":at}


def _measurement_sources(scope, attempts, now):
    if not isinstance(attempts, tuple) or len(attempts) != len(_REQUIRED):
        return None
    sources = {}
    captures = set()
    snapshot_ids = set()
    reasons = set()
    for attempt in attempts:
        if not isinstance(attempt, DesktopAttempt) or not isinstance(attempt.scope, DesktopScope):
            return None
        binding = attempt.scope
        meta, source = attempt.meta, attempt.source
        if (not isinstance(meta, CaptureMetadata) or not isinstance(meta.command, str)
                or meta.command not in _REQUIRED or meta.command in sources
                or not _token(meta.run_id) or meta.run_id != binding.run_id
                or not _token(meta.snapshot_id) or meta.snapshot_id in snapshot_ids
                or meta.mode != "routine" or meta.availability != "available" or meta.relation != "same_attempt"
                or meta.transport_status != "complete" or meta.parse_status != "parsed" or meta.truncated is not False
                or type(meta.captured_at) is not int or not 0 <= meta.captured_at <= now
                or not isinstance(source, SurgeSource) or type(source.at) is not int
                or not 0 <= source.at <= meta.captured_at):
            return None
        stale = now-source.at > _FRESH or now-meta.captured_at > _FRESH
        if meta.command == RADIO:
            if binding != scope or stale:
                return None
        else:
            # A different physical AP or unauthenticated/unidentified target
            # is not affirmative evidence of a competing measurement.
            if (binding.ap_id != scope.ap_id or not isinstance(binding.owner, tuple)
                    or len(binding.owner) != 4 or binding.owner[1] != scope.owner[1]
                    or any(not isinstance(value,str) or not value for value in binding.owner[:3])
                    or type(binding.owner[3]) is not int or binding.owner[3] < 0
                    or type(binding.identity_epoch) is not int or binding.identity_epoch < 0
                    or not _token(binding.request_token)):
                return None
            if binding.owner != scope.owner or binding.identity_epoch != scope.identity_epoch:
                reasons.add("association_different_owner")
            elif binding.run_id != scope.run_id or binding.request_token != scope.request_token:
                reasons.add("association_different_round")
            elif stale:
                reasons.add("association_stale")
        sources[meta.command] = source
        captures.add(meta.captured_at)
        snapshot_ids.add(meta.snapshot_id)
    if len(captures) != 1 and not reasons:
        reasons.add("association_different_round")
    if not _complete_radio(sources[RADIO]):
        return None
    return sources, next((reason for reason in (
        "association_different_owner", "association_different_round", "association_stale",
    ) if reason in reasons), None)


def verify_corroborated_batch(scope, inventory, attempts, committed, *, site, now):
    """Project ephemeral AP counts using this pulse's pre-corroborated payloads.

    This is a private LocalDiagnostics adapter, not a source of stage proof.
    The caller must supply only the SQLite payloads checked against the current
    writer stage, and recheck source and owner scope after this function returns.
    """
    if (not isinstance(scope, DesktopScope) or not isinstance(inventory, Receipt)
            or inventory.owner != scope.owner or type(now) is not int
            or not isinstance(committed, dict) or not 0 < len(committed) <= 6000):
        return {}
    measurements = _measurement_sources(scope, attempts, now)
    if measurements is None:
        return {}
    sources, reason = measurements
    radio, active, association = (sources[c] for c in (RADIO, ACTIVE, ASSOCIATION))
    # Recheck only structural eligibility for an already identified timing or
    # scope discrepancy. Negative evidence is never a comparable count.
    checked_active, checked_association = ((active._replace(at=now), association._replace(at=now))
                                            if reason else (active, association))
    if not comparable_count_sources(inventory.source, checked_active, checked_association, scope.owner[1], now):
        return {}
    scopes = comparable_active_scopes(inventory.source.rows, active.rows, scope.owner[1])
    if not scopes:
        return {}
    by_name = {row["name"]: row for row in active.rows}
    measured, conflicts = merge_association_tables((association.rows,))
    associated = Counter(claim["ap_name"] for claim in measured.values())
    conflicted = {claim["ap_name"] for claims in conflicts.values() for claim in claims}
    by_ap_address = defaultdict(list)
    for row in radio.rows:
        if is_service_radio(row):
            by_ap_address[row.get("name"), row.get("ip")].append(row)

    fields = ("band", "channel", "clients", "utilization", "interference", "noise")
    confirmed = {}
    for ap_id, payloads in committed.items():
        ap_site, _, mac = ap_id.partition(":")
        if ap_site != site or mac not in scopes:
            continue
        (name, address, roster), active_count = scopes[mac]
        if not 0 < len(payloads) <= len(roster) <= 32:
            continue
        source_rows = by_ap_address.get((name,address), ())
        if len(source_rows) != len(payloads):
            continue
        partial_roster = len(payloads) < len(roster)
        direct_counts = all(r.get("clients_reported") is True for r in source_rows)
        if partial_roster and not direct_counts:
            continue
        try:
            rows = [json.loads(raw) for raw in payloads]
            if direct_counts:
                if Counter(tuple(r[k] for k in fields) for r in rows) != Counter(tuple(r[k] for k in fields) for r in source_rows):
                    continue
            else:
                # Missing really means no reported numeric value. Rebind every
                # committed Radio to a unique same-round RF row, verify any
                # direct counts, then check all slots against the Active frame.
                shape = tuple(k for k in fields if k != "clients")
                by_shape = {tuple(r[k] for k in shape): r for r in source_rows}
                stored_shapes = [tuple(r[k] for k in shape) for r in rows]
                if (len(by_shape) != len(rows) or len(set(stored_shapes)) != len(rows)
                        or set(stored_shapes) != set(by_shape)):
                    continue
                if any(
                    (source.get("clients") != r["clients"] if source.get("clients_reported") is True
                     else source.get("clients_reported") is not False or source.get("clients") is not None)
                    for r, source in ((row,by_shape[key]) for row,key in zip(rows,stored_shapes,strict=True))
                ):
                    continue
            slots = {}
            for row in rows:
                rid = row["radio_id"]
                slot = rid.removeprefix(ap_id+":")
                if (row["ap_id"] != ap_id or row["ap_name"] != name or row["controller"] != scope.owner[0]
                        or row["observed_at"] != radio.at or row["source"] != "aos8-cli-unvalidated"
                        or rid != ap_id+":"+slot or not re.fullmatch(r"0|[1-9][0-9]{0,4}", slot)
                        or int(slot) in slots):
                    break
                slots[int(slot)] = (row["band"],row["clients"])
            expected_slots = {r["radio_id"]: (r["band"],r["clients"]) for r in by_name[name]["radios"]}
            if len(slots) != len(rows) or not slots.items() <= expected_slots.items():
                continue
        except (AttributeError, KeyError, TypeError, ValueError):
            continue
        # Coverage is only a denominator for the verified direct subset.
        # It must never promote a partial sum to an AP-wide total.
        if reason:
            if name in associated or name in conflicted:
                confirmed[ap_id] = (reason, None, None, radio.at)
        elif partial_roster:
            confirmed[ap_id] = ("coverage", len(roster), None, radio.at)
        elif name in conflicted:
            confirmed[ap_id] = ("association_conflict", len(roster), None, radio.at)
        elif associated[name] != active_count:
            confirmed[ap_id] = ("mismatch", len(roster), None, radio.at)
        else:
            confirmed[ap_id] = ("confirmed", len(roster), active_count, radio.at)
    return confirmed
