"""Runtime policy for registered AOS 8 controllers without local overrides.

A policy is not a site attestation. Never create approval files or reviewer
records. A present file, including an explicit opt-out, owns the entire scope.
"""
from dataclasses import dataclass, field
from hashlib import sha256
import json
import secrets
import sys

from .field_validation import FINGERPRINT, VERSION, current_pins, load_approvals
from .service_config import safe_path
from .live_clients import ClientApproval, load_client_approvals
from .station_validation import StationApproval, load_station_approvals
from .live_neighbors import NeighborApproval, load_neighbor_approvals
from .association_history import key_envelope, load_key
from .dpapi import unprotect


def tag(*context):
    # Non-hex prefix can never equal the digest of a signed-off manifest.
    return "auto:" + sha256(json.dumps(context).encode()).hexdigest()[:59]


@dataclass(frozen=True)
class ObservedRadio:
    controller: str
    ip: str
    tag: str
    lookup: object = field(repr=False, compare=False)
    # Interface bounds only. Actual access expires with the session/version.
    approved_at: int = 0
    valid_until: int = 253402300799

    def permits(self, identity, key, observed_at, now, version_at, *, max_version_age=660):
        if not (isinstance(identity, tuple) and len(identity) == 2
                and isinstance(identity[0], str) and identity[0].strip()
                and isinstance(identity[1], str) and VERSION.fullmatch(identity[1])
                and 0 <= version_at <= observed_at <= now < self.valid_until
                and now - version_at <= max_version_age):
            return False
        return self.matches_key(key)

    def matches_key(self, key):
        if not self.lookup or not isinstance(key, str) or not FINGERPRINT.fullmatch(key):
            return False
        try:
            # Desktop pins one key. A service known_hosts entry may list several.
            return key in current_pins(self).split(",")
        except (OSError, ValueError, AttributeError, TypeError, RuntimeError):
            return False


def missing(cfg, name):
    try:
        safe_path(cfg.root, "config/" + name + ".json").stat()
    except FileNotFoundError:
        return True
    return False


def radios(cfg, lookup):
    if not missing(cfg, "radio-validation"):
        return load_approvals(cfg)
    return {t.id: ObservedRadio(t.id, t.ip, tag(cfg.site, t.id, t.ip), lookup) for t in cfg.targets}


def policy(cfg, name, parents, loader, factory, *args, **kwargs):
    """Never fill gaps in an explicitly scoped controller list."""
    if not missing(cfg, name):
        return loader(cfg, parents, *args, **kwargs)
    return {slot: factory(slot, parent) for slot, parent in parents.items()}


def clients(cfg, radio):
    return policy(cfg, "client-validation", radio, load_client_approvals,
                  lambda slot, r: ClientApproval(r.tag, r.approved_at, r.valid_until, True, tag("client", r.tag)))


def stations(cfg, client):
    return policy(cfg, "station-validation", {k:v for k,v in client.items() if v.automatic},
                  load_station_approvals,
                  lambda slot, c: StationApproval(c.tag, c.approved_at, c.valid_until, tag("station", c.tag)))


def neighbors(cfg, radio):
    return policy(cfg, "neighbor-validation", radio, load_neighbor_approvals,
                  lambda slot, r: NeighborApproval(r.tag, r.approved_at, r.valid_until, True, None, None))


def history_secret(cfg):
    """Keep an explicit installation's key, or provision a user-bound key locally."""
    if not missing(cfg, "association-history"):
        return load_key(cfg)
    if sys.platform != "win32":
        # Non-Windows synthetic runs have no DPAPI. Never persist a plaintext key.
        return secrets.token_bytes(32)
    path = safe_path(cfg.root, "data/observed-history.dpapi")
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        envelope = key_envelope(cfg)
        try:
            with path.open("xb") as stream:
                stream.write(envelope)
        except FileExistsError:
            pass
    if not path.is_file() or path.stat().st_size > 65536:
        raise ValueError("invalid observed history key")
    raw = unprotect(path.read_bytes())
    prefix = b"AWQM-history-v1\0" + cfg.site.encode("ascii") + b"\0"
    if not raw.startswith(prefix) or len(raw) != len(prefix) + 32:
        raise ValueError("observed history key context mismatch")
    return raw[len(prefix):]
