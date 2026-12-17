"""Read-only, in-memory projection of one validated AWQM analysis package.

The workspace has no handles for the running monitor, operator accounts, config or
live store. Opening it is explicit and substitutes only its own immutable snapshot.
"""
from __future__ import annotations

from bisect import bisect_left
from copy import deepcopy
from datetime import datetime, timezone
from math import fsum
from secrets import token_hex
from threading import RLock

from .offline_analysis_package import PackageError, RAW_RADIO_UNIT, decode_package


class WorkspaceChanged(PackageError):
    """The requested file was replaced or the analysis session was closed."""


_FILTER_FIELDS = frozenset(("wlc_id", "ap_id", "radio", "band", "group", "site", "area"))
_MAX_PAGE_SIZE = 200
_MAX_REPORT_ROWS = 5000
_MAX_QUERY = 256
_MAX_FACET_OPTIONS = 200
_FACET_FIELDS = ("wlc_id","ap_id","group","site","area","radio","band")


_COMPARISON_MAX_ROWS = 2500
_COMPARISON_SCOPE = ("wlc_id","ap_id","radio","band","channel")


def _radio_scope(row):
    return tuple(row.get(key) for key in _COMPARISON_SCOPE)


def _comparison_targets(manifest, indexed):
    item=manifest["items"].get("radio",{})
    if item.get("status") not in ("raw","partial_raw") or item.get("unit")!=RAW_RADIO_UNIT:
        return (), False
    targets=set()
    for _,_,row in indexed.get("radio",()):
        scope=_radio_scope(row)
        if (all(type(v) is str for v in scope[:-1]) and scope[3] in ("2.4GHz","5GHz","6GHz")
                and type(scope[-1]) is int and 1<=scope[-1]<=233):
            targets.add(scope)
            if len(targets)>_MAX_FACET_OPTIONS:
                return tuple(sorted(targets)[:_MAX_FACET_OPTIONS]), True
    return tuple(sorted(targets)), False


def _timestamp(value: str) -> float:
    try:
        if type(value) is not str or not 1 <= len(value) <= 40:
            raise ValueError
        parsed = datetime.fromisoformat(value)
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            raise ValueError
        return parsed.timestamp()
    except (ValueError, OverflowError, OSError):
        raise PackageError("Invalid analysis time") from None


def _query_value(value: str) -> str:
    if type(value) is not str or len(value) > _MAX_QUERY or any(ord(c) < 32 for c in value):
        raise PackageError("Invalid analysis filter")
    return value


class OfflineAnalysisWorkspace:
    """One volatile, generation-scoped slot; incomplete opens never publish data."""

    def __init__(self):
        self._lock = RLock()
        self._request = 0
        self._generation = 0
        self._current = None
        self._retired = False
        self._comparison_request = 0
        self._confirmed_comparison = None

    def open(self, data: bytes, *, password: str | None = None) -> dict:
        """Validate before swap. A competing newer open/close supersedes this request."""
        with self._lock:
            if self._retired:
                raise WorkspaceChanged("Analysis view was closed")
            self._request += 1
            ticket = self._request
        validated = decode_package(data, password=password)
        manifest = validated["manifest"]
        sections = validated["sections"]
        indexed = {
            section: tuple(sorted(((_timestamp(row["at"]), i, row) for i, row in enumerate(rows)),
                                  key=lambda value: (value[0], value[1])))
            for section, rows in sections.items()
        }
        wlcs, aps = set(), set()
        for entries in indexed.values():
            for _, _, row in entries:
                if row.get("wlc_id"):
                    wlcs.add(row["wlc_id"])
                if row.get("ap_id"):
                    aps.add(row["ap_id"])
        counts = (len(wlcs), len(aps))
        labels = {}
        for section in ("wlc", "ap_availability"):
            field = "wlc_id" if section == "wlc" else "ap_id"
            for _, _, row in indexed.get(section, ()):
                if row.get(field) and row.get("name"):
                    labels.setdefault(field, {})[row[field]] = row["name"]
        facets = {}
        for section, entries in indexed.items():
            values = {field: set() for field in _FACET_FIELDS}
            for _, _, row in entries:
                for field, found in values.items():
                    if row.get(field) and len(found) <= _MAX_FACET_OPTIONS:
                        found.add(row[field])
            facets[section] = {
                field: {"truncated": len(found) > _MAX_FACET_OPTIONS,
                        "options": [{"id": ident, "label": labels.get(field, {}).get(ident, ident)}
                                    for ident in sorted(found)[:_MAX_FACET_OPTIONS]]}
                for field, found in values.items() if found
            }
        comparison=_comparison_targets(manifest,indexed)
        with self._lock:
            if ticket != self._request:
                raise WorkspaceChanged("Analysis file selection changed")
            self._generation += 1
            self._confirmed_comparison = None
            self._current = (manifest, indexed, counts, facets, comparison)
            return self._summary(*self._current)

    def close(self, *, retire=False) -> None:
        """Forget package data and invalidate pending opens and stale views."""
        with self._lock:
            self._retired = self._retired or retire
            self._request += 1
            self._generation += 1
            self._current = None
            self._confirmed_comparison = None

    def _get(self, generation) -> tuple:
        if type(generation) is not int or self._current is None or generation != self._generation:
            raise WorkspaceChanged("Analysis file has changed or is closed")
        return self._current

    def _summary(self, manifest, indexed, counts, facets, comparison) -> dict:
        return {"generation": self._generation, "mode": "offline", "read_only": True,
                "manifest": deepcopy(manifest), "sections": sorted(indexed),
                "wlc_count": counts[0], "ap_count": counts[1], "facets": deepcopy(facets),
                "comparison": {"targets":[dict(zip(_COMPARISON_SCOPE, scope)) for scope in comparison[0]],
                               "truncated":comparison[1]}}

    def summary(self, generation: int) -> dict:
        with self._lock:
            return self._summary(*self._get(generation))

    def compare_radio(self, generation, target, before_start, before_end, after_start, after_end):
        """Compare utilization of one identity and channel in equal file-only windows."""
        if type(target) is not int:
            raise PackageError("Invalid comparison target")
        args=(before_start,before_end,after_start,after_end)
        lo,mid,resume,hi=map(_timestamp,args)
        duration=mid-lo
        if (not all(point.is_integer() for point in (lo,mid,resume,hi)) or
                not 1<=duration<=86400 or hi-resume!=duration or mid>resume):
            raise PackageError("Comparison needs equal non-overlapping windows up to 24 hours")
        with self._lock:
            manifest,indexed,_counts,_facets,comparison=self._get(generation)
            if not 0<=target<len(comparison[0]):
                raise PackageError("Invalid comparison target")
            scope=comparison[0][target]
            entries=indexed["radio"]
        if lo<_timestamp(manifest["requested_start"]) or hi>min(
                _timestamp(manifest["requested_end"]),_timestamp(manifest["cutoff"])):
            raise PackageError("Comparison must stay inside the recorded request and cutoff")
        def summarize(start,end):
            values=[]
            observed=0
            first=last=previous=None
            begin=bisect_left(entries,start,key=lambda row:row[0])
            finish=bisect_left(entries,end,key=lambda row:row[0])
            for i in range(begin,finish):
                at,_,row=entries[i]
                if _radio_scope(row)!=scope:
                    continue
                if at==previous:
                    raise PackageError("Duplicate raw observation in comparison")
                previous=at
                observed+=1
                if observed>_COMPARISON_MAX_ROWS:
                    raise PackageError("Narrow the comparison to 2500 matching records per window")
                first=first or row["at"]
                last=row["at"]
                value=row.get("utilization")
                if type(value) in (int,float) and 0<=value<=100:
                    values.append(value)
            return {"start":datetime.fromtimestamp(start,timezone.utc).isoformat(),
                    "end":datetime.fromtimestamp(end,timezone.utc).isoformat(),
                    "first_observed":first,"last_observed":last,"observed":observed,"valid":len(values),
                    "average":fsum(values)/len(values) if values else None,
                    "maximum":max(values) if values else None}
        before,after=summarize(lo,mid),summarize(resume,hi)
        with self._lock:
            self._get(generation)
        return {"generation":generation,"scope":dict(zip(_COMPARISON_SCOPE,scope)),"cutoff":manifest["cutoff"],
                "unit":"%","source":"file_raw_radio","source_status":manifest["items"]["radio"]["status"],
                "duration_seconds":int(duration),"before":before,"after":after,
                "average_difference_pp":after["average"]-before["average"] if before["valid"] and after["valid"] else None}

    def confirm_comparison(self, **selection):
        """Publish a single bounded rendered result; exports never recompute it."""
        generation=selection.get("generation")
        with self._lock:
            self._get(generation)
            self._comparison_request+=1
            serial=self._comparison_request
            self._confirmed_comparison=None
        result=self.compare_radio(**selection)
        with self._lock:
            self._get(generation)
            if serial!=self._comparison_request:
                raise WorkspaceChanged("A newer comparison was requested")
            receipt=token_hex(24)
            self._confirmed_comparison=(receipt,result)
            return {**deepcopy(result),"receipt":receipt}

    def comparison_report(self, generation, receipt):
        with self._lock:
            current=self._get(generation)
            confirmed=self._confirmed_comparison
            if type(receipt) is not str or len(receipt)!=48 or confirmed is None or confirmed[0]!=receipt:
                raise WorkspaceChanged("The confirmed comparison has changed")
            return self._summary(*current),deepcopy(confirmed[1])

    def section(self, generation: int, name: str, *, start=None, end=None,
                limit=50, offset=0, query="", filters=None) -> dict:
        """Filter stored records; unavailable sections do not fall back to the host."""
        return self._section(generation, name, start=start, end=end, limit=limit,
                             offset=offset, query=query, filters=filters, max_limit=_MAX_PAGE_SIZE)

    def report(self, generation, name, *, start=None, end=None, query="", filters=None):
        entry = self._section(generation, name, start=start, end=end, query=query,
                              filters=filters, limit=_MAX_REPORT_ROWS, offset=0, max_limit=_MAX_REPORT_ROWS)
        if entry["has_next"]:
            raise PackageError("Narrow the report to 5000 matching records or fewer")
        summary = self.summary(generation)
        return summary, entry

    def _section(self, generation, name, *, start, end, limit, offset, query, filters, max_limit):
        if (type(name) is not str or not 1 <= len(name) <= 48 or
                type(limit) is not int or not 1 <= limit <= max_limit or
                type(offset) is not int or not 0 <= offset <= 200000):
            raise PackageError("Invalid analysis page")
        query = _query_value(query).strip().casefold()
        filters = {} if filters is None else filters
        if type(filters) is not dict or not filters.keys() <= _FILTER_FIELDS:
            raise PackageError("Invalid analysis filter")
        filters = {key: _query_value(value) for key, value in filters.items()}
        with self._lock:
            manifest, indexed, _counts, _facets, _comparison = self._get(generation)
        entries = indexed.get(name)
        item = manifest["items"].get(name)
        if item is None:
            raise PackageError("Unknown analysis section")
        lo = _timestamp(start) if start is not None else None
        hi = _timestamp(end) if end is not None else None
        if lo is not None and hi is not None and lo >= hi:
            raise PackageError("Invalid analysis interval")
        if entries is None:
            result = {"rows": [], "total": None, "status": item["status"], "available": False}
        else:
            matched = 0
            page = []
            for at, _, row in entries:
                if hi is not None and at >= hi:
                    continue
                if name=="hourly_client_peaks" and hi is not None and _timestamp(row["window_end"])>hi:
                    continue  # Never show a peak possibly observed outside the requested subwindow.
                if lo is not None and at < lo:
                    end_at = row.get("ended_at") if name in {"ap_incidents","ap_hang"} else None
                    if end_at is None or _timestamp(end_at) <= lo:
                        continue
                if any(row.get(key) != value for key,value in filters.items()):
                    continue
                if query and not any(query in v.casefold() for v in row.values() if isinstance(v,str)):
                    continue
                if offset <= matched < offset + limit:
                    page.append(dict(row))
                matched += 1
            result = {"rows": page, "total": matched, "status": item["status"], "available": True}
        with self._lock:
            self._get(generation)
        return {"generation": generation, "section": name, "offset": offset, "unit": item["unit"],
                "has_next": result["total"] is not None and offset+limit < result["total"], **result}
