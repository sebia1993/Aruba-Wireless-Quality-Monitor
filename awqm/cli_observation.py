"""Run-scoped evidence for CLI collection. Private table cells stay in the selected local run."""
import re
from threading import RLock
from uuid import uuid4



def new_run_id():
    return uuid4().hex


class LocalTable:
    """The parser calls this sink only during a requested local capture."""

    def __init__(self, capture):
        self.lock = RLock()
        self.active = True
        self.blocks = []
        self.remaining = 65536
        self.truncated = False
        self.current = None
        self.preview_rows = None
        self.radio_source = None
        capture.on_discard(self.discard)

    def discard(self):
        with self.lock:
            self.active = False
            self.current = None
            self.blocks.clear()
            self.radio_source = None

    def _cells(self, cells):
        size = len(cells) + sum(len(cell) for cell in cells)
        if len(cells) > 96 or size > self.remaining:
            self.truncated = True
            return None
        self.remaining -= size
        return list(cells)

    def start_block(self, columns, *, kind="selected"):
        with self.lock:
            if not self.active:
                return
            self.current = None
            if self.truncated or len(self.blocks) >= 16:
                self.truncated = True
                return
            columns = self._cells(columns)
            if columns is not None:
                self.current = {"kind": kind, "columns": columns, "rows": []}
                self.blocks.append(self.current)

    def row(self, cells):
        with self.lock:
            if self.truncated or self.current is None:
                return
            if len(self.current["rows"]) >= 512:
                self.truncated = True
                return
            values = self._cells(cells)
            if values is not None:
                self.current["rows"].append(values)

    def view(self):
        view = {"blocks": self.blocks, "truncated": self.truncated}
        if self.radio_source is not None:
            view["_radio_source"] = self.radio_source
        return view


def public_trace(diag, structure):
    """Retain only program-generated identifiers, fixed stages, and observed counts."""
    saved = diag.structure.get("trace") if isinstance(diag.structure, dict) else None
    saved = saved if isinstance(saved, dict) else {}
    run_id = saved.get("run_id")
    run_id = run_id if isinstance(run_id, str) and re.fullmatch("[0-9a-f]{32}", run_id) else None
    reason = structure.get("reason_code") or diag.reason_code
    status = structure["collection_status"]
    phase = "unconfirmed"
    if status == "terminal_uncertain":
        phase = "normalization"
    elif reason in ("CAPTURE_INCOMPLETE", "PROMPT_TRUNCATION_SUSPECTED", "PAGING_INCOMPLETE", "CLI_RESPONSE_MIXED"):
        phase = "receive"
    elif reason in ("SCHEMA_VALIDATION_FAILED", "FIELD_INVALID") or structure["stage2"]["dropped_row_count"]:
        phase = "conversion"
    if reason in ("AMBIGUOUS_TABLE_BLOCKS", "AMBIGUOUS_COLUMN_BOUNDARY", "HEADER_MISMATCH",
                  "LINE_WRAP_SUSPECTED", "NO_DASH_LINE_FOUND", "ZERO_DATA_ROWS", "TABLE_ROW_COUNT_MISMATCH"):
        phase = "unconfirmed" if diag.command_key == "show cpuload" else "table"

    def count(key):
        value = saved.get(key)
        return value if type(value) is int and 0 <= value <= 64_000_000 else None
    expected = diag.declared_row_count
    storage = saved.get("storage_kind")
    version = diag.collector_version
    version = version if isinstance(version, str) and re.fullmatch(r"[0-9]{1,3}(?:\.[0-9]{1,3}){2}", version) else None
    return {"storage_kind": storage if storage in ("memory", "sqlite") else None,
            "run_id": run_id, "collector_version": version, "field_verified": False,
            "first_mismatch": phase, "expected_rows": expected if type(expected) is int and 0 <= expected <= 64_000_000 else None,
            "received_rows": count("received_rows"), "separated_rows": structure["stage1"]["raw_row_count"],
            "converted_rows": structure["stage2"]["parsed_record_count"],
            "stored_rows": count("stored_rows"), "projected_rows": count("projected_rows"),
            "displayed_rows": count("displayed_rows")}
