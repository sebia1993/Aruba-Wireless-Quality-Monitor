"""Short-lived local receipts for confirmed settings restore, not data recovery.

Callers must enforce their existing permission/fence, pass a server-derived
scope and revision, and serialize competing writes outside this receipt store.
Only digests and compact result summaries belong here, never backup contents.
"""
from collections import OrderedDict
from copy import deepcopy
from dataclasses import dataclass
from hashlib import sha256
import re
import secrets
import threading
import time

from .policy_restore_transport import MAX_POLICY_FILE_BYTES


class RestorePreviewError(ValueError):
    """A restore would need a new valid preview."""


_TOKEN = re.compile(r"[A-Za-z0-9_-]{43}\Z")
_SECTION = re.compile(r"[a-z][a-z0-9_]{0,62}\Z")
_MODES = frozenset(("merge", "replace"))


def _binding(scope, raw, mode, sections):
    if (type(scope) is not tuple or not scope or any(
            not isinstance(part, str) or not part or len(part) > 256 for part in scope)):
        raise RestorePreviewError("restore_preview_scope_required")
    if (type(raw) is not bytes or not raw or len(raw) > MAX_POLICY_FILE_BYTES
            or type(mode) is not str or mode not in _MODES):
        raise RestorePreviewError("restore_preview_invalid_input")
    if (type(sections) not in (list, tuple) or not 1 <= len(sections) <= 32 or
            any(not isinstance(s, str) or not _SECTION.fullmatch(s) for s in sections)
            or len(set(sections)) != len(sections)):
        raise RestorePreviewError("restore_preview_invalid_selection")
    return (scope, sha256(raw).digest(), mode, tuple(sorted(sections)))


@dataclass
class _Receipt:
    binding: tuple
    revision: str
    expires: float
    attempted: bool = False
    result: dict | None = None


class RestorePreviewReceipts:
    """A bounded, process-local receipt store; restart requires a new preview."""

    def __init__(self, *, clock=time.monotonic, ttl=300, capacity=128):
        if ttl <= 0 or capacity < 1:
            raise ValueError("restore preview lifetime and capacity must be positive")
        self._clock, self._ttl, self._capacity = clock, ttl, capacity
        self._entries: OrderedDict[str, _Receipt] = OrderedDict()
        self._lock = threading.Lock()

    def _prune(self, now):
        while self._entries:
            token, entry = next(iter(self._entries.items()))
            if entry.expires > now:
                break
            del self._entries[token]

    def issue(self, scope, raw, mode, sections, revision):
        binding = _binding(scope, raw, mode, sections)
        if not isinstance(revision, str) or not revision or len(revision) > 256:
            raise RestorePreviewError("restore_preview_revision_required")
        with self._lock:
            now = self._clock()
            self._prune(now)
            if len(self._entries) >= self._capacity:
                raise RestorePreviewError("restore_preview_capacity")
            token = secrets.token_urlsafe(32)
            while token in self._entries:
                token = secrets.token_urlsafe(32)
            self._entries[token] = _Receipt(binding, revision, now + self._ttl)
            return token

    def apply(self, token, *, scope, raw, mode, sections, current_revision, perform):
        if not isinstance(token, str) or not _TOKEN.fullmatch(token):
            raise RestorePreviewError("restore_preview_required")
        binding = _binding(scope, raw, mode, sections)
        with self._lock:
            self._prune(self._clock())
            receipt = self._entries.get(token)
            if receipt is None:
                raise RestorePreviewError("restore_preview_required")
            if binding != receipt.binding:
                raise RestorePreviewError("restore_preview_mismatch")
            if receipt.result is not None:
                return deepcopy(receipt.result)
            if receipt.attempted:
                raise RestorePreviewError("restore_preview_already_attempted")
            if current_revision() != receipt.revision:
                receipt.attempted = True
                raise RestorePreviewError("restore_preview_stale")
            # Consume before side effects. A failure may have changed a store
            # even when its caller didn't receive a final response.
            receipt.attempted = True
            result = perform()
            if not isinstance(result, dict):
                raise TypeError("restore callback requires a result summary")
            receipt.result = deepcopy(result)
            return deepcopy(receipt.result)
