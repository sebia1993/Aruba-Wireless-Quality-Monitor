"""Per-user durable AP/Radio interest targets with dynamic token re-issuance.

The original Radio table stays readable across upgrades. Physical AP entries
store only a keyed fingerprint of the validated site/physical identity.
"""
from contextlib import contextmanager
from pathlib import Path
from threading import Lock
import sqlite3
import time
import hmac
import secrets

MAX_PER_USER = 20
MAX_USERS = 200
MAX_LABEL = 160

# The separate table keeps AP rows out of older Radio-only readers.
ALL_INTERESTS = """SELECT username, radio_id AS target, label, created_at, 'radios' AS kind FROM user_interests
    UNION ALL SELECT username, fingerprint, NULL, created_at, 'aps' FROM physical_ap_interests"""


def verify_schema(db):
    db.execute("SELECT username,radio_id,label,created_at FROM user_interests LIMIT 0")
    tables = {name for name, in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if {"physical_ap_interests", "interest_key"} & tables:
        db.execute("SELECT username,fingerprint,created_at FROM physical_ap_interests LIMIT 0")
        keys = db.execute("SELECT id,length(secret),typeof(secret) FROM interest_key").fetchall()
        if keys != [(1, 32, "blob")]:
            raise ValueError("invalid physical interest key")


class InterestRejected(ValueError):
    def __init__(self, reason, status=400):
        super().__init__(reason)
        self.reason = reason
        self.status = status


class UserInterests:
    def __init__(self, path, clock=time.time):
        self.path = Path(path)
        self.clock = clock
        self.lock = Lock()
        legacy_install = self.path.is_file()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._db() as c:
            c.execute("BEGIN IMMEDIATE")
            from .release_notice import prepare
            prepare(c, legacy_install)
            c.execute("""CREATE TABLE IF NOT EXISTS user_interests(
                username TEXT NOT NULL,
                radio_id TEXT NOT NULL,
                label TEXT NOT NULL,
                created_at INTEGER NOT NULL,
                PRIMARY KEY(username, radio_id))""")
            c.execute("""CREATE INDEX IF NOT EXISTS user_interests_by_user
                ON user_interests(username, created_at DESC, radio_id)""")
            # Distinguish a genuine pre-AP database from a damaged current one
            # before creating tables or generating a replacement identity key.
            verify_schema(c)
            c.execute("""CREATE TABLE IF NOT EXISTS interest_key(
                id INTEGER PRIMARY KEY CHECK(id=1), secret BLOB NOT NULL CHECK(length(secret)=32))""")
            c.execute("""CREATE TABLE IF NOT EXISTS physical_ap_interests(
                username TEXT NOT NULL, fingerprint TEXT NOT NULL, created_at INTEGER NOT NULL,
                PRIMARY KEY(username, fingerprint))""")
            key = c.execute("SELECT secret FROM interest_key WHERE id=1").fetchone()
            if key is None:
                self._ap_key = secrets.token_bytes(32)
                c.execute("INSERT INTO interest_key VALUES(1,?)", (self._ap_key,))
            else:
                self._ap_key = key[0]

    @contextmanager
    def _db(self):
        c = sqlite3.connect(self.path, timeout=5)
        try:
            c.execute("PRAGMA journal_mode=WAL")
            c.execute("PRAGMA synchronous=FULL")
            c.execute("PRAGMA secure_delete=ON")
            with c:
                yield c
        finally:
            c.close()

    @staticmethod
    def _user(username):
        if not isinstance(username, str) or not 1 <= len(username) <= 128 or username != username.strip():
            raise InterestRejected("invalid_user", 400)
        return username

    def dashboard_release_notice(self, username):
        from .release_notice import claim
        user = self._user(username)
        with self.lock, self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            return claim(db, user)

    def list(self, username, view):
        user = self._user(username)
        with self.lock, self._db() as c:
            rows = c.execute(f"""SELECT target, label, created_at, kind FROM ({ALL_INTERESTS})
                WHERE username=? ORDER BY created_at DESC, kind, target LIMIT ?""",
                (user, MAX_PER_USER)).fetchall()
        aps = {target for target, _, _, kind in rows if kind == "aps"}
        anchors = view.physical_interest_anchors(aps, self.ap_fingerprint) if aps else {}
        items = []
        for radio_id, label, created_at, kind in rows:
            if kind == "aps":
                anchor, label, observed = anchors.get(radio_id, (None, "저장된 물리 AP", False))
                items.append({"id": view.token("physical-ap\0"+radio_id), "kind": kind,
                              "anchor": anchor, "label": label, "created_at": created_at,
                              "currently_published": observed})
                continue
            # Always re-issue the opaque token using the current view key so
            # persisted targets survive service restart / token rotation.
            token = view.token(radio_id)
            items.append({
                "id": token,
                "kind": "radios",
                "label": label,
                "created_at": created_at,
                "currently_published": view.radio_present(radio_id),
            })
        return {"rows": items, "total": len(items), "limit": MAX_PER_USER}

    def ap_fingerprint(self, physical):
        return hmac.digest(self._ap_key, physical.encode("utf-8"), "sha256").hex()

    def add_ap(self, username, group, anchor, view):
        user = self._user(username)
        physical = view.physical_interest_target(anchor)
        if physical is None:
            raise InterestRejected("target_not_found", 404)
        fingerprint = self.ap_fingerprint(physical)
        if group != view.token("physical-ap\0" + fingerprint):
            raise InterestRejected("target_not_found", 404)
        with self.lock, self._db() as c:
            c.execute("BEGIN IMMEDIATE")
            exists = c.execute("SELECT 1 FROM physical_ap_interests WHERE username=? AND fingerprint=?",
                               (user, fingerprint)).fetchone()
            if not exists:
                self._check_capacity(c, user)
                c.execute("INSERT INTO physical_ap_interests VALUES(?,?,?)", (user, fingerprint, int(self.clock())))
        current = view.physical_interest_anchors({fingerprint}, self.ap_fingerprint).get(fingerprint)
        return {"id": group, "saved": True, "duplicate": bool(exists),
                "currently_published": bool(current and current[2])}

    @staticmethod
    def _check_capacity(c, user):
        count = c.execute(f"SELECT COUNT(*) FROM ({ALL_INTERESTS}) WHERE username=?", (user,)).fetchone()[0]
        if count >= MAX_PER_USER:
            raise InterestRejected("interest_limit_reached", 409)
        if not count and c.execute(f"SELECT COUNT(DISTINCT username) FROM ({ALL_INTERESTS})").fetchone()[0] >= MAX_USERS:
            raise InterestRejected("interest_store_full", 409)

    def add(self, username, token, view):
        user = self._user(username)
        resolved = view.resolve_radio(token)
        if resolved is None:
            raise InterestRejected("target_not_found", 404)
        radio_id, label = resolved
        label = str(label)[:MAX_LABEL]
        now = int(self.clock())
        with self.lock, self._db() as c:
            c.execute("BEGIN IMMEDIATE")
            exists = c.execute(
                "SELECT 1 FROM user_interests WHERE username=? AND radio_id=?",
                (user, radio_id)).fetchone()
            if exists:
                c.execute(
                    "UPDATE user_interests SET label=? WHERE username=? AND radio_id=?",
                    (label, user, radio_id))
                return {"id": view.token(radio_id), "label": label, "saved": True, "duplicate": True}
            self._check_capacity(c, user)
            c.execute(
                "INSERT INTO user_interests(username, radio_id, label, created_at) VALUES(?,?,?,?)",
                (user, radio_id, label, now))
        return {"id": view.token(radio_id), "label": label, "saved": True, "duplicate": False}

    def remove(self, username, token, view):
        user = self._user(username)
        if not isinstance(token, str) or len(token) != 32:
            raise InterestRejected("invalid_token", 400)
        # Match against the user's own stored rows by re-issuing each row's
        # current token, so removal works even if the radio is no longer live.
        with self.lock, self._db() as c:
            c.execute("BEGIN IMMEDIATE")
            aps = c.execute("SELECT fingerprint FROM physical_ap_interests WHERE username=?", (user,))
            for fingerprint, in aps:
                if view.token("physical-ap\0"+fingerprint) == token:
                    c.execute("DELETE FROM physical_ap_interests WHERE username=? AND fingerprint=?", (user, fingerprint))
                    return {"removed": True}
            rows = c.execute(
                "SELECT radio_id FROM user_interests WHERE username=?", (user,)).fetchall()
            target = next((rid for (rid,) in rows if view.token(rid) == token), None)
            if target is None:
                return {"removed": False}
            c.execute(
                "DELETE FROM user_interests WHERE username=? AND radio_id=?",
                (user, target))
        return {"removed": True}
