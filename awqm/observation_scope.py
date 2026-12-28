"""Read-only, request-local controller scope for Desktop and Service.

Display groups are registration metadata. RF groups are observed membership
with their own identity and expiry. Never infer one from the other's name.
"""
from collections import Counter
from copy import copy
from dataclasses import dataclass, replace
import sqlite3
from urllib.parse import parse_qsl, urlencode

from .cluster import MEMBERSHIP_MAX_AGE
from .rf_store import RFStore
from .search_filters import validate_filters


@dataclass(frozen=True)
class Scope:
    slots: frozenset
    primary: tuple
    groups: tuple
    standalone: tuple
    unconfirmed: tuple
    problem: str | None
    at: int
    configured: str = ""
    observed: str = ""
    mode: str = "all"
    management_area: str = ""
    management_areas: tuple = ()
    management_windows: tuple = ()
    observed_groups: tuple = ()
    retained_groups: tuple = ()
    retired_groups: tuple = ()

    def public(self):
        return {
            "controllers": [slot for slot in self.primary if slot in self.slots],
            "choices": list(self.primary),
            "service_scope": self.mode, "cluster_group": self.configured, "rf_group": self.observed,
            "groups": list(self.groups), "observed_groups": list(self.observed_groups),
            "retained_groups": list(self.retained_groups),
            "retired_groups": list(self.retired_groups),
            "standalone_controllers": list(self.standalone),
            "unconfirmed_controllers": list(dict.fromkeys(slot for slot, _ in self.unconfirmed)),
            "management_area": self.management_area, "management_areas": list(self.management_areas),
            "standalone_count": len(self.standalone),
            "unconfirmed_count": len(self.unconfirmed),
            "unconfirmed_reasons": dict(Counter(reason for _, reason in self.unconfirmed)),
            "problem": self.problem, "as_of": self.at,
        }


def resolve_scope(view, params, context):
    """Resolve only server-owned registrations. Empty and invalid scopes stay empty."""
    ctx = context() if callable(context) else (context or {})
    controller = params.get("controller", "")
    validate_filters(controller, "")
    mode = params.get("service_scope", "all")
    configured = params.get("cluster_group", "")
    observed = params.get("rf_group", "")
    management = params.get("management_area", "")
    if mode not in ("all", "standalone", "unconfirmed") or any(
        not isinstance(value, str) or len(value) > 128 for value in (configured, observed, management)
    ):
        raise ValueError("invalid observation scope")
    with view.lock:
        now = int(view.clock())
        reg = ctx.get("registered_controllers")
        if reg is None:
            # Record-only views have no registration service. Restrict these to
            # the controllers actually published by the authenticated host.
            reg = getattr(view, "registered_controllers", ()) or tuple(
                row["controller"] for row in (*view.rows, *view.client_rows)
            )
        meta = getattr(view, "meta", {})
        nodes = {r["controller"]: r for r in (meta.get("cluster") or {}).get("nodes", ())}
        published = meta.get("published_at")
        valid = (meta.get("available") and not meta.get("paused") and type(published) is int
                 and 0 <= now - published <= 20)
    roles = ctx.get("device_roles") or {}
    excluded = ctx.get("excluded_managers")
    managers = excluded() if callable(excluded) else frozenset()
    labels = ctx.get("display_groups") or {}
    registered = tuple(dict.fromkeys(reg))
    usable, standalone, unknown = [], [], []
    groups = {}
    for slot in registered:
        role = roles.get(slot, nodes.get(slot, {}).get("device_role", "wlc"))
        if role == "mm" or slot in managers:
            continue
        if role not in ("wlc", "md"):
            unknown.append((slot, "role_unconfirmed"))
            continue
        usable.append(slot)
        label = labels.get(slot, {})
        if not isinstance(label, dict):
            label = {}
        node = nodes.get(slot, {})
        stamp = node.get("observed_at")
        fresh = valid and type(stamp) in (int, float) and 0 <= now - stamp <= MEMBERSHIP_MAX_AGE
        affiliation = node.get("membership_affiliation")
        if ctx.get("display_group_error"):
            unknown.append((slot, "configuration_invalid"))
        elif label.get("type") == "cluster":
            if fresh and affiliation == "standalone":
                unknown.append((slot, "membership_conflict"))
                continue
            key = label["id"]
            group = groups.setdefault(key, {"id": key, "name": label.get("name", key), "controllers": []})
            group["controllers"].append(slot)
        elif fresh and affiliation == "standalone" and not node.get("unknown_peer_count"):
            standalone.append(slot)
        elif not fresh or affiliation != "confirmed":
            unknown.append((slot, "membership_stale" if stamp is not None and not fresh
                            else affiliation or "membership_unknown"))
    for key, group in list(groups.items()):
        if len(group["controllers"]) < 2:
            unknown.extend((slot, "incomplete_group") for slot in group["controllers"])
            del groups[key]
    try:
        details = RFStore(view.store).current_rosters()
    except (OSError, sqlite3.Error, ValueError):
        details = []
    eligible = set(usable) - set(standalone)
    # Empty authoritative groups are positively closed. An unreadable store,
    # stale current rows, ambiguous claims, and role errors are not a removal.
    retired_groups = tuple(row["group"] for row in details if row["members"] == 0)[:64]
    candidates = [
        (row, set(row["member_slots"])) for row in details
        if row["members"] >= 2 and 0 <= now - row["last_at"]
    ]
    occurrences = Counter(slot for _, members in candidates for slot in members)
    current_rosters = tuple(
        {"id": row["group"], "controllers": [slot for slot in usable if slot in members],
         "as_of": row["last_at"]}
        for row, members in candidates
        if len(members) == row["members"] and members <= eligible
        and all(occurrences[slot] == 1 for slot in members)
    )
    observed_groups = tuple(g for g in current_rosters if now - g["as_of"] <= MEMBERSHIP_MAX_AGE)
    retained_groups = tuple(g for g in current_rosters if now - g["as_of"] > MEMBERSHIP_MAX_AGE)
    proven_slots = {slot for group in observed_groups for slot in group["controllers"]}
    # The live node projection can omit membership while the authoritative
    # RF roster still proves it. Do not put the same device in two scopes.
    unknown = [(slot, reason) for slot, reason in unknown if slot not in proven_slots]
    annotated = {slot for slot, _ in unknown}
    # A manual-only group remains independently selectable. If it overlaps
    # a real cluster, its other members have no proven RF affiliation.
    grouped = {slot for group in groups.values() if proven_slots.isdisjoint(group["controllers"])
               for slot in group["controllers"]}
    unknown.extend((slot, "membership_unconfirmed") for slot in usable
                   if slot not in proven_slots | annotated | grouped | set(standalone))
    primary = set(standalone if mode == "standalone" else
                  (slot for slot, _ in unknown if slot in eligible) if mode == "unconfirmed" else usable)
    problem = None
    if ("cluster_group" in params and not configured) or ("rf_group" in params and not observed):
        problem = "invalid_group"
    if configured:
        if configured not in groups:
            problem = "configured_group_unavailable"
        else:
            primary.intersection_update(groups[configured]["controllers"])
    if observed:
        rf = next((r for r in details if r["group"] == observed and r["members"] >= 2), None)
        if not rf or not 0 <= now - rf["last_at"] <= MEMBERSHIP_MAX_AGE:
            problem = "rf_membership_stale"
            held = next((g for g in retained_groups if g["id"] == observed), None)
            primary.intersection_update(held["controllers"] if held else ())
        elif configured and set(rf["member_slots"]).intersection(usable) != primary:
            problem = "membership_conflict"
        elif all(group["id"] != observed for group in observed_groups):
            problem = "membership_conflict"
        else:
            primary.intersection_update(rf["member_slots"])
    management_roster = {}
    configured_areas = ctx.get("management_areas") or {}
    for slot in usable:
        area = configured_areas.get(slot)
        if isinstance(area, str) and area.startswith("ma-") and len(area) <= 128:
            management_roster.setdefault(area, []).append(slot)
    if "management_area" in params:
        if management not in management_roster:
            problem = "management_area_unavailable"
        primary.intersection_update(management_roster.get(management, ()))
    if not primary and not problem:
        problem = "empty_scope"
    choices = tuple(s for s in usable if s in primary)
    if controller and controller not in primary and not problem:
        problem = "controller_outside_scope"
    slots = frozenset() if problem else frozenset([controller] if controller else primary)
    management_windows = ()
    if management and slots and callable(read_windows := ctx.get("management_area_windows")):
        try:
            management_windows = tuple((slot, lo, hi)
                for slot, lo, hi in read_windows(management, slots, now)
                if slot in slots and type(lo) is int and type(hi) is int and 0 <= lo < hi <= now + 1)
        except (OSError, sqlite3.Error, RuntimeError, ValueError, TypeError):
            management_windows = ()
    return Scope(slots, choices, tuple(groups.values()), tuple(standalone), tuple(unknown), problem,
                 now, configured=configured, observed=observed, mode=mode, management_area=management,
                 management_areas=tuple({"id": area, "controllers": members}
                                        for area, members in sorted(management_roster.items())),
                 management_windows=management_windows, observed_groups=observed_groups,
                 retained_groups=retained_groups, retired_groups=retired_groups)


def scoped_cache(cache, slots):
    """Filter the source rows before joining BSS, physical AP, area and inventory metadata."""
    if not isinstance(cache, dict):
        return None
    result = dict(cache)
    for name in ("slots", "ap_model_identity", "ssid_counts"):
        if name in cache:
            result[name] = {k: v for k, v in cache[name].items() if k in slots}
    for name in ("ap_rows", "bss_rows"):
        result[name] = [r for r in cache.get(name, ()) if r["controller"] in slots]
    return result


def scoped_view(view, scope):
    """Bind one publication to the request without changing the collector or another session."""
    slots = scope.slots
    with view.lock:
        selected = copy(view)
        selected.observation_scope = scope
        selected.registered_controllers = tuple(s for s in scope.primary if s in slots)
        selected.rows = [r for r in view.rows if r["controller"] in slots]
        selected.client_rows = [r for r in view.client_rows if r["controller"] in slots]
        keys = {r["id"] for r in selected.rows}
        selected.ap_index = {k: v for k, v in view.ap_index.items() if k in keys}
        selected.outside_owner_conflicts = {
            view.ap_index[r["id"]] for r in view.rows if r["controller"] not in slots and r["id"] in view.ap_index
        }.intersection(selected.ap_index.values())
        selected.neighbor_views = {k: v for k, v in view.neighbor_views.items() if k in keys}
        selected._ap_owner_refs = {k: v for k, v in view._ap_owner_refs.items()
                                   if v[0] in slots and v[1] in slots}
        selected._ap_area_loss_refs = tuple(r for r in view._ap_area_loss_refs if r[0] in slots)
        if view.station_controllers is not None:
            selected.station_controllers = view.station_controllers.intersection(slots)
        if view.radio_observation:
            raw = view.radio_observation
            refs = raw.get("unidentified_reference") or {}
            rows = [r for r in refs.get("rows", ()) if r["controller"] in slots]
            selected.radio_observation = {
                **raw, "controllers": {k: v for k, v in raw["controllers"].items() if k in slots},
                "unidentified_reference": {**refs, "rows": rows, "count": len(rows)},
            }
        if view.client_count_state:
            raw = view.client_count_state
            by_slot = {k: v for k, v in raw.get("controllers", {}).items() if k in slots}
            selected.client_count_state = {**raw, "expected_controllers": len(slots), "controllers": by_slot}
            if set(raw.get("controllers", ())) != slots:
                # Unique clients are not additive. Never reuse global totals under a narrower scope.
                # A full-fleet count is never narrowed arithmetically. Choose
                # the Engine-produced independently merged exact member set.
                selected.client_count_state.update(cohort_controllers=[], last_full_success=None)
                matches = [c for c in raw.get("cluster_cohorts", ())
                           if set(c["members"]) == slots] if scope.observed or scope.configured else ()
                if len(matches) == 1:
                    cohort = matches[0]
                    selected.client_count_state.update(
                        cohort_controllers=cohort["observed_members"],
                        cohort_active_clients=cohort["active"],
                        cohort_conflicting_clients=cohort["conflicts"],
                        cohort_observed_at=cohort["observed_at"],
                        cohort_newest_observed_at=cohort["newest_at"],
                    )
            selected.client_count_state.pop("cluster_cohorts", None)
        selected.meta = dict(view.meta)
        if set(view.registered_controllers) != slots or len(selected.rows) != len(view.rows):
            cluster = view.meta.get("cluster") or {}
            fresh = {slot for slot, item in ((selected.radio_observation or {}).get("controllers") or {}).items()
                     if item.get("strict_fresh")}
            if view.meta.get("coherent_controllers") == len(view.registered_controllers):
                fresh = slots.intersection(view.registered_controllers)
            mapped = (sum(r["controller"] in fresh and r["id"] in selected.ap_index for r in selected.rows)
                      if view.meta.get("mapped_radios") is not None and fresh else None)
            selected.meta.update(
                expected_controllers=len(slots), coherent_controllers=len(fresh), mapped_radios=mapped,
                active_clients=None, unresolved_radios=None, client_conflicts=None, association_coverage=None,
                cluster={"nodes": [r for r in cluster.get("nodes", ()) if r["controller"] in slots],
                         "links": [r for r in cluster.get("links", ()) if r["from"] in slots and r["to"] in slots]},
            )
            selected.last_cluster_links = {k: v for k, v in view.last_cluster_links.items()
                                           if v.get("from") in slots and v.get("to") in slots}
            selected.last_cluster_timing = {s: t for s, t in view.last_cluster_timing.items() if s in slots}
            selected.last_cluster_load = {"ap": None, "client": None}
            selected.active_ap_fallback = None
        return selected


SCOPE_KEYS = frozenset({"cluster_group", "service_scope", "rf_group", "management_area"})
AP_CLIENT_USAGE = "/api/ap-client-usage"
AP_CLIENT_USAGE_ROUTES = frozenset(AP_CLIENT_USAGE + suffix for suffix in ("", "/start", "/stop", "/discard"))
SCOPED_PATHS = frozenset({
    "/api/ap-availability", "/api/ap-focus", "/api/ap-focus/detail",
    "/api/observations/wlcs", "/api/observations/diagnostics", "/api/observations/aps", "/api/observations/ap", "/api/observations/ssids", "/api/observations/clients",
    "/api/operations/overview", "/api/neighbors", "/api/radios", "/api/radio", "/api/ap-radios", "/api/client", "/api/clients",
    "/api/history", "/api/incidents", "/api/incidents/as-of", "/api/incidents/manual-investigation",
    "/api/incidents/targets", "/api/incidents/cases",
    "/api/incident", "/api/incident/summary", "/api/incident/evidence", "/api/incident/report",
    "/api/rf/groups", "/api/rf/rankings", "/api/rf/radio", "/api/rf/hourly", "/api/rf/export",
}) | AP_CLIENT_USAGE_ROUTES


def bind_scope(path, view, context):
    """Remove only the additional scope fields; retain endpoint-specific strict query validation."""
    route = path.path.rsplit(".", 1)[0]
    if route not in SCOPED_PATHS or not path.query:
        return path, view, None
    pairs = parse_qsl(path.query, strict_parsing=True, keep_blank_values=True, max_num_fields=32)
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("duplicate query field")
    # Incident search also accepts direct links with no filter. The default
    # service set must still exclude MM and retired registrations.
    batch = route == "/api/incidents/manual-investigation" and ("batch" in fields or "snapshot" in fields)
    if (not batch and not SCOPE_KEYS.intersection(fields)
            and route not in ("/api/incidents/targets", "/api/incidents/cases")
            and not (route in AP_CLIENT_USAGE_ROUTES and "controller" in fields)):
        return path, view, None
    if route == "/api/radios" and not {"service_scope", "cluster_group", "management_area"}.intersection(fields):
        return path, view, None  # Preserve legacy full registration choices alongside a Radio-only RF filter.
    if route in ("/api/operations/overview", "/api/rf/hourly") and not {"service_scope", "rf_group", "management_area"}.intersection(fields):
        return path, view, None  # Original toolbar / hourly API already validates cluster_group.
    scope = resolve_scope(view, fields, context)
    removable = SCOPE_KEYS
    if route in AP_CLIENT_USAGE_ROUTES or route in ("/api/ap-focus/detail", "/api/radio", "/api/neighbors", "/api/client", "/api/incident", "/api/incident/summary",
                 "/api/incident/evidence", "/api/incident/report", "/api/rf/groups", "/api/rf/radio"):
        removable = removable | {"controller"}
    stripped = path._replace(query=urlencode([(k, v) for k, v in pairs if k not in removable]))
    selected = scoped_view(view, scope)
    # When no group was requested, a WLC scan still requires an authorized
    # current inventory. Preserve the single-WLC history policy and enforce
    # the actual controller column on raw readings in manual_investigation.
    # A current AP read can also include a prior Radio receipt (paused
    # collection) or the beginning of a consecutive warning. Verify those
    # times against the selected group's actual membership as for history.
    ap_evidence = (route in ("/api/observations/aps", "/api/observations/ap")
                   and (scope.observed or scope.management_area or scope.configured))
    if ap_evidence or route in HISTORY_ROUTES and (not batch or SCOPE_KEYS.intersection(fields)):
        selected.history_windows, selected.history_basis = _history_windows(view, scope)
    return stripped, selected, scope


HISTORY_ROUTES = {
    "/api/ap-availability",
    "/api/ap-focus", "/api/ap-focus/detail",
    "/api/incidents/targets", "/api/incidents/cases",
    "/api/history", "/api/incidents", "/api/incidents/as-of", "/api/incidents/manual-investigation",
    "/api/incident", "/api/incident/summary", "/api/incident/evidence", "/api/incident/report",
    "/api/rf/hourly",
}


def _history_windows(view, scope):
    """Do not apply the latest display-group label retroactively to a former owner."""
    if scope.management_area:
        if not scope.configured and not scope.observed and scope.mode == "all":
            return scope.management_windows, ("confirmed_intervals" if scope.management_windows else "membership_unconfirmed")
        peer, _ = _history_windows(view, replace(scope, management_area="", management_windows=()))
        by_slot = {}
        for slot, lo, hi in peer:
            by_slot.setdefault(slot, []).append((lo, hi))
        windows = tuple(
            (slot, max(lo, a), min(hi, b))
            for slot, lo, hi in scope.management_windows for a, b in by_slot.get(slot, ())
            if max(lo, a) < min(hi, b)
        )
        return windows, ("confirmed_intervals" if windows else "membership_unconfirmed")
    if scope.mode in ("standalone", "unconfirmed"):
        # A self-only membership snapshot proves no earlier standalone history.
        return (), "membership_unconfirmed"
    if not scope.configured and not scope.observed:
        return tuple((slot, 0, scope.at + 1) for slot in scope.slots), "recorded_controller"
    try:
        store = RFStore(view.store)
        group = scope.observed
        if not group:
            # Require one matching full member set, independent of the two groups' names/IDs.
            configured_members = set(next((g["controllers"] for g in scope.groups
                                           if g["id"] == scope.configured), ()))
            matches = [row["group"] for row in store.current_rosters()
                       if configured_members and set(row["member_slots"]) == configured_members
                       and 0 <= scope.at - row["last_at"] <= MEMBERSHIP_MAX_AGE]
            if len(matches) != 1:
                return (), "membership_unconfirmed"
            group = matches[0]
        windows = store.membership_windows(group, scope.slots, scope.at)
        return windows, "confirmed_intervals" if windows else "membership_unconfirmed"
    except (OSError, sqlite3.Error, ValueError):
        return (), "membership_unconfirmed"


def in_window(windows, slot, at):
    return windows is None or any(slot == owner and lo <= at < hi for owner, lo, hi in windows)
