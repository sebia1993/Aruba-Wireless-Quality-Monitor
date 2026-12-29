"""Bounded historical CL02 comparison receipts in the protected core store.

Receipts are the aggregate result as observed at capture time, not a current
assessment, proof of service recovery or a persisted comparison baseline.
Never read them into live scoring. No automatic eviction or raw IDs.
"""
import hashlib
import json
import shutil
import sqlite3
from contextlib import closing

from .storage import disk_level_with_recovery


class ClusterTransitionArchive:
    MAX_ROWS = 8192
    MAX_PAYLOAD = 16384

    def __init__(self, store):
        if store.mode != "diagnostic":
            raise ValueError("CL02 archive requires diagnostic store")
        self.store = store
        self._last = None
        self._level = "unknown"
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
                self._level = disk_level_with_recovery(self._level, space.free, space.total)
                if self._level == "critical":
                    return "disk_protection"
                if db.execute("SELECT COUNT(*) FROM cl02_comparison_receipts").fetchone()[0] >= self.MAX_ROWS:
                    return "capacity_reached"
                db.execute("INSERT INTO cl02_comparison_receipts VALUES(?,?,?,?)",
                           (digest, end, now, payload))
        # Set only after the transaction and connection successfully close.
        self._last = digest
        return "recorded"



# Aggregate, identity-free historical evidence. This is a disclosure window,
# not authorization to retire any stored evidence or a live scoring input.
HISTORY_DAYS = 365
MAX_QUERY_SECONDS = 30 * 86400
MAX_TIMESTAMP = 253402300799
MAX_PAGE_SIZE = 20
_COVERAGE = ("prior_accepted_radio_count", "current_accepted_radio_count",
             "prior_only_radio_count", "current_only_radio_count",
             "incompatible_radio_count", "ambiguous_radio_count",
             "comparable_radio_count")
_OUTCOMES = ("normal_to_normal", "normal_to_risk", "risk_to_normal", "risk_to_risk")


def _summary(row):
    """Validate stored receipt and project only an explicit numeric allowlist."""
    digest, end, captured, payload = row
    try:
        if (not isinstance(payload, str) or len(payload) > ClusterTransitionArchive.MAX_PAYLOAD
                or hashlib.sha256(payload.encode("ascii")).hexdigest() != digest):
            raise ValueError("receipt integrity")
        doc = json.loads(payload)
        r = doc["comparison"]
        times = [r[k] for k in ("prior_start", "prior_end", "current_start", "current_end")]
        if (type(doc["version"]) is not int or doc["version"] != 1
                or doc["scope"] != "historical_observation_only"
                or r["code"] != "CL02"
                or r["status"] not in ("transition_observation", "comparison_observation")
                or r["verified"] is not False
                or r["cause_assessment"] != "withheld_epoch_change"
                or r["service_impact"] != "unverified"
                or any(type(t) is not int for t in (*times, end, captured, r["valid_until"]))
                or not 0 <= times[0] <= times[1] < times[2] <= times[3] == end <= captured < r["valid_until"] <= MAX_TIMESTAMP):
            raise ValueError("receipt contract")
        def count(value):
            if type(value) is not int or not 0 <= value <= 1000000:
                raise ValueError("receipt count")
            return value
        if r["comparison_coverage"]["scope"] != "accepted_radio_records_only":
            raise ValueError("receipt coverage")
        coverage = {k: count(r["comparison_coverage"][k]) for k in _COVERAGE}
        outcomes = {kind: {k: count(r["comparison_outcomes"][kind][k]) for k in _OUTCOMES}
                    for kind in ("aac_changed", "aac_unchanged")}
        shared = sum(coverage[k] for k in ("incompatible_radio_count", "ambiguous_radio_count",
                                           "comparable_radio_count"))
        if (coverage["prior_accepted_radio_count"] != shared + coverage["prior_only_radio_count"]
                or coverage["current_accepted_radio_count"] != shared + coverage["current_only_radio_count"]
                or sum(sum(c.values()) for c in outcomes.values()) != coverage["comparable_radio_count"]):
            raise ValueError("receipt partitions")
    except (ValueError, KeyError, TypeError, AttributeError, OverflowError, RecursionError):
        raise RuntimeError("CL02 historical evidence unavailable") from None
    return {"code": "CL02", "status": r["status"], "prior_start": times[0],
            "prior_end": times[1], "current_start": times[2], "current_end": end,
            "captured_at": captured, "comparison_coverage": {"scope": "accepted_radio_records_only", **coverage},
            "comparison_outcomes": outcomes, "scope": "historical_observation_only",
            "cause_assessment": "withheld_epoch_change", "service_impact": "unverified",
            "verified": False}


def validate_restore_receipts(db):
    """Validate every historical receipt in an isolated, read-only restore copy.

    A correct file checksum is not proof of a valid receipt. Reuse the
    history query's contract even for records outside its disclosure window.
    Legacy cores without an archive are valid; never create or repair a table.
    Bound the scan by the writer's capacity and never load an oversized payload.
    """
    kind = db.execute(
        "SELECT type FROM sqlite_master WHERE name='cl02_comparison_receipts'"
    ).fetchone()
    if kind is None:
        return
    if kind != ("table",):
        raise ValueError("restore CL02 archive schema invalid")
    try:
        rows = db.execute("""SELECT digest,current_end,captured_at,
            CASE WHEN length(CAST(payload AS BLOB))<=? THEN payload ELSE NULL END
            FROM cl02_comparison_receipts LIMIT ?""",
            (ClusterTransitionArchive.MAX_PAYLOAD, ClusterTransitionArchive.MAX_ROWS + 1))
        for count, row in enumerate(rows, 1):
            if count > ClusterTransitionArchive.MAX_ROWS:
                raise ValueError("restore CL02 archive capacity exceeded")
            try:
                _summary(row)
            except RuntimeError:
                raise ValueError("restore CL02 receipt invalid") from None
    except sqlite3.Error:
        raise ValueError("restore CL02 archive schema invalid") from None


def retention_review(db, backup, now, limit, matched=None):
    """Bounded age/backup review only; never grant permission to retire rows.

    Both capture and observation times must be outside the 365-day window.
    The caller holds the live writer lock and supplies a verified backup
    connection (or None). The oldest sample is not an exhaustive audit.
    """
    if type(now) is not int or not 0 <= now <= MAX_TIMESTAMP or type(limit) is not int or not 1 <= limit <= 31:
        raise ValueError("invalid CL02 retention review")
    result = {"status": "checked", "stored": None,
              "capacity": ClusterTransitionArchive.MAX_ROWS, "aged": None,
              "checked": 0, "outcomes": {}, "truncated": False,
              "retirement_authorized": False}
    try:
        kind = db.execute(
            "SELECT type FROM sqlite_master WHERE name='cl02_comparison_receipts'"
        ).fetchone()
        if kind is None:
            result["status"] = "legacy_no_archive"
            return result
        if kind != ("table",):
            raise ValueError("invalid archive schema")
        cap = ClusterTransitionArchive.MAX_ROWS
        stored = db.execute("""SELECT COUNT(*) FROM
            (SELECT 1 FROM cl02_comparison_receipts LIMIT ?)""", (cap + 1,)).fetchone()[0]
        if stored > cap:
            result["status"] = "capacity_exceeded"
            return result
        cutoff = now - HISTORY_DAYS * 86400
        aged = db.execute("""SELECT COUNT(*) FROM cl02_comparison_receipts
            WHERE current_end<? AND captured_at<?""", (cutoff, cutoff)).fetchone()[0]
        result.update(stored=stored, aged=aged, truncated=aged > limit)
        rows = db.execute("""SELECT digest,current_end,captured_at,
            CASE WHEN length(CAST(payload AS BLOB))<=? THEN payload ELSE NULL END
            FROM cl02_comparison_receipts WHERE current_end<? AND captured_at<?
            ORDER BY current_end,captured_at,digest LIMIT ?""",
            (ClusterTransitionArchive.MAX_PAYLOAD, cutoff, cutoff, limit))
        backup_kind = None
        if backup is not None:
            backup_kind = backup.execute(
                "SELECT type FROM sqlite_master WHERE name='cl02_comparison_receipts'"
            ).fetchone()
        for row in rows:
            try:
                _summary(row)
            except RuntimeError:
                reason = "invalid_receipt"
            else:
                if backup is None:
                    reason = "verified_backup_required"
                elif backup_kind != ("table",):
                    reason = "backup_archive_missing_or_invalid"
                else:
                    saved = backup.execute("""SELECT digest,current_end,captured_at,
                        CASE WHEN length(CAST(payload AS BLOB))<=? THEN payload ELSE NULL END
                        FROM cl02_comparison_receipts WHERE digest=? LIMIT 2""",
                        (ClusterTransitionArchive.MAX_PAYLOAD, row[0])).fetchall()
                    if saved == [row]:
                        reason = "age_and_backup_matched"
                        if matched is not None:
                            matched.append((row[0], row[1], row[2]))
                    else:
                        reason = "backup_receipt_mismatch"
            result["checked"] += 1
            result["outcomes"][reason] = result["outcomes"].get(reason, 0) + 1
    except (ValueError, sqlite3.Error, TypeError):
        # A partial scan cannot be mistaken for an aggregate match.
        result.update(status="unavailable", checked=0, outcomes={}, truncated=False)
    return result


def retire_matched_receipts(db, matched, now):
    """Atomically retire explicitly authorized, backup-matched aged CL02 receipts."""
    outcome = {"retired": 0, "held": {}}
    def hold(reason):
        outcome["held"][reason] = outcome["held"].get(reason, 0) + 1
    if not matched:
        return outcome
    cutoff = now - HISTORY_DAYS * 86400
    for digest_hex, current_end, captured_at in matched:
        if (not isinstance(digest_hex, str) or type(current_end) is not int
                or type(captured_at) is not int or current_end >= cutoff or captured_at >= cutoff):
            hold("not_aged")
            continue
        db.execute("SAVEPOINT awqm_cl02_retire")
        try:
            n = db.execute("""DELETE FROM cl02_comparison_receipts
                WHERE digest=? AND current_end=? AND captured_at=?
                AND current_end<? AND captured_at<?""",
                (digest_hex, current_end, captured_at, cutoff, cutoff)).rowcount
            if n != 1:
                raise ValueError("receipt changed before retirement")
            validate_restore_receipts(db)
        except (ValueError, RuntimeError, sqlite3.Error):
            db.execute("ROLLBACK TO awqm_cl02_retire")
            db.execute("RELEASE awqm_cl02_retire")
            hold("retirement_rolled_back")
            continue
        db.execute("RELEASE awqm_cl02_retire")
        outcome["retired"] += 1
    return outcome


def history_page(store, now, start, end, page=1, size=20):
    """Read an aggregate-only page, never create/migrate an archive on read.

    Time filter is half-open on current_end. Revisions are separate receipts;
    offset pages are not a snapshot and can shift as new receipts arrive.
    """
    if store.mode != "diagnostic":
        raise ValueError("diagnostic store required")
    if type(now) is not int or not 0 <= now < MAX_TIMESTAMP:
        raise RuntimeError("CL02 history clock unavailable")
    if (any(type(v) is not int for v in (start, end, page, size))
            or not 0 <= start < end <= now + 1
            or end - start > MAX_QUERY_SECONDS
            or not 1 <= size <= MAX_PAGE_SIZE
            or not 1 <= page <= ClusterTransitionArchive.MAX_ROWS
            or (page - 1) * size >= ClusterTransitionArchive.MAX_ROWS):
        raise ValueError("invalid CL02 history query")
    floor = max(0, now - HISTORY_DAYS * 86400)
    result = {"available": False, "scope": "historical_observation_only",
              "time_basis": "current_end", "snapshot": False, "disclosure_days": HISTORY_DAYS,
              "disclosure_floor": floor, "disclosure_limited": start < floor,
              "page": page, "size": size, "rows": [], "next_page": None}
    if not store.lock.acquire(blocking=False):
        raise RuntimeError("storage busy")
    try:
        uri = (store.root / "core.db").resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True, timeout=1)) as db:
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='cl02_comparison_receipts'").fetchone() is None:
                return result
            rows = db.execute("""SELECT digest,current_end,captured_at,
                CASE WHEN length(CAST(payload AS BLOB))<=? THEN payload ELSE NULL END
                FROM cl02_comparison_receipts
                WHERE current_end>=? AND current_end<? AND captured_at<=?
                ORDER BY current_end DESC,captured_at DESC,digest DESC LIMIT ? OFFSET ?""",
                (ClusterTransitionArchive.MAX_PAYLOAD, max(start, floor), end, now,
                 size + 1, (page - 1) * size)).fetchall()
        result["available"] = True
        result["rows"] = [_summary(row) for row in rows[:size]]
        if len(rows) > size:
            result["next_page"] = page + 1
        return result
    finally:
        store.lock.release()
