"""Bounded Desktop-only transport for volatile analysis views."""
from contextlib import contextmanager
import json
import re
from secrets import token_hex
from threading import BoundedSemaphore, RLock
from time import monotonic
from urllib.parse import unquote_to_bytes

from .offline_analysis_package import MAX_PACKAGE_BYTES
from .offline_analysis_report import render_comparison_report, render_offline_report
from .offline_analysis_workspace import OfflineAnalysisWorkspace

OFFLINE_PREFIX = "/api/desktop/offline-analysis/"
OFFLINE_ROUTES = frozenset(OFFLINE_PREFIX + name for name in ("new", "open", "section", "export", "compare", "compare-export", "close"))
_VIEW = re.compile(r"[0-9a-f]{48}")
_PASSWORD = re.compile(r"(?:[A-Za-z0-9_.!~*'()-]|%[0-9A-Fa-f]{2}){1,3072}")
_TTL = 1800


class TransportError(ValueError):
    def __init__(self, status, code):
        super().__init__(code)
        self.status, self.code = status, code


class OfflineViews:
    def __init__(self):
        self._views = {}
        self._lock = RLock()
        self._open_slot = BoundedSemaphore(1)
        self._export_slot = BoundedSemaphore(1)
        self._closed = False

    def _expire(self, now):
        for key, (workspace, last_used) in tuple(self._views.items()):
            if now - last_used >= _TTL:
                del self._views[key]
                workspace.close(retire=True)

    def _new(self):
        with self._lock:
            self._expire(monotonic())
            if self._closed or len(self._views) >= 2:
                raise TransportError(503, "offline_views_busy")
            token = token_hex(24)
            self._views[token] = (OfflineAnalysisWorkspace(), monotonic())
            return {"view": token}

    def _get(self, token, *, close=False):
        with self._lock:
            now = monotonic()
            self._expire(now)
            entry = self._views.get(token)
            if entry is None:
                raise TransportError(409, "offline_view_changed")
            workspace = entry[0]
            if close:
                del self._views[token]
                workspace.close(retire=True)
            else:
                self._views[token] = (workspace, now)
            return workspace

    def close_all(self):
        with self._lock:
            self._closed = True
            for workspace, _ in self._views.values():
                workspace.close(retire=True)
            self._views.clear()

    @contextmanager
    def _upload(self):
        if not self._open_slot.acquire(blocking=False):
            raise TransportError(503, "offline_upload_busy")
        try:
            yield
        finally:
            self._open_slot.release()

    def dispatch(self, action, headers, read):
        if headers.get_all("Transfer-Encoding") or headers.get_all("Content-Encoding"):
            raise TransportError(400, "offline_invalid_request")
        lengths = headers.get_all("Content-Length", [])
        if len(lengths) != 1 or not re.fullmatch(r"[0-9]{1,8}", lengths[0]):
            raise TransportError(400, "offline_invalid_request")
        size = int(lengths[0])
        tokens = headers.get_all("X-AWQM-Offline-View", [])
        passwords = headers.get_all("X-AWQM-Offline-Password", [])
        if action == "new" and not (size or tokens or passwords):
            return self._new()
        if len(tokens) != 1 or not _VIEW.fullmatch(tokens[0]):
            raise TransportError(400, "offline_invalid_request")
        if action == "close" and not (size or passwords):
            self._get(tokens[0], close=True)
            return {"closed": True}
        if action == "open":
            if size > MAX_PACKAGE_BYTES:
                raise TransportError(413, "offline_file_too_large")
            if (not size or headers.get_all("Content-Type") != ["application/octet-stream"] or
                    len(passwords) > 1 or (passwords and not _PASSWORD.fullmatch(passwords[0]))):
                raise TransportError(400, "offline_invalid_request")
            password = unquote_to_bytes(passwords[0]).decode("utf-8") if passwords else None
            with self._upload():
                workspace = self._get(tokens[0])
                body = read(size)
                # Close/expiry while reading must not permit a revived view.
                if self._get(tokens[0]) is not workspace:
                    raise TransportError(409, "offline_view_changed")
                return workspace.open(body, password=password)
        if (action not in ("section", "export", "compare", "compare-export") or passwords or not 1 <= size <= 4096 or
                headers.get_all("Content-Type") != ["application/json"]):
            raise TransportError(400, "offline_invalid_request")
        workspace = self._get(tokens[0])
        payload = json.loads(read(size), object_pairs_hook=_unique_keys)
        if action=="compare":
            if type(payload) is not dict or set(payload)!={"generation","target","before_start","before_end","after_start","after_end"}:
                raise TransportError(400, "offline_invalid_request")
            if not self._export_slot.acquire(blocking=False):
                raise TransportError(503, "offline_export_busy")
            try:
                return workspace.confirm_comparison(**payload)
            finally:
                self._export_slot.release()
        if action=="compare-export":
            if type(payload) is not dict or set(payload)!={"generation","receipt","fmt"}:
                raise TransportError(400, "offline_invalid_request")
            if not self._export_slot.acquire(blocking=False):
                raise TransportError(503, "offline_export_busy")
            try:
                return render_comparison_report(workspace, **payload)
            finally:
                self._export_slot.release()
        if action == "export":
            if (type(payload) is not dict or not {"generation", "name", "fmt"} <= payload.keys() <=
                    {"generation", "name", "fmt", "start", "end", "query", "filters"}):
                raise TransportError(400, "offline_invalid_request")
            if not self._export_slot.acquire(blocking=False):
                raise TransportError(503, "offline_export_busy")
            try:
                return render_offline_report(workspace, **payload)
            finally:
                self._export_slot.release()
        if (type(payload) is not dict or not {"generation", "name"} <= payload.keys() <=
                {"generation", "name", "start", "end", "limit", "offset", "query", "filters"}):
            raise TransportError(400, "offline_invalid_request")
        return workspace.section(**payload)


def _unique_keys(pairs):
    value = dict(pairs)
    if len(value) != len(pairs):
        raise TransportError(400, "offline_invalid_request")
    return value
