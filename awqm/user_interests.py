"""Per-user durable AP/Radio interest targets with dynamic token re-issuance.

Raw client MAC/IP/SSID values are never stored here. Only private Radio IDs
resolved from the authenticated DiagnosticView are persisted, and every read
re-issues the current opaque HMAC token so interests survive service restart
and key rotation without exposing internal storage identifiers.
"""
from contextlib import contextmanager
from pathlib import Path
from threading import Lock
import sqlite3
import time

MAX_PER_USER = 20
MAX_USERS = 200
MAX_LABEL = 160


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
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._db() as c:
            c.execute("""CREATE TABLE IF NOT EXISTS user_interests(
                username TEXT NOT NULL,
                radio_id TEXT NOT NULL,
                label TEXT NOT NULL,
                created_at INTEGER NOT NULL,
                PRIMARY KEY(username, radio_id))""")
            c.execute("""CREATE INDEX IF NOT EXISTS user_interests_by_user
                ON user_interests(username, created_at DESC, radio_id)""")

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

    def list(self, username, view):
        user = self._user(username)
        with self.lock, self._db() as c:
            rows = c.execute("""SELECT radio_id, label, created_at FROM user_interests
                WHERE username=? ORDER BY created_at DESC, radio_id LIMIT ?""",
                (user, MAX_PER_USER)).fetchall()
        items = []
        for radio_id, label, created_at in rows:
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

    def add(self, username, token, view):
        user = self._user(username)
        resolved = view.resolve_radio(token)
        if resolved is None:
            raise InterestRejected("target_not_found", 404)
        radio_id, label = resolved
        label = str(label)[:MAX_LABEL]
        now = int(self.clock())
        with self.lock, self._db() as c:
            exists = c.execute(
                "SELECT 1 FROM user_interests WHERE username=? AND radio_id=?",
                (user, radio_id)).fetchone()
            if exists:
                c.execute(
                    "UPDATE user_interests SET label=? WHERE username=? AND radio_id=?",
                    (label, user, radio_id))
                return {"id": view.token(radio_id), "label": label, "saved": True, "duplicate": True}
            user_count = c.execute(
                "SELECT COUNT(*) FROM user_interests WHERE username=?", (user,)).fetchone()[0]
            if user_count >= MAX_PER_USER:
                raise InterestRejected("interest_limit_reached", 409)
            if user_count == 0:
                distinct_users = c.execute(
                    "SELECT COUNT(DISTINCT username) FROM user_interests").fetchone()[0]
                if distinct_users >= MAX_USERS:
                    raise InterestRejected("interest_store_full", 409)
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
            rows = c.execute(
                "SELECT radio_id FROM user_interests WHERE username=?", (user,)).fetchall()
            target = next((rid for (rid,) in rows if view.token(rid) == token), None)
            if target is None:
                return {"removed": False}
            c.execute(
                "DELETE FROM user_interests WHERE username=? AND radio_id=?",
                (user, target))
        return {"removed": True}
