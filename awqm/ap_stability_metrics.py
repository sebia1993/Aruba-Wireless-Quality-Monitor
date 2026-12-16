"""Roll up observed UTC intervals, independent starts and completed cycles.

Only discontinuities and judgement changes are journalled. A steady watermark
reuses its counters until a boundary expires or a rolling window clips a span.
"""

DAY = 86400
WINDOWS = {"15m": 900, "30m": 1800, "60m": 3600, "24h": DAY, "7d": 7 * DAY, "30d": 30 * DAY}
_KST = 9 * 3600


def _day(stamp):
    return (stamp + _KST) // DAY


def rollup(tx, row, *, changed=False, entries=None):
    at = row["at"]
    if not changed and row.get("metrics") and at < row["next_metric_at"]:
        return
    # The AP/time index excludes all other APs. RANGE_END rows carry both
    # endpoints, including a start that lies outside the selected window.
    if entries is None:
        entries = tx.rows("events", uid=row["uid"], since=at - 30 * DAY + 1)
    corrected = {e["target"] for e in entries if e["kind"] == "CORRECTION"}
    days = set()
    due = []
    spans = []
    points = []
    for e in entries:
        if e["kind"] == "RANGE_END":
            spans.append((e["start"], e["end"], e["segment"] in corrected))
        elif e["kind"] in ("STATE_DOWN", "STATE_UP", "UPTIME_RESET", "GAP"):
            excluded = e["segment"] in corrected
            points.append((e, excluded))
            d = _day(e["at"])
            if not excluded and e.get("weight") and d >= _day(at) - 6 and e["at"] <= at:
                days.add(d)
                due.append((d + 7) * DAY - _KST)
    if row["state"] == "DOWN":
        spans.append((row["first_down"], row["last_down"], bool(row["common"])))
        due.append(at + 1)
    metrics = {"d7": len(days)}
    for label, seconds in WINDOWS.items():
        cutoff = at - seconds
        totals = dict(
            occurrences=0,
            transitions=0,
            cycles=0,
            gaps=0,
            longest_down=0,
            down_total=0,
            raw_transitions=0,
            raw_cycles=0,
            raw_occurrences=0,
            raw_down_total=0,
        )
        for e, excluded in points:
            if not cutoff < e["at"] <= at:
                continue
            due.append(e["at"] + seconds)
            if e["kind"] == "GAP":
                totals["gaps"] += 1
                continue
            for field, value in (
                ("transitions", e["kind"] in ("STATE_DOWN", "STATE_UP")),
                ("cycles", e.get("cycle", 0)),
                ("occurrences", e.get("weight", 0)),
            ):
                totals["raw_" + field] += value
                if not excluded:
                    totals[field] += value
        for start, end, excluded in spans:
            if end <= cutoff or start >= end:
                continue
            due.append(max(at + 1, start + seconds))
            seconds_down = max(0, min(at, end) - max(start, cutoff))
            totals["raw_down_total"] += seconds_down
            if not excluded:
                totals["down_total"] += seconds_down
                totals["longest_down"] = max(totals["longest_down"], seconds_down)
        metrics[label] = totals
    row["metrics"] = metrics
    row["next_metric_at"] = min(due, default=at + 31 * DAY)


def classify(row, *, correction=False):
    """Compute current risk without inventing evidence during a poll gap."""
    m = row["metrics"]
    hour, day, dates = m["60m"]["occurrences"], m["24h"]["occurrences"], m["d7"]
    reasons = []
    if hour >= 2:
        reasons.append("E60>=2")
    if day >= 3:
        reasons.append("E24>=3")
    if day >= 2 and row.get("additional_evidence") and not row.get("common"):
        reasons.append("E24>=2+EVIDENCE")
    target = "R2" if reasons else "R0"
    if day >= 2:
        reasons.append("E24>=2")
    if dates >= 3:
        reasons.append("D7>=3")
    if reasons and target == "R0":
        target = "R1"
    risk = row["risk"]
    if correction:
        risk = target
    elif row["state"] != "UNKNOWN":
        if target > risk:
            risk = target
        elif row["state"] == "UP":
            stable = row["at"] - row["continuous_since"]
            if risk == "R2" and hour == 0 and day <= 1 and stable >= 12 * 3600:
                risk = "R1"
            elif risk == "R1" and day == 0 and dates <= 1 and stable >= DAY:
                risk = "R0"
    stale = row["severity"] == "stale"
    row.update(
        risk=risk,
        risk_reasons=reasons,
        rapid=m["15m"]["transitions"] >= 4,
        repeat=not stale and (risk != "R0" or m["30m"]["transitions"] >= 4),
        mandatory=not stale
        and (m["60m"]["transitions"] >= 6 or m["24h"]["cycles"] >= 5 or row["recurrence"]),
        watching=risk == "R0" and (day == 1 or m["30m"]["cycles"] == 1),
    )
