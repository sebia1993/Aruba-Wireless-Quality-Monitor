"""Independent storage oracle for a full scheduled Radio publication."""


def committed_timestamps(previous, published, snapshot):
    if (not previous or previous.keys() != published.keys()
            or any(published[radio] <= at for radio, at in previous.items())):
        raise ValueError("inventory missing or sample has not advanced")
    rows = snapshot["radios"]
    stored = {row["radio_id"]: row["observed_at"] for row in rows}
    if snapshot["pending_writes"] or len(rows) != len(stored) or stored != published:
        raise ValueError("coordinator and durable samples differ")
    # Every row for a WLC belongs to one radio-summary command response.
    by_wlc = {}
    for row in rows:
        at = row["observed_at"]
        if by_wlc.setdefault(row["controller"], at) != at:
            raise ValueError("incomplete controller poll")
    return by_wlc
