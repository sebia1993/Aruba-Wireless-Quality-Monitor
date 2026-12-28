"""AP stability ledger. One transaction belongs to the existing core.db writer."""

from contextlib import closing, contextmanager
from hashlib import sha256
import json
import sqlite3
from threading import Lock
from uuid import uuid4

from .service_config import safe_path

DEFAULTS = dict(
    enabled=False,
    shadow=True,
    deep=False,
    auto=False,
    retention=False,
    history_days=90,
    evidence_days=30,
    scopes=[],
    tray=False,
)
TABLES = frozenset(
    "identity watermarks coverage observations events incidents inspections "
    "evidence notifications maintenance jobs audit receipts peers retention_runs".split()
)
IMMUTABLE = frozenset(("events", "observations", "audit", "coverage"))
SCHEMA = "ap_stability_schema_version"
POLICY = "ap_stability_policy"


def encode(value):
    return json.dumps(value, allow_nan=False, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def digest(value):
    return sha256(encode(value).encode()).hexdigest()


def _table(name):
    if name not in TABLES:
        raise ValueError("unknown AP ledger")
    return "ap_stability_" + name


def _version(db):
    row = db.execute("SELECT value FROM metadata WHERE key=?", (SCHEMA,)).fetchone()
    if row and row != ("1",):
        raise RuntimeError("unsupported_ap_stability_schema")
    return bool(row)


def _migrate(db):
    for name in sorted(TABLES):
        table = _table(name)
        db.execute(f"""CREATE TABLE {table}(
            key TEXT PRIMARY KEY, at INTEGER NOT NULL, uid TEXT, incident TEXT,
            state TEXT, scope TEXT, payload TEXT NOT NULL)""")
        for column in ("uid", "incident", "state", "scope", "at"):
            fields = "at,key" if column == "at" else column + ",at,key"
            db.execute(f"CREATE INDEX {table}_{column} ON {table}({fields})")
    db.execute("INSERT INTO metadata VALUES(?, '1')", (SCHEMA,))


class Transaction:
    def __init__(self, db):
        self.db = db
        self._settings = None

    def settings(self):
        if self._settings is None:
            row = (
                self.db.execute("SELECT value FROM metadata WHERE key=?", (POLICY,)).fetchone()
                if self.db
                else None
            )
            self._settings = dict(DEFAULTS, scopes=[], version=0, updated_at=0)
            if row:
                self._settings.update(json.loads(row[0]))
        return dict(self._settings)

    def get(self, table, key, default=None):
        if self.db is None:
            return default
        row = self.db.execute(f"SELECT payload FROM {_table(table)} WHERE key=?", (key,)).fetchone()
        return json.loads(row[0]) if row else default

    def rows(
        self,
        table,
        *,
        uid=None,
        incident=None,
        since=None,
        until=None,
        state=None,
        scope=None,
        controller=None,
        include_unowned=False,
        kind=None,
        limit=None,
        reverse=False,
        accept=None,
    ):
        if self.db is None:
            return []
        clauses, values = [], []
        for expr, val in (
            ("uid=", uid),
            ("incident=", incident),
            ("at>=", since),
            ("at<=", until),
            ("state=", state),
            ("scope=", scope),
            ("json_extract(payload, '$.kind')=", kind),
        ):
            if val is not None:
                clauses.append(expr + "?")
                values.append(val)
        if controller is not None:
            owner = "json_extract(payload, '$.controller')"
            clauses.append(f"({owner}=? OR {owner} IS NULL)" if include_unowned else f"{owner}=?")
            values.append(controller)
        sql = f"SELECT payload FROM {_table(table)}"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY at DESC,key DESC" if reverse else " ORDER BY at,key"
        # Legacy evidence and inspections may carry their owner only through
        # a job or incident. Limit accepted records, not the raw UID stream.
        if limit is not None and accept is None:
            sql += " LIMIT ?"
            values.append(limit)
        if accept is None:
            return [json.loads(r[0]) for r in self.db.execute(sql, values)]
        rows = []
        for (payload,) in self.db.execute(sql, values):
            item = json.loads(payload)
            if accept(item):
                rows.append(item)
                if limit is not None and len(rows) == limit:
                    break
        return rows

    def _insert(self, table, key, row, conflict):
        values = [key, row["at"], *(row.get(k) for k in ("uid", "incident", "state", "scope"))]
        values.append(encode(dict(row, key=key)))
        return (
            self.db.execute(
                f"INSERT INTO {_table(table)} VALUES(?,?,?,?,?,?,?) " + conflict, values
            ).rowcount
            == 1
        )

    def add(self, table, key, row):
        return self._insert(table, key, row, "ON CONFLICT(key) DO NOTHING")

    def put(self, table, key, row):
        return self._insert(
            table,
            key,
            row,
            ""
            if table in IMMUTABLE
            else "ON CONFLICT(key) DO UPDATE SET at=excluded.at,uid=excluded.uid,"
            "incident=excluded.incident,state=excluded.state,scope=excluded.scope,payload=excluded.payload",
        )


def _validate(current, changes):
    if not isinstance(changes, dict) or changes.keys() - DEFAULTS.keys():
        raise ValueError("invalid AP settings")
    for key, value in changes.items():
        if type(value) is not type(DEFAULTS[key]):
            raise ValueError("invalid AP setting type")
        if key.endswith("_days") and value <= 0:
            raise ValueError("invalid retention period")
    result = {**current, **changes}
    names, members = set(), set()
    for item in result["scopes"]:
        if not isinstance(item, dict) or set(item) != {
            "site",
            "scope",
            "controllers",
            "skew",
            "uptime_verified",
        }:
            raise ValueError("invalid WLC scope")
        controllers = item["controllers"]
        if (
            not isinstance(controllers, list)
            or not controllers
            or any(
                not isinstance(s, str)
                or not s.strip()
                or len(s) > 128
                or ":" in s
                or not s.isprintable()
                for s in [item["site"], item["scope"], *controllers]
            )
            or item["scope"] in names
            or len(set(controllers)) != len(controllers)
            or members.intersection(controllers)
            or type(item["skew"]) is not int
            or item["skew"] < 0
            or type(item["uptime_verified"]) is not bool
        ):
            raise ValueError("invalid WLC membership")
        names.add(item["scope"])
        members.update(controllers)
    return result


class StabilityStore:
    def __init__(self, store):
        self.store = store
        self.core = store.root / "core.db"
        self.problem = ""
        self._cleanup_lock = Lock()
        self._enabled = None
        self.regular_snapshot = None

    @contextmanager
    def read(self):
        if not self.core.exists():
            yield Transaction(None)
            return
        with self.store._read_db(self.core) as db:
            db.execute("BEGIN")
            try:
                yield Transaction(db if _version(db) else None)
            finally:
                db.rollback()

    @contextmanager
    def write(self):
        with self.store.lock, self.store._db(self.core) as db:
            if not _version(db):
                # Rehearse against a consistent copy first. DDL and feature marker
                # then commit together with the initial mutation, never on GET.
                with closing(sqlite3.connect(":memory:")) as trial:
                    db.backup(trial)
                    _migrate(trial)
                    if trial.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
                        raise RuntimeError("ap_migration_check_failed")
                db.execute("BEGIN IMMEDIATE")
                if not _version(db):
                    _migrate(db)
            else:
                db.execute("BEGIN IMMEDIATE")
            yield Transaction(db)

    @property
    def enabled(self):
        if self.regular_snapshot is not None:
            return False
        if self._enabled is None:
            with self.read() as tx:
                self._enabled = tx.settings()["enabled"]
        return self._enabled

    def preview(self, now, changes=None):
        from .ap_stability_retention import preview

        with self.read() as tx:
            return preview(tx, now, _validate(tx.settings(), {} if changes is None else changes))

    def backup_path(self, name):
        return safe_path(self.store.root.parent, "ap-stability-backups/" + name)

    def backup(self):
        from .maintenance import verified_backup, verify

        name = uuid4().hex
        path = self.backup_path(name)
        verified_backup(self.store, path, include_aggregates=False)
        return dict(name=name, sha256=verify(path)["sha256"]["core.db"])

    def configure(self, changes, *, version, now, actor, reason, preview_token="", request_id=None):
        from .ap_stability_retention import preview

        if (
            type(version) is not int
            or not actor
            or not isinstance(reason, str)
            or not reason.strip()
            or len(reason) > 256
        ):
            raise ValueError("operator, reason and integer version required")
        key = "config:" + digest([actor, request_id]) if request_id else ""
        fingerprint = digest([changes, version, reason])

        def check(tx):
            receipt = tx.get("receipts", key) if key else None
            if receipt:
                if receipt["fingerprint"] != fingerprint:
                    raise RuntimeError("request_conflict")
                return receipt["result"], True
            old = tx.settings()
            if version != old["version"]:
                raise RuntimeError("stale_policy")
            updated = _validate(old, changes)
            shorter = any(updated[k] < old[k] for k in ("history_days", "evidence_days"))
            if (updated["retention"] and not old["retention"]) or shorter:
                if preview_token != preview(tx, now, updated)["token"]:
                    raise ValueError("retention_preview_required")
            return updated, False

        with self.read() as tx:
            updated, replay = check(tx)
            if replay:
                return updated
            old = tx.settings()
        backup = None
        if updated["retention"] and (
            not old["retention"] or any(updated[k] < old[k] for k in ("history_days", "evidence_days"))
        ):
            backup = self.backup()
        with self.write() as tx:
            updated, replay = check(tx)
            if replay:
                return updated
            if updated["enabled"] and (not old["enabled"] or updated["scopes"] != old["scopes"]):
                updated["analysis_since"] = now
            updated.update(version=version + 1, updated_at=now)
            tx.db.execute("INSERT OR REPLACE INTO metadata VALUES(?,?)", (POLICY, encode(updated)))
            if backup:
                tx.db.execute(
                    "INSERT OR REPLACE INTO metadata VALUES('ap_stability_backup',?)", (encode(backup),)
                )
            tx.add(
                "audit",
                uuid4().hex,
                dict(at=now, actor=actor, reason=reason, kind="settings", before=old, after=updated),
            )
            if key:
                tx.add("receipts", key, dict(at=now, result=updated, fingerprint=fingerprint))
            if old["enabled"] and any(
                old[k] != updated[k] for k in ("enabled", "auto", "deep", "shadow", "tray", "scopes")
            ):
                from .ap_stability_actions import cancel_disabled

                cancel_disabled(tx, updated, now)
        self._enabled = updated["enabled"]
        return updated

    def cleanup(self, now, **kwargs):
        from .ap_stability_retention import cleanup

        with self._cleanup_lock:
            return cleanup(self, now, **kwargs)
