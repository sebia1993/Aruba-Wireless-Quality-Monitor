"""Aggregate stored Radio observations into a bounded display for operations and NOC."""
from collections import Counter
from heapq import nsmallest

from .diagnostic_view import _quality_visible
from .model import number
from .search_filters import ATTENTION_RISK_STATES, matches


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


def selected_radios(view, filters, available, now):
    """Yield the same public search, freshness and policy population on both boards."""
    query = filters.get("q", "").casefold()
    freshness, risk = filters.get("freshness", ""), filters.get("risk_status", "")
    for row in view.rows:
        if query and not any(query in str(row[k]).casefold() for k in ("ap_name", "controller", "band", "channel", "id")):
            continue
        current = available and row["freshness"] == "observed"
        state = row["risk_status"] if _quality_visible(row, not available, now) else "UNKNOWN"
        if freshness and freshness != ("observed" if current else "stale_or_unconfirmed"):
            continue
        if risk == "attention" and state not in ATTENTION_RISK_STATES:
            continue
        if risk and risk != "attention" and state != risk:
            continue
        yield row, current, state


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
        current_count = assessed_count = 0
        aps, controllers_with_rows = set(), set()
        bands, channels, last = Counter(), Counter(), {}
        utilization_sum, utilization_samples, radio_states = Counter(), Counter(), Counter()
        newest = None
        attention = []
        for row, current, state in selected_radios(view, filters, available, now):
            if not matches(row, controller, band):
                continue
            slot = row["controller"]
            controllers_with_rows.add(slot)
            at = row["observed_at"]
            last[slot] = max(at, last.get(slot, at))
            radio_states[state if current else "stale_or_unconfirmed"] += 1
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
                channel_key = (row["band"], row["channel"])
                channels[channel_key] += 1
                utilization = number(row["utilization"], 0, 100)
                # One stored latest row per physical Radio; a missing metric is not a zero.
                if (physical is not None and utilization is not None and 0 <= now - at <= 90
                        and row["band"] in ("2.4GHz", "5GHz", "6GHz")
                        and type(row["channel"]) is int and row["channel"] > 0):
                    utilization_sum[channel_key] += utilization
                    utilization_samples[channel_key] += 1
            if newest is None or at > newest["observed_at"]:
                newest = {k: row[k] for k in ("id", "ap_name", "band", "controller", "observed_at")}
            if state in PRIORITY:
                attention.append({k: row.get(k) for k in ("id", "ap_name", "band", "controller", "observed_at",
                                                          "risk_status", "incident_id", "quality_score")})

    cluster = meta.get("cluster") or {}
    inventory = {n["controller"]: n for n in cluster.get("nodes", ())}
    timings = {s["id"]: s for s in controller_status}
    ids = sorted(inventory.keys() | timings.keys() | controllers_with_rows)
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
        nodes.append({"id": slot, "controller": slot, "status": timing.get("status") or source_node.get("state") or "unknown",
                      "cpu": source_node.get("cpu"), "memory": (mem.get("data") or {}).get("reported_used_percent"),
                      "last_success_at": latest, "next_due_at": timing.get("next_due_at"),
                      "recent_error": timing.get("recent_error"), "observed_at": source_node.get("observed_at")})
    visible_slots = {n["id"] for n in nodes}
    limited = bool(population_filter or controller)
    expected = meta.get("expected_controllers")
    counted = available and bool(meta.get("coherent_controllers")) and meta.get("mapped_radios") is not None
    association_coverage = meta.get("association_coverage") if available else None
    all_clients_observed = bool(association_coverage and association_coverage == expected)
    total = meta["total"]
    storage = dict(storage or {})
    if capacity:
        count = meta.get("mapped_radios") if available and expected and meta.get("coherent_controllers") == expected else None
        storage.update(capacity.report(count, show_path=show_path))
    return {"source": source, "available": available, "published_at": meta.get("published_at"),
            "storage": storage or {}, "field_validated": False, "total": total, "paused": bool(meta.get("paused")),
            "kpis": {"wlcs": len(ids) if limited or expected is None and ids else expected,
                     "aps": len(aps) if counted else None, "radios": current_count if counted else None,
                     "clients": meta.get("active_clients") if all_clients_observed and not limited else None,
                     "attention": len(attention) if assessed_count else None},
            "scope": "confirmed_physical_aps_and_current_radio_observations",
            "freshness_filter": freshness, "risk_filter": risk,
            "association_coverage": association_coverage, "expected_controllers": expected,
            "coherent_controllers": meta.get("coherent_controllers"),
            "controllers": nodes, "controller_count": len(ids), "controllers_truncated": len(ids)>len(nodes),
            "topology": {"nodes": nodes, "links": _confirmed_links(cluster, now, visible_slots)},
            "load": {key: {**value, "rows": [r for r in value.get("rows", ()) if r.get("controller") in visible_slots]}
                     for key,value in cluster.get("load", {}).items()} if not limited else {},
            "rf": {"bands": [{"band": k, "count": v} for k,v in sorted(bands.items())],
                   "channels": [{"band": b, "channel": ch, "count": n} for (b,ch),n in channels.most_common(CHANNEL_LIMIT)],
                   "channel_utilization": [
                       {"band": b, "channel": ch, "observed": n, "samples": utilization_samples[b, ch],
                        "percent": (round(utilization_sum[b, ch] / utilization_samples[b, ch], 1)
                                    if utilization_samples[b, ch] else None)}
                       for (b, ch), n in channels.most_common(CHANNEL_LIMIT)
                       if b in ("2.4GHz", "5GHz", "6GHz") and type(ch) is int and ch > 0],
                   "states": dict(radio_states),
                   "channels_truncated": len(channels)>CHANNEL_LIMIT},
            "attention": nsmallest(ATTENTION_LIMIT, attention, key=lambda r: (PRIORITY[r["risk_status"]], -r["observed_at"], r["id"])),
            "trend_radio": newest}
