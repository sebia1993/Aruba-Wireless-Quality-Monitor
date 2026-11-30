"""Bounded historical CL02 comparison receipts in the protected core store.

Receipts are the aggregate result as observed at capture time, not a current
assessment, proof of service recovery or a persisted comparison baseline.
Never read them into live scoring. No automatic eviction or raw IDs.
"""
import hashlib
import json
import shutil

from .storage import disk_level


class ClusterTransitionArchive:
    MAX_ROWS = 8192
    MAX_PAYLOAD = 16384

    def __init__(self, store):
        if store.mode != "diagnostic":
            raise ValueError("CL02 archive requires diagnostic store")
        self.store = store
        self._last = None
        with store.lock, store._db(store.root / "core.db") as db:
            db.execute("""CREATE TABLE IF NOT EXISTS cl02_comparison_receipts(
                digest TEXT PRIMARY KEY, current_end INTEGER NOT NULL,
                captured_at INTEGER NOT NULL, payload TEXT NOT NULL)""")
            db.execute("""CREATE INDEX IF NOT EXISTS cl02_receipt_window
                ON cl02_comparison_receipts(current_end)""")

    def record(self, result, now):
        """Append the exact internal aggregate, including changed revisions.

        Called only by the single collection coordinator. Full capacity leaves
        existing evidence untouched; report that the new receipt was not saved.
        Identical cached windows and exact restart replays are idempotent.
        """
        if (result.get("code") != "CL02"
                or result.get("status") not in ("transition_observation", "comparison_observation")
                or result.get("verified") is not False
                or result.get("cause_assessment") != "withheld_epoch_change"
                or result.get("service_impact") != "unverified"):
            raise ValueError("invalid CL02 comparison receipt")
        end = result["current_end"]
        until = result["valid_until"]
        if (type(now) is not int or type(end) is not int or type(until) is not int
                or not 0 <= end <= now < until):
            raise ValueError("invalid CL02 receipt time")
        payload = json.dumps({"version": 1, "scope": "historical_observation_only",
                              "comparison": result}, sort_keys=True,
                             ensure_ascii=True, allow_nan=False, separators=(",", ":"))
        encoded = payload.encode("ascii")
        if len(encoded) > self.MAX_PAYLOAD:
            return "payload_limit"
        digest = hashlib.sha256(encoded).hexdigest()
        if self._last == digest:
            return "recorded"
        with self.store.lock, self.store._db(self.store.root / "core.db") as db:
            existing = db.execute("SELECT payload FROM cl02_comparison_receipts WHERE digest=?",
                                  (digest,)).fetchone()
            if existing is not None:
                if existing[0] != payload:
                    raise ValueError("conflicting CL02 receipt")
            else:
                space = shutil.disk_usage(self.store.root)
                if disk_level(space.free, space.total) == "critical":
                    return "disk_protection"
                if db.execute("SELECT COUNT(*) FROM cl02_comparison_receipts").fetchone()[0] >= self.MAX_ROWS:
                    return "capacity_reached"
                db.execute("INSERT INTO cl02_comparison_receipts VALUES(?,?,?,?)",
                           (digest, end, now, payload))
        # Set only after the transaction and connection successfully close.
        self._last = digest
        return "recorded"
