"""Aggregate stored Radio observations into a bounded display for operations and NOC."""
from collections import Counter
from heapq import nsmallest

from .diagnostic_view import _quality_visible
from .radio_attention import evaluate_radio_observation_attention, summarize_radio_attention
from .radio_observation_status import OBSERVATION_STATUSES, classify_radio_row
from .search_filters import matches


ATTENTION_LIMIT = 12
CHANNEL_LIMIT = 80
CONTROLLER_LIMIT = 100
PRIORITY = {"PERSISTENT": 0, "DETECTED": 1, "WATCH": 2, "RECOVERING": 3}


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
        if all(isinstance(at, (int, float)) and 0 <= now-at <= 120 for at in times) and max(times)-min(times) <= 30:
            links.append({"from": a, "to": b, "state": "connected_observed", "observed_at": min(times)})
    return links


def summarize(view, filters, *, source, storage=None, controller_status=(), capacity=None, show_path=True):
    query = filters.get("q", "").casefold()
    controller, band = filters.get("controller", ""), filters.get("band", "")
    freshness, risk = filters.get("freshness", ""), filters.get("risk_status", "")
    # page() applies the existing request validation and redacts expired cluster
    # resources. Hold one revision while aggregating the same private publication.
    with view.lock:
        meta = view.page(query, 1, 1, controller=controller, band=band, freshness=freshness, risk_status=risk)
        now = int(view.clock())
        available = bool(meta.get("available"))
        pub_state, ctrl_map, _, _, _ = view._radio_observation_context(
            now, controller=controller, band=band, query=query
        )
        current_count = assessed_count = 0
        aps, controllers_with_rows = set(), set()
        bands, channels, last = Counter(), Counter(), {}
        newest = None
        attention = []
        scoped_records = []
        for row in view.rows:
            if not matches(row, controller, band):
                continue
            if query and not any(query in str(row[k]).casefold() for k in ("ap_name", "controller", "band", "channel", "id")):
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
            if not current:
                continue
            current_count += 1
            if state != "UNKNOWN":
                assessed_count += 1
            physical = view.ap_index.get(row["id"])
            if physical is not None:
                aps.add(physical)
            bands[row["band"]] += 1
            if row["channel"] not in ("", None):
                channels[row["band"], row["channel"]] += 1
            if newest is None or at > newest["observed_at"]:
                newest = {k: row[k] for k in ("id", "ap_name", "band", "controller", "observed_at")}
            if state in PRIORITY:
                attention.append({k: row.get(k) for k in ("id", "ap_name", "band", "controller", "observed_at",
                                                          "risk_status", "incident_id", "quality_score")})

    cluster = meta.get("cluster") or {}
    inventory = {n["controller"]: n for n in cluster.get("nodes", ())}
    timings = {s["id"]: s for s in controller_status}
    radio_obs = meta.get("radio_observation") or {}
    radio_ctrl_items = {item["controller"]: item for item in (radio_obs.get("controllers") or {}).get("items", ())}
    ids = sorted(inventory.keys() | timings.keys() | controllers_with_rows | radio_ctrl_items.keys())
    if controller:
        ids = [item for item in ids if item == controller]
    population_filter = bool(query or band or freshness or risk)
    if population_filter:
        ids = [item for item in ids if item in controllers_with_rows]
    nodes = []
    for slot in ids[:CONTROLLER_LIMIT]:
        source_node, timing = inventory.get(slot, {}), timings.get(slot, {})
        mem = source_node.get("resources", {}).get("memory", {})
        timing = {**source_node.get("collection_timing", {}), **{k:v for k,v in timing.items() if v is not None}}
        latest = timing.get("last_success_at")
        if latest is None:
            latest = last.get(slot)
        rc = radio_ctrl_items.get(slot, {})
        nodes.append({"id": slot, "controller": slot, "status": timing.get("status") or source_node.get("state") or "unknown",
                      "cpu": source_node.get("cpu"), "memory": (mem.get("data") or {}).get("reported_used_percent"),
                      "last_success_at": latest, "next_due_at": timing.get("next_due_at"),
                      "recent_error": timing.get("recent_error"), "observed_at": source_node.get("observed_at"),
                      "radio_observation_status": rc.get("observation_status"),
                      "radio_observation_reason": rc.get("reason"),
                      "radio_last_success_at": rc.get("last_radio_success_at"),
                      "radio_next_due_at": rc.get("next_radio_due_at"),
                      "radio_identification_status": rc.get("identification_status"),
                      "radio_db_status": rc.get("db_status"),
                      "radio_last_db_commit_at": rc.get("last_db_commit_at")})
    visible_slots = {n["id"] for n in nodes}
    if radio_obs and isinstance(radio_obs.get("controllers"), dict):
        pub_status = (radio_obs.get("publication") or {}).get("status", "ok")
        pub_reason = (radio_obs.get("publication") or {}).get("reason", "ok")
        merged_items = []
        counts = {s: 0 for s in OBSERVATION_STATUSES}
        for slot in ids:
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
                "basis": "filtered_controllers" if (population_filter or controller) else "registered_controllers",
                "by_observation_status": counts,
                "items": merged_items[:CONTROLLER_LIMIT],
            },
        }
    limited = bool(population_filter or controller)
    expected = meta.get("expected_controllers")
    counted = available and bool(meta.get("coherent_controllers")) and meta.get("mapped_radios") is not None
    association_coverage = meta.get("association_coverage") if available else None
    client_count = meta.get("client_count") or {}
    full_clients = (client_count.get("full") or {}).get("active_clients")
    if client_count.get("mode") == "full" and full_clients is not None and not limited:
        kpi_clients = full_clients
    else:
        kpi_clients = None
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
    return {"source": source, "available": available, "published_at": meta.get("published_at"),
            "storage": storage or {}, "field_validated": False, "total": total, "paused": bool(meta.get("paused")),
            "kpis": {"wlcs": len(ids) if limited or expected is None and ids else expected,
                     "aps": len(aps) if counted else None, "radios": current_count if counted else None,
                     "clients": kpi_clients,
                     "attention": len(attention) if assessed_count else None,
                     "observation_candidates": radio_attention["observation_candidates"]["candidate_total"]},
            "scope": "confirmed_physical_aps_and_current_radio_observations",
            "association_coverage": association_coverage, "expected_controllers": expected,
            "coherent_controllers": meta.get("coherent_controllers"),
            "controllers": nodes, "controller_count": len(ids), "controllers_truncated": len(ids)>len(nodes),
            "topology": {"nodes": nodes, "links": _confirmed_links(cluster, now, visible_slots)},
            "load": {key: {**value, "rows": [r for r in value.get("rows", ()) if r.get("controller") in visible_slots]}
                     for key,value in cluster.get("load", {}).items()} if not limited else {},
            "rf": {"bands": [{"band": k, "count": v} for k,v in sorted(bands.items())],
                   "channels": [{"band": b, "channel": ch, "count": n} for (b,ch),n in channels.most_common(CHANNEL_LIMIT)],
                   "channels_truncated": len(channels)>CHANNEL_LIMIT},
            "attention": attested_top,
            "radio_attention": radio_attention,
            "trend_radio": newest,
            "radio_observation": radio_obs,
            "client_count": client_count}
