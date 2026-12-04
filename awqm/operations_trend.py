"""Read selected WLC/band history in a bounded number of time buckets."""
import json
from contextlib import ExitStack

from .operations_overview import selected_radios
from .storage import day_for


BUCKET_SECONDS = {"15": 60, "60": 60, "180": 180}

_TREND = """
WITH samples AS (
    SELECT radio_id, (observed_at / :step) * :step AS bucket,
        CASE WHEN json_type(payload, '$.utilization') IN ('integer','real')
             AND json_extract(payload, '$.utilization') BETWEEN 0 AND 100
             THEN json_extract(payload, '$.utilization') END AS utilization,
        CASE WHEN json_type(payload, '$.interference') IN ('integer','real')
             AND json_extract(payload, '$.interference') BETWEEN 0 AND 100
             THEN json_extract(payload, '$.interference') END AS interference
    FROM radio_raw
    WHERE radio_id IN (SELECT value FROM json_each(:radios))
      AND observed_at >= :start AND observed_at < :end
      AND json_extract(payload, '$.source') = 'aos8-cli-unvalidated'
      AND coalesce(json_extract(payload, '$.complete'), 1) = 1
      AND (:controller = '' OR json_extract(payload, '$.controller') = :controller)
      AND (:band = '' OR json_extract(payload, '$.band') = :band)
), per_radio AS (
    SELECT bucket, radio_id, avg(utilization) AS u, avg(interference) AS i
    FROM samples GROUP BY bucket, radio_id
)
SELECT bucket, round(avg(u), 2), round(avg(i), 2), count(u), count(i)
FROM per_radio GROUP BY bucket HAVING count(u) + count(i) > 0 ORDER BY bucket
"""


def _committed_versions(core, days):
    core.execute("BEGIN")
    try:
        if core.execute("SELECT 1 FROM pending LIMIT 1").fetchone():
            raise RuntimeError("storage pending")
        return core.execute("SELECT day, revision, retired FROM aggregate_manifest "
                            "WHERE day IN (?, ?) ORDER BY day", days).fetchall()
    finally:
        core.rollback()


def scoped_trend(view, filters):
    minutes = filters["minutes"]
    if minutes not in BUCKET_SECONDS:
        raise ValueError("Unsupported trend window")
    controller, band = filters.get("controller", ""), filters.get("band", "")
    with view.lock:
        meta = view.page(filters.get("q", ""), 1, 1, controller=controller, band=band,
                         freshness=filters.get("freshness", ""), risk_status=filters.get("risk_status", ""))
        now = int(view.clock())
        # Membership policy and freshness refer to the current publication. WLC and band
        # refer to the actual stored sample, including Radios which have since moved.
        radios = [view.index[row["id"]] for row, _, _ in selected_radios(view, filters, meta["available"], now)]
    end = now + 1
    start = max(0, end - int(minutes) * 60)
    step = BUCKET_SECONDS[minutes]
    rows = []
    if radios:
        params = dict(radios=json.dumps(radios), step=step, start=start, end=end, controller=controller, band=band)
        # Every supported bucket divides a KST calendar day exactly. Midnight never
        # splits one bucket across the two possible daily partitions.
        with ExitStack() as stack:
            partitions = []
            days = (day_for(start), day_for(now))
            with view.store.lock:
                core = stack.enter_context(view.store._db(view.store.root / "core.db"))
                versions = _committed_versions(core, days)
                for day in sorted(set(days)):
                    path = view.store._raw_path(day)
                    if not path.is_file():
                        continue
                    db = stack.enter_context(view.store._db(path))
                    # Pin raw WAL snapshots before the relatively expensive aggregation.
                    db.execute("BEGIN")
                    db.execute("SELECT observed_at FROM radio_raw LIMIT 1").fetchone()
                    partitions.append(db)
                # The desktop uses an independent read-only Store. Check its writer
                # completed no cross-partition change between the snapshot pins.
                if versions != _committed_versions(core, days):
                    raise RuntimeError("storage changed")
            for db in partitions:
                for bucket, utilization, interference, u_count, i_count in db.execute(_TREND, params):
                    rows.append({"bucket":max(bucket, start), "utilization_avg":utilization,
                                 "interference_avg":interference, "utilization_radios":u_count,
                                 "interference_radios":i_count})
    return {"start":start, "end":end, "resolution":"scope", "bucket_seconds":step, "rows":rows}
