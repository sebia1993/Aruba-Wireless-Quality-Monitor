"""Bounded evidence from explicit AP inventory transitions on the same WLC."""
from collections import Counter
from math import isfinite
from hashlib import sha256
from hmac import digest
from secrets import token_bytes
import re
from threading import Lock

from .aos8 import MAC, merge_association_tables
from .service_ap_scope import is_wips_model


_DOWN_KEY = token_bytes(32)
_WINDOW = 30 * 60
_CAPACITY = 4096
_UP = re.compile(r"up(?:\s+[0-9][a-z0-9: ]*)?", re.I | re.ASCII)
_DOWN = re.compile(r"down(?:\s+[0-9][a-z0-9: ]*)?", re.I | re.ASCII)


class APStatusHistory:
    def __init__(self):
        self._lock = Lock()
        self._samples = {}
        self._last = None

    def reset(self):
        with self._lock:
            self._samples = {}
            # Preserve timestamp ordering even after invalidation.

    def record(self, rows, now):
        with self._lock:
            if self._last is not None and now <= self._last:
                return
            prior = self._samples if self._last is not None and now - self._last <= _WINDOW else {}
            self._last = now
            self._samples = {}
            if len(rows) > _CAPACITY:
                return
            ids = Counter(r.get("mac") for r in rows)
            for row in rows:
                key = row.get("mac")
                status = row.get("status")
                if (not isinstance(key, str) or not MAC.fullmatch(key) or key != key.lower() or
                        ids[key] != 1 or is_wips_model(row.get("model")) or not isinstance(status, str)):
                    continue
                if _UP.fullmatch(status.strip()):
                    up = True
                elif _DOWN.fullmatch(status.strip()):
                    up = False
                else:
                    continue
                before = prior.get(key)
                events = () if before is None else tuple(t for t in before[1] if now - t <= _WINDOW)
                if before is not None and before[0] != up:
                    # The two most recent transitions suffice to prove the threshold.
                    events = (*events[-1:], now)
                self._samples[key] = (up, events)

    def alert(self, key, now):
        with self._lock:
            record = self._samples.get(key)
            return 2 if record and len(record[1]) == 2 and all(0 <= now-t <= _WINDOW for t in record[1]) else None


def _verified_inventory_membership(rows, diagnostics):
    if not isinstance(rows, (list, tuple)) or len(rows) > _CAPACITY or not isinstance(diagnostics, dict):
        return None
    if diagnostics.get("parser_contract") != "aos8_database_long_v2":
        return None
    structure = diagnostics.get("structure")
    stage = structure.get("stage2") if isinstance(structure, dict) else None
    checks = ((diagnostics, "primary_footer_count", 1), (diagnostics, "declared_row_count", len(rows)),
              (stage, "parsed_record_count", len(rows)), (stage, "dropped_row_count", 0))
    if (not isinstance(stage, dict) or stage.get("batch_complete") is not True
            or any(type(owner.get(key)) is not int or owner[key] != expected
                   for owner, key, expected in checks)):
        return None
    identities = set()
    for row in rows:
        key = row.get("mac") if isinstance(row, dict) else None
        if not isinstance(key, str) or not MAC.fullmatch(key) or key != key.lower() or key in identities:
            return None
        if key in ("00:00:00:00:00:00", "ff:ff:ff:ff:ff:ff"):
            return None
        identities.add(key)
    return identities


class APInventoryChanges:
    """Compare proved AP membership within one verified controller history.

    The caller supplies only the current successful inventory attempt, and
    resets on failures or scope changes. Do not compare cached inventory.
    """

    def __init__(self):
        self._lock = Lock()
        self._last = None
        self._membership = None
        self._counts = None

    def reset(self):
        with self._lock:
            self._membership = self._counts = None

    def accept(self, rows, diagnostics, stamp):
        if type(stamp) not in (int, float) or not isfinite(stamp) or stamp < 0:
            return
        with self._lock:
            last = self._last
            if last is not None and stamp <= last:
                return
            current = _verified_inventory_membership(rows, diagnostics)
            previous = self._membership
            self._last, self._membership = stamp, current
            self._counts = (
                (len(current - previous), len(previous - current))
                if current is not None and previous is not None and stamp - last <= _WINDOW else None
            )

    def publication(self, stamp):
        if type(stamp) not in (int, float) or not isfinite(stamp):
            return None
        with self._lock:
            if self._counts is not None and 0 <= stamp - self._last <= _WINDOW:
                return self._counts, self._last + _WINDOW
        return None

    def delta(self, stamp):
        result = self.publication(stamp)
        return result[0] if result is not None else None


def down_identity(mac):
    """Return a process-local lookup key, never a serializable public identity."""
    return digest(_DOWN_KEY, mac.replace(":", "").encode("ascii"), sha256)


class APDownDuration:
    """Measured span of explicit same-inventory Down observations, not downtime.

    Each controller/authenticated generation has its own tracker. The caller
    invalidates on unsuccessful or unconfirmed collection. Wired identities
    are internal and must never be serialized to the UI.
    """

    def __init__(self):
        self._lock = Lock()
        self._last = None
        self._starts = None
        self._reports = ()
        self._identified = ()

    def reset(self):
        with self._lock:
            self._starts = None
            self._reports = ()
            self._identified = ()

    @staticmethod
    def _valid_stamp(stamp):
        return type(stamp) in (int, float) and 0 <= stamp <= 1e15 and isfinite(stamp)

    def accept(self, rows, diagnostics, stamp):
        if not self._valid_stamp(stamp):
            return
        with self._lock:
            last = self._last
            if last is not None and stamp <= last:
                return
            self._last = stamp
            if _verified_inventory_membership(rows, diagnostics) is None:
                self._starts = None
                self._reports = ()
                self._identified = ()
                return
            previous = self._starts if self._starts and stamp - last <= _WINDOW else {}
            self._starts = {
                row["mac"]: previous.get(row["mac"], stamp)
                for row in rows
                if isinstance(row.get("status"), str) and _DOWN.fullmatch(row["status"].strip())
                and not is_wips_model(row.get("model"))
            }

            # Render only existing AP display names, not wired identities. An
            # ambiguous or MAC-shaped name cannot single out an AP here.
            names = Counter(row.get("name") for row in rows if isinstance(row.get("name"), str))
            self._reports = tuple(
                (name, int(stamp - self._starts[row["mac"]]))
                for row in rows
                if row["mac"] in self._starts and isinstance((name := row.get("name")), str)
                and 0 < len(name) <= 128 and names[name] == 1
                and not re.fullmatch(r"[0-9a-f]{12}", re.sub(r"[:.\-]", "", name), re.I | re.ASCII)
            )

            # One process-local identity per physical AP. Never serialize these keys,
            # including when a display name is ambiguous or looks like a MAC.
            visible = {name for name, _ in self._reports}
            self._identified = tuple(
                (down_identity(row["mac"]),
                 row["name"] if isinstance(row.get("name"), str) and row.get("name") in visible else "이름 미확인",
                 int(stamp - self._starts[row["mac"]]))
                for row in rows if row["mac"] in self._starts
            )

    def identified_publication(self, stamp, wall):
        """A valid empty inventory and a missing inventory are different results."""
        with self._lock:
            if self._starts is not None and 0 <= stamp - self._last <= _WINDOW:
                return self._identified, self._last + _WINDOW, int(wall - (stamp - self._last))
        return None

    def display_publication(self, stamp):
        if not self._valid_stamp(stamp):
            return None
        with self._lock:
            if self._reports and 0 <= stamp - self._last <= _WINDOW:
                return self._reports, self._last + _WINDOW
        return None

    def snapshot(self, stamp):
        if not self._valid_stamp(stamp):
            return None
        with self._lock:
            if self._starts is None or not 0 <= stamp - self._last <= _WINDOW:
                return None
            return {mac: int(self._last - first) for mac, first in self._starts.items()}


def comparable_active_scopes(inventory, active_rows, controller_host):
    """Current owned AP identities and AP-mode Radio scope, not Association proof."""
    if len(inventory) > _CAPACITY or len(active_rows) > _CAPACITY:
        return {}
    names = Counter(r.get("name") for r in inventory)
    macs = Counter(r.get("mac") for r in inventory)
    active_names = Counter(r["name"] for r in active_rows)
    active_by_name = {r["name"]: r for r in active_rows}
    counts = {}
    for row in inventory:
        name, mac, ip = row.get("name"), row.get("mac"), row.get("ip")
        observed = active_by_name.get(name)
        if (not name or not isinstance(mac, str) or not MAC.fullmatch(mac) or mac != mac.lower() or not ip or
                row.get("switch_ip") != controller_host or names[name] != 1 or macs[mac] != 1 or
                not observed or active_names[name] != 1 or observed["ip"] != ip or "A" not in observed["roles"] or
                not _UP.fullmatch(str(row.get("status", "")).strip()) or
                is_wips_model(row.get("model"))):
            continue
        radios = observed["radios"]
        if (not radios or len({r["radio_id"] for r in radios}) != len(radios) or
                any(type(r["clients"]) is not int or r["clients"] < 0 for r in radios)):
            continue
        scope = name, ip, tuple(sorted((r["radio_id"], r["band"]) for r in radios))
        counts[mac] = (scope, sum(r["clients"] for r in radios))
    return counts



def comparable_client_counts(inventory, active_rows, associations, controller_host, *, resolved=None):
    """Cross-check one owning WLC's complete Association and Active inventories.

    Empty Association output alone never proves a zero for a particular AP.
    Deduplicate exact client claims, but withhold APs touched by a conflicting
    claim and APs whose independent Active per-radio count disagrees.
    """
    if len(associations) > 50_000:
        return {}
    scoped = comparable_active_scopes(inventory, active_rows, controller_host)
    if not scoped:
        return {}
    by_name = Counter()
    conflicted = set()
    measured, conflicts = resolved if resolved is not None else merge_association_tables((associations,))
    for claim in measured.values():
        by_name[claim["ap_name"]] += 1
    for claims in conflicts.values():
        conflicted.update(claim["ap_name"] for claim in claims)
    return {mac: (scope, count) for mac, (scope, count) in scoped.items()
            if scope[0] not in conflicted and by_name[scope[0]] == count}


class APClientDropHistory:
    def __init__(self):
        self._lock = Lock()
        self._last = None
        self._samples = {}
        self._drops = {}

    def reset(self):
        with self._lock:
            self._samples = {}
            self._drops = {}

    def record(self, samples, stamp):
        with self._lock:
            if self._last is not None and stamp <= self._last:
                return
            old = self._samples if self._last is not None and stamp - self._last <= _WINDOW else {}
            self._drops = {}
            self._samples = samples if len(samples) <= _CAPACITY else {}
            self._last = stamp
            for mac, (scope, after) in self._samples.items():
                before = old.get(mac)
                if before is not None and before[0] == scope and before[1] >= 10 and after * 2 <= before[1]:
                    self._drops[mac] = before[1], after

    def alert(self, mac, now):
        with self._lock:
            if self._last is None or not 0 <= now - self._last <= _WINDOW:
                return None
            return self._drops.get(mac)


class APIdleDuration:
    """Evidence for a 24-hour sampled Up/zero span on one owning WLC.

    Consumes only the bounded, corroborated output of comparable_client_counts.
    Unobserved time never makes an AP eligible. The default five-minute
    Association cadence has one minute of grace; a larger gap starts over.
    The caller must invalidate on known failures, ownership or coverage loss.
    """

    _GAP = 360
    _MIN_SPAN = 24 * 60 * 60

    def __init__(self):
        self._lock = Lock()
        self._last = None
        self._starts = {}
        self._reports = ()

    def reset(self):
        with self._lock:
            self._starts = {}
            self._reports = ()

    def record(self, samples, stamp):
        if not APDownDuration._valid_stamp(stamp):
            return
        with self._lock:
            if self._last is not None and stamp <= self._last:
                return
            previous = self._starts if self._last is not None and stamp - self._last <= self._GAP else {}
            self._last = stamp
            self._starts = {}
            self._reports = ()
            if len(samples) > _CAPACITY:
                return

            for mac, (scope, count) in samples.items():
                if count != 0:
                    continue
                old_scope, first = previous.get(mac, (scope, stamp))
                self._starts[mac] = (scope, first if old_scope == scope else stamp)
            self._update_reports(samples)

    def has_candidates(self):
        with self._lock:
            return bool(self._starts)

    def retain_confirmable(self, samples):
        """A newer Inventory or Active result can contradict, but never extend."""
        with self._lock:
            self._starts = {mac: (scope, first) for mac, (scope, first) in self._starts.items()
                            if samples.get(mac) == (scope, 0)}
            self._update_reports(samples)

    def _update_reports(self, samples):
        names = Counter(scope[0] for scope, _ in samples.values())
        self._reports = tuple(
            (name, int(self._last - first))
            for scope, first in self._starts.values()
            if self._last - first >= self._MIN_SPAN and names[(name := scope[0])] == 1
            and 0 < len(name) <= 128
            and not re.fullmatch(r"[0-9a-f]{12}", re.sub(r"[:.\-]", "", name), re.I | re.ASCII)
        )

    def display_publication(self, stamp):
        if not APDownDuration._valid_stamp(stamp):
            return None
        with self._lock:
            if self._reports and 0 <= stamp - self._last <= self._GAP:
                return self._reports, self._last + self._GAP
        return None

    def publication(self, stamp):
        publication = self.display_publication(stamp)
        return publication[0] if publication else ()
