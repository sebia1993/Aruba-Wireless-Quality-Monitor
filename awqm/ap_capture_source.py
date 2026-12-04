"""Private parser coordinates and physical AP bindings for one retained Radio reply."""
from array import array
from collections import Counter, defaultdict
from dataclasses import dataclass
import re

from .aos8 import _radio_record
from .cli_display import TerminalOutputLimit, TerminalStructureUncertain, render_terminal
from .cli_sanitize import parse_echo_line
from .cli_schema import OptionalFields, ParseError
from .cli_tables import ArubaTableParser


COMMAND = "show ap radio-summary"
MAX_ROWS = 8192
MAX_HEADERS = 128
_SGR = re.compile(r"\x1b\[[0-9;]*m")


def empty_scope(status="source_unavailable"):
    return {"status": status, "ap_name": None, "columns": [], "rows": [], "partial": False}


@dataclass
class SourceBlock:
    layout: ArubaTableParser
    header: tuple
    first_row: int
    lines: array
    table_index: int | None


class RadioSource:
    """Keep coordinates, not a second copy of the command body or unbounded cell values."""
    def __init__(self):
        self.blocks = []
        self.count = 0
        self.current = None
        self.raw_map = array("I")
        self.clean_lines = 0
        self.unsafe_lines = set()
        self.bindings = {}
        self.groups = {}
        self.observed_at = None

    def header(self, layout, lines, separator, table_index, aliases):
        self.current = None
        if len(self.blocks) >= MAX_HEADERS or self.count >= MAX_ROWS or len(layout.columns) > 64:
            return
        # The table parser has already validated the layout. Check whether a
        # single header line accounts for all labels before including its upper line.
        single = ArubaTableParser.from_header(lines[separator-1:separator], lines[separator], aliases).columns
        if single == layout.columns:
            first = separator - 1
        else:
            first = separator - 2
        self.current = SourceBlock(layout, tuple(range(first + 1, separator + 2)), self.count,
                                   array("I"), table_index)
        self.blocks.append(self.current)

    def row(self, line):
        if self.count < MAX_ROWS and self.current is not None:
            self.current.lines.append(line)
        self.count += 1

    def prepare(self, normalized, raw, *, clipped_tail, clipped_raw, visible):
        clean = normalized.split("\n")
        self.clean_lines = len(clean) - int(clipped_tail)
        self.unsafe_lines = {i for i, line in enumerate(clean[:self.clean_lines], 1) if visible(line) != line}
        # Only count bytes from the retained transcript. A CR overwrite or an
        # erased pager can remove foreign text; never expose it on string match.
        original = raw.decode("utf8", "surrogateescape").split("\n")
        if clipped_raw and original and not raw.endswith(b"\n"):
            original.pop()
        offset = 0
        def plain(index):
            return _SGR.sub("", original[index].removesuffix("\r"))
        while offset < len(original) and not plain(offset):
            offset += 1
        if offset < len(original) and parse_echo_line(plain(offset))[1] == COMMAND:
            offset += 1
        for i, line in enumerate(clean[:self.clean_lines]):
            idx = offset + i
            if idx >= len(original):
                break
            physical = plain(idx)
            if physical == line:
                self.raw_map.append(idx + 1)
                continue
            # A known edit can account for exactly ONE line while making that
            # raw line unsafe to excerpt. Later rows can still be verified.
            try:
                rendered = render_terminal(physical, max_chars=len(line))
            except (TerminalOutputLimit, TerminalStructureUncertain):
                break
            if rendered != line:
                break
            self.raw_map.append(0)

    def size(self):
        return (len(self.raw_map) * self.raw_map.itemsize + len(self.unsafe_lines) * 8 +
                sum(96 + len(b.lines)*b.lines.itemsize + sum(8+len(c.encode("utf8")) for c in b.layout.columns)
                    for b in self.blocks))

    def bind(self, snap, committed, token):
        if len(snap.radios) != self.count or self.observed_at is not None:
            return None
        inventory = defaultdict(list)
        names = Counter()
        addresses = Counter()
        for item in snap.inventory:
            inventory[item["mac"]].append((item["name"], item["ip"]))
            names[item["name"]] += 1
            addresses[item["ip"]] += 1
        source_groups = defaultdict(list)
        slots = defaultdict(list)
        for pos, row in enumerate(snap.radios):
            key = (row["name"], row["ip"])
            source_groups[key].append(pos)
            if row["service"]:
                slots[key, row["band"], row["channel"]].append(pos)
        groups = {}
        bindings = {}
        for row in committed:
            if row.controller != snap.controller or row.observed_at != snap.observed_at:
                continue
            wired = row.ap_id.partition(":")[2]
            identities = inventory.get(wired, ())
            if len(identities) != 1 or identities[0][0] != row.ap_name:
                continue
            key = identities[0]
            if names[key[0]] != 1 or addresses[key[1]] != 1:
                continue
            candidates = slots.get((key, row.band, row.channel), ())
            if len(candidates) != 1 or len(bindings) >= MAX_ROWS:
                continue
            # Every returned sibling has exactly the same local name AND management
            # address as this committed AP. The merger has already established its
            # unique wired identity and owner using this round's active/inventory data.
            positions = source_groups[key]
            group = positions[0]
            if group not in groups:
                groups[group] = (key, tuple(positions[:MAX_ROWS]), len(positions))
            bindings[token(row.radio_id)] = (group, candidates[0], row.band, row.channel)
        cost = (len(bindings)*80 + sum(32+len(key[0].encode("utf8"))+len(key[1])+len(positions)*8
                                       for key, positions, total in groups.values()))
        return bindings, groups, cost

    def project(self, selection, snapshot):
        if self.observed_at is None:
            return empty_scope()
        target = self.bindings.get(selection["radio_id"])
        if selection["observed_at"] != self.observed_at or target is None:
            return empty_scope("identity_unconfirmed")
        group, selected, band, channel = target
        identity, positions, total = self.groups[group]
        wanted = set(positions)
        lines = snapshot.normalized.split("\n")
        result = empty_scope("retention_limited")
        for block in self.blocks:
            header = list(block.header)
            for ordinal, line_no in enumerate(block.lines, block.first_row):
                if ordinal not in wanted:
                    continue
                cells = None
                clean = None
                raw = None
                if line_no <= self.clean_lines and line_no not in self.unsafe_lines:
                    cells = list(block.layout.cells(lines[line_no - 1]))
                    clean = {"header": header, "line": [line_no]}
                    if line_no <= len(self.raw_map) and self.raw_map[line_no-1]:
                        raw_header = [self.raw_map[n-1] for n in header]
                        raw = {"header": raw_header if all(raw_header) else [], "line": [self.raw_map[line_no-1]]}
                elif block.table_index is not None and block.table_index < len(snapshot.table["blocks"]):
                    table = snapshot.table["blocks"][block.table_index]
                    index = ordinal - block.first_row
                    if table["columns"] == list(block.layout.columns) and index < len(table["rows"]):
                        stored = table["rows"][index]
                        if len(stored) == len(table["columns"]) and not snapshot.table["truncated"]:
                            cells = stored.copy()
                if cells is not None:
                    # Check the actual retained cells against the merger's AP
                    # identity and selected Radio, even when ordinals agree.
                    try:
                        record = _radio_record(dict(zip(block.layout.columns, cells)), OptionalFields())
                    except (KeyError, ParseError):
                        return empty_scope("identity_unconfirmed")
                    if (record["name"], record["ip"]) != identity or (ordinal == selected and
                            (not record["service"] or (record["band"], record["channel"]) != (band, channel))):
                        return empty_scope("identity_unconfirmed")
                    result["columns"] = list(block.layout.columns)
                    result["ap_name"] = cells[result["columns"].index("name")]
                    result["rows"].append({"cells": cells, "selected": ordinal == selected, "raw": raw, "normalized": clean})
        if result["rows"]:
            result["status"] = "available"
        result["partial"] = len(result["rows"]) < total
        return result
