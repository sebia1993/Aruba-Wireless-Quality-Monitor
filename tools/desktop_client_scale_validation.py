"""Measure only the volatile association index on generated Desktop fixtures."""
import gc
import json
from time import perf_counter
import tracemalloc

from awqm.desktop_clients import AssociationIndex, MAX_BYTES, MAX_CONNECTIONS, matches, normalize_mac

APS = 2000


def station(i):
    return "02:00:17:00:%02x:%02x" % divmod(i, 256)


def generated(*, wide=False):
    for i in range(MAX_CONNECTIONS + 1):
        ap = i % APS
        yield dict(ap_name=("가"*248 if wide else "") + f"AP-{ap:05d}",
                   ssid="🔵"*128 if wide else "LAB",
                   bssid="02:ff:43:00:%02x:%02x" % divmod(ap, 256),
                   active=True, authenticated=bool(i % 2), client_mac=station(i))


def verify(*, wide=False, measure=False):
    gc.collect()
    if measure:
        tracemalloc.start()
    try:
        started = perf_counter()
        index = AssociationIndex.build(generated(wide=wide), 1000, 300)
        elapsed = (perf_counter() - started) * 1000
        current, peak = tracemalloc.get_traced_memory() if measure else (None, None)
    finally:
        if measure:
            tracemalloc.stop()
    assert index.partial and 0 < index.used <= MAX_BYTES
    if measure:
        assert current <= peak <= MAX_BYTES, (current, peak)
    if wide:
        assert APS <= index.count < MAX_CONNECTIONS
    else:
        assert index.count == MAX_CONNECTIONS
    assert len(index.entries) == index.count
    labels = set()
    for digest, items in index.entries.items():
        assert type(digest) is bytes and len(digest) == 32
        assert len(items) == 1
        labels.add(items[0][0])
        assert all("02:00:17:" not in value for value in items[0] if isinstance(value, str))
    assert len(labels) == APS
    samples = [station(i) for i in (0, index.count//2, index.count-1, index.count)]
    projections = [matches({"w1": (index, False)}, ["w1"], normalize_mac(mac), 1100) for mac in samples]
    assert all(p["status"] == "partial" for p in projections)
    assert [len(p["rows"]) for p in projections] == [1, 1, 1, 0]
    projected = json.dumps(projections)
    assert "02:00:17:" not in projected and all(normalize_mac(mac) not in projected for mac in samples)
    other = AssociationIndex.build([next(generated(wide=wide))], 1000, 300)
    assert next(iter(other.entries)) not in index.entries
    return dict(aps=len(labels), admitted=index.count, partial=index.partial, estimated_bytes=index.used,
                retained_bytes=current, peak_bytes=peak, elapsed_ms=round(elapsed, 1),
                station_identifiers_in_projection=0, per_index_digest=True)


if __name__ == "__main__":
    report = {}
    for label, wide in (("row_limit", False), ("byte_limit", True)):
        run = verify(wide=wide)
        measured = verify(wide=wide, measure=True)
        report[label] = {**measured, "elapsed_ms": run["elapsed_ms"]}
    print(json.dumps(report, indent=2))
