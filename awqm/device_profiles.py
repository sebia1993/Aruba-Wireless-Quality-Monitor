"""Current-user controller profiles and verified, password-only SSH sessions."""
from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass, replace
from fnmatch import fnmatchcase
from hashlib import sha256
from itertools import count
from pathlib import Path
from threading import RLock
import errno
import hmac
import ipaddress
import json
import os
import re
import secrets
import select
import socket
import sqlite3
import sys
import time

from . import dpapi, display_settings, management_areas, portable_wlc_backup, portable_wlc_groups
from .collector import (
    HostKeyUnapproved,
    PinnedSSH,
    SSH_AUTH_TIMEOUT,
    SSH_BANNER_TIMEOUT,
    SSH_CHANNEL_TIMEOUT,
    SSH_CONNECT_TIMEOUT, SSH_TCP_DEADLINE,
)
from .controller_identity import valid_hostname
from .internal_diagnostics import record_suppressed_exception
from .service_config import ID, USER
from .ssh_shell import (
    SSHAlgorithmIncompatible,
    ShellPromptTimeout,
    ShellSession,
    is_ssh_algorithm_incompatible,
    is_ssh_disconnect,
)


class ProfileStorageUnavailable(RuntimeError):
    """Fixed, path-free profile SQLite failure category for local HTTP responses."""

    reason = "profile_db_unavailable"


def _validate_username(username):
    if not isinstance(username, str) or not USER.fullmatch(username):
        raise ValueError("조회 계정 이름을 확인하세요.")


@dataclass(frozen=True)
class DeviceProfile:
    id: str
    host: str
    username: str
    fingerprint: str = ""
    known_hosts: str = ""

    def __post_init__(self):
        if not isinstance(self.id, str) or not ID.fullmatch(self.id):
            raise ValueError("장비 이름을 확인하세요.")
        _validate_username(self.username)
        try:
            if not isinstance(self.host, str) or "%" in self.host:
                raise ValueError
            address = ipaddress.ip_address(self.host)
            if address.is_unspecified or address.is_multicast or str(address) == "255.255.255.255":
                raise ValueError
        except ValueError:
            raise ValueError("장비의 관리 IPv4 또는 IPv6 주소를 입력하세요.") from None
        object.__setattr__(self, "host", str(address))
        if not isinstance(self.fingerprint, str) or (
                self.fingerprint and not re.fullmatch(r"SHA256:[A-Za-z0-9+/]{42}[AEIMQUYcgkosw048]", self.fingerprint)):
            raise ValueError("저장된 SSH 지문 형식이 올바르지 않습니다.")
        path = self.known_hosts
        if not isinstance(path, str) or (path and (
                "\x00" in path or path.startswith(("\\\\", "//")) or not Path(path).is_absolute())):
            raise ValueError("저장된 SSH 키 파일 경로가 올바르지 않습니다.")


def _validate_password(password, *, required):
    if not isinstance(password, str) or len(password) > 1024 or (required and not password):
        raise ValueError("조회 계정 비밀번호를 확인하세요.")


_COLUMNS = "id, host, username, fingerprint, known_hosts"
_WLC_BACKUP_KEY_PREFIX = b"AWQM-WLC-BACKUP-v1\0"
_WLC_BACKUP_UNAVAILABLE = "현재 사용자의 WLC 백업을 읽거나 준비할 수 없습니다."


def _profile_order(profile):
    number = re.fullmatch(r"WLC-([0-9]+)", profile.id)
    return (0, int(number[1]), profile.id) if number else (1, 0, profile.id)


def _store_default_account(db, username, *, replace=False):
    db.execute("""INSERT INTO default_account (id, username) VALUES (1, ?)
        ON CONFLICT(id) DO UPDATE SET username=excluded.username WHERE ?""", (username, replace))


def _registration_roster(db):
    rows = tuple(db.execute("SELECT id,host,revision FROM profiles ORDER BY id")) if db is not None else ()
    # Account credentials and mutable observation summaries are deliberately absent.
    payload = [(slot, host, bytes(revision).hex()) for slot, host, revision in rows]
    return rows, sha256(json.dumps(payload, separators=(",",":")).encode()).hexdigest()


@dataclass(frozen=True, slots=True, repr=False)
class RegistrationInput:
    """Private immutable view of the input reviewed against one account revision."""

    hosts: tuple[str, ...]
    username: str
    password: str
    remember: bool
    account_revision: bytes | None
    roster_revision: str = ""


class Profiles:
    """One instance owns the passwords retained during the desktop session."""

    def __init__(self, root=None):
        if root is None:
            local = os.environ.get("LOCALAPPDATA")
            if not local:
                local = Path.home() / ("AppData/Local" if sys.platform == "win32" else ".local/share")
            root = Path(local) / "AWQM" / "desktop"
        self.root = Path(root)
        self._legacy_install = (self.root / "devices.sqlite3").is_file()
        self._transient = {}
        self._exception_session = {}
        self._shared_session = None
        self._shared_session_epoch = object()
        self._lock = RLock()

    @contextmanager
    def _database(self):
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            with closing(sqlite3.connect(self.root / "devices.sqlite3")) as db, db:
                db.execute("PRAGMA secure_delete=ON")
                # Persist the initial version at the first database access on fresh
                # installs, even when the operator opens settings before the dashboard.
                if self._legacy_install is not None:
                    from .release_notice import prepare
                    prepare(db, self._legacy_install)
                    db.commit()
                    self._legacy_install = None
                db.execute("""CREATE TABLE IF NOT EXISTS profiles (
                    id TEXT PRIMARY KEY, host TEXT NOT NULL UNIQUE, username TEXT NOT NULL,
                    fingerprint TEXT NOT NULL, known_hosts TEXT NOT NULL, revision BLOB NOT NULL,
                    credential BLOB)""")
                if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='default_account'").fetchone():
                    db.execute("BEGIN IMMEDIATE")
                    db.execute("""CREATE TABLE IF NOT EXISTS default_account (
                        id INTEGER PRIMARY KEY CHECK (id=1), username TEXT NOT NULL)""")
                    # Older installations have only per-device accounts. Keep those rows and credentials intact.
                    db.execute("""INSERT OR IGNORE INTO default_account (id, username)
                        SELECT 1, username FROM profiles ORDER BY id LIMIT 1""")
                    db.commit()
                _initialize_host_pins(db)
                db.execute("""CREATE TABLE IF NOT EXISTS controller_names (
                    host TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, hostname TEXT NOT NULL,
                    checked_at REAL NOT NULL)""")
                db.execute("""CREATE TABLE IF NOT EXISTS shared_account (
                    id INTEGER PRIMARY KEY CHECK(id=1), username TEXT NOT NULL,
                    revision BLOB NOT NULL, credential BLOB)""")
                db.execute("""CREATE TABLE IF NOT EXISTS memory_collection_off (
                    host TEXT PRIMARY KEY
                )""")
                db.execute("CREATE TABLE IF NOT EXISTS wan_slow_links (host TEXT PRIMARY KEY)")
                db.execute("CREATE TABLE IF NOT EXISTS paused_collection (host TEXT PRIMARY KEY)")
                db.execute("""CREATE TABLE IF NOT EXISTS device_roles (
                    host TEXT PRIMARY KEY, role TEXT NOT NULL DEFAULT 'wlc'
                )""")
                db.execute("""CREATE TABLE IF NOT EXISTS wlc_account_exceptions (
                    id TEXT PRIMARY KEY, host TEXT NOT NULL, fingerprint TEXT NOT NULL, known_hosts TEXT NOT NULL,
                    username TEXT NOT NULL, revision BLOB NOT NULL, credential BLOB)""")
                yield db
        except sqlite3.IntegrityError:
            raise ValueError("같은 관리 IP의 장비가 이미 등록되어 있습니다.") from None
        except sqlite3.Error as exc:
            record_suppressed_exception("device_profiles.database", exc)
            raise ProfileStorageUnavailable("현재 사용자의 장비 설정을 읽거나 저장할 수 없습니다.") from None

    def list(self):
        try:
            (self.root / "devices.sqlite3").stat()
        except FileNotFoundError:
            return []
        with self._database() as db:
            return sorted((DeviceProfile(*row) for row in db.execute(f"SELECT {_COLUMNS} FROM profiles")),
                          key=_profile_order)

    def memory_disabled_hosts(self):
        if not (self.root / "devices.sqlite3").exists():
            return frozenset()
        with self._database() as db:
            return frozenset(r[0] for r in db.execute("SELECT host FROM memory_collection_off"))

    def memory_enabled(self, profile):
        if not (self.root / "devices.sqlite3").exists():
            return True
        with self._database() as db:
            return db.execute("SELECT 1 FROM memory_collection_off WHERE host=?",(profile.host,)).fetchone() is None

    def set_memory_enabled(self,profile,enabled):
        if not isinstance(profile,DeviceProfile) or type(enabled) is not bool:
            raise ValueError("메모리 수집 설정을 확인하세요.")
        with self._lock,self._database() as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM profiles WHERE id=? AND host=?",(profile.id,profile.host)).fetchone() is None:
                raise ValueError("현재 등록된 WLC를 확인하세요.")
            if enabled:
                db.execute("DELETE FROM memory_collection_off WHERE host=?",(profile.host,))
            else:
                db.execute("INSERT OR IGNORE INTO memory_collection_off(host) VALUES(?)",(profile.host,))

    def wan_slow_hosts(self):
        if not (self.root / "devices.sqlite3").exists():
            return frozenset()
        with self._database() as db:
            return frozenset(r[0] for r in db.execute("SELECT host FROM wan_slow_links"))

    def wan_slow_link(self, profile):
        if not (self.root / "devices.sqlite3").exists():
            return False
        with self._database() as db:
            return db.execute("""SELECT 1 FROM wan_slow_links w JOIN profiles p USING(host)
                                 WHERE p.id=? AND p.host=?""", (profile.id, profile.host)).fetchone() is not None

    def set_wan_slow_link(self, profile, enabled):
        if not isinstance(profile, DeviceProfile) or type(enabled) is not bool:
            raise ValueError("저속망 설정을 확인하세요.")
        with self._lock, self._database() as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM profiles WHERE id=? AND host=?",
                          (profile.id, profile.host)).fetchone() is None:
                raise ValueError("현재 등록된 WLC를 확인하세요.")
            if enabled:
                db.execute("INSERT OR IGNORE INTO wan_slow_links(host) VALUES(?)", (profile.host,))
            else:
                db.execute("DELETE FROM wan_slow_links WHERE host=?", (profile.host,))

    def device_roles(self):
        if not (self.root / "devices.sqlite3").exists():
            return {}
        with self._database() as db:
            return {
                r[0]: (r[1] if r[1] in ("wlc", "mm") else "wlc")
                for r in db.execute("SELECT host, role FROM device_roles")
            }

    def device_role(self, profile_or_host):
        if not (self.root / "devices.sqlite3").exists():
            return "wlc"
        host = profile_or_host.host if isinstance(profile_or_host, DeviceProfile) else str(profile_or_host or "")
        if not host:
            return "wlc"
        with self._database() as db:
            row = db.execute("SELECT role FROM device_roles WHERE host=?", (host,)).fetchone()
            return row[0] if row and row[0] in ("wlc", "mm") else "wlc"

    def set_device_role(self, profile, role):
        if not isinstance(profile, DeviceProfile) or role not in ("wlc", "mm"):
            raise ValueError("장비 역할은 WLC 또는 MM만 지정할 수 있습니다.")
        with self._lock, self._database() as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM profiles WHERE id=? AND host=?",
                          (profile.id, profile.host)).fetchone() is None:
                raise ValueError("현재 등록된 장비를 확인하세요.")
            if role == "wlc":
                db.execute("DELETE FROM device_roles WHERE host=?", (profile.host,))
            else:
                db.execute("INSERT OR REPLACE INTO device_roles(host, role) VALUES(?, ?)", (profile.host, role))

    def backup_wlc_links(self, verified_wlc, *, create_key=False):
        """Snapshot local low-speed flags for server-verified WLC identities.

        Only call with live role evidence from the trusted host, never browser
        claims. This performs no network work. A missing key is created only
        on an explicit export; a damaged key is not silently regenerated.
        """
        if type(verified_wlc) is not frozenset or type(create_key) is not bool:
            raise ValueError(_WLC_BACKUP_UNAVAILABLE)
        if not verified_wlc or not (self.root / "devices.sqlite3").is_file():
            return None
        with self._lock, self._database() as db:
            db.execute("BEGIN IMMEDIATE" if create_key else "BEGIN")
            snapshot = self._wlc_backup_snapshot(db, verified_wlc, create_key=create_key)
            return snapshot[0] if snapshot else None

    @staticmethod
    def _wlc_backup_snapshot(db, verified_wlc, *, create_key=False):
        rows = [row for row in db.execute("""
            SELECT p.host, k.fingerprint, p.revision, w.host IS NOT NULL, p.id
            FROM profiles p
            JOIN ssh_host_keys k ON k.host=p.host AND k.port=22
            LEFT JOIN wan_slow_links w ON w.host=p.host
            WHERE p.fingerprint='' OR p.fingerprint=k.fingerprint
            ORDER BY p.host
        """) if (row[0], row[1]) in verified_wlc]
        if not rows:
            return None
        if len(rows) > 200:
            raise ValueError(_WLC_BACKUP_UNAVAILABLE)
        exists = db.execute("""SELECT 1 FROM sqlite_master
                               WHERE type='table' AND name='wlc_backup_identity'""").fetchone()
        if not exists and create_key:
            db.execute("""CREATE TABLE wlc_backup_identity(
                          id INTEGER PRIMARY KEY CHECK(id=1), sealed BLOB NOT NULL)""")
        old = db.execute("SELECT sealed FROM wlc_backup_identity WHERE id=1").fetchone() if exists else None
        if not old and not create_key:
            return None
        try:
            if old:
                payload = dpapi.unprotect(old[0])
                if not (payload.startswith(_WLC_BACKUP_KEY_PREFIX)
                        and len(payload) == len(_WLC_BACKUP_KEY_PREFIX) + 32):
                    raise ValueError
                key = payload[len(_WLC_BACKUP_KEY_PREFIX):]
            else:
                key = secrets.token_bytes(32)
                sealed = dpapi.protect(_WLC_BACKUP_KEY_PREFIX + key)
                db.execute("INSERT INTO wlc_backup_identity VALUES (1,?)", (sealed,))
            current, hosts, slots, revision_rows = {}, {}, {}, []
            for host, fingerprint, revision, enabled, slot in rows:
                ref = portable_wlc_backup.wlc_reference(key, "desktop", host, fingerprint)
                current[ref] = {"wanSlowLink": bool(enabled)}
                hosts[ref] = host
                slots[ref] = slot
                revision_rows.append([ref, revision.hex(), bool(enabled), slot])
            revision = hmac.new(key, json.dumps(["link-snapshot", revision_rows],
                                 separators=(",", ":")).encode("ascii"), sha256).hexdigest()
        except (dpapi.DPAPIError, TypeError, ValueError, AttributeError):
            raise ValueError(_WLC_BACKUP_UNAVAILABLE) from None
        return {"current": current, "revision": revision}, hosts, slots, key

    def export_wlc_links(self, verified_wlc):
        snapshot = self.backup_wlc_links(verified_wlc, create_key=True)
        if not snapshot:
            raise ValueError(_WLC_BACKUP_UNAVAILABLE)
        return portable_wlc_backup.encode_wlc_backup(snapshot["current"])

    def _plan_wlc_links(self, db, verified_wlc, raw, mode):
        latest = self._wlc_backup_snapshot(db, verified_wlc)
        if latest is None:
            raise ValueError("장비 또는 저속망 설정이 변경되었습니다. 다시 확인하세요.")
        snapshot, hosts, slots, key = latest
        plan = portable_wlc_backup.preview_wlc_backup(snapshot["current"], raw, mode)
        proof = json.dumps(["wlc-link-preview-v1", snapshot["revision"], mode,
                            sha256(raw).hexdigest()], separators=(",", ":")).encode("ascii")
        revision = hmac.new(key, proof, sha256).hexdigest()
        return plan, hosts, slots, revision

    def preview_wlc_links(self, verified_wlc, raw, mode):
        if type(verified_wlc) is not frozenset or not verified_wlc or not (self.root / "devices.sqlite3").is_file():
            raise ValueError(_WLC_BACKUP_UNAVAILABLE)
        with self._lock, self._database() as db:
            db.execute("BEGIN")
            plan, _, slots, revision = self._plan_wlc_links(db, verified_wlc, raw, mode)
            details = []
            for index, (ref, row) in enumerate(plan["changes"].items(), 1):
                slot = slots[ref]
                label = slot if re.fullmatch(r"WLC-[1-9][0-9]{0,5}",slot) else f"변경 항목 {index}"
                details.append({"label": label, "enabled": row["wanSlowLink"]})
            count = sum(row["enabled"] for row in details)
            return {"enabled": count, "disabled": len(details) - count, "details": details,
                    "unavailable": plan["unavailable"], "revision": revision}

    def restore_wlc_links(self, verified_wlc, raw, mode, expected_revision):
        """Recompute the exact file's confirmed change set under the write transaction."""
        stale = "장비 또는 저속망 설정이 변경되었습니다. 다시 확인하세요."
        if (type(verified_wlc) is not frozenset or not verified_wlc
                or type(expected_revision) is not str
                or re.fullmatch(r"[a-f0-9]{64}", expected_revision) is None
                or not (self.root / "devices.sqlite3").is_file()):
            raise ValueError(stale)
        with self._lock, self._database() as db:
            db.execute("BEGIN IMMEDIATE")
            plan, hosts, _, revision = self._plan_wlc_links(db, verified_wlc, raw, mode)
            if not hmac.compare_digest(revision, expected_revision):
                raise ValueError(stale)
            for ref, settings in plan["changes"].items():
                if settings["wanSlowLink"]:
                    db.execute("INSERT INTO wan_slow_links (host) VALUES (?)", (hosts[ref],))
                else:
                    db.execute("DELETE FROM wan_slow_links WHERE host=?", (hosts[ref],))
            return len(plan["changes"])

    def export_wlc_groups(self, verified_wlc):
        if type(verified_wlc) is not frozenset or not verified_wlc or not (self.root/"devices.sqlite3").is_file():
            raise ValueError(_WLC_BACKUP_UNAVAILABLE)
        with self._lock,self._database() as db:
            db.execute("BEGIN IMMEDIATE")
            scoped=self._wlc_backup_snapshot(db,verified_wlc,create_key=True)
            if scoped is None:
                raise ValueError(_WLC_BACKUP_UNAVAILABLE)
            _,_,slots,_=scoped
            raw,omitted=portable_wlc_groups.export_groups(display_settings.read_groups(db)["groups"],
                                                           {slot:ref for ref,slot in slots.items()})
            return {"raw":raw,"omitted":omitted}

    def _plan_wlc_groups(self,db,verified_wlc,raw,mode):
        scoped=self._wlc_backup_snapshot(db,verified_wlc)
        if scoped is None:
            raise ValueError("장비 또는 그룹이 변경되었습니다. 다시 확인하세요.")
        flags,_,slots,key=scoped
        saved=display_settings.read_groups(db)
        plan=portable_wlc_groups.preview_groups(saved["groups"],slots,raw,mode)
        canonical=portable_wlc_groups.encode_groups(portable_wlc_groups.decode_groups(raw))
        proof=json.dumps(["wlc-group-preview-v1",flags["revision"],saved["revision"],mode,
                          sha256(canonical).hexdigest()],separators=(",",":")).encode("ascii")
        revision=hmac.new(key,proof,sha256).hexdigest()
        return plan,revision,saved["groups"]

    def preview_wlc_groups(self,verified_wlc,raw,mode):
        if type(verified_wlc) is not frozenset or not verified_wlc or not (self.root/"devices.sqlite3").is_file():
            raise ValueError(_WLC_BACKUP_UNAVAILABLE)
        with self._lock,self._database() as db:
            db.execute("BEGIN")
            plan,revision,current=self._plan_wlc_groups(db,verified_wlc,raw,mode)
            initial = {group["id"]: group for group in current}
            details = []
            for target in plan["groups"]:
                before = initial.get(target["id"])
                if before == target:
                    continue
                same_members = before and sorted(before["members"],key=lambda m:m["controller"]) == target["members"]
                if before and same_members and (before["name"],before["type"]) == (target["name"],target["type"]):
                    continue
                details.append({"before": before["name"] if before else None,"after":target["name"],
                                "kind":target["type"],"roles_changed":bool(before and not same_members)})
            return {"changed":plan["changed"],"unavailable":plan["unavailable"],"details":details,"revision":revision}

    def restore_wlc_groups(self,verified_wlc,raw,mode,expected_revision):
        if (type(verified_wlc) is not frozenset or not verified_wlc or not (self.root/"devices.sqlite3").is_file()
            or type(expected_revision) is not str or re.fullmatch(r"[a-f0-9]{64}",expected_revision) is None):
            raise ValueError(_WLC_BACKUP_UNAVAILABLE)
        with self._lock,self._database() as db:
            db.execute("BEGIN IMMEDIATE")
            plan,revision,_=self._plan_wlc_groups(db,verified_wlc,raw,mode)
            if not hmac.compare_digest(revision,expected_revision):
                raise ValueError("장비 또는 그룹이 변경되었습니다. 다시 확인하세요.")
            if plan["changed"]:
                display_settings.write_groups(db,plan["groups"])
            return plan["changed"]

    def export_wlc_sites(self, verified_wlc):
        if type(verified_wlc) is not frozenset or not verified_wlc or not (self.root / "devices.sqlite3").is_file():
            raise ValueError(_WLC_BACKUP_UNAVAILABLE)
        with self._lock, self._database() as db:
            db.execute("BEGIN IMMEDIATE")
            snapshot = self._wlc_backup_snapshot(db, verified_wlc, create_key=True)
            if not snapshot:
                raise ValueError(_WLC_BACKUP_UNAVAILABLE)
            _, _, slots, _ = snapshot
            raw, omitted = portable_wlc_groups.export_sites(display_settings.read_wlc_sites(db)["group_names"], slots)
            return {"raw": raw, "omitted": omitted}

    def _plan_wlc_sites(self, db, verified_wlc, raw, mode):
        snapshot = self._wlc_backup_snapshot(db, verified_wlc)
        if not snapshot:
            raise ValueError("장비 또는 지점·건물 표시명이 변경되었습니다. 다시 확인하세요.")
        flags, _, slots, key = snapshot
        saved = display_settings.read_wlc_sites(db)
        patch, changes, unavailable = portable_wlc_groups.preview_sites(saved["group_names"], slots, raw, mode)
        bound = json.dumps(["wlc-site-preview-v1", flags["revision"], saved["revision"], mode,
                            sha256(raw).hexdigest()], separators=(",", ":")).encode("ascii")
        return patch, {"changes": changes, "unavailable": unavailable,
                       "revision": hmac.new(key, bound, sha256).hexdigest()}

    def preview_wlc_sites(self, verified_wlc, raw, mode):
        if type(verified_wlc) is not frozenset or not verified_wlc or not (self.root / "devices.sqlite3").is_file():
            raise ValueError(_WLC_BACKUP_UNAVAILABLE)
        with self._lock, self._database() as db:
            db.execute("BEGIN")
            return self._plan_wlc_sites(db, verified_wlc, raw, mode)[1]

    def restore_wlc_sites(self, verified_wlc, raw, mode, expected_revision):
        stale = "장비 또는 지점·건물 표시명이 변경되었습니다. 다시 확인하세요."
        if (type(verified_wlc) is not frozenset or not verified_wlc or not (self.root / "devices.sqlite3").is_file()
                or type(expected_revision) is not str or not re.fullmatch(r"[a-f0-9]{64}", expected_revision)):
            raise ValueError(stale)
        with self._lock, self._database() as db:
            db.execute("BEGIN IMMEDIATE")
            patch, preview = self._plan_wlc_sites(db, verified_wlc, raw, mode)
            if not hmac.compare_digest(preview["revision"], expected_revision):
                raise ValueError(stale)
            if patch:
                display_settings.write_wlc_site_patch(db, patch)
            return len(patch)

    def paused_hosts(self):
        if not (self.root / "devices.sqlite3").exists():
            return frozenset()
        with self._database() as db:
            return frozenset(row[0] for row in db.execute("SELECT host FROM paused_collection"))

    def set_collection_paused(self, profile, paused):
        if not isinstance(profile,DeviceProfile) or type(paused) is not bool:
            raise ValueError("수집 일시정지 설정을 확인하세요.")
        with self._lock,self._database() as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM profiles WHERE id=? AND host=?",(profile.id,profile.host)).fetchone() is None:
                raise ValueError("현재 등록된 WLC를 확인하세요.")
            if paused:
                db.execute("INSERT OR IGNORE INTO paused_collection(host) VALUES(?)",(profile.host,))
            else:
                db.execute("DELETE FROM paused_collection WHERE host=?",(profile.host,))

    def hostnames(self):
        if not (self.root / "devices.sqlite3").exists():
            return {}
        with self._database() as db:
            rows = db.execute("""SELECT p.id, n.hostname, n.checked_at FROM profiles p
                JOIN controller_names n ON n.host=p.host
                JOIN ssh_host_keys k ON k.host=p.host AND k.port=22 AND k.fingerprint=n.fingerprint
                WHERE p.fingerprint='' OR p.fingerprint=n.fingerprint""")
            return {id: (name, at) for id, name, at in rows if valid_hostname(name)}

    def host_key_fingerprints(self):
        """Read verified SSH host key fingerprints keyed by normalized management IP."""
        if not (self.root / "devices.sqlite3").exists():
            return {}
        with self._database() as db:
            pins = {
                host: fp
                for host, fp in db.execute("SELECT host, fingerprint FROM ssh_host_keys WHERE port=22")
                if fp
            }
            for host, fp in db.execute("SELECT host, fingerprint FROM profiles WHERE fingerprint<>''"):
                pins.setdefault(host, fp)
            return pins

    def trusted_role_keys(self, slot, ip):
        """Return previously approved keys for this registered endpoint, never enroll a key."""
        profile = next((p for p in self.list() if p.id == slot and p.host == ip), None)
        if profile is None:
            return ()
        saved = self.host_key_fingerprints().get(ip, "")
        if saved and profile.fingerprint and saved != profile.fingerprint:
            return ()
        required = saved or profile.fingerprint
        try:
            keys, revoked = _configured_keys(ip, 22, required, profile.known_hosts)
        except HostKeyUnapproved:
            return ()
        if required:
            return (required,) if required not in revoked else ()
        return tuple(key.fingerprint for key in keys if key.fingerprint not in revoked)

    def approve_role_key(self, profile, public_key, expected):
        from .hang_trust import approved_key
        key = approved_key(public_key,expected)
        configured,revoked = _configured_keys(profile.host,22,"",profile.known_hosts)
        if expected in revoked or configured and not any(k.fingerprint == expected for k in configured):
            raise ValueError("기존 known_hosts 신뢰 정책을 현장 관리자와 확인하세요.")
        with self._lock,self._database() as db:
            db.execute("BEGIN IMMEDIATE")
            current=db.execute(f"SELECT {_COLUMNS}, credential FROM profiles WHERE id=?", (profile.id,)).fetchone()
            if current is None or DeviceProfile(*current[:5])!=profile:
                raise ValueError("변경된 WLC 등록을 다시 확인하세요.")
            db.execute("""INSERT OR REPLACE INTO ssh_host_keys(host,port,fingerprint) VALUES (?,22,?)""",
                       (profile.host,key.fingerprint))
            if profile.fingerprint and profile.fingerprint != expected:
                updated = replace(profile, fingerprint=expected)
                def rebind(blob, old, new, revision=None):
                    if blob is None:
                        return None
                    data = json.loads(dpapi.unprotect(blob))
                    if not isinstance(data, dict) or data.get("profile") != asdict(old):
                        raise ValueError("저장된 계정의 장비 범위를 확인하세요.")
                    if revision is not None and (data.get("revision") != revision.hex() or data.get("scope") != "single-wlc-account"):
                        raise ValueError("개별 계정의 적용 범위를 확인하세요.")
                    _validate_password(data.get("password"), required=True)
                    data["profile"] = asdict(new)
                    return dpapi.protect(json.dumps(data,ensure_ascii=False).encode("utf-8"))
                db.execute("UPDATE profiles SET fingerprint=?, credential=? WHERE id=?",
                           (expected,rebind(current[5], profile, updated),profile.id))
                override = db.execute("""SELECT username,revision,credential FROM wlc_account_exceptions
                                       WHERE id=? AND host=? AND known_hosts=? AND fingerprint=?""",
                                      (profile.id, profile.host, profile.known_hosts, profile.fingerprint)).fetchone()
                if override:
                    blob = rebind(override[2], replace(profile, username=override[0]),
                                  replace(updated, username=override[0]), override[1])
                    db.execute("UPDATE wlc_account_exceptions SET fingerprint=?, credential=? WHERE id=?",
                               (expected, blob, profile.id))
            db.execute("DELETE FROM controller_names WHERE host=? AND fingerprint<>?",(profile.host,expected))

    def record_hostname(self, profile, fingerprint, hostname, checked_at):
        """Only the still-configured endpoint with this authenticated SSH key may update its name."""
        if not fingerprint or not valid_hostname(hostname):
            return False
        with self._lock, self._database() as db:
            changed = db.execute("""INSERT INTO controller_names(host, fingerprint, hostname, checked_at)
                SELECT p.host, k.fingerprint, ?, ? FROM profiles p JOIN ssh_host_keys k
                ON k.host=p.host AND k.port=22 WHERE p.id=? AND p.host=? AND k.fingerprint=?
                AND p.fingerprint=? AND p.known_hosts=? AND (p.fingerprint='' OR p.fingerprint=k.fingerprint)
                ON CONFLICT(host) DO UPDATE SET fingerprint=excluded.fingerprint,
                    hostname=excluded.hostname, checked_at=excluded.checked_at""",
                (hostname, checked_at, profile.id, profile.host, fingerprint, profile.fingerprint, profile.known_hosts))
            return changed.rowcount == 1

    def discard_hostname(self, profile):
        with self._lock, self._database() as db:
            db.execute("DELETE FROM controller_names WHERE host=? AND EXISTS (SELECT 1 FROM profiles WHERE id=? AND host=?)",
                       (profile.host, profile.id, profile.host))

    def display_groups(self):
        if not (self.root / "devices.sqlite3").exists():
            return {"groups": [], "revision": ""}
        with self._lock, self._database() as db:
            return display_settings.read_groups(db)

    def set_display_groups(self, groups, revision):
        with self._lock, self._database() as db:
            display_settings.replace_groups(db, groups, revision)

    def management_areas(self):
        """Local read-only mapping; manual sites and RF cluster IDs stay separate."""
        with self._lock, self._database() as db:
            registered = dict(db.execute("""SELECT p.id,p.host FROM profiles p
                LEFT JOIN device_roles d ON p.host=d.host WHERE COALESCE(d.role,'wlc')='wlc'"""))
            return {slot: area for area, slots in management_areas.read_assignments(db, registered).items()
                    for slot in slots}

    @staticmethod
    def _management_overview_identities(db):
        """Bind stored topology to the exact registration and enrolled SSH key."""
        return {slot:(role, sha256(json.dumps([host, username, revision.hex(), fingerprint,
                                              known_hosts, enrolled, role],
                                             separators=(",",":")).encode()).hexdigest())
                for slot,host,username,revision,fingerprint,known_hosts,enrolled,role in db.execute("""
                SELECT p.id,p.host,p.username,p.revision,p.fingerprint,p.known_hosts,
                       k.fingerprint,COALESCE(d.role,'wlc')
                FROM profiles p LEFT JOIN device_roles d ON p.host=d.host
                LEFT JOIN ssh_host_keys k ON p.host=k.host AND k.port=22""")}

    def management_overview_groups(self, *, now=None):
        """Read existing relations without inferring managers from area IDs."""
        now = time.time() if now is None else now
        with self._lock, self._database() as db:
            db.execute("BEGIN")
            ids=self._management_overview_identities(db)
            registered = dict(db.execute("""SELECT p.id,p.host FROM profiles p LEFT JOIN device_roles d
                          ON p.host=d.host WHERE COALESCE(d.role,'wlc')='wlc'"""))
            assigned=management_areas.read_assignments(db,registered)
            groups={}
            for slot,area,identity,at,until in management_areas.read_overview_managers(db,ids,assigned):
                group=groups.setdefault(area,{"id":area,"manager_ids":[],"wlc_ids":sorted(assigned[area]),
                                               "confirmed_at":at,"manager_proofs":[]})
                current=getattr(self,"_management_rosters",{}).get(slot)
                snapshot=current[1] if (current and not current[2].is_set() and current[1].get("identity")==identity
                         and current[1]["observed_at"]<=now<current[1]["valid_until"]) else None
                fresh=bool(snapshot and current[3]==area and snapshot["observed_at"]==at and at<=now<until)
                states={}
                if snapshot:
                    observed=set(snapshot["members"])
                    approved=set(snapshot.get("approved",()))
                    for wlc in assigned[area]:
                        host=registered[wlc]
                        if host in observed:
                            states[wlc]={"UP":"up","DOWN":"down"}.get(snapshot.get("states",{}).get(host),"listed")
                        elif host in approved:
                            states[wlc]="omitted"
                group["manager_ids"].append(slot)
                group["confirmed_at"]=max(at,group["confirmed_at"])
                group["manager_proofs"].append({"id":slot,"confirmed_at":at,"current":fresh,
                    "observed_at":snapshot["observed_at"] if snapshot else None,"wlc_states":states})
            for group in groups.values():
                group["state"]=management_areas.overview_evidence_state(group["manager_proofs"])
            return tuple(groups[area] for area in sorted(groups))

    def management_area_windows(self, area, slots, now):
        """No historical reassignment from current mappings or recycled slots."""
        with self._lock, self._database() as db:
            registered = dict(db.execute("SELECT id,host FROM profiles"))
            return management_areas.read_windows(db, area, slots, registered, now)

    def invalidate_management_roster(self, profile, capture, stopped):
        """Downgrade the exact failed observation without changing durable history."""
        with self._lock:
            cache = getattr(self, "_management_rosters", {})
            saved = cache.get(profile.id)
            if (not saved or saved[0] != profile.host or saved[2] is not stopped
                    or saved[1]["observed_at"] != capture["observed_at"]
                    or saved[1].get("continuity") is not capture.get("continuity")):
                return False
            del cache[profile.id]
            return True

    def record_management_roster(self, profile, capture, stopped, *, now=None):
        """Record authenticated MM evidence from the approved collector only."""
        now = time.time() if now is None else now
        if stopped.is_set() or not capture["observed_at"] <= now < capture["valid_until"]:
            return False
        with self._lock, self._database() as db:
            db.execute("BEGIN IMMEDIATE")
            roles = {i: (host, role) for i, host, role in db.execute("""SELECT p.id,p.host,
                COALESCE(d.role,'wlc') FROM profiles p LEFT JOIN device_roles d ON p.host=d.host""")}
            registration=db.execute(f"SELECT {_COLUMNS} FROM profiles WHERE id=?",(profile.id,)).fetchone()
            if (stopped.is_set() or roles.get(profile.id) != (profile.host,"mm")
                    or not registration or DeviceProfile(*registration)!=profile):
                return False
            if "source_fingerprint" in capture:
                # Close the race between the collector's current-session check
                # and a trust change before its optional write reaches SQLite.
                pin = db.execute("SELECT fingerprint FROM ssh_host_keys WHERE host=? AND port=22",
                                 (profile.host,)).fetchone()
                supplied = capture["source_fingerprint"]
                if (not supplied or not pin or pin[0] != supplied
                        or profile.fingerprint and profile.fingerprint != supplied):
                    return False
            ids=self._management_overview_identities(db)
            capture={**capture,"identity":ids[profile.id][1]}
            registered = {i: host for i, (host, role) in roles.items() if role == "wlc"}
            prior = management_areas.read_assignments(db, registered)
            roster_cache = getattr(self, "_management_rosters", {})
            roster_cache = {i: (host, data, flag, old_area)
                            for i, (host, data, flag, old_area) in roster_cache.items()
                            if roles.get(i) == (host, "mm") and ids.get(i) == ("mm",data.get("identity")) and not flag.is_set()
                            and now < data["valid_until"]}
            previous_capture = roster_cache.get(profile.id)
            if previous_capture and previous_capture[1]["observed_at"] >= capture["observed_at"]:
                return False
            roster_cache[profile.id] = (profile.host, dict(capture), stopped, None)
            by_source = {source: frozenset(i for i, host in registered.items()
                                          if host in data["members"])
                         for source, (_, data, _, _) in roster_cache.items()}
            observations = [management_areas.Roster("mm", "ma-" + source, members)
                            for source, members in by_source.items()]
            resolved = management_areas.resolve(prior, observations, registered.keys())
            if stopped.is_set():
                return False
            if resolved != prior:
                management_areas.write_assignments(db, resolved, registered)
            members = by_source[profile.id]
            # A conflicting active receipt invalidates both historical continuity
            # anchors without deleting any already established intervals.
            for source, group in by_source.items():
                if any(group & other and group != other for other in by_source.values()):
                    host, data, flag, _ = roster_cache[source]
                    roster_cache[source] = (host, data, flag, None)
            conflict = any(members & peer and members != peer for peer in by_source.values())
            area = next((key for key, slots in resolved.items() if slots == members), None)
            if area and not conflict:
                if previous_capture:
                    _, old, previous_flag, previous_area = previous_capture
                    marker = capture.get("continuity")
                    if (marker is not None and marker is old.get("continuity")
                            and previous_flag is stopped and previous_area == area
                            and set(old["members"]) == set(capture["members"])):
                        from math import ceil, floor
                        management_areas.add_windows(db, area, members, registered,
                                                     ceil(old["observed_at"]), floor(capture["observed_at"]))
                management_areas.save_overview_manager(db, area=area, slot=profile.id,
                    identity=capture["identity"], members={i:ids[i][1] for i in members},
                    observed_at=capture["observed_at"], valid_until=capture["valid_until"])
                roster_cache[profile.id] = (profile.host,dict(capture),stopped,area)
            if stopped.is_set():
                db.rollback()
                return False
            db.commit()
            self._management_rosters = roster_cache
            return True

    def wlc_sites(self):
        with self._lock, self._database() as db:
            return display_settings.read_wlc_sites(db)

    def set_wlc_sites(self, names, revision):
        with self._lock, self._database() as db:
            display_settings.replace_wlc_sites(db, names, revision)

    def set_wlc_site_row(self, slot, host, name, revision):
        with self._lock, self._database() as db:
            return display_settings.change_wlc_site_row(db,slot,host,name,revision)

    def display_preferences(self):
        if not (self.root / "devices.sqlite3").exists():
            return {}
        with self._lock, self._database() as db:
            return display_settings.read_preferences(db)

    def set_display_preferences(self, patch):
        display_settings.validate_preferences(patch)
        with self._lock, self._database() as db:
            db.execute("BEGIN IMMEDIATE")
            current = display_settings.read_preferences(db)
            # A tab submits only the edited table. Serialize the merge with
            # concurrent writes; the last commit wins for that same table.
            # An explicitly empty mapping is the all-tables reset operation.
            if patch.get("columns"):
                patch = {**patch, "columns": {**current.get("columns", {}), **patch["columns"]}}
            display_settings.write_preferences(db, {**current, **patch})

    def backup_observation_columns(self):
        if not (self.root / "devices.sqlite3").exists():
            return display_settings.backup_observation_columns()
        with self._lock, self._database() as db:
            return display_settings.backup_observation_columns(db)

    def restore_observation_columns(self, columns, revision):
        with self._lock, self._database() as db:
            return display_settings.restore_observation_columns(db, columns, revision)

    def dashboard_release_notice(self):
        from .release_notice import claim
        with self._lock, self._database() as db:
            db.execute("BEGIN IMMEDIATE")
            return claim(db, "desktop")

    def collection_preference_rows(self):
        """Snapshot the explicit values, not the defaults for absent rows."""
        with self._lock:
            if not (self.root / "devices.sqlite3").exists():
                return None, None
            with self._database() as db:
                def value(table, column):
                    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
                        return None
                    row = db.execute(f"SELECT {column} FROM {table} WHERE id=1").fetchone()
                    return row[0] if row else None
                return value("desktop_settings","interval"), value("desktop_quiet_collection","enabled")

    def restore_collection_preference_rows(self, values):
        """Restore only the two compatibility profile rows in one local transaction."""
        with self._lock, self._database() as db:
            for (table,column,value) in (("desktop_settings","interval",values[0]),
                                         ("desktop_quiet_collection","enabled",values[1])):
                if value is None:
                    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
                        db.execute(f"DELETE FROM {table} WHERE id=1")
                else:
                    db.execute(f"INSERT INTO {table}(id,{column}) VALUES(1,?) "
                               f"ON CONFLICT(id) DO UPDATE SET {column}=excluded.{column}", (value,))

    def poll_interval(self):
        if not (self.root / "devices.sqlite3").exists():
            return 60
        with self._lock, self._database() as db:
            db.execute("CREATE TABLE IF NOT EXISTS desktop_settings (id INTEGER PRIMARY KEY CHECK(id=1), interval INTEGER NOT NULL)")
            row = db.execute("SELECT interval FROM desktop_settings WHERE id=1").fetchone()
            value = row[0] if row else 60
            if type(value) is not int or not 60 <= value <= 600:
                raise ValueError("저장된 수집 주기를 확인하세요.")
            return value

    def set_poll_interval(self, seconds):
        if type(seconds) is not int or not 60 <= seconds <= 600:
            raise ValueError("수집 주기는 60~600초 사이의 정수로 입력하세요.")
        with self._lock, self._database() as db:
            db.execute("CREATE TABLE IF NOT EXISTS desktop_settings (id INTEGER PRIMARY KEY CHECK(id=1), interval INTEGER NOT NULL)")
            db.execute("INSERT INTO desktop_settings(id, interval) VALUES(1, ?) ON CONFLICT(id) DO UPDATE SET interval=excluded.interval", (seconds,))

    def quiet_collection(self):
        explicit = self.explicit_quiet_collection()
        return False if explicit is None else explicit

    def explicit_quiet_collection(self):
        if not (self.root / "devices.sqlite3").exists():
            return None
        with self._lock, self._database() as db:
            db.execute("CREATE TABLE IF NOT EXISTS desktop_quiet_collection (id INTEGER PRIMARY KEY CHECK(id=1), enabled INTEGER NOT NULL CHECK(enabled IN (0,1)))")
            row = db.execute("SELECT enabled FROM desktop_quiet_collection WHERE id=1").fetchone()
            return bool(row[0]) if row else None

    def set_quiet_collection(self, enabled):
        if type(enabled) is not bool:
            raise ValueError("저빈도 수집 설정을 확인하세요.")
        with self._lock, self._database() as db:
            db.execute("CREATE TABLE IF NOT EXISTS desktop_quiet_collection (id INTEGER PRIMARY KEY CHECK(id=1), enabled INTEGER NOT NULL CHECK(enabled IN (0,1)))")
            db.execute("INSERT INTO desktop_quiet_collection(id, enabled) VALUES(1, ?) ON CONFLICT(id) DO UPDATE SET enabled=excluded.enabled", (int(enabled),))

    def dashboard_port(self):
        path = self.root / "devices.sqlite3"
        if not path.exists():
            return 0
        try:
            with self._lock, closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
                if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='desktop_port'").fetchone():
                    return 0
                row = db.execute("SELECT port FROM desktop_port WHERE id=1").fetchone()
                return row[0] if row else 0
        except sqlite3.Error:
            raise RuntimeError("저장한 로컬 포트를 읽을 수 없습니다.") from None

    def set_dashboard_port(self, port):
        if type(port) is not int or not 0 <= port <= 65535:
            raise ValueError("포트 범위를 확인하세요.")
        with self._lock, self._database() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS desktop_port (
                id INTEGER PRIMARY KEY CHECK(id=1), port INTEGER NOT NULL CHECK(port BETWEEN 0 AND 65535))""")
            db.execute("INSERT OR REPLACE INTO desktop_port(id,port) VALUES(1,?)", (port,))

    def alerts_enabled(self):
        if not (self.root / "devices.sqlite3").exists():
            return False
        with self._lock, self._database() as db:
            db.execute("CREATE TABLE IF NOT EXISTS desktop_alerts (id INTEGER PRIMARY KEY CHECK(id=1), enabled INTEGER NOT NULL CHECK(enabled IN (0,1)))")
            row = db.execute("SELECT enabled FROM desktop_alerts WHERE id=1").fetchone()
            return bool(row[0]) if row else False

    def set_alerts_enabled(self, enabled):
        if type(enabled) is not bool:
            raise ValueError("알림 설정을 확인하세요.")
        with self._lock, self._database() as db:
            db.execute("CREATE TABLE IF NOT EXISTS desktop_alerts (id INTEGER PRIMARY KEY CHECK(id=1), enabled INTEGER NOT NULL CHECK(enabled IN (0,1)))")
            db.execute("INSERT INTO desktop_alerts(id, enabled) VALUES(1, ?) ON CONFLICT(id) DO UPDATE SET enabled=excluded.enabled", (int(enabled),))

    def default_username(self):
        if not (self.root / "devices.sqlite3").exists():
            return ""
        with self._database() as db:
            row = db.execute("SELECT username FROM default_account WHERE id=1").fetchone()
            return row[0] if row else ""

    def _read_shared(self, db):
        row = db.execute("SELECT username, revision, credential FROM shared_account WHERE id=1").fetchone()
        if row is None:
            legacy = db.execute("SELECT username FROM default_account WHERE id=1").fetchone()
            return (legacy[0] if legacy else "", "", False)
        username, revision, encrypted = row
        if encrypted is None:
            cached = self._shared_session
            return (username, cached[2] if cached and cached[:2] == (username, revision) else "", False)
        try:
            data = json.loads(dpapi.unprotect(encrypted))
            if (isinstance(data, dict) and data.get("scope") == "shared-controller-account"
                    and data.get("username") == username and data.get("revision") == revision.hex()):
                password = data.get("password")
                _validate_password(password, required=True)
                return username, password, True
        except (dpapi.DPAPIError, ValueError, TypeError):
            pass
        return username, "", True

    def shared_credentials(self):
        """Never promote an old slot-specific credential to the common account."""
        if not (self.root / "devices.sqlite3").exists():
            return "", "", False
        with self._lock, self._database() as db:
            return self._read_shared(db)

    def collection_identities(self):
        """Read only registration and account generations, never credential bytes."""
        if not (self.root / "devices.sqlite3").exists():
            return {}
        with self._lock, self._database() as db:
            rows = db.execute("""SELECT p.id,p.host,p.revision,a.revision,e.revision
                FROM profiles AS p LEFT JOIN shared_account AS a ON a.id=1
                LEFT JOIN wlc_account_exceptions AS e ON e.id=p.id AND e.host=p.host""")
            return {slot: (host, device, account, override)
                    for slot, host, device, account, override in rows}

    def bind_session_password(self, username, password, profiles):
        """Reuse the current account revision only when no credential needs to be removed."""
        _validate_username(username)
        _validate_password(password, required=True)
        with self._lock, self._database() as db:
            db.execute("BEGIN")
            account = db.execute(
                "SELECT username, revision, credential IS NULL FROM shared_account WHERE id=1"
            ).fetchone()
            current = {row[0]: DeviceProfile(*row) for row in db.execute(f"SELECT {_COLUMNS} FROM profiles")}
            if not current or current != profiles or (account and account[0] != username):
                raise ValueError("장비 구성이 변경되었습니다. 새 목록에서 다시 선택하세요.")
            if (account is None or not account[2]
                    or db.execute("SELECT 1 FROM profiles WHERE credential IS NOT NULL LIMIT 1").fetchone()):
                # Legacy account migration and opting out of DPAPI require a durable update.
                return False
            if any(profile.username != username for profile in current.values()):
                raise ValueError("등록된 장비의 공통 조회 계정을 확인하세요.")
            self._shared_session = (username, account[1], password)
            self._shared_session_epoch = object()
            return True

    def forget_session(self):
        with self._lock:
            self._shared_session = None
            self._shared_session_epoch = object()
            self._transient.clear()
            self._exception_session.clear()

    def preview_device_batch(self, raw):
        """Validate a bounded paste without provisioning accounts or connecting."""
        with self._lock:
            path = self.root / "devices.sqlite3"
            known = set()
            if path.exists():
                try:
                    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro",
                                                 uri=True, timeout=1)) as db:
                        known = {row[0] for row in db.execute("SELECT host FROM profiles")}
                except sqlite3.Error as exc:
                    raise ValueError("기존 장비 목록을 확인할 수 없습니다. 다시 불러오세요.") from exc
        return self._classify_device_batch(raw, known)

    def registration_preview_input(self, raw, *, username=None, password=None, remember=None):
        """Read the current common account and exact new targets, without creating data."""
        with self._lock:
            path = self.root / "devices.sqlite3"
            rows, roster_revision = _registration_roster(None)
            account, saved = None, ""
            if path.exists():
                try:
                    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro",
                                                 uri=True, timeout=1)) as db:
                        db.execute("BEGIN")
                        rows, roster_revision = _registration_roster(db)
                        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='shared_account'").fetchone():
                            account = db.execute("SELECT username, revision, credential IS NOT NULL "
                                                 "FROM shared_account WHERE id=1").fetchone()
                            if account is not None:
                                _, saved, _ = self._read_shared(db)
                except sqlite3.Error as exc:
                    raise ValueError("기존 장비 목록을 확인할 수 없습니다. 다시 불러오세요.") from exc
            registered = {row[1] for row in rows}
            if account is None:
                if registered or type(remember) is not bool:
                    raise ValueError("공통 조회 계정과 보관 방식을 먼저 확인하세요.")
                revision = None
            else:
                if username is not None or remember is not None or (password is not None and saved):
                    raise ValueError("저장된 공통 조회 계정의 변경은 계정 설정에서 진행하세요.")
                username, revision, remember = account
                if not isinstance(revision, bytes) or not 1 <= len(revision) <= 64:
                    raise ValueError("공통 조회 계정을 다시 확인하세요.")
                password = saved if password is None else password
                remember = bool(remember)

            _validate_username(username)
            _validate_password(password, required=True)
            plan = self._classify_device_batch(raw, registered)
            self._require_ready_device_batch(plan)
            hosts = tuple(row["host"] for row in plan["entries"] if row["state"] == "new")
            return RegistrationInput(hosts, username, password, remember, revision, roster_revision)

    @staticmethod
    def _require_ready_device_batch(plan):
        if plan["invalid_count"]:
            invalid = [row for row in plan["entries"] if row["state"] == "invalid"]
            locations = ", ".join(f'{row["row"]}행 {row["column"]}번째' for row in invalid[:8])
            suffix = f" 외 {len(invalid)-8}건" if len(invalid)>8 else ""
            raise ValueError(f"관리 IP 형식 오류 {len(invalid)}건: {locations}{suffix}. "
                             "주소를 수정하거나 해당 항목을 제거한 뒤 다시 확인하세요.")
        if not plan["ready"]:
            raise ValueError("신규 주소를 한 번에 1대에서 20대까지 확인하세요.")

    @staticmethod
    def _classify_device_batch(raw, known):
        if not isinstance(raw, str) or len(raw) > 12_000:
            raise ValueError("붙여넣은 주소가 너무 깁니다. 한 번에 20대씩 나눠 입력하세요.")
        entries, seen = [], set()
        counts = dict.fromkeys(("new", "registered", "duplicate", "invalid"), 0)
        for row, line in enumerate(raw.splitlines(), 1):
            # Preserve physical columns in TSV, even when earlier cells are blank.
            # Other text keeps its existing whitespace/comma token positions.
            if "\t" in line:
                words = ((column, word) for column, cell in enumerate(line.split("\t"), 1)
                         for word in re.findall(r"[^\s,]+", cell))
            else:
                words = enumerate(re.findall(r"[^\s,]+", line), 1)
            for column, word in words:
                if len(entries) >= 256:
                    raise ValueError("붙여넣은 주소가 너무 많습니다. 한 번에 20대씩 나눠 입력하세요.")
                item = {"row": row, "column": column}
                try:
                    if len(word) > 45:
                        raise ValueError()
                    # Reuse normal IPv4/IPv6 validation without user credentials.
                    address = DeviceProfile("WLC-1", word, "preview").host
                except ValueError:
                    state = "invalid"
                else:
                    state = "duplicate" if address in seen else "registered" if address in known else "new"
                    item["host"] = address
                    seen.add(address)
                counts[state] += 1
                entries.append({**item, "state": state})
        over = counts["new"] > 20
        return {"entries": entries, **{k + "_count": v for k, v in counts.items()},
                "over_limit": over, "ready": 0 < counts["new"] <= 20 and counts["invalid"] == 0}
    def storage_resume_epoch(self):
        """No password or DPAPI read: eligibility for the current memory-only shared login."""
        with self._lock:
            return self._shared_session_epoch if self._shared_session is not None else None

    def storage_resume_identity_current(self, profile, fingerprint, epoch, *, password=None):
        """Return non-secret registered identity evidence or None if no longer eligible."""
        with self._lock:
            session=self._shared_session
            if (epoch is not self._shared_session_epoch or session is None or session[0]!=profile.username
                    or (password is not None and password != session[2])):
                return None
            try:
                with closing(sqlite3.connect((self.root/"devices.sqlite3").absolute().as_uri()+"?mode=ro",
                                             uri=True,timeout=.15)) as db:
                    db.execute("BEGIN")
                    account=db.execute("SELECT username,revision,credential IS NULL FROM shared_account WHERE id=1").fetchone()
                    endpoint=db.execute(f"SELECT {_COLUMNS},revision,credential IS NULL FROM profiles WHERE id=?",(profile.id,)).fetchone()
                    role=db.execute("SELECT role FROM device_roles WHERE host=?",(profile.host,)).fetchone()
                    key=db.execute("SELECT fingerprint FROM ssh_host_keys WHERE host=? AND port=22",(profile.host,)).fetchone()
                    blocked=db.execute("SELECT 1 FROM paused_collection WHERE host=? UNION ALL "
                        "SELECT 1 FROM wlc_account_exceptions WHERE id=? LIMIT 1",(profile.host,profile.id)).fetchone()
                if (account!=(session[0],session[1],1) or endpoint is None or DeviceProfile(*endpoint[:-2])!=profile
                        or not isinstance(endpoint[-2],bytes) or not endpoint[-2] or endpoint[-1]!=1
                        or (role is not None and role[0] not in ("wlc","mm"))
                        or blocked is not None or (key or (profile.fingerprint,))[0]!=fingerprint
                        or profile.fingerprint not in ("",fingerprint)):
                    return None
                keys,revoked=_configured_keys(profile.host,22,fingerprint,profile.known_hosts)
                if fingerprint in revoked or (keys and not all(k.fingerprint==fingerprint for k in keys)):
                    return None
                return endpoint[-2],role[0] if role else "wlc"
            except (OSError,sqlite3.Error,ValueError,HostKeyUnapproved):
                return None

    def append_shared_devices(self, hosts):
        """Add saved addresses without replacing existing profiles or account material."""
        if type(hosts) is not list or not 1 <= len(hosts) <= 20:
            raise ValueError("추가할 관리 IP를 1개에서 20개까지 입력하세요.")
        with self._lock, self._database() as db:
            db.execute("BEGIN IMMEDIATE")
            shared = db.execute("SELECT username FROM shared_account WHERE id=1").fetchone()
            registered = db.execute("SELECT id,host FROM profiles").fetchall()
            if not shared or not registered:
                raise ValueError("공통 조회 계정과 장비를 먼저 등록하세요.")
            additions=self._new_shared_device_rows(hosts,registered,shared[0])
            self._prune_device_batch_reviews(db)
            self._insert_shared_device_rows(db, additions)
        return len(additions)

    @staticmethod
    def _new_shared_device_rows(hosts, registered, username):
        ids = {row[0] for row in registered}
        addresses = {row[1] for row in registered}
        free = (f"WLC-{n}" for n in count(1) if f"WLC-{n}" not in ids)
        additions, errors = [], []
        for line, host in enumerate(hosts, 1):
            try:
                if type(host) is not str or len(host)>45:
                    raise ValueError
                address = DeviceProfile("WLC-1",host,username).host
            except ValueError:
                errors.append(f"{line}번: 올바른 관리 IP가 아닙니다.")
                continue
            if address in addresses:
                errors.append(f"{line}번: 이미 등록됐거나 입력이 중복됐습니다.")
                continue
            addresses.add(address)
            additions.append((next(free),address,username,"","",secrets.token_bytes(16),None))
        if errors:
            raise ValueError(" ".join(errors))
        return additions

    @staticmethod
    def _insert_shared_device_rows(db, additions):
        db.executemany("""INSERT INTO profiles
            (id,host,username,fingerprint,known_hosts,revision,credential) VALUES(?,?,?,?,?,?,?)""", additions)

    @staticmethod
    def _has_device_batch_reviews(db):
        return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='device_batch_review'").fetchone()

    @classmethod
    def _prune_device_batch_reviews(cls, db):
        if cls._has_device_batch_reviews(db):
            db.execute("""DELETE FROM device_batch_review AS r WHERE NOT EXISTS
                          (SELECT 1 FROM profiles p WHERE p.id=r.slot AND p.host=r.host)""")

    def stage_shared_devices(self, raw):
        """Persist the batch before login; new rows remain ineligible for collection."""
        with self._lock, self._database() as db:
            db.execute("BEGIN IMMEDIATE")
            shared=db.execute("SELECT username FROM shared_account WHERE id=1").fetchone()
            if not shared:
                raise ValueError("공통 조회 계정을 먼저 준비하세요.")
            registered=db.execute("SELECT id,host FROM profiles").fetchall()
            plan=self._classify_device_batch(raw,{host for _,host in registered})
            self._require_ready_device_batch(plan)
            additions=self._new_shared_device_rows(
                (entry["host"] for entry in plan["entries"] if entry["state"]=="new"),registered,shared[0])
            return self._stage_batch_rows(db, additions)

    @staticmethod
    def _device_batch_role_columns(db):
        return {row[1] for row in db.execute("PRAGMA table_info(device_batch_review)")}

    @classmethod
    def _ensure_device_batch_role_columns(cls, db):
        cols=cls._device_batch_role_columns(db)
        for name in ("requested_role","review_pin"):
            if name not in cols:
                db.execute("ALTER TABLE device_batch_review ADD COLUMN "+name+" TEXT")

    def _stage_batch_rows(self, db, additions):
        db.execute("""CREATE TABLE IF NOT EXISTS device_batch_review(
            slot TEXT PRIMARY KEY, host TEXT NOT NULL, state TEXT NOT NULL)""")
        self._ensure_device_batch_role_columns(db)
        self._prune_device_batch_reviews(db)
        self._insert_shared_device_rows(db, additions)
        db.executemany("INSERT INTO device_batch_review(slot,host,state) VALUES (?,?,'not_attempted')",
                       [(row[0], row[1]) for row in additions])
        return [{"id":row[0],"host":row[1],"state":"not_attempted"} for row in additions]

    def stage_first_device_batch(self, raw, username, password, remember):
        # No account update/replacement path: this is only for an empty setup.
        _validate_username(username)
        _validate_password(password, required=True)
        if type(remember) is not bool:
            raise ValueError("계정 보관 방식을 선택하세요.")
        plan=self._classify_device_batch(raw, set())
        self._require_ready_device_batch(plan)
        with self._lock:
            revision=secrets.token_bytes(16)
            with self._database() as db:
                db.execute("BEGIN IMMEDIATE")
                if db.execute("SELECT 1 FROM profiles UNION ALL SELECT 1 FROM shared_account LIMIT 1").fetchone():
                    raise ValueError("기존 장비 또는 공통 계정이 있습니다. 최신 목록에서 다시 확인하세요.")
                additions=self._new_shared_device_rows(
                    (entry["host"] for entry in plan["entries"] if entry["state"]=="new"), (), username)
                encrypted=None
                if remember:
                    payload={"scope":"shared-controller-account","username":username,
                             "revision":revision.hex(),"password":password}
                    encrypted=dpapi.protect(json.dumps(payload,ensure_ascii=False).encode("utf-8"))
                _store_default_account(db, username, replace=True)
                db.execute("INSERT INTO shared_account(id,username,revision,credential) VALUES(1,?,?,?)",
                           (username,revision,encrypted))
                result=self._stage_batch_rows(db,additions)
            # Publish a transient password only after the durable transaction committed.
            self._shared_session=None if remember else (username, revision, password)
            return result

    def commit_registration_review(self, intent, entries, *, authorized):
        """Add reviewed addresses without replacing an account or enabling a collector."""
        # The caller holds the Desktop mutation lock and supplies consumed
        # server-side receipts only. Never accept statuses or keys over HTTP.
        from .registration_preview import _AUTHENTICATED, _OTHER

        if (not isinstance(intent, RegistrationInput) or not 1 <= len(intent.hosts) <= 20
                or len(entries) != len(intent.hosts)):
            raise ValueError("검토한 장비 목록을 다시 확인하세요.")
        new_session = None
        with self._lock:
            with self._database() as db:
                db.execute("BEGIN IMMEDIATE")
                account = db.execute("SELECT username,revision,credential IS NOT NULL "
                                     "FROM shared_account WHERE id=1").fetchone()
                registered, roster_revision = _registration_roster(db)
                if intent.roster_revision != roster_revision:
                    raise ValueError("기존 장비 목록이 바뀌었습니다. 다시 확인하세요.")
                if intent.account_revision is None:
                    if account or registered:
                        raise ValueError("공통 조회 계정 또는 장비 목록이 바뀌었습니다.")
                else:
                    expected = (intent.username,intent.account_revision,int(intent.remember))
                    if account != expected:
                        raise ValueError("공통 조회 계정이 바뀌었습니다. 다시 확인하세요.")
                    _, password, _ = self._read_shared(db)
                    if ((password and password != intent.password) or (intent.remember and not password)):
                        raise ValueError("공통 조회 계정의 인증정보를 다시 확인하세요.")
                    if not password:
                        new_session = (intent.username,intent.account_revision,intent.password)
                additions = self._new_shared_device_rows(intent.hosts,registered,intent.username)
                for host,(state,pin) in zip(intent.hosts,entries,strict=True):
                    if state in _AUTHENTICATED:
                        pinned = db.execute("SELECT fingerprint FROM ssh_host_keys WHERE host=? AND port=22",
                                            (host,)).fetchone()
                        if not isinstance(pin,str) or not pin or pinned != (pin,):
                            raise ValueError("검토 이후 장비 신뢰 정보가 바뀌었습니다. 다시 확인하세요.")
                    elif state not in _OTHER or pin is not None:
                        raise ValueError("장비 확인 결과를 다시 확인하세요.")
                if not authorized():
                    raise ValueError("연결 확인 이후 작업 범위가 바뀌었습니다.")
                if account is None:
                    revision = secrets.token_bytes(16)
                    credential = None
                    if intent.remember:
                        payload = {"scope":"shared-controller-account","username":intent.username,
                                   "revision":revision.hex(),"password":intent.password}
                        credential = dpapi.protect(json.dumps(payload,ensure_ascii=False).encode("utf-8"))
                    else:
                        new_session = (intent.username,revision,intent.password)
                    _store_default_account(db,intent.username,replace=True)
                    db.execute("INSERT INTO shared_account(id,username,revision,credential) VALUES(1,?,?,?)",
                               (intent.username,revision,credential))
                added = self._stage_batch_rows(db,additions)
                for row,(state,pin) in zip(added,entries,strict=True):
                    db.execute("UPDATE device_batch_review SET state=?,review_pin=? WHERE slot=? AND host=?",
                               (state,pin if state in ("role_unknown","verified_mm","verified_wlc") else None,row["id"],row["host"]))
                    row["state"] = state
                if not authorized():
                    raise ValueError("장비 저장 중 작업 범위가 바뀌었습니다.")
            if new_session is not None:
                self._shared_session = new_session
        return added

    def device_batch_reviews(self):
        if not (self.root/"devices.sqlite3").exists():
            return {}
        with self._lock,self._database() as db:
            if not self._has_device_batch_reviews(db):
                return {}
            has_intent={"requested_role","review_pin"} <= self._device_batch_role_columns(db)
            fields="r.requested_role,r.review_pin" if has_intent else "NULL,NULL"
            rows=db.execute(f"""SELECT r.slot,r.state,{fields},k.fingerprint
                FROM device_batch_review r JOIN profiles p ON p.id=r.slot AND p.host=r.host
                LEFT JOIN ssh_host_keys k ON k.host=p.host AND k.port=22""")
            return {slot:{"state":("trust_required" if state in ("verified_wlc","verified_mm")
                                    and (not pin or pin!=current) else state),
                          **({"can_choose_role":True,
                        **({"requested_role":role} if role in ("wlc","mm") else {})}
                        if state=="role_unknown" and pin and pin==current else {})}
                    for slot,state,role,pin,current in rows}

    def verified_registration_key(self, profile, role):
        """The private pin bound to this review must still match the current trust store."""
        with self._lock, self._database() as db:
            row = db.execute("""SELECT r.review_pin FROM device_batch_review r
                JOIN ssh_host_keys k ON k.host=r.host AND k.port=22 AND r.review_pin=k.fingerprint
                WHERE r.slot=? AND r.host=? AND r.state=?""",
                (profile.id,profile.host,"verified_"+role)).fetchone()
            return row[0] if row else None

    def record_device_batch_role_intent(self, profile, role):
        """Record a desired type for an exact authenticated unknown, not verified role."""
        if role not in ("wlc","mm"):
            return False
        with self._lock,self._database() as db:
            db.execute("BEGIN IMMEDIATE")
            if (not self._has_device_batch_reviews(db)
                    or not {"requested_role","review_pin"} <= self._device_batch_role_columns(db)):
                return False
            return db.execute("""UPDATE device_batch_review AS r SET requested_role=?
                WHERE r.slot=? AND r.host=? AND r.state='role_unknown' AND r.review_pin IS NOT NULL
                AND EXISTS (SELECT 1 FROM profiles p JOIN ssh_host_keys k ON k.host=p.host AND k.port=22
                    WHERE p.id=r.slot AND p.host=r.host AND p.username=?
                      AND p.fingerprint=? AND p.known_hosts=? AND k.fingerprint=r.review_pin)
                AND NOT EXISTS (SELECT 1 FROM paused_collection WHERE host=r.host)""",
                (role,profile.id,profile.host,profile.username,profile.fingerprint,profile.known_hosts)).rowcount==1

    def device_batch_credential(self, profile):
        with self._lock,self._database() as db:
            db.execute("BEGIN")
            row=db.execute("""SELECT p.revision,a.revision,p.username,p.fingerprint,p.known_hosts
                FROM device_batch_review r JOIN profiles p ON p.id=r.slot AND p.host=r.host
                JOIN shared_account a ON a.id=1 AND a.username=p.username
                WHERE p.id=? AND p.host=?""",(profile.id,profile.host)).fetchone()
            username,password,_=self._read_shared(db)
            if (not row or tuple(row[2:])!=(profile.username,profile.fingerprint,profile.known_hosts)
                    or username!=profile.username or not password):
                raise ValueError("최신 장비 목록에서 공통 계정을 확인하세요.")
            return tuple(row[:2]),password

    def record_device_batch_review(self, profile, guard, state, *, unknown_key=None):
        if state not in {"verified_mm","verified_wlc","role_unknown","auth_failed","trust_required",
                         "role_blocked","role_conflict","unreachable","connection_failed","close_failed","start_failed"}:
            raise ValueError("장비 연결 확인 상태를 확인하세요.")
        with self._lock,self._database() as db:
            db.execute("BEGIN IMMEDIATE")
            self._ensure_device_batch_role_columns(db)
            return db.execute("""UPDATE device_batch_review SET state=?,
                requested_role=CASE WHEN review_pin=? AND ?='role_unknown' THEN requested_role ELSE NULL END,
                review_pin=?
                WHERE slot=? AND host=? AND EXISTS (
                    SELECT 1 FROM profiles p JOIN shared_account a ON a.id=1 AND a.username=p.username
                    WHERE p.id=? AND p.host=? AND p.revision=? AND a.revision=?
                      AND p.username=? AND p.fingerprint=? AND p.known_hosts=?)""",
                (state,unknown_key,state,unknown_key if state in ("role_unknown","verified_mm","verified_wlc") else None,
                 profile.id,profile.host,profile.id,profile.host,*guard,
                 profile.username,profile.fingerprint,profile.known_hosts)).rowcount==1

    def admit_device_batch(self, profile, guard, role, authenticated_key, *, keep_review=False):
        """Persist only a role whose recent shared-account connection is still trusted."""
        if (role not in ("wlc","mm") or type(authenticated_key) is not str
                or not re.fullmatch(r"SHA256:[A-Za-z0-9+/]{43}",authenticated_key)):
            return False
        with self._lock,self._database() as db:
            db.execute("BEGIN IMMEDIATE")
            row=db.execute("""SELECT r.state,p.revision,a.revision,p.username,p.fingerprint,p.known_hosts,
                    COALESCE(k.fingerprint,''),r.review_pin
                FROM device_batch_review r JOIN profiles p ON p.id=r.slot AND p.host=r.host
                JOIN shared_account a ON a.id=1 AND a.username=p.username
                LEFT JOIN ssh_host_keys k ON k.host=p.host AND k.port=22
                WHERE p.id=? AND p.host=?""",(profile.id,profile.host)).fetchone()
            if (not row or row[0]!="verified_"+role or tuple(row[1:3])!=guard
                    or tuple(row[3:6])!=(profile.username,profile.fingerprint,profile.known_hosts)
                    or row[6]!=authenticated_key or row[7]!=authenticated_key
                    or profile.fingerprint and profile.fingerprint!=authenticated_key):
                return False
            if authenticated_key not in self.trusted_role_keys(profile.id,profile.host):
                return False
            if role=="mm":
                db.execute("INSERT OR REPLACE INTO device_roles(host,role) VALUES(?,'mm')",(profile.host,))
            else:
                db.execute("DELETE FROM device_roles WHERE host=?",(profile.host,))
            if not keep_review:
                db.execute("DELETE FROM device_batch_review WHERE slot=? AND host=?",(profile.id,profile.host))
            return True

    def replacement_impact(self, hosts, username):
        """Return roster impact from one read-only snapshot without loading secrets."""
        _validate_username(username)
        if type(hosts) is not list or len(hosts) > 256:
            raise ValueError("WLC 관리 IP 목록을 확인하세요.")
        addresses = set()
        for host in hosts:
            if type(host) is not str or len(host) > 45:
                raise ValueError("WLC 관리 IP 목록을 확인하세요.")
            address = DeviceProfile("WLC-1", host, username).host
            if address in addresses:
                raise ValueError("중복된 WLC 관리 IP가 있습니다.")
            addresses.add(address)
        path = (self.root / "devices.sqlite3").resolve()
        try:
            with self._lock, closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
                db.execute("BEGIN")
                existing = dict(db.execute("SELECT host,id FROM profiles"))
                removed = {slot for host, slot in existing.items() if host not in addresses}
                groups = display_settings.read_groups(db)["groups"]
                lost_groups = sum(
                    any(member["controller"] in removed for member in group["members"])
                    for group in groups
                )
                lost_exceptions = sum(slot in removed or bool(conflict) for slot, conflict in db.execute(
                    """SELECT e.id, lower(e.username)=lower(?) FROM wlc_account_exceptions e
                       JOIN profiles p ON p.id=e.id AND p.host=e.host
                       AND p.fingerprint=e.fingerprint AND p.known_hosts=e.known_hosts
                       WHERE lower(e.username)!=lower(p.username)""", (username,)
                ))
        except sqlite3.Error as error:
            raise ValueError("저장된 장비 목록의 변경 영향을 확인할 수 없습니다.") from error
        return {"counts": {"existing":len(existing), "retained":len(existing)-len(removed),
                           "added":len(addresses-existing.keys()), "removed":len(removed),
                           "lost_groups":lost_groups, "lost_exceptions":lost_exceptions},
                "removed_slots": removed}

    def configure_shared(self, username, password, remember, hosts):
        """Replace the address list and common account together after validating all inputs."""
        _validate_username(username)
        _validate_password(password, required=False)
        if type(remember) is not bool or not isinstance(hosts, list):
            raise ValueError("서로 다른 WLC 관리 IP를 입력하세요.")
        addresses = [DeviceProfile("WLC-1", host, username).host for host in hosts]
        if len(addresses) != len(set(addresses)):
            raise ValueError("중복된 WLC 관리 IP가 있습니다.")
        with self._lock:
            revision = secrets.token_bytes(16)
            with self._database() as db:
                db.execute("BEGIN IMMEDIATE")
                old_user, old_password, _ = self._read_shared(db)
                if not password and username == old_user:
                    password = old_password
                _validate_password(password, required=True)
                previous = {p.host: p for p in (DeviceProfile(*row) for row in
                            db.execute(f"SELECT {_COLUMNS} FROM profiles"))}
                reserved = {previous[h].id for h in addresses if h in previous}
                ids = (f"WLC-{n}" for n in count(1))
                free = (slot for slot in ids if slot not in reserved)
                updated = []
                for host in addresses:
                    old = previous.get(host)
                    profile = (replace(old, username=username) if old else
                               DeviceProfile(next(free), host, username))
                    updated.append(profile)
                # The endpoint-key table is independent of profile order and lifetime.
                db.execute("DELETE FROM profiles")
                db.executemany("""INSERT INTO profiles(id, host, username, fingerprint, known_hosts,
                                  revision, credential) VALUES(?,?,?,?,?,?,NULL)""", [
                    (p.id, p.host, username, p.fingerprint, p.known_hosts, revision) for p in updated])
                db.execute("""DELETE FROM wlc_account_exceptions AS e WHERE lower(e.username)=lower(?)
                    OR NOT EXISTS (SELECT 1 FROM profiles p WHERE p.id=e.id AND p.host=e.host
                                  AND p.fingerprint=e.fingerprint AND p.known_hosts=e.known_hosts)""",(username,))
                db.execute("DELETE FROM controller_names WHERE host NOT IN (SELECT host FROM profiles)")
                db.execute("DELETE FROM memory_collection_off WHERE host NOT IN (SELECT host FROM profiles)")
                db.execute("DELETE FROM wan_slow_links WHERE host NOT IN (SELECT host FROM profiles)")
                db.execute("DELETE FROM paused_collection WHERE host NOT IN (SELECT host FROM profiles)")
                db.execute("DELETE FROM device_roles WHERE host NOT IN (SELECT host FROM profiles)")
                self._prune_device_batch_reviews(db)
                if (old_user != username or old_password != password) and self._has_device_batch_reviews(db):
                    self._ensure_device_batch_role_columns(db)
                    db.execute("UPDATE device_batch_review SET state='not_attempted', requested_role=NULL, review_pin=NULL")
                _store_default_account(db, username, replace=True)
                display_settings.discard_changed_groups(db)
                display_settings.discard_changed_wlc_sites(db)
                encrypted = None
                if remember:
                    payload = {"scope":"shared-controller-account", "username":username,
                               "revision":revision.hex(), "password":password}
                    encrypted = dpapi.protect(json.dumps(payload, ensure_ascii=False).encode("utf-8"))
                db.execute("""INSERT INTO shared_account(id,username,revision,credential) VALUES(1,?,?,?)
                           ON CONFLICT(id) DO UPDATE SET username=excluded.username,
                           revision=excluded.revision, credential=excluded.credential""",
                           (username, revision, encrypted))
                valid={r[0] for r in db.execute("SELECT id FROM wlc_account_exceptions")}
            self._exception_session={k:v for k,v in self._exception_session.items() if k in valid}
            self._shared_session = None if remember else (username, revision, password)
            self._shared_session_epoch = object()
            self._transient.clear()
            return old_user != username or old_password != password

    def exception_candidate(self, profile, username, password):
        """Validate a manual exception without modifying saved credentials."""
        _validate_username(username)
        _validate_password(password,required=True)
        if profile.username.casefold()==username.casefold():
            raise ValueError("공통 계정과 다른 사용자 이름을 지정하세요.")
        row=self._credential(profile)
        if row is None:
            raise ValueError("장비 등록이 변경되었습니다.")
        return replace(profile,username=username),row[0]

    def save_verified_exception(self, profile, candidate, password, remember, expected_revision,
                                *, registration_evidence=None):
        if type(remember) is not bool or replace(candidate,username=profile.username)!=profile:
            raise ValueError("개별 계정 적용 범위를 확인하세요.")
        _validate_password(password,required=True)
        if candidate.username.casefold()==profile.username.casefold():
            raise ValueError("공통 계정과 다른 사용자 이름을 지정하세요.")
        with self._lock,self._database() as db:
            db.execute("BEGIN IMMEDIATE")
            cur=db.execute(f"SELECT {_COLUMNS},revision FROM profiles WHERE id=?",(profile.id,)).fetchone()
            if not cur or DeviceProfile(*cur[:5])!=profile or cur[5]!=expected_revision:
                raise ValueError("연결 확인 이후 장비 등록이 변경되었습니다.")
            if registration_evidence is not None:
                role,key = registration_evidence
                row=db.execute("SELECT state FROM device_batch_review WHERE slot=? AND host=?",
                               (profile.id,profile.host)).fetchone()
                if (role not in ("mm","wlc") or row!=("auth_failed",)
                        or db.execute("SELECT 1 FROM paused_collection WHERE host=?",(profile.host,)).fetchone()
                        or not isinstance(key,str) or key not in self.trusted_role_keys(profile.id,profile.host)):
                    raise ValueError("등록 장비의 인증·신뢰 및 역할을 다시 확인하세요.")
                if role=="mm":
                    db.execute("INSERT OR REPLACE INTO device_roles(host,role) VALUES(?,'mm')",(profile.host,))
                else:
                    db.execute("DELETE FROM device_roles WHERE host=?",(profile.host,))
                db.execute("DELETE FROM device_batch_review WHERE slot=? AND host=?",(profile.id,profile.host))
            revision=secrets.token_bytes(16)
            blob=None
            if remember:
                payload={"scope":"single-wlc-account","profile":asdict(candidate),
                         "revision":revision.hex(),"password":password}
                blob=dpapi.protect(json.dumps(payload,ensure_ascii=False).encode("utf-8"))
            db.execute("""INSERT OR REPLACE INTO wlc_account_exceptions
                         (id,host,fingerprint,known_hosts,username,revision,credential)
                         VALUES(?,?,?,?,?,?,?)""",
                       (profile.id,profile.host,profile.fingerprint,profile.known_hosts,candidate.username,revision,blob))
        with self._lock:
            if remember:
                self._exception_session.pop(profile.id,None)
            else:
                self._exception_session[profile.id]=(revision,password)

    def exception_metadata(self):
        if not (self.root/"devices.sqlite3").exists():
            return {}
        with self._lock,self._database() as db:
            return {id:{"username":name,"remember":blob is not None,
                        "has_password":blob is not None or (id in self._exception_session and self._exception_session[id][0]==rev)}
                    for id,name,rev,blob in db.execute("""SELECT e.id,e.username,e.revision,e.credential
                       FROM wlc_account_exceptions e JOIN profiles p ON p.id=e.id AND p.host=e.host
                       AND p.fingerprint=e.fingerprint AND p.known_hosts=e.known_hosts
                       WHERE lower(p.username)!=lower(e.username)""")}

    def account_override(self, profile):
        with self._lock,self._database() as db:
            row=db.execute("""SELECT username,revision,credential FROM wlc_account_exceptions e
                    WHERE e.id=? AND e.host=? AND e.fingerprint=? AND e.known_hosts=?
                    AND EXISTS (SELECT 1 FROM profiles p WHERE p.id=e.id AND p.host=e.host
                        AND p.fingerprint=e.fingerprint AND p.known_hosts=e.known_hosts AND p.username=?)
                 """,(profile.id,profile.host,profile.fingerprint,profile.known_hosts,profile.username)).fetchone()
            if not row or row[0].casefold()==profile.username.casefold():
                return None
            candidate=replace(profile,username=row[0])
            user,revision,blob=row
            secret=""
            if blob is None:
                token=self._exception_session.get(profile.id)
                if token and token[0]==revision:
                    secret=token[1]
            else:
                try:
                    x=json.loads(dpapi.unprotect(blob))
                    if (x.get("scope")=="single-wlc-account" and x.get("profile")==asdict(candidate)
                            and x.get("revision")==revision.hex()):
                        _validate_password(x.get("password"),required=True)
                        secret=x["password"]
                except (dpapi.DPAPIError,ValueError,TypeError,AttributeError):
                    pass
            return candidate,secret,blob is not None

    def revert_exception(self, profile):
        with self._lock,self._database() as db:
            db.execute("""DELETE FROM wlc_account_exceptions WHERE id=? AND host=? AND fingerprint=? AND known_hosts=?
                    AND EXISTS (SELECT 1 FROM profiles WHERE id=? AND host=? AND fingerprint=? AND known_hosts=?)""",
                       (profile.id,profile.host,profile.fingerprint,profile.known_hosts,
                        profile.id,profile.host,profile.fingerprint,profile.known_hosts))
            self._exception_session.pop(profile.id,None)

    def set_default_username(self, username, *, replace=False):
        _validate_username(username)
        with self._database() as db:
            _store_default_account(db, username, replace=replace)
            return db.execute("SELECT username FROM default_account WHERE id=1").fetchone()[0]

    def save(self, profile, password, remember):
        if not isinstance(profile, DeviceProfile) or not isinstance(remember, bool):
            raise ValueError("장비 설정을 확인하세요.")
        _validate_password(password, required=remember)
        encrypted = None
        if remember:
            envelope = {"profile": asdict(profile), "password": password}
            encrypted = dpapi.protect(json.dumps(envelope, ensure_ascii=False).encode("utf-8"))
        revision = secrets.token_bytes(16)
        with self._lock:
            with self._database() as db:
                db.execute("BEGIN IMMEDIATE")
                db.execute("""DELETE FROM controller_names WHERE host IN (SELECT host FROM profiles
                    WHERE id=? AND (host<>? OR fingerprint<>? OR known_hosts<>?))""",
                    (profile.id, profile.host, profile.fingerprint, profile.known_hosts))
                db.execute("""INSERT INTO profiles (id, host, username, fingerprint, known_hosts, revision, credential)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(id) DO UPDATE SET host=excluded.host, username=excluded.username,
                        fingerprint=excluded.fingerprint, known_hosts=excluded.known_hosts,
                        revision=excluded.revision, credential=excluded.credential""",
                    (profile.id, profile.host, profile.username, profile.fingerprint, profile.known_hosts,
                     revision, encrypted))
                db.execute("DELETE FROM device_roles WHERE host NOT IN (SELECT host FROM profiles)")
                _store_default_account(db, profile.username)
                display_settings.discard_changed_groups(db)
                display_settings.discard_changed_wlc_sites(db)
            self._transient.pop(profile.id, None)
            if password and not remember:
                self._transient[profile.id] = (revision, password)

    def _credential(self, profile):
        with self._database() as db:
            return db.execute("""SELECT revision, credential FROM profiles
                WHERE id=? AND host=? AND username=? AND fingerprint=? AND known_hosts=?""",
                (profile.id, profile.host, profile.username, profile.fingerprint, profile.known_hosts)).fetchone()

    def password(self, profile):
        with self._lock:
            row = self._credential(profile)
            if row is None:
                return ""
            revision, encrypted = row
            if encrypted is None:
                cached = self._transient.get(profile.id)
                return cached[1] if cached and cached[0] == revision else ""
            try:
                data = json.loads(dpapi.unprotect(encrypted))
                if not isinstance(data, dict) or data.get("profile") != asdict(profile):
                    return ""
                password = data.get("password")
                _validate_password(password, required=True)
                return password
            except (dpapi.DPAPIError, ValueError, TypeError):
                return ""

    def remembered(self, profile):
        row = self._credential(profile)
        return row is not None and row[1] is not None

    def remove(self, id):
        with self._lock:
            with self._database() as db:
                db.execute("DELETE FROM controller_names WHERE host IN (SELECT host FROM profiles WHERE id=?)", (id,))
                db.execute("DELETE FROM memory_collection_off WHERE host IN (SELECT host FROM profiles WHERE id=?)",(id,))
                db.execute("DELETE FROM wlc_account_exceptions WHERE id=?", (id,))
                db.execute("DELETE FROM wan_slow_links WHERE host IN (SELECT host FROM profiles WHERE id=?)", (id,))
                db.execute("DELETE FROM paused_collection WHERE host IN (SELECT host FROM profiles WHERE id=?)",(id,))
                db.execute("DELETE FROM device_roles WHERE host IN (SELECT host FROM profiles WHERE id=?)", (id,))
                db.execute("DELETE FROM profiles WHERE id=?", (id,))
                self._prune_device_batch_reviews(db)
                display_settings.discard_changed_groups(db)
                display_settings.discard_changed_wlc_sites(db)
            self._transient.pop(id, None)
            self._exception_session.pop(id,None)


class HostKeyMismatch(HostKeyUnapproved):
    """The supplied trust source disagrees with the selected target or key."""


def _initialize_host_pins(db):
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='ssh_host_keys'").fetchone():
        return
    db.execute("BEGIN IMMEDIATE")
    db.execute("""CREATE TABLE IF NOT EXISTS ssh_host_keys (
        host TEXT NOT NULL, port INTEGER NOT NULL, fingerprint TEXT NOT NULL,
        PRIMARY KEY(host, port))""")
    # v0.46 profiles always used port 22. Keep verified fingerprints even if
    # the user's first action after upgrading is editing or removing a profile.
    db.execute("""INSERT OR IGNORE INTO ssh_host_keys(host, port, fingerprint)
        SELECT host, 22, fingerprint FROM profiles WHERE fingerprint <> ''""")
    db.commit()


def _remember_host_key(profile, port, fingerprint, stopped, *, pin_store=None):
    # Keep endpoint pins independent of profile edits, deletion and password storage.
    endpoint = (profile.host, port)

    def verified_pin(db):
        if stopped is not None and stopped.is_set():
            raise ConnectionAbortedError("장비 연결을 중지했습니다.")
        saved = db.execute("SELECT fingerprint, known_hosts FROM profiles WHERE host=?",
                           (profile.host,)).fetchone()
        if port == 22 and saved and any(saved) and saved != (profile.fingerprint, profile.known_hosts):
            # An unsaved draft for the same endpoint must honor the stored
            # profile's trust settings, including a legacy selected file.
            keys, revoked = _configured_keys(profile.host, port, *saved)
            if (fingerprint in revoked or (saved[0] and saved[0] != fingerprint)
                    or (keys and all(key.fingerprint != fingerprint for key in keys))):
                raise HostKeyMismatch("저장된 장비 설정의 SSH 키와 일치하지 않습니다.")
        existing = db.execute("SELECT fingerprint FROM ssh_host_keys WHERE host=? AND port=?",
                              endpoint).fetchone()
        if existing is None:
            return False
        if existing[0] != fingerprint:
            raise HostKeyMismatch("이전에 저장한 SSH 키와 달라 인증을 중단했습니다.")
        return True

    try:
        store = Profiles() if pin_store is None else pin_store
        path = store.root / "devices.sqlite3"
        if path.is_file():
            # Profiles._database also initializes the version receipt, which needs a
            # write lock. Verify saved profile restrictions and the pin in one snapshot.
            with closing(sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True)) as reader:
                reader.execute("BEGIN")
                pins = reader.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='ssh_host_keys'")
                if pins.fetchone() and verified_pin(reader):
                    return
        # A first contact or legacy migration must recheck under the writer lock.
        # Never release the password before the new pin has committed.
        with store._database() as db:
            db.execute("BEGIN IMMEDIATE")
            if not verified_pin(db):
                db.execute("INSERT INTO ssh_host_keys(host, port, fingerprint) VALUES(?, ?, ?)",
                           (*endpoint, fingerprint))
    except (HostKeyUnapproved, ConnectionAbortedError):
        raise
    except (OSError, RuntimeError, ValueError, sqlite3.Error):
        raise HostKeyUnapproved("현재 사용자의 SSH 키 기록을 읽거나 저장할 수 없습니다.") from None


class DeviceShellUnavailable(RuntimeError):
    """The login succeeded, but the Aruba CLI channel could not be opened."""


class DeviceShellDisconnected(DeviceShellUnavailable):
    """The SSH transport dropped while opening the authenticated shell."""


class DevicePromptUnavailable(DeviceShellUnavailable):
    """The channel opened but the CLI prompt could not be recognized."""


class _FingerprintPolicy:
    def __init__(self, expected, revoked):
        self.expected = expected
        self.revoked = revoked

    def missing_host_key(self, client, hostname, key):
        # SSHClient invokes this after key exchange and before authentication.
        if key.fingerprint in self.revoked:
            raise HostKeyMismatch("해당 SSH 지문은 known_hosts에서 폐기한 키입니다.")
        if self.expected and not hmac.compare_digest(key.fingerprint, self.expected):
            raise HostKeyMismatch("장비의 SSH 키와 확인한 지문이 일치하지 않습니다.")


def _host_matches(patterns, name):
    from paramiko import HostKeys
    positive = False
    for pattern in patterns.split(","):
        negated = pattern.startswith("!")
        pattern = pattern.removeprefix("!")
        if pattern.startswith("|"):
            # Both OpenSSH v1 fields are canonical Base64 encodings of 20 bytes.
            sha1_b64 = r"[A-Za-z0-9+/]{26}[AEIMQUYcgkosw048]="
            if not re.fullmatch(rf"\|1\|{sha1_b64}\|{sha1_b64}", pattern):
                raise ValueError("invalid hashed known_hosts entry")
            matches = hmac.compare_digest(HostKeys.hash_host(name, pattern), pattern)
        else:
            # OpenSSH host patterns use * and ?. IPv6 and port brackets are literal.
            matches = fnmatchcase(name, pattern.replace("[", "[[]"))
        if matches:
            if negated:
                return False
            positive = True
    return positive


def _known_keys(path, name):
    from paramiko.hostkeys import HostKeyEntry
    trusted = []
    revoked = set()
    requires_ca = False
    with path.open(encoding="utf-8-sig") as stream:
        for line in stream:
            fields = line.split()
            if not fields or fields[0].startswith("#"):
                continue
            marker = fields.pop(0) if fields[0].startswith("@") else ""
            if not fields or fields[0].startswith("@") or (len(fields) == 1
                    and not any(c in fields[0] for c in ".:|")):
                raise ValueError("missing known_hosts target")
            if not _host_matches(fields[0], name):
                continue
            if len(fields) < 3 or marker not in ("", "@revoked", "@cert-authority"):
                raise ValueError("invalid known_hosts entry")
            if marker == "@cert-authority":
                requires_ca = True
                continue
            entry = HostKeyEntry.from_line(" ".join(fields[:3]))
            if entry is None or entry.key is None:
                raise ValueError("unsupported known_hosts entry")
            if marker == "@revoked":
                revoked.add(entry.key.fingerprint)
            else:
                trusted.append(entry.key)
    if requires_ca and not trusted:
        raise HostKeyUnapproved("이 장비의 known_hosts 항목에 인증 기관의 호스트 인증서 검증이 필요합니다.")
    return trusted, revoked


def _configured_keys(host, port, fingerprint, known_hosts):
    import paramiko
    name = host if port == 22 else f"[{host}]:{port}"
    path = Path(known_hosts) if known_hosts else Path.home() / ".ssh" / "known_hosts"
    try:
        keys, revoked = _known_keys(path, name)
    except FileNotFoundError:
        if known_hosts or path.is_symlink():
            raise HostKeyUnapproved("known_hosts 파일을 찾을 수 없습니다.") from None
        keys, revoked = [], set()
    except (OSError, ValueError, IndexError, AssertionError, paramiko.SSHException, paramiko.hostkeys.InvalidHostKey):
        raise HostKeyUnapproved("known_hosts 파일을 읽거나 확인할 수 없습니다.") from None
    if fingerprint in revoked:
        raise HostKeyMismatch("해당 SSH 지문은 known_hosts에서 폐기한 키입니다.")
    if keys:
        keys = [key for key in keys if key.fingerprint not in revoked
                and (not fingerprint or key.fingerprint == fingerprint)]
        if not keys:
            raise HostKeyMismatch("known_hosts의 유효한 키와 장비 지문을 확인하세요.")
    elif known_hosts:
        raise HostKeyUnapproved("선택한 known_hosts 파일에 이 장비의 신뢰 항목이 없습니다.")
    return keys, revoked


class _DeviceSocket(socket.socket):
    """Interrupt a pending TCP connection and subsequent SSH packets at Stop."""

    def __init__(self, host, stopped):
        super().__init__(socket.AF_INET6 if ":" in host else socket.AF_INET, socket.SOCK_STREAM)
        self.stopped = stopped

    def _check(self):
        if self.stopped.is_set():
            self.close()
            raise ConnectionAbortedError(errno.ECONNABORTED, "장비 연결을 중지했습니다.")

    def connect_device(self, host, port, timeout=SSH_CONNECT_TIMEOUT):
        self._check()
        self.setblocking(False)
        result = self.connect_ex((host, port))
        if result in (errno.EINPROGRESS, errno.EWOULDBLOCK, errno.EALREADY, errno.EINTR):
            deadline = time.monotonic() + timeout
            while True:
                self._check()
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("SSH 연결 제한 시간이 지났습니다.")
                _, ready, errors = select.select([], [self], [self], min(.1, remaining))
                if ready or errors:
                    result = self.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR)
                    break
        if result:
            raise OSError(result, os.strerror(result))
        self.settimeout(timeout)

    def send(self, data, flags=0):
        # Paramiko writes each encrypted packet here, including authentication.
        if self.stopped.is_set():
            self.close()
            raise EOFError
        return super().send(data, flags)

    def recv(self, size, flags=0):
        # The Paramiko transport polls its socket, including while waiting for a banner or PTY.
        if self.stopped.is_set():
            self.close()
            return b""
        return super().recv(size, flags)


class _DeviceSSH(PinnedSSH):
    def __init__(self, profile, port, stopped, *, connect_timeout=SSH_CONNECT_TIMEOUT, role_keys=None,
                 rejoin_authority=None, pin_store=None):
        if rejoin_authority is not None and (not callable(rejoin_authority) or stopped is None
                or not profile.fingerprint or role_keys!=(profile.fingerprint,)):
            raise ValueError("재개 자격 및 기존 SSH 키를 확인하세요.")
        super().__init__(profile.host, profile.known_hosts, port=port, connect_timeout=connect_timeout)
        self.profile = profile
        self.role_keys = role_keys
        self.pin_store = pin_store
        self._rejoin_authority = rejoin_authority
        self.stopped = stopped
        self._device_socket = None

    def close_cli(self):
        # The cancellable socket rejects packets after Stop. Do not try to
        # send SSH channel EOF/CLOSE through it; terminate the entire local
        # transport instead. This is not a claim that a WLC command ended.
        self.close()

    def close(self):
        sock = self._device_socket
        try:
            if sock is not None:
                sock.close()
                if sock.fileno() != -1:
                    raise OSError("local SSH socket close unconfirmed")
                self._device_socket = None
        finally:
            # Even a socket close error must attempt Paramiko cleanup, and
            # must propagate so DeviceMonitor retains its owner guard.
            super().close()

    def _connect_client(self, client, username, password):
        from paramiko.auth_strategy import Password

        def verified_password():
            # Called after key exchange and known_hosts verification on this transport.
            key = client.get_transport().get_remote_server_key()
            if self.role_keys is not None and key.fingerprint not in self.role_keys:
                raise HostKeyMismatch("승인된 역할 조회 대상의 SSH 키와 일치하지 않습니다.")
            if self._rejoin_authority is None:
                args = (self.profile, self.port, key.fingerprint, self.stopped)
                if self.pin_store is None:
                    _remember_host_key(*args)
                else:
                    _remember_host_key(*args, pin_store=self.pin_store)
            self.host_key_fingerprint = key.fingerprint
            if self.stopped is not None and self.stopped.is_set():
                raise ConnectionAbortedError("장비 연결을 중지했습니다.")
            if self._rejoin_authority is not None and (self._rejoin_authority() is not True or self.stopped.is_set()):
                raise ConnectionAbortedError("저장소 복구 자동 재개 자격이 변경되었습니다.")
            return password

        sock = _DeviceSocket(self.host, self.stopped) if self.stopped is not None else None
        self._device_socket = sock
        try:
            if sock is not None:
                sock.connect_device(self.host, self.port, timeout=min(self.connect_timeout, SSH_TCP_DEADLINE))
            client.connect(self.host, port=self.port, username=username, sock=sock,
                           timeout=self.connect_timeout, banner_timeout=SSH_BANNER_TIMEOUT,
                           auth_timeout=SSH_AUTH_TIMEOUT, channel_timeout=SSH_CHANNEL_TIMEOUT,
                           auth_strategy=Password(username, verified_password))
            transport = client.get_transport()
            if transport is not None:
                try:
                    transport.set_keepalive(30)
                except Exception:
                    pass
        except BaseException:
            if sock is not None:
                sock.close()
            raise

    def _configure_trust(self, client):
        import paramiko
        fingerprint = self.profile.fingerprint
        keys, revoked = _configured_keys(self.host, self.port, fingerprint, self.known_hosts)
        if keys:
            name = self.host if self.port == 22 else f"[{self.host}]:{self.port}"
            for key in keys:
                client.get_host_keys().add(name, key.get_name(), key)
            client.set_missing_host_key_policy(paramiko.RejectPolicy())
        else:
            client.set_missing_host_key_policy(_FingerprintPolicy(fingerprint, revoked))


def open_session(profile, password, *, port=22, stopped=None, connect_timeout=SSH_CONNECT_TIMEOUT, role_keys=None,
                 rejoin_authority=None, _pin_store=None):
    import paramiko
    if not isinstance(profile, DeviceProfile):
        raise ValueError("장비 설정을 확인하세요.")
    _validate_password(password, required=True)
    if _pin_store is not None and not isinstance(_pin_store, Profiles):
        raise ValueError("invalid local SSH pin store")
    transport = _DeviceSSH(profile, port, stopped, connect_timeout=connect_timeout, role_keys=role_keys,
                           rejoin_authority=rejoin_authority, pin_store=_pin_store)
    try:
        transport.connect(profile.username, password)
    except paramiko.BadHostKeyException:
        raise HostKeyMismatch("장비의 SSH 키가 known_hosts 항목과 일치하지 않습니다.") from None
    except Exception as exc:
        if stopped is not None and stopped.is_set():
            raise ConnectionAbortedError("장비 연결을 중지했습니다.") from None
        if is_ssh_algorithm_incompatible(exc) and not isinstance(exc, SSHAlgorithmIncompatible):
            raise SSHAlgorithmIncompatible("장비의 SSH 알고리즘(KEX/호스트키/암호화)이 보안 정책과 호환되지 않습니다.") from None
        raise
    session = ShellSession(transport)
    try:
        session.open()
        if stopped is not None and stopped.is_set():
            raise ConnectionAbortedError
    except Exception as exc:
        try:
            session.close()
        except (EOFError, OSError, paramiko.SSHException):
            pass
        finally:
            transport.close()
        if stopped is not None and stopped.is_set():
            raise ConnectionAbortedError("장비 연결을 중지했습니다.") from None
        if isinstance(exc, ShellPromptTimeout):
            raise DevicePromptUnavailable("CLI 프롬프트를 확인하지 못했습니다.") from None
        if is_ssh_disconnect(exc):
            raise DeviceShellDisconnected("SSH 인증 후 CLI를 여는 중 연결이 끊겼습니다.") from None
        raise DeviceShellUnavailable("SSH 인증에 성공했으나 장비 CLI를 열 수 없습니다.") from None
    session.host_key_fingerprint = transport.host_key_fingerprint
    return session
