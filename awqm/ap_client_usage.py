"""Identifier-free presentation of previously scoped AP-detail measurements."""


def client_usage(observation, labels=None, roster=None):
    """Assign view-scoped labels and compute averages from exact server-side deltas."""
    if labels is None:
        labels = {}
    result = []
    for row in observation.get("devices", ()):
        if not row.get("latest_in_scope") or roster is not None and row["device"] not in roster:
            continue
        label = labels.setdefault(row["device"], len(labels) + 1)
        amount, seconds = row.get("total_bytes"), row.get("seconds")
        measured = type(amount) is int and amount >= 0 and type(seconds) is int and seconds > 0
        result.append({
            "label": f"단말 {label:02d}",
            "bytes": str(amount) if measured else None,
            "average_mbps": amount * 8 / (seconds * 1_000_000) if measured else None,
            "seconds": seconds if measured else None,
            **({"ssid":roster[row["device"]]} if roster is not None and isinstance(roster[row["device"]],str) else {}),
        })
    result.sort(key=lambda r: (r["bytes"] is None, -int(r["bytes"] or "0"), r["label"]))
    return {"rows": result, "visible": len(result),
            "measured": sum(r["bytes"] is not None for r in result)}


def ap_summary(target, meta, *, source, available, cache, now):
    """Existing aggregates only. A BSS count is never an SSID unique-device count."""
    current = available and not meta.get("paused")
    radios = []
    for row in target["_radios"]:
        fresh = current and row.get("freshness") == "observed" and row.get("display_fresh")
        radios.append({
            "band": row.get("band"), "channel": row.get("channel"),
            "utilization": row.get("utilization") if fresh else None,
            "interference": row.get("interference") if fresh else None,
            "observed_at": row.get("observed_at"),
            "status": "current" if fresh else "unavailable",
        })
    ssids = {}
    if source == "desktop":
        for row in target["_bsses"]:
            ssid = row.get("ssid")
            if ssid == "":
                key = ("hidden", None)
            elif isinstance(ssid, str) and ssid:
                key = ("named", ssid)
            else:
                continue
            slot = (cache or {}).get("slots", {}).get(row.get("controller"), {})
            receipt=next((src for src in slot.get("sources",()) if src.get("command")=="show ap bss-table"),{})
            at=receipt.get("last_success_at")
            fresh = (current and slot.get("running") is True and not slot.get("stale")
                     and receipt.get("status")=="parsed" and not receipt.get("stale")
                     and type(at) in (int,float) and 0 <= now-at <= 300
                     and row.get("bss_at") and "이전 값" not in row["bss_at"])
            ssids.setdefault(key,set()).add(bool(fresh))
    wired=":".join(target["physical_id"].split(":")[-6:]).lower()
    counts=(cache or {}).get("ssid_counts",{}).get(target["controller"],{}).get(wired,{})
    current_owners={r.get("controller") for r in target["_radios"]
                    if r.get("freshness")=="observed" and r.get("display_fresh")}
    if (current_owners-{target["controller"]} or counts.get("ap_name")!=target["ap_name"]
            or not 0<=now-counts.get("at",0)<=300):
        counts={}
    return {
        "id": target["id"], "summary": True, "source": source,
        "ap_name": target["ap_name"], "controller": target["controller"],
        "status": "current" if current else "unavailable", "identity_verified": True,
        "published_at": meta.get("published_at"), "radios": radios,
        "ssids": [{"kind":kind,"name":name,"clients":counts.get("counts",{}).get("" if kind=="hidden" else name)
                   if flags=={True} else None,
                   "uncertain":counts.get("uncertain",{}).get("" if kind=="hidden" else name) if flags=={True} else None,
                   "status":"observed" if flags=={True} else "partial" if True in flags else "unavailable"}
                  for (kind,name),flags in ssids.items()],
    }


def unique_ssid_counts(inventory, active_aps, bsses, resolved, at):
    """Project only counts from a single complete, deduplicated WLC association table."""
    from collections import Counter, defaultdict
    table, conflicts=resolved
    names=Counter(row["name"] for row in active_aps)
    addresses=Counter(row["ip"] for row in active_aps)
    inventory_names=Counter(row["name"] for row in inventory)
    inventory_ips=Counter(row["ip"] for row in inventory)
    inventory_macs=Counter(row["mac"] for row in inventory)
    local={r["name"]:r for r in active_aps if "A" in r["roles"] and r["ip"]
           and names[r["name"]]==addresses[r["ip"]]==1}
    issued={}
    for row in inventory:
        name,ip,mac=row["name"],row["ip"],row["mac"]
        if (name in local and local[name]["ip"]==ip and mac and
                inventory_names[name]==inventory_ips[ip]==inventory_macs[mac]==1):
            issued[name]=mac.lower()
    bss_keys=defaultdict(set)
    for row in bsses:
        if row["ap_name"] in issued and isinstance(row["ssid"],str) and row.get("bssid"):
            bss_keys[row["ap_name"]].add((row["bssid"],row["ssid"]))
    counts={name:{ssid:0 for _,ssid in keys} for name,keys in bss_keys.items()}
    uncertain=defaultdict(lambda:defaultdict(set))
    for device,row in table.items():  # merge_association_tables already resolves distinct clients
        name,ssid=row["ap_name"],row["ssid"]
        if (row["bssid"],ssid) in bss_keys.get(name,()):
            counts[name][ssid]+=1
        elif name in counts:
            if ssid in counts[name]:
                uncertain[name][ssid].add(device)
            elif ssid is None:
                for label in counts[name]:
                    uncertain[name][label].add(device)
    for device,claims in conflicts.items():
        for row in claims:
            name,ssid=row["ap_name"],row["ssid"]
            if name in counts:
                if ssid in counts[name]:
                    uncertain[name][ssid].add(device)
                elif ssid is None:
                    for label in counts[name]:
                        uncertain[name][label].add(device)
    return {issued[name]: {"ap_name":name,"at":at,
                          "counts":{ssid:None if not n and uncertain[name][ssid] else n for ssid,n in values.items()},
                          "uncertain":{ssid:len(keys) for ssid,keys in uncertain[name].items() if keys}}
            for name,values in counts.items()}
