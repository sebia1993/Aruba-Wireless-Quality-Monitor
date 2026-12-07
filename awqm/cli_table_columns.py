"""Stage 3: column offset calculation and fixed-width cell boundary parsing for ArubaOS CLI tables."""
from array import array
from bisect import bisect_left
from dataclasses import dataclass
import ipaddress
import re

from .cli_display import cell_width, expand_terminal_tabs

COLUMN_SEP = re.compile(r"[ \t]*-+(?:[ \t]+-+)+[ \t]*")
ANY_SEP = re.compile(r"\s*-+(?:\s+-+)*\s*")
TITLE_UNDERLINE = re.compile(r"\s*-{3,}\s*")


def _norm(value):
    return re.sub(r"\s+", " ", value.strip()).lower()


def _cell_positions(line, last_start):
    positions = array("I", [0])
    for char in line:
        positions.append(positions[-1] + cell_width(char))
        if positions[-1] > last_start + 3:
            break
    return positions


def _char_starts(line, starts):
    if line.isascii():
        return starts, None
    positions = _cell_positions(line, starts[-1])
    # Keep zero-width combining marks with the preceding character.
    indices = []
    for start in starts:
        index = bisect_left(positions, start)
        while 0 < index < len(line) and positions[index + 1] == positions[index]:
            index += 1
        indices.append(min(index, len(line)))
    return indices, positions


class AmbiguousColumnBoundary(ValueError):
    """No unique schema-compatible split exists within the terminal-cell tolerance."""


_FIELD_SHAPES = {
    "bss": r"(?:[\da-f]{2}:){5}[\da-f]{2}", "bssid": r"(?:[\da-f]{2}:){5}[\da-f]{2}",
    "mac": r"(?:[\da-f]{2}:){5}[\da-f]{2}", "wired mac address": r"(?:[\da-f]{2}:){5}[\da-f]{2}",
    "status": r"(?:up|down|inactive|unknown|unprovisioned|rebooting)(?:\s+.*)?",
    "band": r"(?:(?:2\.4|5|6)\s*(?:GHz)?|dot11[ag])",
    "phy-type": r"(?:(?:2\.4|5|6)\s*(?:GHz)?|dot11[ag])",
    "auth": r"[yn]", "assoc": r"[yn]", "type": r"ap|am",
    "ap flags": r"active|passive|indirect",
    "mode": r"(?:AP|AM|Spectrum|Disabled|Down|Off|Monitor)[\^?]?(?::[^\s]*)?",
    "channel": r"\d{1,3}[-+ES]?(?:\+\d{1,3}E)?\*?",
}
_COUNTER_FIELDS = frozenset(("clients", "cur-cl", "aid", "num assoc", "tx_pkts", "rx_pkts",
                             "tx_bytes", "rx_bytes", "tx_retries", "idle time", "11a clients", "11g clients"))


def _plausible(column, value):
    """Only constrain repairs; ordinarily aligned fields still reach their typed adapter."""
    if not value or value.lower() in ("na", "n/a", "-", "*", "down"):
        return column not in ("name", "ap name", "bssid", "bss", "mac", "auth", "assoc")
    if column in ("ip", "ip address", "switch ip", "standby ip", "outer ip"):
        try:
            ipaddress.ip_address(value)
            return True
        except ValueError:
            return False
    if column in _COUNTER_FIELDS:
        return bool(re.fullmatch(r"[0-9]+", value))
    pattern = _FIELD_SHAPES.get(column)
    return pattern is None or bool(re.fullmatch(pattern, value, re.I))


@dataclass(frozen=True)
class ArubaTableParser:
    """One CLI table's dash starts and normalized header names."""

    starts: tuple[int, ...]
    columns: tuple[str, ...]

    @staticmethod
    def is_separator(line):
        return bool(COLUMN_SEP.fullmatch(line) and len(re.findall(r"-{2,}", line)) >= 2)

    @classmethod
    def from_header(cls, header, separator, aliases=None):
        if "\t" in separator:
            separator = expand_terminal_tabs(separator)
        if not cls.is_separator(separator):
            raise ValueError("no column separator")
        starts = tuple(match.start() for match in re.finditer(r"-+", separator))
        lines = (header,) if isinstance(header, str) else header
        aliases = aliases or {}
        fragments = [[] for _ in starts]
        for line in lines:
            if "\t" in line:
                line = expand_terminal_tabs(line)
            indices, _ = _char_starts(line, starts)
            if line[:indices[0]].strip():
                raise ValueError("header text precedes the first column")
            for parts, left, right in zip(fragments, indices, (*indices[1:], None)):
                parts.append(line[left:right])
        labels = (_norm(" ".join(parts)) for parts in fragments)
        return cls(starts, tuple(aliases.get(label, label) for label in labels))

    @classmethod
    def after_title(cls, lines, title_index, aliases=None, *, header_note_end=None):
        """Find the first header, optionally stacked on two lines, after a title."""
        pos = title_index + 1
        limit = min(title_index + 8, len(lines))
        while pos < limit and not lines[pos].strip():
            pos += 1
        if pos < limit and TITLE_UNDERLINE.fullmatch(lines[pos]):
            pos += 1
        while pos < limit and not lines[pos].strip():
            pos += 1
        if header_note_end is not None:
            pos = header_note_end(lines, pos)
        for count in (1, 2):
            separator = pos + count
            if separator >= len(lines) or not lines[separator - 1].strip():
                break
            if cls.is_separator(lines[separator]):
                return separator, cls.from_header(lines[pos:separator], lines[separator], aliases)
        raise ValueError("no column header following title")

    def _boundary(self, line, start, previous, following, positions, index):
        if start >= len(line):
            return start
        aligned = line[start - 1].isspace() or line[start].isspace()
        left_column, right_column = self.columns[index - 1:index + 1]
        if aligned:
            left, right = line[previous:start].strip(), line[start:following].strip()
            # An interior space in a long name can coincide with the dash start.
            # Preserve aligned empty cells and accept the nominal split when
            # both neighbors fit. Otherwise look for a unique populated split.
            if not left or not right or (_plausible(left_column, left) and _plausible(right_column, right)):
                return start
        nominal = self.starts[index]
        lo = max(previous + 1, bisect_left(positions, nominal - 2) if positions else nominal - 2)
        hi = min(len(line), following, bisect_left(positions, nominal + 3) - 1 if positions else nominal + 2)
        candidates = {}
        for pos in range(lo, hi + 1):
            if pos < len(line) and not (line[pos - 1].isspace() or line[pos].isspace()):
                continue
            left, right = line[previous:pos].strip(), line[pos:following].strip()
            if aligned and not (left and right):
                continue
            if _plausible(left_column, left) and _plausible(right_column, right):
                candidates[(left, right)] = pos
        if aligned and not candidates:
            # Genuinely unknown or invalid optional values belong to the adapter.
            return start
        if len(candidates) != 1:
            raise AmbiguousColumnBoundary("column boundary unconfirmed")
        return next(iter(candidates.values()))

    def cells_with_collisions(self, line):
        if "\t" in line:
            line = expand_terminal_tabs(line)
        indices, positions = _char_starts(line, self.starts)
        if line[:indices[0]].strip():
            raise AmbiguousColumnBoundary("data begins before the first column")
        bounds = [indices[0]]
        collisions = 0
        for index, start in enumerate(indices[1:], 1):
            following = indices[index + 1] if index + 1 < len(indices) else len(line)
            fixed = self._boundary(line, start, bounds[-1], following, positions, index)
            collisions += fixed != start or (positions is not None and start < len(line)
                                             and positions[start] != self.starts[index])
            bounds.append(fixed)
        cells = tuple(line[a:b].strip() for a, b in zip(bounds, (*bounds[1:], None)))
        return cells, collisions

    def cells(self, line):
        return self.cells_with_collisions(line)[0]

    def row(self, line):
        return dict(zip(self.columns, self.cells(line)))
