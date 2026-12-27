"""Synthetic sidecars for rendering fixtures without an on-disk device profile."""
import json

from awqm.display_settings import index_groups, validate_site_names
from awqm.service_config import safe_path


def service_groups(cfg):
    """Optional protected sidecar. Never block collection on a bad display label."""
    try:
        path = safe_path(cfg.root, "config/display-groups.json")
        if not path.exists():
            return {}, False
        if not path.is_file() or path.stat().st_size > 128000:
            raise ValueError
        document = json.loads(path.read_text(encoding="utf-8"))
        if (type(document) is not dict or set(document) != {"version", "groups"}
                or type(document["version"]) is not int or document["version"] != 1):
            raise ValueError
        return index_groups(document["groups"], {target.id for target in cfg.targets}), False
    except (OSError, ValueError, RecursionError):
        return {}, True


def service_wlc_sites(cfg):
    """Optional protected labels; only matching configured slots and IPs are allowed."""
    def unique(pairs):
        out = dict(pairs)
        if len(out) != len(pairs):
            raise ValueError("duplicate site display field")
        return out

    try:
        path = safe_path(cfg.root, "config/wlc-site-display.json")
        if not path.exists():
            return {}, False
        if not path.is_file() or path.stat().st_size > 128000:
            raise ValueError("site display file too large")
        with path.open("rb") as stream:
            raw = stream.read(128001)
        if len(raw) > 128000:
            raise ValueError("site display file too large")
        cfg_doc = json.loads(raw.decode("utf-8"), object_pairs_hook=unique)
        registered = {target.id: target.ip for target in cfg.targets}
        if (type(cfg_doc) is not dict or set(cfg_doc) != {"version", "sites"}
                or type(cfg_doc["version"]) is not int or cfg_doc["version"] != 1
                or type(cfg_doc["sites"]) is not list or len(cfg_doc["sites"]) > len(registered)):
            raise ValueError("invalid site display schema")
        labels = {}
        for site in cfg_doc["sites"]:
            if type(site) is not dict or set(site) != {"controller", "management_ip", "group_name"}:
                raise ValueError("invalid site display entry")
            slot = site["controller"]
            if (type(slot) is not str or slot in labels or slot not in registered
                    or type(site["management_ip"]) is not str or site["management_ip"] != registered[slot]):
                raise ValueError("unmatched controller site display entry")
            labels[slot] = site["group_name"]
        return validate_site_names(labels, registered), False
    except (OSError, ValueError, RecursionError):
        return {}, True
