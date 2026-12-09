"""Desktop AP selection defaults and optional site restrictions.

A local selection is independent of field attestation and congestion polling.
Only the explicit manifest chain can supply calibrated byte directions.
"""
from dataclasses import dataclass
import json
import time

from .ap_detail_cycle import PollPolicy
from .field_validation import Approval, fingerprint, load_approvals
from .live_clients import ClientApproval, load_client_approvals
from .service_config import safe_path

CONTRACT = "aos8-ap-focus-v1"
CHECKS = frozenset(("selected_ap_only", "read_only_permission", "poll_budget", "privacy_approval"))
DIRECTION_CHECK = "byte_direction"
DEFAULT_POLL = PollPolicy(per_controller=1, max_targets=2, cadence=60, max_gap=180,
                          max_duration=3600, rf_skew=30, slow_after=10, backoff=120)


@dataclass(frozen=True)
class _Grant:
    radio: Approval
    client: ClientApproval
    approved_at: int
    valid_until: int
    reviewed_by: str


@dataclass(frozen=True)
class FocusPolicy:
    poll: PollPolicy
    direction: str | None
    grants: tuple[_Grant, ...] | None

    def permits(self, worker, now: int, *, pinned_key=None) -> bool:
        """Check the live slot, without granting field or automatic collection capability."""
        if (not worker.live_detail or worker.session is None or worker.blocked
                or worker.maintenance_requested or worker.schedule.paused):
            return False
        radio = worker.latest.get("show ap radio-summary")
        if (radio is None or worker.outcomes.get(radio.command) is not radio
                or radio.status != "success" or radio.generation != worker.generation
                or not 0 <= now - radio.observed_at <= 90
                or not any(row.get("service") is True for row in radio.data)):
            return False
        key = fingerprint(worker.session)
        if self.grants is None:
            # The authenticated slot checks AOS 8 on demand before any client read.
            return bool(key and key == pinned_key and self.direction is None)
        grant = next((g for g in self.grants if g.radio.controller == worker.controller), None)
        version = worker.latest.get("show version")
        return bool(grant and grant.approved_at <= now < grant.valid_until
                    and worker.field_approval == grant.radio and worker.client_approval == grant.client
                    and version and worker.outcomes.get(version.command) is version
                    and version.status == "success" and version.generation == worker.generation
                    and grant.radio.permits(version.data, key, radio.observed_at, now, version.observed_at)
                    and grant.client.permits(grant.radio.tag, radio.observed_at, now))


def _unique_fields(pairs):
    doc = dict(pairs)
    if len(doc) != len(pairs):
        raise ValueError("duplicate AP focus field")
    return doc


def load_policy(cfg, now=None) -> FocusPolicy | None:
    """Only a missing local file selects defaults. Explicit restrictions fail closed."""
    try:
        path = safe_path(cfg.root, "config/ap-focus.json")
        if cfg.site != "desktop" or cfg.account != "desktop":
            return None
        try:
            size = path.stat().st_size
        except FileNotFoundError:
            return FocusPolicy(DEFAULT_POLL, None, None)
        if not path.is_file() or size > 64000:
            return None
        now = int(time.time()) if now is None else now
        doc = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_unique_fields)
        if (not isinstance(doc, dict)
                or set(doc) != {"version", "enabled", "site", "contract", "poll", "direction", "controllers"}
                or type(doc["version"]) is not int or doc["version"] != 1 or doc["enabled"] is not True
                or doc["site"] != cfg.site or doc["contract"] != CONTRACT
                or doc["direction"] not in (None, "tx_down", "rx_down")):
            return None
        poll = PollPolicy(**doc["poll"])
        if poll.cadence < 60 or poll.backoff > 7200:
            return None
        checks = CHECKS if doc["direction"] is None else CHECKS | {DIRECTION_CHECK}
        radios = load_approvals(cfg, now)
        clients = load_client_approvals(cfg, radios, now)
        rows = doc["controllers"]
        if not isinstance(rows, list) or not 1 <= len(rows) <= len(clients):
            return None
        grants = {}
        for row in rows:
            if (not isinstance(row, dict) or set(row) != {
                    "controller", "client_tag", "approved_at", "valid_until", "reviewed_by", "checks"}):
                return None
            slot = row["controller"]
            client = clients.get(slot)
            start, end, reviewer = row["approved_at"], row["valid_until"], row["reviewed_by"]
            if (slot in grants or not client or not client.automatic or row["client_tag"] != client.tag
                    or type(start) is not int or type(end) is not int
                    or not client.approved_at <= start <= now < end <= client.valid_until
                    or not isinstance(reviewer, str) or not reviewer.strip()
                    or len(reviewer) > 128 or not reviewer.isprintable()
                    or not isinstance(row["checks"], dict) or set(row["checks"]) != checks
                    or any(v is not True for v in row["checks"].values())):
                return None
            grants[slot] = _Grant(radios[slot], client, start, end, reviewer)
        return FocusPolicy(poll, doc["direction"], tuple(grants[k] for k in sorted(grants)))
    except (OSError, TypeError, ValueError, RecursionError):
        return None
