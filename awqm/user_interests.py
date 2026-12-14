"""Per-user durable AP/Radio interest targets with dynamic token re-issuance.

The original Radio table stays readable across upgrades. Physical AP entries
store only a keyed fingerprint of the validated site/physical identity.
"""
from contextlib import contextmanager
from pathlib import Path
from threading import Lock
import sqlite3
import ipaddress
import json
import re
import time
import hmac
import secrets

from . import ap_alias_backup as alias_backup
from . import ap_pin_backup as pin_backup

MAX_PER_USER = 20
MAX_USERS = 200
MAX_LABEL = 160
MAX_AP_ALIASES_PER_USER = alias_backup.MAX_AP_ALIASES_PER_USER

# The separate table keeps AP rows out of older Radio-only readers.
ALL_INTERESTS = """SELECT username, radio_id AS target, label, created_at, 'radios' AS kind FROM user_interests
    UNION ALL SELECT username, fingerprint, NULL, created_at, 'aps' FROM physical_ap_interests"""


def verify_schema(db):
    db.execute("SELECT username,radio_id,label,created_at FROM user_interests LIMIT 0")
    tables = {name for name, in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "physical_ap_aliases" in tables:
        db.execute("SELECT username,fingerprint,label FROM physical_ap_aliases LIMIT 0")
    if {"physical_ap_interests", "interest_key", "physical_ap_aliases"} & tables:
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
            c.execute("""CREATE TABLE IF NOT EXISTS physical_ap_aliases(
                username TEXT NOT NULL, fingerprint TEXT NOT NULL, label TEXT NOT NULL,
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
                anchor, label, observed, controller = anchors.get(radio_id, (None, "저장된 물리 AP", False, None))
                items.append({"id": view.token("physical-ap\0"+radio_id), "kind": kind,
                              "anchor": anchor, "label": label, "created_at": created_at,
                              "currently_published": observed, "controller": controller})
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

    def ap_note_id(self, username, physical):
        """Non-grant reference only for a caller-verified physical AP."""
        user = self._user(username)
        if not isinstance(physical, str) or not 1 <= len(physical) <= 192 or not physical.isprintable():
            return None
        binding = json.dumps([user, physical], ensure_ascii=True, separators=(",", ":"))
        return hmac.digest(self._ap_key, ("operator-ap-note-v1\0" + binding).encode("ascii"), "sha256").hex()[:32]

    def wlc_note_id(self, username, slot, endpoint, host_proof):
        """A display-only stable key; never a credential or lookup grant."""
        user = self._user(username)
        if (not isinstance(slot, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", slot)
                or not isinstance(host_proof, str) or not 1 <= len(host_proof) <= 512
                or not host_proof.isascii() or not host_proof.isprintable()
                or not isinstance(endpoint, str) or "%" in endpoint):
            return None
        try:
            address = str(ipaddress.ip_address(endpoint))
        except ValueError:
            return None
        binding = json.dumps([user, slot, address, host_proof], ensure_ascii=True, separators=(",", ":"))
        return hmac.digest(self._ap_key, ("operator-wlc-note-v1\0" + binding).encode("ascii"), "sha256").hex()[:32]

    @staticmethod
    def _alias_label(value):
        try:
            return alias_backup.alias_label(value, allow_clear=True)
        except ValueError:
            raise InterestRejected("invalid_ap_alias") from None

    def _alias_fingerprint(self, user, physical):
        if type(physical) is not str or not 1 <= len(physical) <= 192 or not physical.isprintable():
            return None
        binding = json.dumps([user, physical], ensure_ascii=True, separators=(",", ":"))
        return hmac.digest(self._ap_key, ("operator-ap-alias-v1\0" + binding).encode("ascii"), "sha256").hex()

    def desktop_location_backup_ref(self, physical):
        if type(physical) is not str or not 1 <= len(physical) <= 192 or not physical.isprintable():
            return None
        return hmac.digest(self._ap_key, b"desktop-ap-location-ref-v1\0"+physical.encode("utf-8"), "sha256").hex()

    def sign_desktop_location_backup(self, proof):
        return hmac.digest(self._ap_key, b"desktop-ap-location-apply-v1\0"+proof, "sha256").hex()

    def ap_alias_lookup(self, username):
        """Read once per explicit view request; never expose stored digests."""
        user = self._user(username)
        with self.lock, self._db() as c:
            rows = c.execute("""SELECT fingerprint,label FROM physical_ap_aliases WHERE username=?
                                ORDER BY fingerprint LIMIT ?""", (user, MAX_AP_ALIASES_PER_USER)).fetchall()
        labels = dict(rows)
        return lambda physical: labels.get(self._alias_fingerprint(user, physical)) if labels else None

    def _ap_alias_rows(self, db, user):
        return dict(db.execute("""SELECT fingerprint,label FROM physical_ap_aliases WHERE username=?
                                  ORDER BY fingerprint LIMIT ?""",
                               (user, MAX_AP_ALIASES_PER_USER + 1)).fetchall())

    def export_ap_aliases(self, username, view):
        user = self._user(username)
        active = {self._alias_fingerprint(user, item) for item in view.current_physical_alias_targets()}
        with self.lock, self._db() as db:
            owned = self._ap_alias_rows(db, user)
        return alias_backup.encode_alias_backup({ref: label for ref, label in owned.items() if ref in active})

    def _ap_alias_restore_plan(self, db, user, active, incoming, mode):
        owned = self._ap_alias_rows(db, user)
        # A revision reveals neither physical identities nor other accounts.
        matched = sorted(ref for ref in incoming if ref in active)
        proof = json.dumps([user, owned, incoming, matched, mode], ensure_ascii=True, sort_keys=True,
                           separators=(",", ":")).encode("ascii")
        revision = hmac.digest(self._ap_key, b"awqm-ap-alias-restore-v1\0" + proof, "sha256").hex()
        changes = {ref: incoming[ref] for ref in matched if
                   ref not in owned or (mode == "replace" and incoming[ref] != owned[ref])}
        return {"changes": changes, "unavailable": len(incoming) - len(matched), "revision": revision}

    def preview_ap_aliases(self, username, view, raw, mode):
        if mode not in ("merge", "replace"):
            raise InterestRejected("invalid_ap_alias")
        user, incoming = self._user(username), alias_backup.decode_alias_backup(raw)
        active = {self._alias_fingerprint(user, item) for item in view.current_physical_alias_targets()}
        with self.lock, self._db() as db:
            return self._ap_alias_restore_plan(db, user, active, incoming, mode)

    @staticmethod
    def _require_alias_capacity(db, user, additions):
        if not additions:
            return
        count, = db.execute("SELECT COUNT(*) FROM physical_ap_aliases WHERE username=?", (user,)).fetchone()
        if count + additions > MAX_AP_ALIASES_PER_USER or (count == 0 and db.execute(
                "SELECT COUNT(DISTINCT username) FROM physical_ap_aliases").fetchone()[0] >= MAX_USERS):
            raise InterestRejected("ap_alias_limit_reached", 409)

    def restore_ap_aliases(self, username, view, raw, mode, expected_revision):
        """Recompute the same preview under one write transaction; never delete."""
        if (mode not in ("merge", "replace") or type(expected_revision) is not str
                or re.fullmatch(r"[a-f0-9]{64}", expected_revision) is None):
            raise InterestRejected("invalid_ap_alias")
        user, incoming = self._user(username), alias_backup.decode_alias_backup(raw)
        with self.lock, self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            active = {self._alias_fingerprint(user, item) for item in view.current_physical_alias_targets()}
            plan = self._ap_alias_restore_plan(db, user, active, incoming, mode)
            if not hmac.compare_digest(plan["revision"], expected_revision):
                raise InterestRejected("stale_ap_alias_backup", 409)
            changes = plan["changes"]
            if changes:
                owned = self._ap_alias_rows(db, user)
                self._require_alias_capacity(db, user, len(changes.keys() - owned.keys()))
                db.executemany("""INSERT INTO physical_ap_aliases VALUES(?,?,?)
                    ON CONFLICT(username,fingerprint) DO UPDATE SET label=excluded.label""",
                    ((user, ref, label) for ref, label in changes.items()))
            return {"changed": len(changes), "unavailable": plan["unavailable"]}

    def set_ap_alias(self, username, anchor, value, view):
        """Display label only, with no collection or controller changes."""
        user, label = self._user(username), self._alias_label(value)
        physical = view.current_physical_alias_target(anchor)
        fingerprint = self._alias_fingerprint(user, physical)
        if not fingerprint:
            raise InterestRejected("target_not_found", 404)
        with self.lock, self._db() as c:
            c.execute("BEGIN IMMEDIATE")
            row = c.execute("SELECT label FROM physical_ap_aliases WHERE username=? AND fingerprint=?",
                            (user, fingerprint)).fetchone()
            if (row[0] if row else "") == label:
                return False
            if not label:
                c.execute("DELETE FROM physical_ap_aliases WHERE username=? AND fingerprint=?",
                          (user, fingerprint))
            else:
                self._require_alias_capacity(c, user, int(row is None))
                c.execute("""INSERT INTO physical_ap_aliases VALUES(?,?,?)
                              ON CONFLICT(username,fingerprint) DO UPDATE SET label=excluded.label""",
                          (user, fingerprint, label))
            return True

    def _pin_backup_bindings(self, user, view):
        result = {}
        for physical in view.current_physical_alias_targets():
            target = self.ap_fingerprint(physical)
            binding = json.dumps([user,target],ensure_ascii=True,separators=(",",":")).encode("ascii")
            ref = hmac.digest(self._ap_key,b"operator-ap-pin-backup-v1\0"+binding,"sha256").hex()
            result[ref] = target
        return result

    @staticmethod
    def _saved_ap_fingerprints(db,user):
        return {target for target, in db.execute("SELECT fingerprint FROM physical_ap_interests WHERE username=?",(user,))}

    def export_ap_pin_backup(self, username, view):
        user = self._user(username)
        current = self._pin_backup_bindings(user,view)
        with self.lock,self._db() as db:
            saved=self._saved_ap_fingerprints(db,user)
        return pin_backup.encode_pin_backup([ref for ref,target in current.items() if target in saved])

    def _ap_pin_backup_plan(self,db,user,view,refs):
        bindings = self._pin_backup_bindings(user,view)
        saved = self._saved_ap_fingerprints(db,user)
        matching=[(ref,bindings[ref]) for ref in refs if ref in bindings]
        current_count=db.execute(f"SELECT COUNT(*) FROM ({ALL_INTERESTS}) WHERE username=?",(user,)).fetchone()[0]
        proof=json.dumps([user,refs,matching,sorted(saved),current_count],ensure_ascii=True,
                         separators=(",",":")).encode("ascii")
        revision=hmac.digest(self._ap_key,b"operator-ap-pin-restore-v1\0"+proof,"sha256").hex()
        additions=[target for _,target in matching if target not in saved]
        return additions,len(refs)-len(matching),revision

    def preview_ap_pin_backup(self,username,view,raw):
        user,refs=self._user(username),pin_backup.decode_pin_backup(raw)
        with self.lock,self._db() as db:
            db.execute("BEGIN")
            additions,unavailable,revision=self._ap_pin_backup_plan(db,user,view,refs)
        return {"additions":len(additions),"unavailable":unavailable,"revision":revision}

    def restore_ap_pin_backup(self,username,view,raw,expected_revision):
        if type(expected_revision) is not str or not re.fullmatch(r"[a-f0-9]{64}",expected_revision):
            raise InterestRejected("invalid_ap_pin_backup")
        user,refs=self._user(username),pin_backup.decode_pin_backup(raw)
        with self.lock,self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            additions,unavailable,revision=self._ap_pin_backup_plan(db,user,view,refs)
            if not hmac.compare_digest(revision,expected_revision):
                raise InterestRejected("stale_ap_pin_backup",409)
            for target in additions:
                self._check_capacity(db,user)
                db.execute("INSERT INTO physical_ap_interests VALUES(?,?,?)",(user,target,int(self.clock())))
            return {"changed":len(additions),"unavailable":unavailable}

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
