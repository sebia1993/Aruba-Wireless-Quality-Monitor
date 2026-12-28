"""Aggregate stored Radio observations into a bounded display for operations and NOC."""
from collections import Counter
from heapq import nsmallest

from .cluster import MEMBERSHIP_DISPLAY_GRACE, MEMBERSHIP_MAX_AGE, PEER_ALIGNMENT, PEER_DISPLAY_ALIGNMENT, cpu_display_max_age
from .command_status import command_summary
from .cluster_load import build_overview_load
from .daily_cpu_peak import project_daily_cpu
from .diagnostic_view import _quality_visible
from .observation_scope import in_window, _history_windows
from .radio_attention import evaluate_current_candidate, evaluate_radio_observation_attention, summarize_radio_attention
from .radio_observation_status import (
    ACTIVE_COMMAND, DISPLAY_GRACE_SECONDS, INVENTORY_COMMAND, OBSERVATION_STATUSES, RADIO_COMMAND, classify_radio_row,
)
from .search_filters import ap_name_matcher, maintenance_id, maintenance_ids, matches


ATTENTION_LIMIT = 12
AP_PREVIEW_LIMIT = 12
CHANNEL_LIMIT = 80
CONTROLLER_LIMIT = 100
PRIORITY = {"PERSISTENT": 0, "DETECTED": 1, "WATCH": 2, "RECOVERING": 3}


def _fresh(at, now, age):
    return isinstance(at, (int, float)) and 0 <= now - at <= age


def _current_peer_evidence(cluster, nodes, now):
    """Cross-check only fresh, aligned, registered observations. This never changes connectivity."""
    visible = {n["id"]: n["membership"] for n in nodes}
    expired, fresh, aligned = set(), Counter(), Counter()
    for link in cluster.get("links", ()):
        observer, target = link["from"], link["to"]
        if observer == target or observer not in visible or target not in visible:
            continue
        own = visible[target]
        role, at = link.get("role"), link.get("observed_at")
        if not _fresh(at, now, MEMBERSHIP_MAX_AGE):
            expired.add(target)
            continue
        fresh[target] += 1
        if (not _fresh(own["observed_at"], now, MEMBERSHIP_MAX_AGE)
                or abs(own["observed_at"] - at) > PEER_ALIGNMENT):
            continue
        aligned[target] += 1
        if (link.get("state") == "CONNECTED" and own["self_state"] == "CONNECTED"
                and role in ("leader", "member") and own["role"] in ("leader", "member")
                and role != own["role"]):
            own["role_conflicts"].append({"observer": observer, "role": role, "observed_at": at})

    # The peer's observation can expire before the target's self report.
    for node in nodes:
        cid, own = node["id"], node["membership"]
        if cid not in expired:
            continue
        own.update(peer_observations=fresh[cid], aligned_peer_observations=aligned[cid])
        node["cross_check"]["aligned_peers"] = aligned[cid]
        if own["state"] == "connected_observed" and not aligned[cid]:
            own["state"] = "time_unaligned" if fresh[cid] else "self_only"
            node["cross_check"]["status"] = own["state"]
            if node["status"] == "connected_observed":
                node["status"] = own["state"]


def _confirmed_links(cluster, now, allowed):
    nodes = {n["controller"]: n for n in cluster.get("nodes", ()) if n["controller"] in allowed}
    peers = {(l["from"], l["to"]): l for l in cluster.get("links", ())
             if l["from"] in nodes and l["to"] in nodes and l.get("state") == "CONNECTED"}
    links = []
    for (a, b), forward in sorted(peers.items()):
        if a >= b or (b, a) not in peers:
            continue
        first, second = nodes[a], nodes[b]
        if any(node.get("state") != "connected_observed" for node in (first, second)):
            continue
        times = [first.get("observed_at"), second.get("observed_at"),
                 forward.get("observed_at"), peers[b, a].get("observed_at")]
        if all(_fresh(at, now, MEMBERSHIP_MAX_AGE) for at in times) and max(times)-min(times) <= PEER_ALIGNMENT:
            links.append({"from": a, "to": b, "state": "connected_observed", "observed_at": min(times)})
    return links


def _ssh_connection_state(timing, source_node, rc, *, paused=False):
    raw_conn = timing.get("connection")
    if isinstance(raw_conn, str) and raw_conn:
        if raw_conn in ("연결 성공", "SSH 인증 성공"):
            return {"status": "connected", "label": raw_conn}
        if raw_conn == "재접속 중":
            return {"status": "reconnecting", "label": "재연결 중"}
        if raw_conn == "연결 중":
            return {"status": "connecting", "label": raw_conn}
        if raw_conn in ("인증 실패", "SSH 인증 실패", "인증 보류", "키 불일치", "신뢰한 장비 키 확인 필요") or "키 불일치" in raw_conn:
            return {"status": "auth_blocked", "label": raw_conn}
        if raw_conn in ("연결 끊김", "SSH 인증 성공 · 연결 종료"):
            reconn = timing.get("status") in ("재접속 대기", "재접속 중")
            return {"status": "reconnecting" if reconn else "disconnected", "label": "재접속 대기" if reconn else raw_conn}
        if raw_conn == "미연결":
            return {"status": "waiting", "label": "미연결 (수집 대기)"}
        return {"status": "disconnected", "label": raw_conn}
    if timing.get("blocked"):
        return {"status": "auth_blocked", "label": "인증·호스트 키 확인 필요"}
    if timing.get("paused") or paused:
        return {"status": "paused", "label": "수집 일시 중지"}
    connected = bool(timing.get("connected") or source_node.get("connected") or rc.get("connected"))
    if connected:
        return {"status": "connected", "label": "SSH 연결됨"}
    retry = timing.get("retry_after_seconds")
    if isinstance(retry, (int, float)) and retry > 0:
        return {"status": "reconnecting", "label": "재접속 대기"}
    if timing.get("connection_error") or timing.get("recent_error"):
        return {"status": "disconnected", "label": "SSH 연결 끊김 (장비 장애 확정 아님)"}
    return {"status": "waiting", "label": "연결 대기"}


def _topology_links_summary(cluster, now, visible_slots, last_cluster_links, *, available, pub_reason, paused):
    confirmed = _confirmed_links(cluster, now, visible_slots) if (available and not paused and cluster) else []
    confirmed_pairs = {(min(l["from"], l["to"]), max(l["from"], l["to"])) for l in confirmed}
    withheld = []
    last_confirmed = []
    seen_non_confirmed = set()

    if available and isinstance(cluster, dict):
        for entry in cluster.get("link_history") or ():
            if not isinstance(entry, dict):
                continue
            a, b = entry.get("from"), entry.get("to")
            if a not in visible_slots or b not in visible_slots or a == b:
                continue
            pair = (min(a, b), max(a, b))
            if pair in confirmed_pairs or pair in seen_non_confirmed:
                continue
            seen_non_confirmed.add(pair)
            record = {
                "from": pair[0],
                "to": pair[1],
                "link": entry.get("link"),
                "status": entry.get("status") or "last_confirmed_unconfirmed",
                "current_confirmed": False,
                "observed_at": None,
                "last_confirmed_at": entry.get("last_confirmed_at"),
                "reason": entry.get("reason") or "membership_stale_or_unconfirmed",
            }
            # A link can expire between publication and display. A former success is
            # historical evidence only, never a new withheld candidate.
            if record["status"] == "connected_observed":
                record.update(status="last_confirmed_unconfirmed",
                              reason="paused" if paused else "membership_stale_or_unconfirmed")
                if record["last_confirmed_at"] is None:
                    record["last_confirmed_at"] = entry.get("observed_at")
                if record["last_confirmed_at"] is None:
                    continue
            if record["status"] == "last_confirmed_unconfirmed" and record["last_confirmed_at"] is not None:
                last_confirmed.append(record)
            else:
                withheld.append(record)

    fallback_reason = "paused" if paused else (pub_reason if not available else "membership_stale_or_unconfirmed")
    for pair in sorted(last_cluster_links):
        a, b = pair
        if a not in visible_slots or b not in visible_slots or pair in confirmed_pairs or pair in seen_non_confirmed:
            continue
        entry = last_cluster_links[pair]
        seen_non_confirmed.add(pair)
        last_confirmed.append({
            "from": a,
            "to": b,
            "link": entry.get("link"),
            "status": "last_confirmed_unconfirmed",
            "current_confirmed": False,
            "observed_at": None,
            "last_confirmed_at": entry.get("last_confirmed_at"),
            "reason": fallback_reason,
        })

    if available and not paused:
        # Reciprocal CONNECTED snapshots can support presentation continuity
        # for longer than they can support a strict current confirmation.
        connected = {(link["from"], link["to"]): link.get("observed_at")
                     for link in cluster.get("links", ()) if link.get("state") == "CONNECTED"
                     and link["from"] in visible_slots and link["to"] in visible_slots}
        for record in (*last_confirmed, *withheld):
            a, b = record["from"], record["to"]
            forward, reverse = connected.get((a, b)), connected.get((b, a))
            if (record["reason"] == "time_unaligned"
                    and _fresh(forward, now, MEMBERSHIP_MAX_AGE)
                    and _fresh(reverse, now, MEMBERSHIP_MAX_AGE)
                    and abs(forward - reverse) <= PEER_DISPLAY_ALIGNMENT):
                record["retain_display_membership"] = True
            if (record["reason"] in ("time_unaligned", "unidirectional_only", "membership_stale_or_unconfirmed")
                    and _fresh(record["last_confirmed_at"], now, MEMBERSHIP_DISPLAY_GRACE)):
                record["retain_display_membership"] = True
    return confirmed, last_confirmed, withheld


def operator_notification_snapshot(view, records, slots, states, *, now, available, publication_status, muted=()):
    """Complete, current AP reference snapshot; never infer recovery from absent rows."""
    population = set(slots)
    muted = population.intersection(muted)
    slots = tuple(sorted(population - muted))
    if not available or publication_status != "ok" or not 1 <= len(slots) <= 64:
        return None
    samples = {}
    for slot in slots:
        state = states.get(slot, {})
        at = state.get("last_radio_success_at")
        interval = state.get("sample_radio_interval")
        if (not state.get("strict_fresh") or not state.get("connected")
                or state.get("observation_status") != "observed"
                or type(at) is not int or at <= 0 or at != state.get("last_db_commit_at")
                or state.get("unidentified_radios") or type(interval) not in (int, float)
                or not 0 <= now - at <= interval):
            return None
        samples[slot] = at
    covered, danger = set(), set()
    for row, _, evidence in records:
        slot = row["controller"]
        if slot in muted:
            continue
        if (slot not in samples or row.get("freshness") != "observed"
                or row["observed_at"] != samples[slot]
                or evidence.get("status") not in ("normal_reference", "watch", "danger", "measurement_check_needed")
                or not evidence.get("complete_metrics")):
            return None
        covered.add(slot)
        if evidence["status"] == "danger":
            physical = view.ap_index.get(row["id"])
            if physical is None:
                return None
            # Existing same-session AP detail token; it stays in the page and
            # is never put into OS notifications, preferences, or external URLs.
            danger.add(view.token("obs-ap\0" + physical))
            if len(danger) > 128:
                return None
    if covered != set(slots):
        return None
    return {"samples": [[view.token("operator-notice-wlc\0" + slot), at]
                        for slot, at in samples.items()], "danger": sorted(danger)}


def _channel_usage(records, states, nodes, frames, *, now, published, matching, owners, conflicts):
    """Per-WLC peak on the filtered, physically identified Radio sample.

    Reuse the same publication as NOC. A heartbeat, another controller's commit
    or a CPU response cannot advance this measurement. No browser cache or
    unscoped history lookup survives a controller/scope change.
    """
    eligible = {}
    for node in nodes:
        slot = node["id"]
        if (slot not in matching or node.get("planned_maintenance_seconds") or node.get("collection_role") == "unknown"
                or (node.get("ssh_connection") or {}).get("status") in ("auth_blocked", "paused")):
            continue
        state = states.get(slot, {})
        status = state.get("observation_status")
        if status == "not_run" and state.get("reason") == "awaiting_first_collection":
            node["channel_usage"] = {"status": "unmeasured"}
            continue
        cmd = state.get("commands", {}).get(RADIO_COMMAND, {})
        if status != "observed" and not (
                status == "delayed" and state.get("reason") in ("refresh_delayed", "reconnecting", "disconnected")
                or status == "failed" and state.get("reason") != "auth_blocked"
                and cmd.get("status") in ("transport_error", "parse_error", "worker_error", "partial")):
            continue
        at = state.get("last_radio_success_at")
        if (type(at) is not int or not 0 < at <= published <= now or state.get("last_db_commit_at") != at
                or state.get("db_status") == "commit_failed"):
            continue
        if cmd.get("generation") not in (None, state.get("generation")):
            continue
        eligible[slot] = (node, at, status)
    for physical, row, _ in records:
        entry = eligible.get(row["controller"])
        if (not entry or not physical or physical in conflicts
                or owners.get(physical, row["controller"]) != row["controller"]):
            continue
        node, at, status = entry
        if row.get("observed_at") != at:
            continue
        value = row.get("utilization")
        frame = frames.get(row["controller"])
        if frame and frame["at"] == at:
            if frame["delayed"]:
                status = "delayed"
            if value is None and row["id"] in frame["held"]:
                at, value = frame["held"][row["id"]]
                status = "delayed"
        if now - at >= 180:
            node.setdefault("channel_usage", {"status": "expired"})
            continue
        if type(value) not in (int, float) or not 0 <= value <= 100:
            node.setdefault("channel_usage", {"status": "unmeasured"})
            continue
        previous = node.get("channel_usage", {})
        if (previous.get("status") == "current", previous.get("value", -1)) >= (status == "observed", value):
            continue
        node["channel_usage"] = {"status": "current" if status == "observed" else "delayed",
                                 "value": value, "observed_at": at}


def operator_noc_candidates(records, *, available, now, proven_token=None, proven_ap_ref=None):
    """The worst current observation per already scoped physical AP; never expose its key."""
    if not available:
        return {"candidate_total": None, "danger_count": None, "watch_count": None, "items": []}
    best = {}
    radio_by_ap = {}
    best_owner = {}
    oldest = None
    covered = True

    def rank(row):
        return (row["status"] != "danger",
                -max((row["utilization"] or 0) / 75, (row["interference"] or 0) / 30),
                -row["observed_at"], row["ap_name"], row["band"], row["channel"] or 0)

    for physical, row, evidence in records:
        status = evidence.get("status")
        at = row.get("observed_at")
        # Only render current saved observations even for a delayed worker.
        if not physical or not _fresh(at, now, 179) or status not in ("danger", "watch", "normal_reference"):
            covered = False
            continue
        oldest = at if oldest is None else min(oldest, at)
        if status not in ("danger", "watch") or not evidence.get("candidate"):
            continue
        triggers = evidence.get("triggers")
        if isinstance(triggers, list) and triggers:
            non_noise = [t for t in triggers if isinstance(t, dict) and t.get("metric") != "noise"]
            if not non_noise:
                continue
            status = "danger" if any(t.get("level") == "danger" for t in non_noise) else "watch"
        values = {}
        for field, low, high in (("utilization", 0, 100), ("interference", 0, 100)):
            value = row.get(field)
            values[field] = value if type(value) in (int, float) and low <= value <= high else None
        raw_clients = row.get("clients")
        values["clients"] = raw_clients if type(raw_clients) is int and raw_clients >= 0 else None
        card = {"ap_name": str(row.get("ap_name") or "이름 미확인")[:128],
                "band": row.get("band") or "", "channel": row.get("channel"),
                "observed_at": row["observed_at"], "status": status, **values}
        score = rank(card)
        # Join only within the already-scoped physical identifier, never by AP name.
        radio_key = row.get("id") or (card["band"], card["channel"])
        radios = radio_by_ap.setdefault(physical, {})
        former = radios.get(radio_key)
        if former is None or score < former[0]:
            radios[radio_key] = (score, {key: value for key, value in card.items() if key != "ap_name"})
        if physical not in best or score < best[physical][0]:
            best[physical] = (score, card)
            best_owner[physical] = row.get("controller")
    danger = sum(card["status"] == "danger" for _, card in best.values())
    items = []
    for physical, (_, card) in sorted(best.items(), key=lambda item: item[1][0]):
        radios = sorted(radio_by_ap[physical].values(), key=lambda entry: entry[0])
        public = dict(card, radio_evidence=[record for _, record in radios[:16]],
                      radio_evidence_omitted=max(0, len(radios) - 16))
        if proven_token is not None and (token := proven_token(physical, best_owner[physical])):
            public["noc_match"] = token
        if proven_ap_ref is not None and (ref := proven_ap_ref(physical, best_owner[physical])):
            public["ap_summary_ref"] = ref
        items.append(public)
    return {"candidate_total": len(best), "danger_count": danger, "watch_count": len(best) - danger,
            "clear_observed_at": oldest if covered else None, "items": items}


def _wlc_site_summaries(roster, registered, scope, *, inventory, now, eligible,
                        muted, clients, controller, states, risk_rows):
    """Bounded snapshot reuse for exact configured site memberships."""
    out = []
    for name, slots in sorted(roster.items()):
        summary = {"name": name, "slots": sorted(slots), "wlc": len(slots),
                   "ap": None, "clients": None, "warnings": None}
        out.append(summary)
        if not eligible or not slots.issubset(scope) or slots & muted:
            continue
        seen = inventory.read(slots, now)
        if seen is not None:
            summary["ap"] = seen["total"]
        full, single = clients.get("full") or {}, clients.get("scope") or {}
        if (slots == registered == scope and clients.get("mode") == "full"
                and full.get("coverage") == full.get("expected_controllers") == len(slots)):
            summary["clients"] = full.get("active_clients")
        elif (slots == {controller} and single.get("controller") == controller
              and single.get("reason") == "single_controller_observed"):
            summary["clients"] = single.get("active_clients")
        warnings = 0
        for slot in slots:
            state = states.get(slot) or {}
            total, checked, flagged = risk_rows.get(slot, (0, 0, 0))
            if (not state.get("strict_fresh") or not state.get("connected")
                    or state.get("observation_status") != "observed" or state.get("unidentified_radios") != 0
                    or not (0 < total == checked == state.get("identified_radios"))):
                break
            warnings += flagged
        else:
            summary["warnings"] = warnings
    return out


def _service_coverage(slots, states, now, available):
    """Count only the selected WLCs. Never borrow an observation from another scope."""
    observed, upcoming = {}, []
    failed = delayed = False
    for slot in slots:
        state = states.get(slot, {})
        status = state.get("observation_status")
        due = state.get("next_radio_due_at")
        if available and due is not None and due >= now:
            upcoming.append(due)
        if status in ("failed", "permission_denied", "storage_failed"):
            failed = True
            continue
        if status != "observed":
            delayed |= status in ("delayed", "protection_withheld", "unidentified", "publication_delayed")
            continue
        stamp = state.get("last_radio_success_at")
        if not available or stamp is None or not state.get("connected"):
            continue
        dependencies = [state["commands"][key] for key in (ACTIVE_COMMAND, INVENTORY_COMMAND)]
        if any(cmd["status"] in ("parse_error", "partial", "transport_error", "permission_denied",
                                  "unsupported", "worker_error") for cmd in dependencies):
            failed = True
            continue
        if not state.get("strict_fresh"):
            # The display can outlive strict RF correlation, but never the
            # successful identity assignment or the exact committed Radio read.
            if (stamp != state.get("last_db_commit_at") or any(
                    cmd["status"] != "success" or cmd["generation"] != state["generation"]
                    or cmd["last_success_at"] is None or cmd["last_success_at"] > now
                    or cmd["next_due_at"] is None or now > cmd["next_due_at"] + DISPLAY_GRACE_SECONDS
                    for cmd in dependencies)):
                delayed = True
                continue
        observed[slot] = stamp
    if not available or not slots:
        status = "unavailable"
    elif observed:
        status = "current" if len(observed) == len(slots) else "partial"
    else:
        status = "failed" if failed else "delayed" if delayed else "waiting"
    return observed, {"expected": len(slots), "observed": len(observed), "status": status,
                      "last_observed_at": max(observed.values(), default=None),
                      "next_due_at": min(upcoming, default=None)}


def cluster_resource_summary(nodes, members, now):
    """Summarize current measured values, using registered scopes as denominator."""
    member_ids = frozenset(members)
    selected = {node["id"]: node for node in nodes if node.get("id") in member_ids}
    counters = Counter((node.get("ssh_connection") or {}).get("status") for node in selected.values())
    result = {"members": len(member_ids), "connection": {
        "connected": counters["connected"], "disconnected": counters["disconnected"],
        "unconfirmed": len(member_ids) - counters["connected"] - counters["disconnected"],
    }}
    for key in ("cpu", "memory"):
        observed = []
        for node in selected.values():
            resource = node.get("resource_collection") or {}
            value = resource.get(key)
            if resource.get(key+"_status") == "observed" and type(value) in (int, float) and 0 <= value <= 100:
                observed.append(value)
        result[key] = {"mean": round(sum(observed)/len(observed), 2) if observed else None,
                       "max": max(observed, default=None), "samples": len(observed)}
    result["last_success_at"] = max((stamp for row in selected.values()
        if type(stamp := row.get("last_success_at")) in (int, float) and 0 < stamp <= now), default=None)
    return result


def summarize(view, filters, *, source, storage=None, controller_status=(), capacity=None, show_path=True,
              registered_controllers=None, capture_lookup=None, ap_note_ref=None, noc_link_allowed=False):
    scope = getattr(view, "observation_scope", None)
    if scope is not None:
        registered_controllers = view.registered_controllers
        controller_status = [row for row in controller_status if row["id"] in scope.slots]
    saved_windows = getattr(view, "history_windows", None)
    if source == "desktop" and scope is not None and saved_windows is None:
        saved_windows, _ = _history_windows(view, scope)
    query = filters.get("q", "").casefold()
    ap_matches = ap_name_matcher(query)

    def matches_query(row):
        return (not query or any(query in str(row[k]).casefold()
                                 for k in ("ap_name", "controller", "band", "channel", "id"))
                or ap_matches(row["ap_name"]))

    controller, band = filters.get("controller", ""), filters.get("band", "")
    freshness, risk = filters.get("freshness", ""), filters.get("risk_status", "")
    group_id = filters.get("cluster_group", "")
    rf_band = filters.get("rf_band", "5GHz")
    if rf_band not in ("5GHz", "2.4GHz"):
        raise ValueError("unknown overview RF band")

    candidate_page = int(filters["candidate_page"]) if "candidate_page" in filters else None
    if candidate_page is not None and not 1 <= candidate_page <= 1000:
        raise ValueError("candidate page out of range")

    maintenance = maintenance_ids(filters.get("maintenance", ""))
    excluded = set()
    candidate_mode = filters.get("candidate_mode")
    if candidate_mode is not None and (candidate_page is None or
                                  candidate_mode not in ("all", "attention", "high_utilization", "clients")):
        raise ValueError("invalid candidate review mode")

    # Reuse the registered display configuration, never a coincidental name,
    # SSH response, AP configuration group, or observed peer link.
    mm_slots = {item["id"] for item in controller_status if item.get("device_role") == "mm"}
    groups = {}
    for item in controller_status:
        if item["id"] in mm_slots:
            continue
        label = item.get("display_group")
        if isinstance(label, dict) and not item.get("display_group_error") and label.get("type") == "cluster":
            key = label["id"]
            groups.setdefault(key, {"id": key, "name": label["name"], "controllers": []})["controllers"].append(item["id"])
    groups = {key: group for key, group in groups.items() if len(set(group["controllers"])) >= 2}
    if group_id and group_id not in groups:
        raise ValueError("unknown configured cluster group")
    group_members = frozenset(groups[group_id]["controllers"]) if group_id else frozenset()
    if group_id and controller and controller not in group_members:
        raise ValueError("controller not in selected cluster group")
    # page() applies the existing request validation and redacts expired cluster
    # resources. Hold one revision while aggregating the same private publication.
    with view.lock:
        meta = view.page(query, 1, 1, controller=controller, band=band, freshness=freshness, risk_status=risk)
        source_revision = view.publication_revision
        now = int(view.clock())
        available = bool(meta.get("available"))
        pub_state, ctrl_map, _, _, _ = view._radio_observation_context(
            now, controller=controller, band=band, query=query
        )
        view_registered, last_cluster_links, last_cluster_timing = view.cluster_continuity()
        last_cluster_load, active_ap_fallback = view.cluster_load_context(now)
        registered_site_slots = set(registered_controllers if registered_controllers is not None
                                    else (view_registered or ())) - mm_slots
        site_names = {}
        if 0 < len(registered_site_slots) <= 100:
            site_names = {item["id"]: item["group_name"] for item in controller_status
                          if item.get("group_name") and not item.get("group_name_error")
                          and item.get("id") in registered_site_slots}
        risk_by_site_slot = {}
        current_count = assessed_count = 0
        aps, controllers_with_rows = set(), set()
        # Compact display counts only. Keep distribution, risks, notifications,
        # thresholds and the strict coherent-controller denominator independent.
        display_rows = {}
        desktop_summary = source == "desktop" and not (freshness or risk)
        service_rf_rows = []
        bands, channels, last = Counter(), Counter(), {}
        distribution = {}
        newest = None
        last_saved_radio_at = None
        attention = []
        scoped_records = []
        candidate_records = []
        noc_records = []
        preview_ready = available and pub_state.get("status") == "ok" and not meta.get("paused") and candidate_page is None
        # A replaced device may reuse a slot before a new sample is published.
        channel_ready = preview_ready and source_revision > view._previous_rf_publication_floor
        channel_frames = view._operator_channel_frames
        delayed_slots = {slot for slot, frame in channel_frames.items() if frame["delayed"]}
        current_ap_owners = {}
        ap_preview_rows = {}
        for row in view.rows:
            if row["controller"] in mm_slots:
                continue
            physical = view.ap_index.get(row["id"])
            if preview_ready and physical and row["freshness"] == "observed":
                # Check before filters: WLC/group/band/name cannot mask a
                # competing current owner of the same physical AP.
                slot = row["controller"]
                if current_ap_owners.setdefault(physical, slot) != slot:
                    current_ap_owners[physical] = None
            if group_id and row["controller"] not in group_members:
                continue
            if (matches(row, controller) and row["band"] in ("5GHz", "2.4GHz")
                    and row["id"] in view.ap_index
                    and (candidate_mode is None or (
                        matches(row, controller, band) and
                        matches_query(row)
                    ))):
                cstate = ctrl_map.get(row["controller"])
                cand = evaluate_current_candidate(row, now=now, publication=pub_state, controller=cstate)
                cand_attested = _quality_visible(row, not available, now)
                cand_class = classify_radio_row(
                    row, now=now, strict_fresh=available and row["freshness"] == "observed",
                    publication_state=pub_state, controller_state=cstate, attested=cand_attested,
                )
                ap_display_id = maintenance_id(view, view.ap_index.get(row["id"])) if maintenance else None
                if ap_display_id in maintenance:
                    excluded.add(ap_display_id)
                else:
                    candidate_records.append((
                        {**row, "_candidate_physical_ap": physical,
                         "_suspected_ap_in_scope": matches(row, controller, band) and matches_query(row),
                         "effective_risk_status": row["risk_status"] if cand_attested else "UNKNOWN",
                         "effective_incident_id": row.get("incident_id") if cand_attested else None},
                        cand_class, cand
                    ))
                    if (candidate_page is None and matches(row, controller, band)
                            and matches_query(row)
                            and (not freshness or freshness == (
                                "observed" if available and row["freshness"] == "observed" else "stale_or_unconfirmed"))
                            and (not risk or cand_attested and row["risk_status"] == risk)):
                        # The candidate-review window can outlive a missed refresh.
                        # Keep the wider review history separate from live NOC alerts.
                        live = cand if (channel_ready and cstate and cstate["observation_status"] == "observed"
                                        and row["controller"] not in delayed_slots) else {}
                        noc_records.append((physical, row, live))
            if not matches(row, controller, band):
                continue
            if not matches_query(row):
                continue
            current = available and row["freshness"] == "observed"
            attested = _quality_visible(row, not available, now)
            state = row["risk_status"] if attested else "UNKNOWN"
            if freshness and freshness != ("observed" if current else "stale_or_unconfirmed"):
                continue
            if risk and state != risk:
                continue
            row_cls = classify_radio_row(
                row,
                now=now,
                strict_fresh=current,
                publication_state=pub_state,
                controller_state=ctrl_map.get(row["controller"]),
                attested=attested,
            )
            if desktop_summary and physical and row_cls["display_fresh"]:
                state_info = ctrl_map.get(row["controller"], {})
                if row["observed_at"] == state_info.get("last_db_commit_at") == state_info.get("last_radio_success_at"):
                    display_rows.setdefault(row["controller"], []).append(physical)
            obs_eval = evaluate_radio_observation_attention(
                row,
                eligible=available and bool(row_cls.get("display_fresh")),
                unavailable_reason=row_cls.get("observation_reason"),
            )
            scoped_records.append(
                (
                    {
                        **row,
                        "effective_risk_status": state,
                        "effective_incident_id": row.get("incident_id") if attested else None,
                    },
                    row_cls,
                    obs_eval,
                )
            )
            slot = row["controller"]
            controllers_with_rows.add(slot)
            at = row["observed_at"]
            last[slot] = max(at, last.get(slot, at))
            # A restart reloads committed rows before a live publication. The
            # publication time, CLI completion and cross-WLC watermark cannot
            # serve as the measurement time of this authorized selection.
            if (source == "desktop" and slot in registered_site_slots and type(at) is int
                    and 0 < at <= now and in_window(saved_windows, slot, at)):
                last_saved_radio_at = max(at, last_saved_radio_at or at)
            if not current:
                continue
            current_count += 1
            if slot in site_names:
                evidence = risk_by_site_slot.setdefault(slot, [0, 0, 0])
                evidence[0] += 1
                if state != "UNKNOWN" and row_cls.get("strict_fresh") and row_cls.get("display_fresh"):
                    evidence[1] += 1
                    evidence[2] += int(state in ("PERSISTENT", "DETECTED", "WATCH"))
            service_rf_rows.append({key: row[key] for key in (
                "id", "ap_name", "controller", "band", "channel", "observed_at", "utilization", "interference"
            )})
            if (preview_ready and physical and row_cls["strict_fresh"] and row_cls["display_fresh"]
                    and row["band"] in ("5GHz", "2.4GHz")):
                recent, count = ap_preview_rows.get(physical, (row, 0))
                if (at, row["id"]) > (recent["observed_at"], recent["id"]):
                    recent = row
                ap_preview_rows[physical] = (recent, count + 1)
            if state != "UNKNOWN":
                assessed_count += 1
            physical = view.ap_index.get(row["id"])
            if physical is not None:
                aps.add(physical)
            # Keep legacy Radio counts intact. Only aggregate the same filtered
            # current rows and never send physical keys to the client.
            for channel in (None, row["channel"]) if row["channel"] not in ("", None) else (None,):
                key = row["band"], channel
                data = distribution.setdefault(key, {
                    "physical": set(), "unidentified": 0, "valid": 0, "sum": 0, "last": 0,
                })
                if physical:
                    data["physical"].add(physical)
                else:
                    data["unidentified"] += 1
                value = row.get("utilization")
                if type(value) in (int, float) and 0 <= value <= 100:
                    data["valid"] += 1
                    data["sum"] += value
                data["last"] = max(data["last"], at)
            bands[row["band"]] += 1
            if row["channel"] not in ("", None):
                channels[row["band"], row["channel"]] += 1
            if newest is None or at > newest["observed_at"]:
                newest = {k: row[k] for k in ("id", "ap_name", "band", "controller", "observed_at")}
            if state in PRIORITY:
                attention.append({k: row.get(k) for k in ("id", "ap_name", "band", "controller", "observed_at",
                                                          "risk_status", "incident_id", "quality_score", "quality")})

        ap_preview = {"observed_total": None, "rows": []}
        if preview_ready:
            valid = ((physical, row, count) for physical, (row, count) in ap_preview_rows.items()
                     if current_ap_owners.get(physical) == row["controller"])
            visible = nsmallest(AP_PREVIEW_LIMIT, valid, key=lambda item: (
                -item[1]["observed_at"], item[1]["ap_name"].casefold(), item[1]["controller"], item[0]
            ))
            ap_preview = {
                "observed_total": sum(current_ap_owners.get(p) == r["controller"]
                                      for p, (r, _) in ap_preview_rows.items()),
                "rows": [{"id": view.token("obs-ap\0" + p), "ap_name": r["ap_name"],
                          "controller": r["controller"], "observed_at": r["observed_at"],
                          "observed_radios": count} for p, r, count in visible],
            }

        # Use the exact registered population and one locked snapshot. Global
        # text/metric filters and candidate review are not threshold baselines.
        slot_population = set(registered_controllers if registered_controllers is not None
                              else (view_registered or ctrl_map)) - mm_slots
        if group_id:
            slot_population &= group_members
        if controller:
            slot_population &= {controller}
        noc_coverage = bool(slot_population) and all(
            state.get("strict_fresh") and state.get("connected") and
            state.get("observation_status") == "observed" and state.get("unidentified_radios") == 0 and
            state.get("identified_radios", 0) > 0
            for state in (ctrl_map.get(slot) or {} for slot in slot_population)
        )
        operator_quiet = None
        if available and pub_state.get("status") == "ok" and noc_coverage and not (
                controller or group_id or query or band or freshness or risk or maintenance
                or candidate_page is not None or meta.get("paused")):
            active_frames = view._operator_rf_frames
            if all(slot in active_frames and active_frames[slot][0][0] == ctrl_map[slot].get("last_db_commit_at")
                   for slot in slot_population):
                operator_quiet = view.operator_rf_continuity.read(now, slot_population)
        inventory_summary = None
        if (available and pub_state.get("status") == "ok" and candidate_page is None
                and not (query or band or freshness or risk or meta.get("paused"))
                and not any(item.get("id") in slot_population and item.get("planned_maintenance_seconds")
                            for item in controller_status)):
            inventory_summary = view.overview_inventory.read(slot_population, now)
        site_roster = {}
        for slot, site in site_names.items():
            site_roster.setdefault(site, set()).add(slot)
        site_summaries = _wlc_site_summaries(
            site_roster, registered_site_slots, slot_population, inventory=view.overview_inventory,
            now=now, eligible=(available and pub_state.get("status") == "ok" and not (
                query or band or freshness or risk or maintenance or candidate_page is not None or meta.get("paused"))),
            muted={item["id"] for item in controller_status if item.get("planned_maintenance_seconds")},
            clients=meta.get("client_count") or {}, controller=controller,
            states=ctrl_map, risk_rows=risk_by_site_slot,
        )
        # Last verified MM management areas are distinct from operator sites and LC groups.
        management_roster = {}
        if source == "desktop" and 0 < len(registered_site_slots) <= 100:
            for item in controller_status:
                slot, area = item.get("id"), item.get("management_area")
                if slot in registered_site_slots and isinstance(area, str) and area.startswith("ma-"):
                    management_roster.setdefault(area, set()).add(slot)
        management_summaries = _wlc_site_summaries(
            {area: slots for area, slots in management_roster.items() if slots <= slot_population},
            registered_site_slots, slot_population, inventory=view.overview_inventory,
            now=now, eligible=(available and pub_state.get("status") == "ok" and not (
                query or band or freshness or risk or maintenance or candidate_page is not None or meta.get("paused"))),
            muted={item["id"] for item in controller_status if item.get("planned_maintenance_seconds")},
            clients=meta.get("client_count") or {}, controller=controller,
            states=ctrl_map, risk_rows=risk_by_site_slot,
        )
        rf_episodes = None
        if available and pub_state.get("status") == "ok" and not (
                query or band or freshness or risk or candidate_page is not None or meta.get("paused")):
            frames = view.operator_rf_episodes.frames
            monitored = {slot for slot in slot_population if slot in frames
                         and (ctrl_map.get(slot) or {}).get("strict_fresh")
                         and (ctrl_map.get(slot) or {}).get("observation_status") == "observed"
                         and frames[slot][0] == ctrl_map[slot].get("last_db_commit_at")}
            if monitored:
                excluded_ids = maintenance | view.hourly_rf_service_exclusions
                excluded_aps = {ap for slot in monitored
                                for ap in (view.operator_rf_episodes.frames.get(slot, (0, {}))[1].keys()
                                           | view.operator_rf_episodes.events.get(slot, {}).keys())
                                if excluded_ids and maintenance_id(view, ap) in excluded_ids}
                rf_episodes = view.operator_rf_episodes.read(now, monitored, excluded_aps)
        notification_snapshot = None
        if filters.get("operator_notify") == "1" and not (
                query or band or freshness or risk or candidate_page is not None or meta.get("paused")):
            notification_snapshot = operator_notification_snapshot(
                view, candidate_records, slot_population, ctrl_map, now=now,
                available=available, publication_status=pub_state.get("status"),
                muted={item["id"] for item in controller_status
                       if type(item.get("planned_maintenance_seconds")) is int
                       and 0 < item["planned_maintenance_seconds"] <= 14400})

    cluster = meta.get("cluster") or {}
    inventory = {n["controller"]: n for n in cluster.get("nodes", ())}
    timings = {s["id"]: s for s in controller_status}
    radio_obs = meta.get("radio_observation") or {}
    radio_ctrl_items = {item["controller"]: item for item in (radio_obs.get("controllers") or {}).get("items", ())}
    population_filter = bool(query or band or freshness or risk)
    limited = bool(population_filter or controller or group_id)

    # Fixed registered inventory baseline: never remove registered WLC cards due to
    # stale publications, startup wait, collection failures, or observation filters.
    if registered_controllers is not None:
        ids = list(dict.fromkeys(registered_controllers))
    else:
        ordered = []
        for candidate_id in (
            *(s["id"] for s in controller_status),
            *(n["controller"] for n in cluster.get("nodes", ()) if isinstance(n, dict) and n.get("controller")),
            *view_registered,
            *sorted(radio_ctrl_items.keys() | controllers_with_rows),
        ):
            if candidate_id not in ordered:
                ordered.append(candidate_id)
        ids = ordered

    matching_ids = set(ids)
    if group_id:
        matching_ids &= group_members
    if controller:
        matching_ids &= {controller}
    if population_filter:
        matching_ids &= controllers_with_rows

    paused_view = bool(meta.get("paused"))
    nodes = []
    for slot in ids[:CONTROLLER_LIMIT]:
        source_node, raw_timing = inventory.get(slot, {}), timings.get(slot, {})
        prev_timing = last_cluster_timing.get(slot, {})
        mem = source_node.get("resources", {}).get("memory", {})
        timing = {**source_node.get("collection_timing", {}), **{k: v for k, v in raw_timing.items() if v is not None}}
        latest = timing.get("last_success_at")
        if latest is None:
            latest = prev_timing.get("last_success_at")
        if latest is None:
            latest = last.get(slot)
        rc = radio_ctrl_items.get(slot, {})
        cpu_source = source_node if source_node.get("cpu") is not None else raw_timing
        cpu_val = cpu_source.get("cpu")
        cpu_at = cpu_source.get("cpu_observed_at")
        cpu_stale = (not available or paused_view or cpu_source.get("stale")
                     or ("cpu_observed_at" in cpu_source and not _fresh(cpu_at, now, cpu_display_max_age(raw_timing.get("cpu_interval_seconds")))))
        daily_cpu = project_daily_cpu(
            raw_timing.get("daily_cpu_peak"),
            raw_timing.get("routine_cpu") if not paused_view else None,
            now, max_age=90 if source == "service" else cpu_display_max_age(raw_timing.get("cpu_interval_seconds")),
        )
        command_sources = raw_timing.get("sources") or ()
        stopped = bool(paused_view or raw_timing.get("paused") or
                       raw_timing.get("status") in ("점검 중지", "중지됨", "점검 중지됨", "일시 중지"))
        local_memory=raw_timing.get("desktop_memory") if source=="desktop" else None
        if local_memory is not None:
            mem = local_memory
            mem_val = (mem.get("data") or {}).get("percent")
            memory_status = mem.get("status","not_run")
            if memory_status == "parsed":
                # 360 seconds remains the strict display limit, even if a quiet
                # period or an operator override delays the next refresh.
                memory_status = "observed" if _fresh(mem.get("observed_at"),now,360) and not stopped else "stale"
        else:
            mem_val = (mem.get("data") or {}).get("reported_used_percent")
            if mem.get("status") == "stale" or (mem_val is not None and paused_view):
                memory_status = "stale"
            elif mem_val is not None:
                memory_status = "observed"
            else:
                memory_status = "not_collected" if source == "desktop" else "unavailable"
        # Individual metrics expire independently of the latest Radio and
        # dashboard publication timestamps. Do not rewrite raw wire statuses.
        metric_sources = []
        for src in command_sources:
            if src.get("command") == "show memory":
                if memory_status == "disabled":
                    src = {**src, "status": "disabled"}
                elif memory_status == "stale" or (src.get("last_success_at") is not None and
                        not _fresh(src["last_success_at"], now, 360)):
                    src = {**src, "stale": True}
                elif source == "service" and src.get("status") == "parsed" and memory_status != "observed":
                    src = {**src, "status": "withheld"}
            elif src.get("command") == "show cpuload" and cpu_stale and cpu_at is not None:
                src = {**src, "stale": True}
            metric_sources.append(src)
        sources, counts = command_summary(metric_sources, now, stopped=stopped)
        memory_source = next((s for s in sources if s.get("command") == "show memory"), {})
        cpu_source_state = next((s for s in sources if s.get("command") == "show cpuload"), {})
        if cpu_source_state.get("clock_unverified"):
            cpu_stale = True
        if memory_source.get("clock_unverified") and memory_status == "observed":
            memory_status = "stale"
        ssh_state = _ssh_connection_state(raw_timing, source_node, rc, paused=paused_view)
        compact_timing = {}
        if available and not paused_view and not raw_timing.get("paused") and ssh_state["status"] == "connected":
            elapsed, reply_at = timing.get("cpu_reply_ms"), timing.get("cpu_reply_at")
            max_age = cpu_display_max_age(raw_timing.get("cpu_interval_seconds"))
            if (cpu_val is not None and not cpu_stale and type(elapsed) is int and 0 <= elapsed <= 90_000
                    and type(reply_at) in (int, float) and _fresh(reply_at, now, max_age)):
                compact_timing.update(cpu_reply_ms=elapsed, cpu_reply_valid_until=reply_at + max_age)
            due = (raw_timing if source == "desktop" else timing).get("next_due_at")
            if type(due) in (int, float) and -20 <= due-now <= 7200:
                compact_timing["next_due_at"] = due
        membership_at = source_node.get("observed_at")
        expired = membership_at is not None and not _fresh(membership_at, now, MEMBERSHIP_MAX_AGE)
        mem_state = "stale" if expired else source_node.get("state") or "unknown"
        cross_check_state = source_node.get("cross_check_status") or (
            "confirmed" if mem_state == "connected_observed" else (
                mem_state if mem_state in ("peer_disagreement", "time_unaligned", "self_only", "peer_only") else (
                    "issue_observed" if mem_state in ("self_issue_observed", "peer_issue_observed") else "not_observed"
                )
            )
        )
        last_mem_at = source_node.get("last_membership_success_at") or source_node.get("observed_at") or prev_timing.get("last_membership_success_at")
        nodes.append({
            "id": slot,
            "controller": slot,
            "device_role": raw_timing.get("device_role") or "wlc",
            "registered": True,
            **({"group_name": raw_timing["group_name"]} if raw_timing.get("group_name") else {}),
            **({"management_area": raw_timing["management_area"]}
               if source == "desktop" and raw_timing.get("device_role") != "mm" and raw_timing.get("management_area") else {}),
            **({"group_name_error": True} if raw_timing.get("group_name_error") else {}),
            "display_group": raw_timing.get("display_group"),
            "display_group_error": bool(raw_timing.get("display_group_error")),
            "matches_filter": slot in matching_ids,
            "hostname": raw_timing.get("hostname"),
            "hostname_status": raw_timing.get("hostname_status"),
            "management_ip": raw_timing.get("management_ip"),
            "status": timing.get("status") or ("paused" if paused_view else mem_state),
            "cpu": cpu_val,
            "memory": mem_val,
            "last_success_at": latest,
            "collection_success": raw_timing.get("collection_success"),
            "collection_timeline": raw_timing.get("collection_timeline") if available and not paused_view and not raw_timing.get("paused") else None,
            "collection_schedule_summary": raw_timing.get("collection_schedule_summary"),
            "collection_schedule_bins": raw_timing.get("collection_schedule_bins") if available and not paused_view and not raw_timing.get("paused") else None,
            "collection_failures": raw_timing.get("collection_failures"),
            "sources": sources,
            "collection_role": raw_timing.get("collection_role"),
            **({"mm_details": raw_timing["mm_details"]} if raw_timing.get("mm_details") and not stopped else {}),
            **({"mm_live_area_at":raw_timing["mm_live_area_at"] if available and not stopped else None}
               if source == "desktop" and "mm_live_area_at" in raw_timing else {}),
            "command_summary": counts,
            "current_command": raw_timing.get("current_command"),
            "planned_maintenance_seconds": raw_timing.get("planned_maintenance_seconds"),
            "maintenance_status": raw_timing.get("maintenance_status"),
            "card_timing": compact_timing,
            "next_due_at": timing.get("next_due_at"),
            "recent_error": timing.get("recent_error"),
            "observed_at": source_node.get("observed_at"),
            "ssh_connection": ssh_state,
            "resource_collection": {
                "cpu": cpu_val,
                "memory": mem_val,
                "cpu_observed_at": cpu_at,
                "cpu_status": "unavailable" if cpu_val is None else ("stale" if cpu_stale else "observed"),
                **({"daily_cpu": daily_cpu} if daily_cpu is not None else {}),
                "memory_status": memory_status,
                "memory_observed_at": mem.get("observed_at"),
                "cpu_interval_seconds": raw_timing.get("cpu_interval_seconds"),
                "memory_period_seconds": memory_source.get("period_seconds"),
                "memory_next_due_at": memory_source.get("next_due_at"),
                "memory_display": memory_source.get("display_state"),
                "memory_expired": bool(memory_source.get("stale")),
            },
            "membership": {
                "state": mem_state,
                "self_state": source_node.get("self_state"),
                "role": None if expired else source_node.get("role"),
                "role_conflicts": [],
                "peer_observations": source_node.get("peer_observations", 0),
                "aligned_peer_observations": source_node.get("aligned_peer_observations"),
                "observed_at": source_node.get("observed_at"),
                "last_success_at": last_mem_at,
                "unknown_peer_count": source_node.get("unknown_peer_count", 0),
            },
            "cross_check": {
                "status": "not_observed" if expired else cross_check_state,
                "aligned_peers": source_node.get("aligned_peer_observations"),
            },
            "timing": {
                "last_success_at": latest,
                "next_due_at": timing.get("next_due_at"),
                "recent_error": timing.get("recent_error"),
            },
            "outage_inferred": False,
            "radio_observation_status": rc.get("observation_status"),
            "radio_observation_reason": rc.get("reason"),
            "radio_last_success_at": rc.get("last_radio_success_at"),
            "radio_next_due_at": rc.get("next_radio_due_at"),
            "radio_identification_status": rc.get("identification_status"),
            "radio_db_status": rc.get("db_status"),
            "radio_last_db_commit_at": rc.get("last_db_commit_at"),
        })
    # MM cards remain visible, but cannot contribute to wireless coverage or topology.
    wlc_nodes_only = [n for n in nodes if n["id"] not in mm_slots]
    if available and not paused_view:
        _current_peer_evidence(cluster, wlc_nodes_only, now)
    wlc_ids = [slot for slot in ids if slot not in mm_slots]
    visible_slots = {n["id"] for n in wlc_nodes_only}
    radio_ctrl_scope_ids = [slot for slot in wlc_ids if slot in matching_ids] if limited else wlc_ids
    if radio_obs and isinstance(radio_obs.get("controllers"), dict):
        pub_status = (radio_obs.get("publication") or {}).get("status", "ok")
        pub_reason = (radio_obs.get("publication") or {}).get("reason", "ok")
        merged_items = []
        counts = {s: 0 for s in OBSERVATION_STATUSES}
        for slot in radio_ctrl_scope_ids:
            item = radio_ctrl_items.get(slot)
            if item is None:
                timing = timings.get(slot, {})
                fallback_status = "storage_failed" if pub_status == "storage_failed" else (
                    "publication_delayed" if pub_status == "publication_delayed" else (
                        "failed" if timing.get("recent_error") else (
                            "delayed" if timing.get("last_success_at") is not None else "not_run")))
                fallback_reason = pub_reason if pub_status != "ok" else (
                    timing.get("recent_error") or ("stale_or_unconfirmed" if timing.get("last_success_at") is not None else "awaiting_first_collection"))
                item = {
                    "controller": slot,
                    "observation_status": fallback_status,
                    "reason": fallback_reason,
                    "connected": False,
                    "generation": 0,
                    "strict_fresh": False,
                    "display_fresh": False,
                    "last_radio_attempt_at": None,
                    "last_radio_success_at": timing.get("last_success_at") or last.get(slot),
                    "next_radio_due_at": timing.get("next_due_at"),
                    "scheduled_radio_interval": None,
                    "display_freshness_window_seconds": None,
                    "identification_status": "not_applicable",
                    "identification_reason": None,
                    "identified_radios": 0,
                    "unidentified_radios": 0,
                    "db_status": "commit_failed" if pub_status == "storage_failed" else "not_applicable",
                    "last_db_commit_at": last.get(slot),
                    "storage_error": (radio_obs.get("publication") or {}).get("storage_error"),
                    "commands": {},
                }
            counts[item["observation_status"] if item["observation_status"] in counts else "delayed"] += 1
            merged_items.append(item)
        radio_obs = {
            **radio_obs,
            "controllers": {
                "denominator": len(merged_items),
                "basis": "filtered_controllers" if limited else "registered_controllers",
                "by_observation_status": counts,
                "items": merged_items[:CONTROLLER_LIMIT],
            },
        }
    confirmed_links, last_confirmed_links, withheld_links = _topology_links_summary(
        cluster, now, visible_slots, last_cluster_links,
        available=available, pub_reason=pub_state.get("reason", "ok"), paused=paused_view,
    )
    expected = meta.get("expected_controllers")
    if mm_slots or (expected is None and registered_controllers is not None):
        expected = len(wlc_ids)
    counted = available and bool(meta.get("coherent_controllers")) and meta.get("mapped_radios") is not None
    if group_id:
        # Unavailable group collection is not a confirmed zero, even if a
        # different cluster group was successfully polled.
        selected_slots = group_members if not controller else {controller}
        counted = counted and any(bool(ctrl_map.get(slot, {}).get("strict_fresh"))
                                  for slot in selected_slots)
    summary_counts = {}
    summary_aps, summary_radios = (len(aps), current_count) if counted else (None, None)
    if desktop_summary and (ctrl_map or not available):
        observed, coverage = _service_coverage(
            radio_ctrl_scope_ids, ctrl_map, now, available and not paused_view and pub_state["status"] == "ok")
        summary_counts["service_coverage"] = coverage
        if observed:
            summary_aps = len({ap for slot in observed for ap in display_rows.get(slot, ())})
            summary_radios = sum(len(display_rows.get(slot, ())) for slot in observed)
        elif not counted or current_count or limited:
            summary_aps = summary_radios = None
    association_coverage = meta.get("association_coverage") if available else None
    client_count = meta.get("client_count") or {}
    full_clients = (client_count.get("full") or {}).get("active_clients")
    if client_count.get("mode") == "full" and full_clients is not None and not limited:
        kpi_clients = full_clients
    else:
        kpi_clients = None
    scoped_clients = (client_count.get("scope") or {})
    verified_clients = (scoped_clients.get("active_clients")
                        if (controller and not population_filter
                            and scoped_clients.get("controller") == controller
                            and scoped_clients.get("reason") == "single_controller_observed")
                        else kpi_clients)
    if not available or pub_state.get("status") != "ok" or paused_view:
        verified_clients = None
    total = meta["total"]
    storage = dict(storage or {})
    if capacity:
        count = meta.get("mapped_radios") if available and expected and meta.get("coherent_controllers") == expected else None
        storage.update(capacity.report(count, show_path=show_path))
    attested_top = nsmallest(ATTENTION_LIMIT, attention, key=lambda r: (PRIORITY[r["risk_status"]], -r["observed_at"], r["id"]))
    radio_attention = summarize_radio_attention(
        scoped_records,
        available=available,
        publication_reason=pub_state.get("reason", "ok"),
        attested_items_all=attention,
        attested_items_top=attested_top,
        attested_assessed_rows=assessed_count,
        display_limit=ATTENTION_LIMIT,
    )
    candidate_limit = 50 if candidate_page is not None else 5
    ap_scope = candidate_records
    if candidate_mode is None and (band or query):
        ap_scope = [record for record in candidate_records if record[0]["_suspected_ap_in_scope"]]
    rf_candidates = summarize_radio_attention(
        candidate_records, available=available, publication_reason=pub_state.get("reason", "ok"),
        display_limit=candidate_limit, page=candidate_page or 1, review_mode=candidate_mode,
        include_suspected_aps=ap_scope is candidate_records,
    )["observation_candidates"]
    if ap_scope is not candidate_records:
        # Radio KPIs deliberately retain their historic two-band-only review contract.
        # The AP tile follows the visible filter, just like its AP details endpoint.
        scoped_ap = summarize_radio_attention(
            ap_scope, available=available, publication_reason=pub_state.get("reason", "ok"),
            display_limit=candidate_limit, page=candidate_page or 1, include_suspected_aps=True,
        )["observation_candidates"]
        rf_candidates["suspected_aps"] = scoped_ap["suspected_aps"]
    if available and not paused_view and pub_state.get("status") == "ok" and rf_candidates["items"]:
        with view.lock:
            if source_revision == view.publication_revision:
                for item in rf_candidates["items"]:
                    if item["observation_status"] == "observed" and (key := view.operator_ack_key(item)):
                        item["ack_key"] = key
    if maintenance:
        rf_candidates["maintenance_excluded"] = len(excluded)
    note_ids, stable_note_ids = {}, {}
    if candidate_page is None:
        visible_ids = {item["id"] for item in rf_candidates["items"]}
        for physical, row, _ in noc_records:
            if physical and row["id"] in visible_ids:
                note_ids[row["id"]] = maintenance_id(view, physical)
                if callable(ap_note_ref) and (token := ap_note_ref(physical)):
                    stable_note_ids[row["id"]] = token
    if channel_ready:
        _channel_usage(noc_records, ctrl_map, wlc_nodes_only, channel_frames,
                       now=now, published=meta["published_at"], matching=matching_ids,
                       owners=current_ap_owners, conflicts=getattr(view, "outside_owner_conflicts", ()))
    with view.lock:
        if source_revision <= view._previous_rf_publication_floor:
            for node in wlc_nodes_only:
                node.pop("channel_usage", None)
            noc_records = []
        def current_noc_owner(physical, owner):
            return (preview_ready and source_revision == view.publication_revision
                    and owner and current_ap_owners.get(physical) == owner)

        def proven_noc_token(physical, owner):
            # Both projections bind the same physical AP and current owner.
            # A different owner cannot be joined even across cached responses.
            if current_noc_owner(physical, owner):
                return view.token("noc-ap-owner\0" + physical + "\0" + owner)
            return None

        def proven_ap_ref(physical, owner):
            if (current_noc_owner(physical, owner) and
                    physical not in getattr(view, "outside_owner_conflicts", ())):
                return {"id": view.token("obs-ap\0" + physical), "controller": owner}
            return None

        noc = operator_noc_candidates(noc_records, available=available and not meta.get("paused"),
                                      now=now, proven_token=proven_noc_token,
                                      proven_ap_ref=proven_ap_ref if noc_link_allowed and filters.get("noc_current") == "1" else None)
    if not noc_coverage:
        noc["clear_observed_at"] = None
    rf_clusters = None
    if filters.get("rf_summary") != "omit":
        try:
            from .rf_service import list_rf_groups
            dgroups = {n["id"]: n["display_group"] for n in wlc_nodes_only if n.get("display_group")}
            dgroup_err = any(n.get("display_group_error") for n in wlc_nodes_only)
            rf_clusters = list_rf_groups(
                view,
                display_groups=dgroups,
                display_group_error=dgroup_err,
                controller_status=wlc_nodes_only,
                registered_controllers=wlc_ids,
                band=rf_band,
                current_enabled=available and not paused_view,
            )
            if group_id or controller:
                rf_clusters["groups"] = [
                    g for g in rf_clusters["groups"] if
                    (not group_id or frozenset(g["member_slots"]) == group_members)
                    and (not controller or controller in g["member_slots"])
                ]
                rf_clusters["group_count"] = len(rf_clusters["groups"])
                rf_clusters["unconfirmed_controllers"] = [
                    r for r in rf_clusters["unconfirmed_controllers"] if
                    (not group_id or r["slot"] in group_members) and (not controller or r["slot"] == controller)
                ]
        except Exception:
            rf_clusters = {
                "groups": [], "group_count": 0, "registered_controllers": len(wlc_ids),
                "unconfirmed_controllers": [], "display_group_error": False,
                "published_at": meta.get("published_at"), "timezone": "Asia/Seoul",
                "location_filter_available": False, "field_validated": False,
            }
    return {"source": source, "available": available, "published_at": meta.get("published_at"),
            "storage": storage or {}, "field_validated": False, "total": total, "paused": paused_view,
            "kpis": {"wlcs": len(radio_ctrl_scope_ids) if limited or registered_controllers is not None or (expected is None and ids) else expected,
                     "aps": summary_aps, "radios": summary_radios,
                     "clients": kpi_clients,
                     "attention": len(attention) if assessed_count else None,
                     "observation_candidates": radio_attention["observation_candidates"]["candidate_total"]},
            **summary_counts,
            "operator_integrated_summary": {
                "wlc": len(slot_population) if slot_population else None,
                "ap": inventory_summary,
                "clients": verified_clients,
            },
            **({"wlc_site_summaries": site_summaries} if site_summaries else {}),
            **({"management_area_summaries": management_summaries} if management_summaries else {}),
            "scope": "confirmed_physical_aps_and_current_radio_observations",
            "ap_preview": ap_preview,
            "service_ap_monitoring": {
                "cluster_groups": list(groups.values()),
                "selected_group": group_id or None,
                "group_expected_wlcs": len(group_members) if group_id else None,
                "group_observed_wlcs": (sum(bool(ctrl_map.get(slot, {}).get("strict_fresh"))
                                           for slot in group_members) if group_id else None),
                "count_basis": "distinct_confirmed_physical_service_aps_and_current_service_radios",
                "service_aps": len(aps) if counted else None,
                "service_radios": current_count if counted else None,
                "top_channel_utilization": nsmallest(
                    ATTENTION_LIMIT, (r for r in service_rf_rows if r["utilization"] is not None),
                    key=lambda r: (-r["utilization"], -r["observed_at"], r["id"])),
                "top_channel_interference": nsmallest(
                    ATTENTION_LIMIT, (r for r in service_rf_rows if r["interference"] is not None),
                    key=lambda r: (-r["interference"], -r["observed_at"], r["id"])),
            },
            "association_coverage": association_coverage, "expected_controllers": expected,
            "coherent_controllers": meta.get("coherent_controllers"),
            "controllers": nodes, "controller_count": len(ids), "controllers_truncated": len(ids)>len(nodes),
            **({"registered_wlc_count": len(wlc_ids)} if source == "desktop" else {}),
            "topology": {
                "nodes": nodes,
                "links": confirmed_links,
                "last_confirmed_links": last_confirmed_links,
                "withheld_links": withheld_links,
                "unknown_member_observations": int(cluster.get("unknown_member_observations") or 0) if available else 0,
                "filter_active": limited,
                "matching_controllers": [slot for slot in ids if slot in matching_ids],
                "outage_inferred": False,
            },
            "load": build_overview_load(
                cluster,
                available=available,
                paused=paused_view,
                pub_reason=pub_state.get("reason", "ok"),
                visible_slots=visible_slots,
                limited=limited,
                population_filter=population_filter or bool(group_id),
                controller_filter=controller,
                last_cluster_load=last_cluster_load,
                active_ap_fallback=active_ap_fallback,
                capture_lookup=capture_lookup,
            ),
            "rf": {"distribution": [
                       {"band": b, "channel": ch, "count": n, "observed_at": dist["last"],
                        "identified_aps": len(dist["physical"]), "unidentified_radios": dist["unidentified"],
                        "valid_utilization": dist["valid"],
                        "mean_utilization": round(dist["sum"] / dist["valid"], 1) if dist["valid"] else None}
                       for (b, ch), n in ([((b, None), n) for b, n in sorted(bands.items())]
                                          + channels.most_common(CHANNEL_LIMIT))
                       for dist in (distribution[b, ch],)
                   ], "bands": [{"band": k, "count": v} for k,v in sorted(bands.items())],
                   "channels": [{"band": b, "channel": ch, "count": n} for (b,ch),n in channels.most_common(CHANNEL_LIMIT)],
                   "channels_truncated": len(channels)>CHANNEL_LIMIT},
            "rf_clusters": rf_clusters,
            "attention": attested_top,
            "radio_attention": radio_attention,
            "rf_candidates": rf_candidates,
            "operator_ap_note_ids": note_ids,
            **({"operator_stable_ap_note_ids": stable_note_ids} if stable_note_ids else {}),
            "operator_noc": noc,
            "operator_notification": notification_snapshot,
            "operator_rf_episodes": rf_episodes,
            "operator_quiet": operator_quiet,
            **({"last_saved_radio_at": last_saved_radio_at} if source == "desktop" else {}),
            "trend_radio": newest,
            "radio_observation": radio_obs,
            "client_count": client_count}
