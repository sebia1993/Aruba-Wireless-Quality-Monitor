"""Shared desktop policy, target records and local path validation."""
from dataclasses import dataclass, fields
from math import isfinite
from pathlib import Path
import json, re, sys, ctypes

ID=re.compile(r"[A-Za-z0-9_.-]{1,64}",re.ASCII)
USER=re.compile(r"[A-Za-z0-9_.@\\-]{1,128}",re.ASCII)


@dataclass(frozen=True)
class HangPolicy:
    enabled: bool = True
    mode: str = "shadow"
    allow_bulk_assoc_failure: bool = False
    allow_targeted_detail: bool = False
    h03_min_active_clients: int = 3
    common_impact_min_aps: int = 5
    common_impact_ratio: float = 0.20
    common_impact_abs_aps: int = 20
    bulk_fail_max_sec: float = 5.0
    bulk_fail_max_bytes: int = 2097152
    bulk_fail_max_rows: int = 10000
    raw_retention_days: int = 14
    exclude_ap_modes: tuple = ("AM", "Monitor", "Spectrum")
    exclude_ap_group_patterns: tuple = ("*WIPS*",)
    export_mask_client_pii: bool = True
    role_probe_allow_switches_fallback: bool = False
    alert_suppression_minutes: int = 30
    investigation_max_seconds: int = 300
    investigation_queue_wait_seconds: int = 300

    @classmethod
    def from_settings(cls, values):
        defaults = cls()
        if not isinstance(values, dict) or values.keys() - {f.name for f in fields(cls)}:
            raise ValueError("invalid hang detection settings")
        options = dict(values)
        for name, value in values.items():
            kind = type(getattr(defaults, name))
            if kind is tuple:
                valid = isinstance(value, list) and len(value) <= 100 and all(
                    isinstance(term, str) and 0 < len(term) <= 128 and term.isprintable()
                    for term in value)
                if valid:
                    options[name] = tuple(value)
            elif kind is float:
                valid = type(value) in (int, float) and 0 < value <= 2147483647 and isfinite(value)
            elif kind is int:
                valid = type(value) is int and 0 < value <= 2147483647
            else:
                valid = type(value) is kind
            if not valid:
                raise ValueError("invalid hang detection setting")
        policy = cls(**options)
        if policy.mode not in ("shadow", "alert") or policy.common_impact_ratio > 1:
            raise ValueError("invalid hang detection mode or ratio")
        return policy


def load_hang_policy(root, default=None):
    """Load Hang policy with v1.5 Path C default-enabled migration on new installs and upgrades."""
    from dataclasses import replace
    base = default
    if base is None:
        profile = safe_path(root, "config/hang-policy.json")
        try:
            with profile.open("rb") as stream:
                limits = stream.read(16385)
        except FileNotFoundError:
            base = HangPolicy()
        else:
            if len(limits) > 16384:
                raise ValueError("invalid desktop hang policy")
            base = HangPolicy.from_settings(json.loads(limits))
    path = safe_path(root, "config/hang-pilot.json")
    try:
        with path.open("rb") as stream:
            raw = stream.read(1025)
    except FileNotFoundError:
        # Owner Decision 3: Path C is unconditionally default-enabled on new installs and upgrades.
        return replace(base, enabled=True)
    if len(raw) > 1024:
        raise ValueError("invalid pilot settings")
    data = json.loads(raw)
    if (not isinstance(data, dict) or not {"enabled"} <= set(data)
            or set(data) - {"enabled", "explicit"}
            or type(data["enabled"]) is not bool
            or ("explicit" in data and type(data["explicit"]) is not bool)):
        raise ValueError("invalid pilot settings")
    # Legacy pre-v1.5 {"enabled": false} without explicit v1.5 opt-out migrates to Path C enabled.
    if data["enabled"] is False and data.get("explicit") is not True:
        return replace(base, enabled=True)
    return replace(base, enabled=data["enabled"])


def set_hang_pilot(root, enabled):
    from .fs_safe import atomic_write_text
    if type(enabled) is not bool:
        raise ValueError("invalid pilot toggle")
    path = safe_path(root, "config/hang-pilot.json")
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    atomic_write_text(path, json.dumps({"enabled": enabled, "explicit": True}))

@dataclass(frozen=True)
class Target:
    id:str
    ip:str
    username:str

@dataclass(frozen=True)
class Config:
    root:Path
    account:str
    site:str
    targets:tuple
    hang_detection: HangPolicy = HangPolicy()

def core_only_enabled(root):
    """Restart-scoped, fail-closed switch; does not grant any CLI approval."""
    def unique(pairs):
        out = dict(pairs)
        if len(out) != len(pairs):
            raise ValueError("duplicate runtime scope field")
        return out
    try:
        path = safe_path(root, "config/runtime-scope.json")
        if not path.is_file() or path.stat().st_size > 1024:
            return True
        with path.open("rb") as stream:
            raw = stream.read(1025)
        if len(raw) > 1024:
            return True
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=unique)
        return not (isinstance(value, dict) and set(value) == {"version", "extended"}
                    and type(value["version"]) is int and value["version"] == 1
                    and value["extended"] is True)
    except (OSError, ValueError):
        return True

def safe_path(root,relative):
    if not isinstance(relative,str) or not relative or "\x00" in relative:
        raise ValueError("invalid relative path")
    # Reject drive/UNC/ADS and traversal even when tests run on Linux.
    parts=relative.replace("\\","/").split("/")
    if any(not p or p in (".","..") or ":" in p or p.endswith((" ",".")) for p in parts):
        raise ValueError("unsafe relative path")
    root=Path(root).absolute()
    for check in range(2):
        p=root
        for part in parts:
            p=p/part
            if p.is_symlink() or getattr(p,"is_junction",lambda:False)():
                raise ValueError("reparse points not supported")
        resolved=p.resolve()
        if root.resolve() in resolved.parents:
            return resolved
        # NTFS may move a SQLite sidecar into $Deleted between the two
        # lookups in realpath, or leave an extended-length prefix in place.
        # Never use that path. Validate the original components again once,
        # including every reparse and containment check.
        if (check or sys.platform!="win32" or not p.name.endswith(("-wal","-shm","-journal"))
                or not (str(resolved)=="\\\\?\\"+str(p) or re.fullmatch(
                    r"\\\\\?\\[A-Z]:\\\$Extend\\\$Deleted\\[0-9A-F]+",str(resolved),re.I))):
            break
    raise ValueError("path escapes protected root")

def fixed_local(path):
    p=Path(path).absolute()
    if not p.is_absolute() or p.is_symlink() or getattr(p,"is_junction",lambda:False)():
        raise ValueError("local fixed path required")
    if sys.platform=="win32":
        if str(p).startswith(("\\\\","//")):raise ValueError("UNC paths prohibited")
        if ctypes.windll.kernel32.GetDriveTypeW(str(p.anchor))!=3:
            raise ValueError("fixed local drive required")
    return p.resolve()

def load_profile(cfg):
    """Use standard diagnostic cadence unless a local profile overrides it."""
    p=safe_path(cfg.root,"config/collection.json")
    if not p.exists():return "standard"
    if p.stat().st_size>4096:raise ValueError("collection profile too large")
    d=json.loads(p.read_text(encoding="utf-8"))
    if d=={"version":1,"profile":"safe"}:return "safe"
    if isinstance(d,dict) and type(d.get("version")) is int and d.get("authorized",True) is True:
        if {k:v for k,v in d.items() if k!="authorized"}=={"version":1,"profile":"standard"}:
            return "standard"
    raise ValueError("unsupported or unauthorized collection profile")
