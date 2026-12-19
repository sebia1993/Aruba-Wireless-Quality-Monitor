"""RF repository backed by the owning AWQM Store, not a shared/global database."""
from contextlib import closing, contextmanager
import hashlib
import hmac
import json
import re
import secrets
import sqlite3
from collections import defaultdict

from .cluster import MEMBERSHIP, MEMBERSHIP_MAX_AGE, PEER_ALIGNMENT
from .client_count_aggregation import CLUSTER_CLIENT_MAX_SKEW_SECONDS
from .internal_diagnostics import record_suppressed_exception
from .model import number
from .rf_history import RawHistory
from .rf_identity import Generations
from .rf_membership import Ledger, diagnose_discovery
from .rf_metrics import INTERVAL_PAD, _valid, rankings
from .repeat_rf_aps import rank_repeat_rf_aps
from .rf_observations import observations_with_catalog
from .rf_rollup import ClosedHourReadBudget, Rollups
from .service_config import safe_path
from .operator_hourly_rf import kst_business_hour, kst_day
from .weekly_rf_heatmap import weekly_heatmap, weekly_heatmap_window
from .weekly_rf_comparison import compare_weekly_rf, weekly_comparison_windows

RF_SCHEMA = 1
RF_EXT_SCHEMA = 3
RF_CURRENT_SECONDS = 120
_REPEAT_RF_CATALOG_LIMIT = 16384
_RF_PHYSICAL_AP = re.compile(r"[A-Za-z0-9_.-]{1,64}:(?:[0-9a-f]{2}:){5}[0-9a-f]{2}",re.ASCII)


class RFStore:
    def __init__(self, store):
        self.store = store
        self.path = store.root / "core.db"

    def _exists(self):
        return self.path.is_file()

    @contextmanager
    def _read_db(self):
        """Open a dedicated read-only SQLite handle without contending on store.lock."""
        path = safe_path(self.store.root, "core.db")
        for suffix in ("-wal", "-shm", "-journal"):
            safe_path(self.store.root, "core.db" + suffix)
        with self.store._read_db(path) as db:
            yield db

    def _available(self, db):
        row = db.execute("SELECT value FROM metadata WHERE key='rf_cluster_schema'").fetchone()
        if row is None:
            return False
        if row[0] != str(RF_SCHEMA):
            raise ValueError("unsupported cluster RF schema")
        return True

    @staticmethod
    def _has_table(db, name):
        return bool(db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
        ).fetchone())

    @staticmethod
    def _ensure_extensions(db):
        db.execute("""
            CREATE TABLE IF NOT EXISTS rf_retired_generations_v1 (
                generation TEXT PRIMARY KEY, slot TEXT NOT NULL, retired_at INTEGER NOT NULL
            ) WITHOUT ROWID
        """)
        db.execute("""
            CREATE TABLE IF NOT EXISTS rf_controller_catalog_v1 (
                generation TEXT PRIMARY KEY, slot TEXT NOT NULL,
                first_at INTEGER NOT NULL, last_at INTEGER NOT NULL
            ) WITHOUT ROWID
        """)
        db.execute("""
            CREATE TABLE IF NOT EXISTS rf_radio_catalog_v1 (
                group_id TEXT NOT NULL, radio TEXT NOT NULL, ap_id TEXT NOT NULL,
                ap_name TEXT NOT NULL, radio_slot INTEGER, last_controller TEXT NOT NULL,
                last_at INTEGER NOT NULL,
                PRIMARY KEY (group_id, radio)
            ) WITHOUT ROWID
        """)
        db.execute("""
            CREATE TABLE IF NOT EXISTS rf_discovery_state_v1 (
                slot TEXT PRIMARY KEY, state TEXT NOT NULL, reason TEXT NOT NULL,
                unregistered_peers INTEGER NOT NULL, observed_at INTEGER,
                updated_at INTEGER NOT NULL
            ) WITHOUT ROWID
        """)
        # Supplemental metric with the same scope/retention as its accepted utilization row.
        # Keep the two-metric rollup format and previous app versions compatible.
        db.execute("""
            CREATE TABLE IF NOT EXISTS rf_interference_v1 (
                radio TEXT NOT NULL, sample_key TEXT NOT NULL, value NUMERIC NOT NULL,
                group_id TEXT NOT NULL, band TEXT NOT NULL, sample_at INTEGER NOT NULL,
                conflict INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (radio, sample_key)
            ) WITHOUT ROWID
        """)
        db.execute("""
            CREATE INDEX IF NOT EXISTS rf_interference_peak_v1
            ON rf_interference_v1(group_id,band,value DESC,sample_at,radio,sample_key)
            WHERE conflict=0
        """)
        db.execute("""
            CREATE TRIGGER IF NOT EXISTS rf_prune_interference_v1 AFTER DELETE ON rf_raw_v1
            WHEN OLD.metric='utilization'
            BEGIN
                DELETE FROM rf_interference_v1 WHERE radio=OLD.radio AND sample_key=OLD.sample_key;
            END
        """)
        if db.execute("SELECT 1 FROM metadata WHERE key='rf_proof_salt'").fetchone() is None:
            db.execute("INSERT INTO metadata VALUES(?,?)", ("rf_proof_salt", secrets.token_hex(32)))

    @staticmethod
    def _ensure_client_cohorts(db):
        db.execute("""
            CREATE TABLE IF NOT EXISTS rf_client_cohort_v1 (
                group_id TEXT NOT NULL, roster TEXT NOT NULL, observed_at INTEGER NOT NULL,
                newest_at INTEGER NOT NULL, clients INTEGER NOT NULL, conflict INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY(group_id, roster, observed_at, newest_at)
            ) WITHOUT ROWID
        """)
        db.execute("CREATE INDEX IF NOT EXISTS rf_client_cohort_expiry_v1 ON rf_client_cohort_v1(observed_at)")

    @staticmethod
    def _roster_digest(generations):
        text = json.dumps(sorted(generations), ensure_ascii=True, separators=(",", ":"))
        return hashlib.sha256(text.encode("ascii")).hexdigest()

    def initialize(self):
        """Idempotent additive migration; don't attribute existing samples retroactively."""
        with self.store.lock, self.store._db(self.path) as db:
            db.execute("SAVEPOINT rf_migrate")
            try:
                if not self._available(db):
                    Ledger(db)
                    Generations(db)
                    Rollups(RawHistory(db))
                    self._ensure_extensions(db)
                    db.execute("INSERT INTO metadata VALUES(?,?)", ("rf_cluster_schema", str(RF_SCHEMA)))
                    db.execute("INSERT OR REPLACE INTO metadata VALUES(?,?)", ("rf_cluster_ext", str(RF_EXT_SCHEMA)))
                elif db.execute("SELECT value FROM metadata WHERE key='rf_cluster_ext'").fetchone() != (str(RF_EXT_SCHEMA),):
                    Rollups(RawHistory(db))
                    self._ensure_extensions(db)
                    db.execute("INSERT OR REPLACE INTO metadata VALUES(?,?)", ("rf_cluster_ext", str(RF_EXT_SCHEMA)))
                if not self._has_table(db, "rf_client_cohort_v1"):
                    self._ensure_client_cohorts(db)
            except BaseException:
                db.execute("ROLLBACK TO rf_migrate")
                raise
            finally:
                db.execute("RELEASE rf_migrate")

    def _proof_salt(self, db):
        row = db.execute("SELECT value FROM metadata WHERE key='rf_proof_salt'").fetchone()
        if row is None:
            salt = secrets.token_hex(32)
            db.execute("INSERT INTO metadata VALUES(?,?)", ("rf_proof_salt", salt))
            return salt.encode("ascii")
        return row[0].encode("ascii")

    def generations(self, verified_identities):
        """Use verified, opaque registration evidence before projecting observations."""
        self.initialize()
        with self.store.lock, self.store._db(self.path) as db:
            return Generations(db, initialize=False).reconcile(verified_identities)

    def sync_registrations(self, registrations, *, active_slots=None, now=0):
        """Reconcile controller registrations into opaque generations and persist retirements.

        registrations maps slot -> (host, device_proof). Raw IPs and SSH fingerprints
        are HMAC-keyed with a local store salt before storage in rf_generations_v1.
        Missing entries are only forgotten when active_slots explicitly asserts the
        complete registered set.
        """
        self.initialize()
        now_int = int(now)
        with self.store.lock, self.store._db(self.path) as db:
            db.execute("SAVEPOINT rf_sync_reg")
            try:
                salt = self._proof_salt(db)
                proof_map = {}
                for slot, spec in registrations.items():
                    if isinstance(spec, tuple) and len(spec) == 2:
                        host, device_proof = spec
                        payload = f"rf-gen-v1|{slot}|{host}|{device_proof or ''}".encode("utf-8")
                    else:
                        payload = f"rf-gen-v1|{slot}|{spec}".encode("utf-8")
                    proof_map[slot] = hmac.new(salt, payload, hashlib.sha256).hexdigest()
                instances, retired = Generations(db, initialize=False).reconcile(proof_map)
                retired_set = set(retired)
                if active_slots is not None:
                    active = set(active_slots)
                    removed = db.execute("SELECT slot, generation FROM rf_generations_v1").fetchall()
                    for slot, gen in removed:
                        if slot not in active:
                            db.execute("DELETE FROM rf_generations_v1 WHERE slot=?", (slot,))
                            retired_set.add(gen)
                            db.execute("""
                                INSERT OR IGNORE INTO rf_retired_generations_v1(generation, slot, retired_at)
                                VALUES(?,?,?)
                            """, (gen, slot, now_int))
                for gen in retired:
                    slot_row = db.execute(
                        "SELECT slot FROM rf_controller_catalog_v1 WHERE generation=?", (gen,)
                    ).fetchone()
                    slot_name = slot_row[0] if slot_row else ""
                    db.execute("""
                        INSERT OR IGNORE INTO rf_retired_generations_v1(generation, slot, retired_at)
                        VALUES(?,?,?)
                    """, (gen, slot_name, now_int))
                for slot, gen in instances.items():
                    db.execute("""
                        INSERT INTO rf_controller_catalog_v1(generation, slot, first_at, last_at)
                        VALUES(?,?,?,?)
                        ON CONFLICT(generation) DO UPDATE SET
                            slot=excluded.slot, last_at=MAX(last_at, excluded.last_at)
                    """, (gen, slot, now_int, now_int))
            except BaseException:
                db.execute("ROLLBACK TO rf_sync_reg")
                raise
            finally:
                db.execute("RELEASE rf_sync_reg")
        return instances, retired_set

    def forget_slot(self, slot, *, now=0):
        """Explicitly retire one removed controller slot's active generation."""
        if not self._exists():
            return None
        self.initialize()
        now_int = int(now)
        with self.store.lock, self.store._db(self.path) as db:
            db.execute("SAVEPOINT rf_forget_slot")
            try:
                old = db.execute(
                    "DELETE FROM rf_generations_v1 WHERE slot=? RETURNING generation", (slot,)
                ).fetchone()
                if old:
                    db.execute("""
                        INSERT OR IGNORE INTO rf_retired_generations_v1(generation, slot, retired_at)
                        VALUES(?,?,?)
                    """, (old[0], slot, now_int))
                db.execute("DELETE FROM rf_discovery_state_v1 WHERE slot=?", (slot,))
            except BaseException:
                db.execute("ROLLBACK TO rf_forget_slot")
                raise
            finally:
                db.execute("RELEASE rf_forget_slot")
        return old[0] if old else None

    def ingest(self, *, targets, instances, frames, snapshots, now, aliases=None, labels=None,
               retired=(), identity_only=(), site="default", cluster_client_cohorts=()):
        """The existing collection coordinator supplies verified instance IDs."""
        if set(targets) != set(instances) or len(set(instances.values())) != len(instances):
            raise ValueError("missing or duplicate controller generation")
        generation_targets = {instances[k]: v for k, v in targets.items()}
        gen_to_slot = {gen: slot for slot, gen in instances.items()}
        evidence, details = diagnose_discovery(
            generation_targets,
            {instances[k]: v for k, v in frames.items() if k in instances},
            now,
            {instances[k]: v for k, v in (aliases or {}).items() if k in instances},
        )
        self.initialize()
        now_int = int(now)
        with self.store.lock, self.store._db(self.path) as db:
            db.execute("SAVEPOINT rf_ingest")
            try:
                for slot, gen in instances.items():
                    db.execute("""
                        INSERT INTO rf_controller_catalog_v1(generation, slot, first_at, last_at)
                        VALUES(?,?,?,?)
                        ON CONFLICT(generation) DO UPDATE SET
                            slot=excluded.slot, last_at=MAX(last_at, excluded.last_at)
                    """, (gen, slot, now_int, now_int))
                for gen, info in details.items():
                    slot = gen_to_slot[gen]
                    db.execute("""
                        INSERT INTO rf_discovery_state_v1(slot, state, reason, unregistered_peers, observed_at, updated_at)
                        VALUES(?,?,?,?,?,?)
                        ON CONFLICT(slot) DO UPDATE SET
                            state=excluded.state, reason=excluded.reason,
                            unregistered_peers=excluded.unregistered_peers,
                            observed_at=excluded.observed_at, updated_at=excluded.updated_at
                    """, (slot, info["state"], info["reason"], int(info["unregistered_peers"]),
                          info["observed_at"], now_int))
                persisted_retired = {
                    row[0] for row in db.execute("SELECT generation FROM rf_retired_generations_v1")
                }
                all_retired = set(retired) | persisted_retired
                ledger = Ledger(db, initialize=False)
                groups, ambiguous = ledger.reconcile(evidence.groups, labels, departed=all_retired)
                # Permit identified members without recent membership replies
                # only while other fresh evidence confirms their known grouping.
                latest = self._current(db)
                unsafe = evidence.conflicting.union(*map(set, ambiguous))
                trusted = {
                    gid: {m for m in v["members"] if m not in unsafe}
                    for gid, v in latest.items()
                    if v["last_at"] <= now <= v["last_at"] + MEMBERSHIP_MAX_AGE
                }
                # Current unconfirmed/expired groups never lend history to new samples.
                cohort_unavailable = False
                db.execute("SAVEPOINT rf_optional_client_cohorts")
                try:
                    self._save_client_cohorts(db, groups, trusted, instances, now_int,
                                              cluster_client_cohorts)
                except sqlite3.Error as exc:
                    # An optional client-history write must not lose normal RF evidence.
                    db.execute("ROLLBACK TO rf_optional_client_cohorts")
                    cohort_unavailable = True
                    record_suppressed_exception("rf_cluster.association_cohort", exc)
                finally:
                    db.execute("RELEASE rf_optional_client_cohorts")
                interference = []
                samples, withheld, catalog = observations_with_catalog(
                    trusted, snapshots, instances, ledger.at, site=site, identity_only=identity_only,
                    interference_samples=interference,
                )
                saved = RawHistory(db, initialize=False).save(samples, membership_at=ledger.at)
                if interference:
                    db.executemany("""
                        INSERT INTO rf_interference_v1(radio,sample_key,value,group_id,band,sample_at)
                        SELECT ?,?,?,?,?,? WHERE EXISTS (
                            SELECT 1 FROM rf_raw_v1 r WHERE r.radio=? AND r.sample_key=?
                            AND r.metric='utilization' AND r.group_id=? AND r.band=? AND r.sample_at=? AND r.conflict=0)
                        ON CONFLICT(radio,sample_key) DO UPDATE SET conflict=1
                        WHERE rf_interference_v1.value!=excluded.value AND rf_interference_v1.conflict=0
                    """, (row + (row[0],row[1],*row[3:]) for row in interference))
                if catalog:
                    db.executemany("""
                        INSERT INTO rf_radio_catalog_v1(group_id, radio, ap_id, ap_name, radio_slot, last_controller, last_at)
                        VALUES(?,?,?,?,?,?,?)
                        ON CONFLICT(group_id, radio) DO UPDATE SET
                            ap_id=excluded.ap_id,
                            ap_name=excluded.ap_name,
                            radio_slot=COALESCE(excluded.radio_slot, rf_radio_catalog_v1.radio_slot),
                            last_controller=CASE WHEN excluded.last_at>=rf_radio_catalog_v1.last_at
                                THEN excluded.last_controller ELSE rf_radio_catalog_v1.last_controller END,
                            last_at=MAX(rf_radio_catalog_v1.last_at, excluded.last_at)
                    """, catalog)
                result = {
                    "groups_confirmed": len(groups),
                    "withheld_observations": len(withheld),
                    "ambiguous_groups": len(ambiguous),
                    "unknown_members": len(evidence.unconfirmed),
                    **({"cluster_clients_store_unavailable": True} if cohort_unavailable else {}),
                    **saved,
                }
            except BaseException:
                db.execute("ROLLBACK TO rf_ingest")
                raise
            finally:
                db.execute("RELEASE rf_ingest")
        return result

    def _save_client_cohorts(self, db, groups, trusted, instances, now, cohorts):
        rows = []
        for cohort in cohorts:
            slots = tuple(cohort["members"])
            if (not 2 <= len(slots) <= 64 or len(set(slots)) != len(slots)
                    or slots != tuple(cohort["observed_members"]) or not set(slots) <= instances.keys()):
                continue
            gens = tuple(sorted(instances[slot] for slot in slots))
            group = groups.get(gens)
            at, newest, count = (cohort[key] for key in ("observed_at", "newest_at", "active"))
            if (not group or set(gens) != trusted.get(group)
                    or any(type(value) is not int for value in (at, newest, count))
                    or not 0 <= count <= 2**53-1 or not now-600 <= at <= newest <= now
                    or newest-at > CLUSTER_CLIENT_MAX_SKEW_SECONDS):
                continue
            # A generation must remain in the same recorded membership interval
            # through the *entire* cohort window, not just the two endpoints.
            placeholders = ",".join("?" for _ in gens)
            continuous = db.execute(
                "SELECT COUNT(*) FROM rf_membership_v1 WHERE group_id=? "
                f"AND controller IN ({placeholders}) AND start_at<=? AND (end_at IS NULL OR end_at>?)",
                (group, *gens, at, newest),
            ).fetchone()[0]
            if continuous != len(gens):
                continue
            rows.append((group, self._roster_digest(gens), at, newest, count))
        db.executemany("""
            INSERT INTO rf_client_cohort_v1(group_id, roster, observed_at, newest_at, clients)
            VALUES(?,?,?,?,?) ON CONFLICT(group_id,roster,observed_at,newest_at)
            DO UPDATE SET conflict=1 WHERE rf_client_cohort_v1.clients!=excluded.clients
        """, rows)
        db.execute("DELETE FROM rf_client_cohort_v1 WHERE observed_at<?", (now-172800,))

    def cluster_client_peak(self, group, slots, *, now):
        """Exact rolling 24h peak among aligned, full deduplicated cohorts, not a coverage claim."""
        required = frozenset(slots)
        if len(required) < 2 or not self._exists():
            return None
        with self._read_db() as db:
            if not self._available(db) or not self._has_table(db, "rf_client_cohort_v1"):
                return None
            item = self._current(db).get(group)
            if not item or not 0 <= now-item["last_at"] <= MEMBERSHIP_MAX_AGE:
                return None
            generations = item["members"]
            slot_map = self._controller_slot_map(db)
            active = dict(db.execute("SELECT slot,generation FROM rf_generations_v1"))
            retired = {row[0] for row in db.execute("SELECT generation FROM rf_retired_generations_v1")}
            mapped = {slot_map.get(gen, gen): gen for gen in generations}
            if (set(mapped) != required or len(generations) != len(required)
                    or any(gen in retired or active.get(slot,gen) != gen for slot, gen in mapped.items())):
                return None
            predicate = ("FROM rf_client_cohort_v1 WHERE group_id=? AND roster=? AND conflict=0 "
                         "AND observed_at>=? AND newest_at<=?")
            args = (group, self._roster_digest(generations), now-86400, now)
            result = db.execute("SELECT clients,observed_at,newest_at "+predicate+
                                " ORDER BY clients DESC,observed_at,newest_at LIMIT 1", args).fetchone()
            if not result:
                return None
            samples, first, latest = db.execute(
                "SELECT COUNT(*),MIN(observed_at),MAX(newest_at) "+predicate, args).fetchone()
            return {"clients":result[0], "at":result[1], "newest_at":result[2], "controllers":len(required),
                    "samples":samples, "first_observed_at":first, "last_observed_at":latest,
                    "start":now-86400, "end":now, "basis":"aligned_unique_associations"}

    @staticmethod
    def _current(db):
        result = {}
        for gid, label, last, controller in db.execute("""
            SELECT g.id,g.label,g.last_at,m.controller FROM rf_group_v1 g
            LEFT JOIN rf_membership_v1 m ON m.group_id=g.id AND m.end_at IS NULL
            ORDER BY g.label,g.id,m.controller
        """):
            item = result.setdefault(gid, {"group": gid, "label": label, "last_at": last, "members": []})
            if controller is not None:
                item["members"].append(controller)
        return result

    @classmethod
    def _controller_slot_map(cls, db):
        mapping = {}
        if cls._has_table(db, "rf_controller_catalog_v1"):
            for gen, slot in db.execute("SELECT generation, slot FROM rf_controller_catalog_v1"):
                if slot:
                    mapping[gen] = slot
        if cls._has_table(db, "rf_generations_v1"):
            for slot, gen in db.execute("SELECT slot, generation FROM rf_generations_v1"):
                if slot:
                    mapping[gen] = slot
        if cls._has_table(db, "rf_retired_generations_v1"):
            for gen, slot in db.execute("SELECT generation, slot FROM rf_retired_generations_v1"):
                if slot and gen not in mapping:
                    mapping[gen] = slot
        return mapping

    def controller_slots(self):
        if not self._exists():
            return {}
        with self._read_db() as db:
            if not self._available(db):
                return {}
            return self._controller_slot_map(db)

    def _discovery_states_map(self, db):
        if not self._has_table(db, "rf_discovery_state_v1"):
            return {}
        return {
            slot: {
                "state": state,
                "reason": reason,
                "unregistered_peers": unreg,
                "observed_at": obs_at,
                "updated_at": upd_at,
            }
            for slot, state, reason, unreg, obs_at, upd_at in db.execute("""
                SELECT slot, state, reason, unregistered_peers, observed_at, updated_at
                FROM rf_discovery_state_v1 ORDER BY slot
            """)
        }

    def discovery_states(self):
        if not self._exists():
            return {}
        with self._read_db() as db:
            if not self._available(db):
                return {}
            return self._discovery_states_map(db)

    def groups(self, *, allowed_groups):
        """Leave device-generation internals out of this display projection."""
        if not self._exists():
            return []
        allowed = frozenset(allowed_groups)
        with self._read_db() as db:
            if not self._available(db):
                return []
            return [
                {"group": key, "label": v["label"], "last_at": v["last_at"], "members": len(v["members"])}
                for key, v in self._current(db).items()
                if key in allowed
            ]

    def _group_details_rows(self, db, *, allowed=None, slot_map=None):
        if slot_map is None:
            slot_map = self._controller_slot_map(db)
        current = self._current(db)
        has_summary = self._has_table(db, "rf_rollup_summary_v1")
        has_retired = self._has_table(db, "rf_retired_raw_v1")
        out = []
        for gid, v in current.items():
            if allowed is not None and gid not in allowed:
                continue
            gens = tuple(v["members"])
            slots = tuple(sorted({slot_map.get(g, g) for g in gens}))
            raw_bounds = db.execute(
                "SELECT MIN(sample_at), MAX(sample_at) FROM rf_raw_v1 WHERE group_id=? AND conflict=0",
                (gid,),
            ).fetchone()
            first_at, last_at = raw_bounds if raw_bounds else (None, None)
            if has_summary:
                sum_bounds = db.execute(
                    "SELECT MIN(bucket_at), MAX(bucket_at + step) FROM rf_rollup_summary_v1 WHERE group_id=?",
                    (gid,),
                ).fetchone()
                if sum_bounds and sum_bounds[0] is not None:
                    first_at = sum_bounds[0] if first_at is None else min(first_at, sum_bounds[0])
                if sum_bounds and sum_bounds[1] is not None:
                    last_at = sum_bounds[1] if last_at is None else max(last_at, sum_bounds[1])
            retired_map = {}
            if has_retired:
                for b, cut in db.execute(
                    "SELECT band, retired_before FROM rf_retired_raw_v1 WHERE group_id=?", (gid,)
                ):
                    retired_map[b] = cut
            out.append({
                "group": gid,
                "label": v["label"],
                "last_at": v["last_at"],
                "members": len(gens),
                "member_generations": gens,
                "member_slots": slots,
                "first_sample_at": first_at,
                "last_sample_at": last_at,
                "retired_before": retired_map,
            })
        return out

    def current_rosters(self):
        """Read only membership identities for UI scopes; do not scan telemetry."""
        if not self._exists():
            return []
        with self._read_db() as db:
            if not self._available(db):
                return []
            by_slot = (dict(db.execute("SELECT slot,generation FROM rf_generations_v1"))
                       if self._has_table(db, "rf_generations_v1") else {})
            retired = ({r[0] for r in db.execute("SELECT generation FROM rf_retired_generations_v1")}
                       if self._has_table(db, "rf_retired_generations_v1") else set())
            slot_map = self._controller_slot_map(db)
            out = []
            for gid, item in self._current(db).items():
                members = tuple(item["members"])
                slots = tuple(slot_map.get(gen, gen) for gen in members)
                if any(gen in retired or by_slot.get(slot, gen) != gen
                       for slot, gen in zip(slots, members)):
                    continue
                out.append({"group": gid, "last_at": item["last_at"],
                            "members": len(members), "member_slots": slots})
            return out

    def group_details(self, *, allowed_groups=None):
        """Return confirmed RF group metadata with member slot mapping and sample bounds."""
        if not self._exists():
            return []
        allowed = None if allowed_groups is None else frozenset(allowed_groups)
        with self._read_db() as db:
            if not self._available(db):
                return []
            return self._group_details_rows(db, allowed=allowed)

    def overview_snapshot(self, *, allowed_groups=None):
        """Read confirmed group details, discovery states, and controller slots in one pass."""
        if not self._exists():
            return [], {}, {}
        allowed = None if allowed_groups is None else frozenset(allowed_groups)
        with self._read_db() as db:
            if not self._available(db):
                return [], {}, {}
            slot_map = self._controller_slot_map(db)
            details = self._group_details_rows(db, allowed=allowed, slot_map=slot_map)
            disc = self._discovery_states_map(db)
            return details, disc, slot_map

    def membership_windows(self, group, slots, now):
        """Confirmed membership in the registered generation, never a recycled slot."""
        from .cluster import MEMBERSHIP_MAX_AGE
        if not self._exists():
            return ()
        with self._read_db() as db:
            if not self._available(db):
                return ()
            current = (dict(db.execute("SELECT generation, slot FROM rf_generations_v1"))
                       if self._has_table(db, "rf_generations_v1") else {})
            active_slots = set(current.values())
            retired = ({row[0] for row in db.execute("SELECT generation FROM rf_retired_generations_v1")}
                       if self._has_table(db, "rf_retired_generations_v1") else set())
            for gen, slot in self._controller_slot_map(db).items():
                if slot not in active_slots and gen not in retired:
                    current[gen] = slot
            active = db.execute("""
                SELECT m.controller,m.start_at,COALESCE(m.end_at, g.last_at+?+1)
                FROM rf_membership_v1 m JOIN rf_group_v1 g ON g.id=m.group_id
                WHERE m.group_id=? AND m.start_at<=? ORDER BY m.start_at DESC LIMIT 4097
            """, (MEMBERSHIP_MAX_AGE, group, now)).fetchall()
            if len(active) > 4096:
                return ()
            return tuple((current.get(gen, gen), lo, min(hi, now+1))
                         for gen, lo, hi in active if current.get(gen, gen) in slots)

    def slot_generations(self, group, slot, start, end):
        """Resolve a display slot to controller generations belonging to group in [start, end)."""
        if not self._exists():
            return ()
        with self._read_db() as db:
            if not self._available(db):
                return ()
            slot_map = self._controller_slot_map(db)
            rows = db.execute("""
                SELECT DISTINCT controller FROM rf_membership_v1
                WHERE group_id=? AND start_at<? AND (end_at IS NULL OR end_at>?)
            """, (group, end, start)).fetchall()
            matched = []
            for (gen,) in rows:
                mapped = slot_map.get(gen, gen)
                if mapped == slot or gen == slot:
                    matched.append(gen)
            return tuple(sorted(matched))

    def radio_catalog(self, group):
        if not self._exists():
            return {}
        with self._read_db() as db:
            if not self._available(db) or not self._has_table(db, "rf_radio_catalog_v1"):
                return {}
            slot_map = self._controller_slot_map(db)
            return {
                radio: {
                    "ap_id": ap_id,
                    "ap_name": ap_name,
                    "radio_slot": radio_slot,
                    "last_controller": last_ctrl,
                    "last_slot": slot_map.get(last_ctrl, last_ctrl),
                    "last_at": last_at,
                }
                for radio, ap_id, ap_name, radio_slot, last_ctrl, last_at in db.execute("""
                    SELECT radio, ap_id, ap_name, radio_slot, last_controller, last_at
                    FROM rf_radio_catalog_v1 WHERE group_id=?
                """, (group,))
            }

    def build_bucket(self, *, group, band, bucket, step, watermark, cancel=None):
        with self._read_db() as reader:
            if not self._available(reader):
                return False
            revision = reader.execute("PRAGMA data_version").fetchone()
            prepared = Rollups(RawHistory(reader, initialize=False), initialize=False).prepare(
                group=group, band=band, bucket=bucket, step=step, watermark=watermark, cancel=cancel,
            )
            if prepared is None:
                return False
            with self.store.lock, self.store._db(self.path) as writer:
                # Guard the short publish with an actual SQLite writer reservation.
                writer.execute("BEGIN IMMEDIATE")
                if ((cancel is not None and cancel.is_set())
                        or reader.execute("PRAGMA data_version").fetchone() != revision):
                    return False
                Rollups(RawHistory(writer, initialize=False), initialize=False).publish_prepared(prepared)
                return True

    def maintain_rollups(self, now, *, max_buckets=64, cancel=None):
        """Build closed 5m, 1h, and 1d RF buckets with one short publish at a time."""
        built = {"built_5m": 0, "built_1h": 0, "built_1d": 0, "remaining": 0}
        if not self._exists():
            return built
        watermark = int(now)
        with self._read_db() as db:
            if not self._available(db):
                return built
            needs_upgrade = not self._has_table(db, "rf_rollup_summary_v1")
        if needs_upgrade:
            with self.store.lock, self.store._db(self.path) as db:
                if not self._has_table(db, "rf_rollup_summary_v1"):
                    Rollups(RawHistory(db))
                    self._ensure_extensions(db)
                    db.execute("INSERT OR REPLACE INTO metadata VALUES(?,?)", ("rf_cluster_ext", str(RF_EXT_SCHEMA)))
        with self._read_db() as db:
            scopes = db.execute("SELECT DISTINCT group_id, band FROM rf_raw_v1 ORDER BY group_id, band").fetchall()
        budget = max_buckets
        for group, band in scopes:
            for step, key in ((300, "built_5m"), (3600, "built_1h")):
                limit_ts = (watermark // step) * step
                if limit_ts <= 0:
                    continue
                with self._read_db() as db:
                    needed = db.execute("""
                        WITH needed AS (
                            SELECT DISTINCT (sample_at / ?) * ? AS bucket_at
                            FROM rf_raw_v1 WHERE group_id=? AND band=? AND sample_at<?
                        )
                        SELECT bucket_at FROM needed n
                        WHERE NOT EXISTS (
                            SELECT 1 FROM rf_rollup_v1 r
                            WHERE r.group_id=? AND r.band=? AND r.step=? AND r.bucket_at=n.bucket_at
                        ) OR NOT EXISTS (
                            SELECT 1 FROM rf_rollup_summary_v1 s
                            WHERE s.group_id=? AND s.band=? AND s.step=? AND s.bucket_at=n.bucket_at
                        )
                        ORDER BY bucket_at
                    """, (step, step, group, band, limit_ts, group, band, step, group, band, step)).fetchall()
                for (bucket,) in needed:
                    if cancel is not None and cancel.is_set():
                        built["remaining"] += len(needed)
                        return built
                    if budget <= 0:
                        built["remaining"] += 1
                        continue
                    if self.build_bucket(group=group, band=band, bucket=bucket, step=step,
                                         watermark=watermark, cancel=cancel):
                        built[key] += 1
                    else:
                        built["remaining"] += 1
                    budget -= 1
            day_limit = (watermark // 86400) * 86400
            if day_limit <= 0:
                continue
            with self._read_db() as db:
                hourly_days = db.execute("""
                    SELECT DISTINCT (bucket_at / 86400) * 86400 AS d
                    FROM rf_rollup_summary_v1
                    WHERE group_id=? AND band=? AND step=3600 AND bucket_at<?
                    ORDER BY d
                """, (group, band, day_limit)).fetchall()
                existing_days = {row[0] for row in db.execute("""
                    SELECT bucket_at FROM rf_rollup_summary_v1
                    WHERE group_id=? AND band=? AND step=86400 AND bucket_at<?
                """, (group, band, day_limit))}
            missing_days = [day for (day,) in hourly_days if day not in existing_days]
            for day in missing_days:
                if cancel is not None and cancel.is_set():
                    built["remaining"] += len(missing_days)
                    return built
                if budget <= 0:
                    built["remaining"] += 1
                    continue
                with self.store.lock, self.store._db(self.path) as db:
                    if cancel is not None and cancel.is_set():
                        built["remaining"] += 1
                        return built
                    rollups = Rollups(RawHistory(db, initialize=False), initialize=False)
                    if rollups.build_summary(group=group, band=band, bucket=day, step=86400, watermark=watermark):
                        built["built_1d"] += 1
                budget -= 1
        return built

    def retire_expired(self, now, *, raw_days=7, five_min_days=30, hourly_days=365, backup_db=None):
        """Retire expired RF tiers only after rollups (and optional backup) are verified."""
        result = {"raw_deleted": 0, "rollup_5m_deleted": 0, "rollup_1h_deleted": 0, "held": {}}
        if not self._exists():
            return result
        now_int = int(now)
        raw_cutoff = ((now_int - raw_days * 86400) // 86400) * 86400
        five_min_cutoff = ((now_int - five_min_days * 86400) // 86400) * 86400
        hourly_cutoff = ((now_int - hourly_days * 86400) // 86400) * 86400
        with self.store.lock, self.store._db(self.path) as db:
            if not self._available(db) or not self._has_table(db, "rf_rollup_summary_v1"):
                return result
            raw_hist = RawHistory(db, initialize=False)
            scopes = db.execute(
                "SELECT DISTINCT group_id, band FROM rf_raw_v1 WHERE sample_at<? ORDER BY group_id, band",
                (raw_cutoff,),
            ).fetchall()
            for group, band in scopes:
                scope_key = f"{group}:{band}"
                # Verify every 5m, 1h, and 1d bucket covering raw < raw_cutoff exists
                incomplete = False
                for step, table in ((300, "rf_rollup_v1"), (300, "rf_rollup_summary_v1"),
                                    (3600, "rf_rollup_summary_v1"), (86400, "rf_rollup_summary_v1")):
                    req = {
                        r[0] for r in db.execute("""
                            SELECT DISTINCT (sample_at / ?) * ? FROM rf_raw_v1
                            WHERE group_id=? AND band=? AND sample_at<?
                        """, (step, step, group, band, raw_cutoff))
                    }
                    have = {
                        r[0] for r in db.execute(f"""
                            SELECT bucket_at FROM {table}
                            WHERE group_id=? AND band=? AND step=? AND bucket_at<?
                        """, (group, band, step, raw_cutoff))
                    }
                    if not req <= have:
                        incomplete = True
                        break
                if incomplete:
                    result["held"][scope_key] = "rf_rollups_incomplete"
                    continue
                if backup_db is not None:
                    if not self._has_table(backup_db, "rf_rollup_summary_v1"):
                        result["held"][scope_key] = "rf_backup_schema_missing"
                        continue
                    backup_ok = True
                    for step in (300, 3600, 86400):
                        live_rows = db.execute("""
                            SELECT bucket_at, size, summary FROM rf_rollup_summary_v1
                            WHERE group_id=? AND band=? AND step=? AND bucket_at<?
                            ORDER BY bucket_at
                        """, (group, band, step, raw_cutoff)).fetchall()
                        bak_rows = backup_db.execute("""
                            SELECT bucket_at, size, summary FROM rf_rollup_summary_v1
                            WHERE group_id=? AND band=? AND step=? AND bucket_at<?
                            ORDER BY bucket_at
                        """, (group, band, step, raw_cutoff)).fetchall()
                        if live_rows != bak_rows:
                            backup_ok = False
                            break
                    if not backup_ok:
                        result["held"][scope_key] = "rf_backup_behind"
                        continue
                result["raw_deleted"] += raw_hist.retire_before(group=group, band=band, cutoff=raw_cutoff)

            # Prune expired 5m (>30d) and 1h (>365d) buckets ONLY within retired raw horizon
            # and where coarser rollups (1h/1d) preserve long-range queries.
            db.execute("SAVEPOINT rf_retire_rollups")
            try:
                retired_rows = db.execute(
                    "SELECT group_id, band, retired_before FROM rf_retired_raw_v1"
                ).fetchall() if self._has_table(db, "rf_retired_raw_v1") else []
                for group, band, retired_before in retired_rows:
                    eff_5m = min(five_min_cutoff, retired_before)
                    if eff_5m > 0:
                        del_ev = db.execute("""
                            DELETE FROM rf_rollup_v1
                            WHERE group_id=? AND band=? AND step=300 AND bucket_at+300<=?
                            AND EXISTS (
                                SELECT 1 FROM rf_rollup_summary_v1 s
                                WHERE s.group_id=rf_rollup_v1.group_id AND s.band=rf_rollup_v1.band
                                AND s.step=3600 AND s.bucket_at=(rf_rollup_v1.bucket_at/3600)*3600
                            )
                            AND EXISTS (
                                SELECT 1 FROM rf_rollup_summary_v1 d
                                WHERE d.group_id=rf_rollup_v1.group_id AND d.band=rf_rollup_v1.band
                                AND d.step=86400 AND d.bucket_at=(rf_rollup_v1.bucket_at/86400)*86400
                            )
                        """, (group, band, eff_5m)).rowcount
                        del_sum = db.execute("""
                            DELETE FROM rf_rollup_summary_v1
                            WHERE group_id=? AND band=? AND step=300 AND bucket_at+300<=?
                            AND EXISTS (
                                SELECT 1 FROM rf_rollup_summary_v1 s
                                WHERE s.group_id=rf_rollup_summary_v1.group_id AND s.band=rf_rollup_summary_v1.band
                                AND s.step=3600 AND s.bucket_at=(rf_rollup_summary_v1.bucket_at/3600)*3600
                            )
                            AND EXISTS (
                                SELECT 1 FROM rf_rollup_summary_v1 d
                                WHERE d.group_id=rf_rollup_summary_v1.group_id AND d.band=rf_rollup_summary_v1.band
                                AND d.step=86400 AND d.bucket_at=(rf_rollup_summary_v1.bucket_at/86400)*86400
                            )
                        """, (group, band, eff_5m)).rowcount
                        result["rollup_5m_deleted"] += del_ev + del_sum
                    eff_1h = min(hourly_cutoff, retired_before)
                    if eff_1h > 0:
                        del_1h_ev = db.execute("""
                            DELETE FROM rf_rollup_v1
                            WHERE group_id=? AND band=? AND step=3600 AND bucket_at+3600<=?
                        """, (group, band, eff_1h)).rowcount
                        del_1h_sum = db.execute("""
                            DELETE FROM rf_rollup_summary_v1
                            WHERE group_id=? AND band=? AND step=3600 AND bucket_at+3600<=?
                            AND EXISTS (
                                SELECT 1 FROM rf_rollup_summary_v1 d
                                WHERE d.group_id=rf_rollup_summary_v1.group_id AND d.band=rf_rollup_summary_v1.band
                                AND d.step=86400 AND d.bucket_at=(rf_rollup_summary_v1.bucket_at/86400)*86400
                            )
                        """, (group, band, eff_1h)).rowcount
                        result["rollup_1h_deleted"] += del_1h_ev + del_1h_sum
            except BaseException:
                db.execute("ROLLBACK TO rf_retire_rollups")
                raise
            finally:
                db.execute("RELEASE rf_retire_rollups")
        return result

    def board_metrics(self, *, group, band, now, window=86400, current_enabled=True):
        """Current exact-group metrics and raw historical interference, never inferred from older rows."""
        empty = {"utilization": None, "interference": None, "clients": None, "group_clients": None,
                 "peak_interference": None, "channels": []}
        if not self._exists():
            return empty
        if band not in ("5GHz", "2.4GHz"):
            raise ValueError("invalid RF band")
        with self._read_db() as db:
            if not self._available(db):
                return empty
            db.execute("BEGIN")
            has_interference = self._has_table(db, "rf_interference_v1")
            raw_conflict = """NOT EXISTS (
                SELECT 1 FROM rf_raw_v1 x WHERE x.radio=r.radio AND x.sample_at=r.sample_at
                AND (x.group_id!=r.group_id OR x.controller!=r.controller))"""
            def point(row):
                if row is None:
                    return None
                radio, value, at, channel, generation = row
                return {"radio":radio, "value":value, "at":at, "channel":channel, "generation":generation}
            if has_interference:
                empty["peak_interference"] = point(db.execute(f"""
                    SELECT r.radio,i.value,r.sample_at,r.channel,r.controller
                    FROM rf_interference_v1 i JOIN rf_raw_v1 r
                    ON r.radio=i.radio AND r.sample_key=i.sample_key AND r.metric='utilization'
                    WHERE i.group_id=? AND i.band=? AND i.sample_at>=? AND i.sample_at<=?
                      AND i.conflict=0 AND r.conflict=0 AND {raw_conflict}
                    ORDER BY i.value DESC,i.sample_at,i.radio,i.sample_key LIMIT 1
                """, (group,band,max(0,now+1-window),now)).fetchone())
            if not current_enabled:
                return empty
            before = max(0, now - RF_CURRENT_SECONDS)
            if has_interference:
                link = """LEFT JOIN rf_interference_v1 i ON i.radio=r.radio AND i.sample_key=r.sample_key
                          AND r.metric='utilization' AND i.conflict=0"""
                extra = "i.value"
            else:
                link, extra = "", "NULL"
            members = {x[0] for x in db.execute(
                "SELECT controller FROM rf_membership_v1 WHERE group_id=? AND end_at IS NULL", (group,))}
            rows = db.execute(f"""
                SELECT r.radio,r.value,r.sample_at,r.channel,r.controller,r.metric,{extra}
                FROM rf_raw_v1 r JOIN rf_membership_v1 m
                ON m.controller=r.controller AND m.group_id=r.group_id AND m.start_at<=r.sample_at
                AND m.end_at IS NULL {link}
                WHERE r.group_id=? AND r.band=? AND r.sample_at>=? AND r.sample_at<=?
                AND r.conflict=0 AND {raw_conflict}
                ORDER BY r.sample_at DESC,r.sample_key DESC
            """, (group,band,before,now)).fetchall()
        latest = {}
        for radio, value, at, channel, gen, metric, intr in rows:
            latest.setdefault((radio,metric), (radio,value,at,channel,gen))
            if metric=="utilization":
                latest.setdefault((radio,"interference"), (radio,intr,at,channel,gen))
        def valid(metric, value):
            return type(value) is int and value >= 0 if metric=="clients" else number(value,0,100) is not None
        for metric in ("utilization","interference","clients"):
            values = (v for k,v in latest.items() if k[1]==metric and valid(metric,v[1]))
            empty[metric]=point(min(values,key=lambda v:(-v[1],-v[2],v[0]),default=None))
        channels = defaultdict(int)
        for (radio,metric), row in latest.items():
            if metric=="utilization" and row[3] is not None:
                channels[row[3]]+=1
        empty["channels"] = [{"channel":ch, "count":n} for ch,n in sorted(channels.items())]
        # Only the newest per-member complete round may appear as current.
        # Unknown client counts, stale members, and mixed timestamps are never added as zero.
        latest_util_at = {}
        util_by_round, clients_by_round = defaultdict(set), defaultdict(dict)
        for radio,value,at,_ch,gen,metric,_intr in rows:
            if metric=="utilization":
                latest_util_at.setdefault(gen,at)
                util_by_round[gen,at].add(radio)
            elif metric=="clients" and valid(metric,value):
                clients_by_round[gen,at][radio]=value
        if members and set(latest_util_at)==members:
            times=tuple(latest_util_at.values())
            if max(times)-min(times)<=PEER_ALIGNMENT and all(
                util_by_round[g,at]==clients_by_round[g,at].keys() for g,at in latest_util_at.items()
            ):
                empty["group_clients"]={"value":sum(sum(clients_by_round[k].values()) for k in latest_util_at.items()),
                                        "at":max(times),"members":len(members)}
        return empty

    def interference_rank(self, *, group, band, start, end, now, top, order, controllers=None, channel=None,
                          business_hours=False):
        """Rank currently retained confirmed raw interference (no historic rollup backfill)."""
        rank_by = {"max":"maximum", "mean":"average", "p95":"maximum", "current":"current_rank"}[order]
        constraints = ""
        args = [group,band,start,end]
        if business_hours:
            # Integer arithmetic for nonnegative RF epoch seconds, matching unified 08:00-17:00 KST policy.
            constraints += """ AND ((i.sample_at+32400)/86400+3)%7<5
                               AND (i.sample_at+32400)%86400>=28800
                               AND (i.sample_at+32400)%86400<61200"""
        if channel is not None:
            constraints += " AND r.channel=?"
            args.append(channel)
        if controllers is not None:
            if not controllers:
                return []
            constraints += " AND r.controller IN (" + (",".join("?" for _ in controllers)) + ")"
            args.extend(controllers)
        with self._read_db() as db:
            if not self._has_table(db,"rf_interference_v1"):
                return []
            args.extend((now-RF_CURRENT_SECONDS,now,top))
            values = db.execute(f"""
                WITH valid AS (
                    SELECT r.radio,i.value,r.sample_at,r.channel,r.controller,
                           ROW_NUMBER() OVER(PARTITION BY r.radio ORDER BY i.value DESC,r.sample_at,r.sample_key) AS peak_order,
                           ROW_NUMBER() OVER(PARTITION BY r.radio ORDER BY r.sample_at DESC,r.sample_key DESC) AS latest_order,
                           EXISTS(SELECT 1 FROM rf_membership_v1 m WHERE m.group_id=r.group_id
                             AND m.controller=r.controller AND m.end_at IS NULL AND m.start_at<=r.sample_at) AS still_member
                    FROM rf_interference_v1 i JOIN rf_raw_v1 r ON r.radio=i.radio
                    AND r.sample_key=i.sample_key AND r.metric='utilization'
                    WHERE i.group_id=? AND i.band=? AND i.sample_at>=? AND i.sample_at<?
                    AND i.conflict=0 AND r.conflict=0 {constraints}
                    AND NOT EXISTS (SELECT 1 FROM rf_raw_v1 x
                       WHERE x.radio=r.radio AND x.sample_at=r.sample_at
                       AND (x.group_id!=r.group_id OR x.controller!=r.controller))
                )
                SELECT radio, COUNT(*), MAX(value) AS maximum, AVG(value) AS average,
                       MAX(CASE WHEN latest_order=1 AND still_member AND sample_at BETWEEN ? AND ? THEN value END) AS current_rank,
                       MAX(CASE WHEN peak_order=1 THEN sample_at END),
                       MAX(CASE WHEN peak_order=1 THEN channel END),
                       MAX(CASE WHEN peak_order=1 THEN controller END),
                       MIN(sample_at),MAX(sample_at)
                FROM valid GROUP BY radio
                HAVING {rank_by} IS NOT NULL
                ORDER BY {rank_by} DESC,radio LIMIT ?
            """,args).fetchall()
        return [{"radio":rid,"metric":{"count":count,"current":current,"mean":mean,"max":maximum,
                  "p95":None,"peak":{"at":at,"channel":ch,"controller":gen,"source":"radio_summary"}},
                 "first_at":first,"last_at":last}
                for rid,count,maximum,mean,current,at,ch,gen,first,last in values]

    def _weekly_rf_read_db(self):
        path = self.store._rf_reference_path("core.db")
        return closing(self.store._open_conn(path, read_only=True, read_timeout_ms=150))

    @staticmethod
    def _weekly_rf_inputs(group, registered_slots):
        if (not isinstance(group,str) or not 1 <= len(group) <= 128
                or type(registered_slots) not in (tuple,list,set,frozenset)
                or not 1 <= len(registered_slots) <= 128
                or any(not isinstance(slot,str) or not 1 <= len(slot) <= 64 for slot in registered_slots)):
            raise ValueError("RF group unavailable")
        return tuple(sorted(set(registered_slots)))

    def _weekly_rf_members(self, db, group, slots, endpoint_proofs=None):
        required = ("rf_generations_v1", "rf_membership_v1", "rf_retired_generations_v1")
        if not self._available(db) or not all(self._has_table(db, name) for name in required):
            raise ValueError("RF group unavailable")
        # Only exact currently registered, nonretired generations with an open
        # interval in this group. A display slot never inherits its old owner's samples.
        placeholders = ",".join("?" for _ in slots)
        rows = db.execute(f"""
            SELECT g.generation,m.start_at,g.slot,g.proof_key FROM rf_generations_v1 g
            JOIN rf_membership_v1 m ON m.controller=g.generation
            WHERE g.slot IN ({placeholders}) AND m.group_id=? AND m.end_at IS NULL
              AND NOT EXISTS (SELECT 1 FROM rf_retired_generations_v1 r WHERE r.generation=g.generation)
            ORDER BY g.generation LIMIT 129
        """, (*slots,group)).fetchall()
        if endpoint_proofs is not None:
            salt = db.execute("SELECT value FROM metadata WHERE key='rf_proof_salt'").fetchone()
            if not salt or not isinstance(salt[0],str):
                raise ValueError("RF group unavailable")
            valid = []
            for gen, stamp, slot, saved in rows:
                proof = endpoint_proofs.get(slot)
                if not proof or not isinstance(saved,str):
                    continue
                host, fingerprint = proof
                payload = f"rf-gen-v1|{slot}|{host}|{fingerprint}".encode("utf-8")
                expected = hmac.new(salt[0].encode("ascii"), payload, hashlib.sha256).hexdigest()
                if fingerprint and hmac.compare_digest(saved,expected):
                    valid.append((gen,stamp,slot,saved))
            rows = valid
        scope = tuple((gen,stamp) for gen,stamp,_,_ in rows)
        if (not scope or len(scope) > len(slots)
                or len({key for key,_ in scope}) != len(scope)
                or any(not isinstance(gen,str) or not 1 <= len(gen) <= 192
                       or type(stamp) is not int or stamp<0 for gen,stamp in scope)):
            raise ValueError("RF group unavailable")
        return scope

    def weekly_rf_scope(self, group, registered_slots, *, endpoint_proofs=None):
        """Internal exact generation proof for an authenticated weekly request/cache."""
        slots = self._weekly_rf_inputs(group, registered_slots)
        if not self._exists():
            raise ValueError("RF group unavailable")
        with self._weekly_rf_read_db() as db:
            return self._weekly_rf_members(db, group, slots, endpoint_proofs)

    def weekly_rf_heatmap(self, *, group, band, now, registered_slots, issued_scope, threshold=75, business_hours=False, endpoint_proofs=None):
        slots = self._weekly_rf_inputs(group, registered_slots)
        start, end = weekly_heatmap_window(now)
        if band not in ("5GHz","2.4GHz") or type(business_hours) is not bool or not self._exists():
            raise ValueError("invalid weekly RF request")
        with self._weekly_rf_read_db() as db:
            db.execute("BEGIN")  # Read-only snapshot binds scope and rollup rows.
            scope = self._weekly_rf_members(db, group, slots, endpoint_proofs)
            if scope != issued_scope:
                raise ValueError("weekly RF scope changed")
            scope_by_hour = {at: tuple(gen for gen, since in scope if since <= at)
                             for at in range(start,end,3600)}
            rows = Rollups(RawHistory(db,initialize=False),initialize=False).closed_hour_coverage(
                group=group,band=band,start=start,end=end,admitted_hours=scope_by_hour,threshold=threshold,
            )
        self._recheck_weekly_rf_scope(group, slots, scope, endpoint_proofs)
        return weekly_heatmap(now, rows, business_hours=business_hours)

    def _recheck_weekly_rf_scope(self, group, slots, scope, endpoint_proofs):
        # Revoke a just-reassigned cohort instead of publishing an old snapshot.
        try:
            current = self.weekly_rf_scope(group, slots, endpoint_proofs=endpoint_proofs)
        except ValueError:
            raise ValueError("weekly RF scope changed") from None
        if current != scope:
            raise ValueError("weekly RF scope changed")

    def weekly_rf_comparison(self, *, group, band, now, registered_slots, issued_scope,
                             threshold=75, business_hours=False, endpoint_proofs=None):
        """Read both calendar ranges in one authorized snapshot and decode budget."""
        slots = self._weekly_rf_inputs(group, registered_slots)
        (start,end),(prior,prior_end) = weekly_comparison_windows(now)
        if (band not in ("5GHz","2.4GHz") or type(business_hours) is not bool
                or number(threshold,0,100) is None or not self._exists()):
            raise ValueError("invalid weekly RF request")
        offset = start-prior
        with self._weekly_rf_read_db() as db:
            db.execute("BEGIN")
            scope = self._weekly_rf_members(db, group, slots, endpoint_proofs)
            if scope != issued_scope:
                raise ValueError("weekly RF scope changed")
            common = {}
            for at in range(start,end,3600):
                day = kst_day(at)
                if business_hours and not kst_business_hour(day,(at-day)//3600):
                    continue
                # Current-only owners never inflate this week's side. Both
                # reads need the exact same continuously admitted members.
                owners = tuple(gen for gen,since in scope if since<=at-offset)
                if owners:
                    common[at] = owners
            rows, history = (), ()
            if common:
                roll = Rollups(RawHistory(db,initialize=False),initialize=False)
                budget = ClosedHourReadBudget()
                rows = roll.closed_hour_coverage(group=group,band=band,start=start,end=end,
                                                  admitted_hours=common,threshold=threshold,read_budget=budget)
                history = roll.closed_hour_coverage(group=group,band=band,start=prior,end=prior_end,
                                                     admitted_hours={at-offset:owners for at,owners in common.items()},
                                                     threshold=threshold,read_budget=budget)
        self._recheck_weekly_rf_scope(group, slots, scope, endpoint_proofs)
        return compare_weekly_rf(now,rows,history,business_hours=business_hours)

    def weekly_rf_recurrent_aps(self, *, group, band, now, registered_slots, issued_scope,
                                threshold=75, business_hours=False, endpoint_proofs=None):
        """Rank the same proven physical AP across closed group-specific Radio hours."""
        slots = self._weekly_rf_inputs(group, registered_slots)
        start,end = weekly_heatmap_window(now)
        if (band not in ("5GHz","2.4GHz") or type(business_hours) is not bool
                or number(threshold,0,100) is None or not self._exists()):
            raise ValueError("invalid weekly RF request")
        with self._weekly_rf_read_db() as db:
            db.execute("BEGIN")
            scope = self._weekly_rf_members(db,group,slots,endpoint_proofs)
            if scope != issued_scope:
                raise ValueError("weekly RF scope changed")
            owners_now = frozenset(gen for gen,_ in scope)
            catalog, capacity = {}, False
            if self._has_table(db, "rf_radio_catalog_v1"):
                rows = db.execute("""
                    SELECT substr(radio,1,193),substr(ap_id,1,161),substr(ap_name,1,129),
                           radio_slot,substr(last_controller,1,193),last_at
                    FROM rf_radio_catalog_v1 WHERE group_id=? ORDER BY radio LIMIT ?
                """, (group,_REPEAT_RF_CATALOG_LIMIT+1))
                for i,(rid,ap,name,slot,generation,at) in enumerate(rows):
                    if i == _REPEAT_RF_CATALOG_LIMIT:
                        capacity = True
                        break
                    if (generation in owners_now and isinstance(ap,str) and _RF_PHYSICAL_AP.fullmatch(ap)
                            and type(slot) is int and 0<=slot<=255 and rid==f"{ap}:{slot}"
                            and type(at) is int and start<=at<=now
                            and isinstance(name,str) and 1<=len(name.strip())<=128 and len(name)<=128
                            and not any(ord(c)<32 or 127<=ord(c)<160 for c in name)):
                        catalog[rid] = (ap,name,generation,at)

            def project(at, owners, coverage):
                samples = []
                for rid,observed,congested in coverage:
                    record = catalog.get(rid)
                    if (record is None or record[2] not in owners or record[3]<at):
                        return None  # Unattributed positive evidence makes the hour unverifiable.
                    samples.append((record[0],rid,record[1],observed,congested))
                return samples

            hours = {}
            for at in range(start,end,3600):
                day = kst_day(at)
                if not business_hours or kst_business_hour(day,(at-day)//3600):
                    hours[at] = tuple(gen for gen,since in scope if since<=at)
            available = () if capacity else Rollups(
                RawHistory(db,initialize=False),initialize=False,
            ).project_closed_hours(group=group,band=band,start=start,end=end,
                                   admitted_hours=hours,threshold=threshold,projector=project)
            result = rank_repeat_rf_aps(now,available,business_hours=business_hours)
            if capacity:
                result.update(status="capacity",candidate_count=None,rows=[])
        self._recheck_weekly_rf_scope(group,slots,scope,endpoint_proofs)
        return result

    def rank(self, *, group, allowed_groups, band, start, end, max_step=86400, historical_members=False, **options):
        """No implicit 'all groups'; caller provides authorized groups for this store."""
        if group not in allowed_groups or not self._exists():
            raise ValueError("RF group unavailable")
        with self._read_db() as db:
            if not self._available(db) or not db.execute("SELECT 1 FROM rf_group_v1 WHERE id=?", (group,)).fetchone():
                raise ValueError("RF group unavailable")
            if historical_members:
                history = db.execute("""
                    SELECT controller,start_at,end_at FROM rf_membership_v1 WHERE group_id=?
                    AND start_at<? AND (end_at IS NULL OR end_at>?)
                """, (group,end,start)).fetchall()
                options["members_at"] = lambda at: {gen for gen,frm,to in history if frm<=at and (to is None or at<to)}
            return Rollups(RawHistory(db, initialize=False), initialize=False).rank(
                group=group, band=band, start=start, end=end, max_step=max_step, **options
            )

    def radio_detail(self, *, group, allowed_groups, radio, band, start, end,
                     threshold=75, pairing_seconds=30, freshness_seconds=120, allowed_slots=None):
        """Return single-group physical Radio detail, dual-metric series, gaps, and transitions."""
        if group not in allowed_groups or not self._exists():
            raise ValueError("RF group unavailable")
        if not radio or band not in ("5GHz", "2.4GHz") or type(start) is not int or type(end) is not int or start >= end:
            raise ValueError("invalid RF radio query")
        with self._read_db() as db:
            if not self._available(db) or not db.execute("SELECT 1 FROM rf_group_v1 WHERE id=?", (group,)).fetchone():
                raise ValueError("RF group unavailable")
            slot_map = self._controller_slot_map(db)
            cat_row = None
            if self._has_table(db, "rf_radio_catalog_v1"):
                cat_row = db.execute("""
                    SELECT ap_id, ap_name, radio_slot, last_controller, last_at
                    FROM rf_radio_catalog_v1 WHERE group_id=? AND radio=?
                """, (group, radio)).fetchone()
            rollups = Rollups(RawHistory(db, initialize=False), initialize=False)
            rows = rollups.read_radio_samples(group=group, band=band, radio=radio, start=start, end=end)
            if allowed_slots is not None:
                rows = [r for r in rows if slot_map.get(r.controller, r.controller) in allowed_slots]
                if not rows:
                    raise LookupError("RF radio unavailable in selected scope")
                if cat_row and slot_map.get(cat_row[3], cat_row[3]) not in allowed_slots:
                    cat_row = None
            if cat_row is None and not rows:
                in_group = db.execute(
                    "SELECT 1 FROM rf_raw_v1 WHERE radio=? AND group_id=? LIMIT 1", (radio, group)
                ).fetchone()
                if not in_group:
                    raise LookupError("RF radio unavailable")
            ranked = rankings(
                rows, group=group, band=band, start=start, end=end, top=10, order="max",
                threshold=threshold, pairing_seconds=pairing_seconds, freshness_seconds=freshness_seconds,
            )
            entry = None
            if ranked["utilization"]:
                entry = ranked["utilization"][0]
            elif ranked["clients"]:
                entry = ranked["clients"][0]
            else:
                empty_m = {"count": 0, "current": None, "max": None, "mean": None, "p95": None, "peak": None}
                entry = {
                    "radio": radio, "utilization": dict(empty_m), "clients": dict(empty_m),
                    "observed_seconds": 0, "congested_seconds": 0,
                }
            util_pts = sorted(
                (r for r in rows if r.metric == "utilization" and start <= r.at < end),
                key=lambda s: (s.at, s.key),
            )
            cli_pts = sorted(
                (r for r in rows if r.metric == "clients" and start <= r.at < end),
                key=lambda s: (s.at, s.key),
            )
            gaps = []
            transitions = []
            for a, b in zip(util_pts, util_pts[1:]):
                gap = b.at - a.at
                if not _valid(a) or not _valid(b):
                    gaps.append({"start": a.at, "end": b.at, "duration": gap, "reason": "invalid_or_missing_value"})
                elif gap > 2 * a.expected_interval or gap > INTERVAL_PAD:
                    gaps.append({"start": a.at, "end": b.at, "duration": gap, "reason": "collection_gap"})
                if _valid(a) and _valid(b):
                    if a.controller != b.controller:
                        transitions.append({
                            "at": b.at, "kind": "controller",
                            "from": slot_map.get(a.controller, a.controller),
                            "to": slot_map.get(b.controller, b.controller),
                        })
                    if a.channel != b.channel:
                        transitions.append({"at": b.at, "kind": "channel", "from": a.channel, "to": b.channel})
                    if a.epoch != b.epoch:
                        transitions.append({"at": b.at, "kind": "epoch", "from": a.epoch, "to": b.epoch})
            retired = rollups.raw.retired_before(group, band)
            retired_notice = None
            if retired is not None and start < retired:
                retired_notice = "raw_retired_within_window"
            return {
                "group": group,
                "band": band,
                "start": start,
                "end": end,
                "threshold": threshold,
                "radio": radio,
                "catalog": None if cat_row is None else {
                    "ap_id": cat_row[0], "ap_name": cat_row[1], "radio_slot": cat_row[2],
                    "last_slot": slot_map.get(cat_row[3], cat_row[3]), "last_at": cat_row[4],
                },
                "summary": entry,
                "series": {
                    "utilization": [
                        {
                            "at": r.at, "value": r.value if _valid(r) else None,
                            "channel": r.channel, "controller": slot_map.get(r.controller, r.controller),
                            "epoch": r.epoch, "source": r.source, "expected_interval": r.expected_interval,
                        }
                        for r in util_pts
                    ],
                    "clients": [
                        {
                            "at": r.at, "value": r.value if _valid(r) else None,
                            "channel": r.channel, "controller": slot_map.get(r.controller, r.controller),
                            "epoch": r.epoch, "source": r.source, "expected_interval": r.expected_interval,
                        }
                        for r in cli_pts
                    ],
                },
                "gaps": gaps,
                "transitions": transitions,
                "retired_notice": retired_notice,
            }


class RFCollector:
    """Change-gated live adapter from Engine frames into RFStore with zero extra SSH."""

    def __init__(self, store, targets, *, site="default", aliases=None, proof_provider=None):
        self.rf = RFStore(store)
        self.targets = dict(targets)
        self.site = site
        self.aliases = dict(aliases or {})
        self.proof_provider = proof_provider
        self._last_sig = None
        self._last_result = None
        self._active_initialized = self._has_existing_schema()

    def _has_existing_schema(self):
        if not self.rf._exists():
            return False
        try:
            with self.rf._read_db() as db:
                return self.rf._available(db)
        except (sqlite3.Error, OSError, ValueError):
            return False

    def _resolve_proof(self, slot, ip, workers=None):
        if workers is not None:
            worker = workers.get(slot)
            session = getattr(worker, "session", None) if worker is not None else None
            if session is not None:
                for candidate in (
                    getattr(session, "host_key_fingerprint", None),
                    getattr(getattr(session, "source", None), "host_key_fingerprint", None),
                    getattr(getattr(session, "transport", None), "host_key_fingerprint", None),
                ):
                    if isinstance(candidate, str) and candidate:
                        return candidate
        if self.proof_provider is not None:
            try:
                proof = self.proof_provider(slot, ip)
                if isinstance(proof, str) and proof:
                    return proof
            except Exception:
                pass
        return ""

    def sync(self, *, workers=None, active_slots=None, now=0):
        """Reconcile controller registration generations; retire removed/changed slots."""
        if not self._active_initialized and not self.targets:
            return {}, set()
        if not self._active_initialized and active_slots is not None and not self.rf._exists():
            return {}, set()
        regs = {slot: (ip, self._resolve_proof(slot, ip, workers)) for slot, ip in self.targets.items()}
        instances, retired = self.rf.sync_registrations(regs, active_slots=active_slots, now=now)
        self._active_initialized = True
        return instances, retired

    def observe(self, *, cluster_frames, active_snapshots, identity_snapshots, workers, now,
                cluster_client_cohorts=()):
        any_mem = False
        mem_sig = []
        for slot in sorted(self.targets):
            reading = (cluster_frames.get(slot) or {}).get("readings", {}).get(MEMBERSHIP)
            if reading is not None:
                any_mem = True
                data_len = len(reading.data) if reading.data is not None else 0
                mem_sig.append((slot, reading.status, reading.observed_at, data_len))
            else:
                mem_sig.append((slot, None, None, 0))
        if not any_mem and not self._active_initialized:
            return None
        regs = {slot: (ip, self._resolve_proof(slot, ip, workers)) for slot, ip in self.targets.items()}
        reg_sig = tuple(sorted(regs.items()))
        snap_sig = tuple(sorted(
            (s.controller, s.observed_at, s.anchor_at, len(s.radios))
            for s in active_snapshots
        ))
        id_sig = tuple(sorted(
            (s.controller, s.observed_at, s.anchor_at)
            for s in identity_snapshots
        ))
        cohort_sig = tuple((c["members"], c["observed_members"], c["observed_at"], c["newest_at"],
                            c["active"]) for c in cluster_client_cohorts)
        sig = (reg_sig, tuple(mem_sig), snap_sig, id_sig, cohort_sig)
        if sig == self._last_sig:
            return self._last_result
        instances, retired = self.rf.sync_registrations(regs, active_slots=set(self.targets), now=now)
        result = self.rf.ingest(
            targets=self.targets,
            instances=instances,
            frames=cluster_frames,
            snapshots=active_snapshots,
            now=now,
            aliases=self.aliases,
            retired=retired,
            identity_only=identity_snapshots,
            site=self.site, cluster_client_cohorts=cluster_client_cohorts,
        )
        self._active_initialized = True
        self._last_sig = sig
        self._last_result = result
        return result
