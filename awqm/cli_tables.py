"""Identify, split and count fixed-width blocks within an ArubaOS command reply."""
from bisect import bisect_left
from collections.abc import Callable
from array import array
from dataclasses import dataclass
from functools import partial
import ipaddress
import re

from .cli_legend_notes import active_note_end, inventory_note_end, association_note_end, bss_note_end
from .cli_response import ParseContext, ParseDiagnostics
from .cli_display import TerminalOutputLimit, TerminalStructureUncertain, cell_width, expand_terminal_tabs
from .cli_sanitize import PROMPT, parse_echo_line, sanitize_cli_output
from .cli_structure import COUNTED_TABLE_COMMANDS, record_layout

FAIL = re.compile(
    r"(?im)^\s*(?:%\s*(?:invalid|incomplete|ambiguous|error|permission)|"
    r"(?:%\s*)?(?:not authorized|authorization failed|unrecognized command|"
    r"permission denied|access denied|unknown command|command not found|"
    r"invalid command|error:))"
)
PAGER_LEFTOVER = re.compile(r"(?im)^[ \t]*--[ \t]*more[ \t]*--[ \t]*$")
COLUMN_SEP = re.compile(r"[ \t]*-+(?:[ \t]+-+)+[ \t]*")
ANY_SEP = re.compile(r"\s*-+(?:\s+-+)*\s*")
TITLE_UNDERLINE = re.compile(r"\s*-{3,}\s*")
UNKNOWN_LEGEND_SHAPE = re.compile(r"^\s*[A-Za-z][A-Za-z0-9 /_-]{0,30}:\s*\S")

_FLAG_EQ_CONT = re.compile(
    r"^\s*[A-Za-z0-9][+-]?\s*=\s*[^;=]+(?:;\s*[A-Za-z0-9][+-]?\s*=\s*[^;=]+)*;?\s*$"
)
_FLAG_COLON_CONT = re.compile(
    r"^\s*[A-Za-z0-9]\s*:\s*[^:,]+(?:,\s*[A-Za-z0-9]\s*:\s*[^:,]+)*,?\s*$"
)
_PHY_CONT = re.compile(r"^\s*(?:(?:HT|VHT|HE|EHT)\s*:|<n>ss\s*:)", re.I)


def _norm(value):
    return re.sub(r"\s+", " ", value.strip()).lower()


_RADIO_MODE_NOTES = (
    re.compile(r'ap followed by "\^" indicates that spe?ctrum monitoring is enabled? on the radio in ap mode'),
    re.compile(r'ap followed by "\?" indicates that spe?ctrum monitoring is enabled? on a radio that does not support it'),
)


def _radio_mode_note_end(lines, index):
    """Recognize the full ordered pair, allowing the spelling printed by older WLCs."""
    if index >= len(lines) or lines[index].lstrip()[:2].casefold() != "ap":
        return index
    pos = index
    for pattern in _RADIO_MODE_NOTES:
        if pos >= len(lines) or not pattern.fullmatch(_norm(lines[pos].rstrip().removesuffix(r"\r"))):
            return index
        pos += 1
        while pos < len(lines) and not lines[pos].strip():
            pos += 1
    return pos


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


class TableScanError(ValueError):
    """Structural table scan failure carrying only allowlisted code and diagnostics."""

    def __init__(self, message, *, code, diagnostics: ParseDiagnostics):
        super().__init__(message)
        self.code = code
        self.diagnostics = diagnostics


def command_boundary_reason(context, command_keys):
    if context is None:
        return None
    evidence = context.evidence
    if evidence.source in ("ssh", "synthetic") and evidence.prompt_status != "matched":
        return "CLI_BOUNDARY_UNCONFIRMED"
    if evidence.echo_status == "mismatch" or (evidence.command_key and evidence.command_key not in command_keys):
        return "CLI_RESPONSE_MIXED"
    return None


@dataclass(frozen=True)
class TablePolicy:
    profile_id: str
    command_key: str
    column_aliases: tuple[tuple[str, str], ...] = ()
    allow_paged_headers: bool = True
    pre_title_legends: tuple[tuple[re.Pattern, bool], ...] = ()
    pre_title_continuations: tuple[re.Pattern, ...] = ()
    legend_starts: tuple[tuple[re.Pattern, bool], ...] = ()
    legend_continuations: tuple[re.Pattern, ...] = ()
    primary_footer_aliases: tuple[re.Pattern, ...] = ()
    secondary_totals: tuple[tuple[str, re.Pattern], ...] = ()
    post_footer_legend_starts: tuple[tuple[re.Pattern, bool], ...] = ()
    post_footer_legend_continuations: tuple[re.Pattern, ...] = ()
    base_command: str | None = None
    optional_footer: bool = False
    client_legend: bool = False
    auxiliary_schemas: tuple[frozenset[str], ...] = ()
    allow_unpaged_counted_headers: bool = False
    header_note_end: Callable[[list[str], int], int] | None = None


@dataclass(frozen=True)
class TableParseResult:
    rows: list
    columns: tuple[str, ...]
    spans: tuple[int, ...]
    secondary_totals: dict
    diagnostics: ParseDiagnostics
    footer_alias_used: bool = False


RADIO_SUMMARY_POLICY = TablePolicy(
    profile_id="aos8_radio_summary_v2",
    command_key="show ap radio-summary",
    column_aliases=(("eirp/max eirp", "eirp/maxeirp"), ("ap name", "name")),
    allow_paged_headers=True,
    auxiliary_schemas=(frozenset(("band", "count")),),
    allow_unpaged_counted_headers=True,
    header_note_end=_radio_mode_note_end,
    legend_starts=(
        (re.compile(r"^\s*NF\s*:", re.I), False),
        (re.compile(r"^\s*TD(?:/TM/TC)?(?:\s*:|\b)", re.I), False),
        (re.compile(r"^\s*Mode\s*:", re.I), False),
        (re.compile(r"^\s*AP\s+followed\s+by\b", re.I), False),
    ),
)

ACTIVE_DETAILS_POLICY = TablePolicy(
    profile_id="aos8_active_details_v2",
    command_key="show ap active details",
    base_command="show ap active",
    column_aliases=(("ap name", "name"),),
    allow_paged_headers=True,
    allow_unpaged_counted_headers=True,
    header_note_end=active_note_end,
    legend_starts=(
        (re.compile(r"^\s*Flags\s*:", re.I), True),
        (re.compile(r"^\s*Channel\s+followed\s+by\b", re.I), False),
        (re.compile(r'^\s*"?Spectrum"?\s+followed\s+by\b', re.I), False),
        (re.compile(r"^\s*AP\s+followed\s+by\b", re.I), False),
        (re.compile(r"^\s*Channel\s+flags\s*:", re.I), False),
        (re.compile(r"^\s*Cluster\s+Role\s*:", re.I), False),
    ),
    legend_continuations=(_FLAG_EQ_CONT,),
    primary_footer_aliases=(re.compile(r"^Total APs:\s*(\d+)$", re.I),),
)

DATABASE_LONG_POLICY = TablePolicy(
    profile_id="aos8_database_long_v2",
    command_key="show ap database long",
    base_command="show ap database",
    column_aliases=(("ap name", "name"),),
    allow_paged_headers=True,
    allow_unpaged_counted_headers=True,
    header_note_end=inventory_note_end,
    legend_starts=((re.compile(r"^\s*Flags\s*:", re.I), True),),
    legend_continuations=(_FLAG_EQ_CONT,),
)

ASSOCIATION_POLICY = TablePolicy(
    profile_id="aos8_association_v2",
    command_key="show ap association",
    column_aliases=(("ap name", "name"), ("phy cap", "phy_cap")),
    allow_paged_headers=True,
    allow_unpaged_counted_headers=True,
    header_note_end=association_note_end,
    pre_title_legends=(
        (re.compile(r"^\s*The\s+phy\s+column\s+shows\b", re.I), False),
        (re.compile(r"^\s*Flags\s*:", re.I), True),
        (re.compile(r"^\s*PHY\s+Details\s*:", re.I), True),
    ),
    pre_title_continuations=(_PHY_CONT, _FLAG_COLON_CONT),
    legend_starts=(
        (re.compile(r"^\s*The\s+phy\s+column\s+shows\b", re.I), False),
        (re.compile(r"^\s*Flags\s*:", re.I), True),
        (re.compile(r"^\s*PHY\s+Details\s*:", re.I), True),
    ),
    legend_continuations=(_PHY_CONT, _FLAG_COLON_CONT),
    secondary_totals=(
        ("dual_band_total", re.compile(r"^Total num of dual-band capable clients:\s*(.+)$", re.I)),
        ("dual_band_24g", re.compile(r"^Total num of dual-band capable clients in 2\.4G(?:Hz)? band:\s*(.+)$", re.I)),
        ("dual_band_5g", re.compile(r"^Total num of dual-band capable clients in 5G(?:Hz)? band:\s*(.+)$", re.I)),
        ("band_6g", re.compile(r"^Total num of (?:dual-band capable )?clients in 6G(?:Hz)? band:\s*(.+)$", re.I)),
        ("single_band_total", re.compile(r"^Total num of single-band only clients:\s*(.+)$", re.I)),
    ),
)

BSS_TABLE_POLICY = TablePolicy(
    profile_id="aos8_bss_table_v2",
    command_key="show ap bss-table",
    allow_paged_headers=True,
    allow_unpaged_counted_headers=True,
    header_note_end=bss_note_end,
    pre_title_legends=(
        (re.compile(r"^\s*fm\s*(?:\(forward mode\)\s*)?:", re.I), False),
        (re.compile(r"^\s*cluster\s*(?:\(cluster role\)\s*)?:", re.I), False),
    ),
    legend_starts=(
        (re.compile(r"^\s*Channel\s+followed\s+by\b", re.I), False),
        (re.compile(r'^\s*"?Spectrum"?\s+followed\s+by\b', re.I), False),
    ),
    secondary_totals=(
        ("num_associations", re.compile(r"^Num Associations:\s*(.+)$", re.I)),
    ),
    post_footer_legend_starts=((re.compile(r"^\s*Flags\s*:", re.I), True),),
    post_footer_legend_continuations=(_FLAG_EQ_CONT,),
)


def _match_legend_start(line, patterns):
    for pattern, allows_cont in patterns:
        if pattern.match(line):
            return True, allows_cont
    return False, False


def _match_any(line, patterns):
    return any(pattern.match(line) for pattern in patterns)


def _valid_header(cols, required, one_of):
    if "" in cols or len(cols) != len(set(cols)):
        return False
    col_set = set(cols)
    if not set(required) <= col_set:
        return False
    if one_of and len(col_set.intersection(one_of)) != 1:
        return False
    return True


def _match_primary_footer(stripped, primary_re, alias_res, fail):
    for index, pattern in enumerate((primary_re, *alias_res)):
        match = pattern.fullmatch(stripped)
        if match:
            # Bounded input cannot contain a billion rows. Reject the count without
            # passing an arbitrarily long digit string to Python's int conversion.
            digits = match.group(1).lstrip("0") or "0"
            if len(digits) > 9:
                fail("invalid declared row count", "TABLE_ROW_COUNT_MISMATCH")
            return int(digits), index > 0
    return None, False


def _match_secondary_total(stripped, secondary_specs):
    for key, pattern in secondary_specs:
        m = pattern.fullmatch(stripped)
        if m:
            return key, m.group(1).strip()
    return None, None


_SECTION = re.compile(r"(?:AP Group|Group|Band|Radio|Controller|Section)(?::\s*[\w ./()-]+| +[\w.-]+)", re.I)
_AUX_TOTAL = re.compile(r"(?:Total|Num)\b[\w ()/-]*:\s*[0-9]+", re.I)
_AUX_SECTION = re.compile(r"(?:Summary|Totals|Statistics)(?: by (?:band|group|radio|AP type))?:?", re.I)
_PLAIN_TITLE = re.compile(r"[A-Za-z][\w/-]*(?: [\w/-]+){0,10}")
_DATA_TITLES = frozenset(("aps radios information", "active ap table", "ap database", "aruba ap bss table",
                          "association table", "client table", "arm neighbors"))
_POLICIES = (RADIO_SUMMARY_POLICY, ACTIVE_DETAILS_POLICY, DATABASE_LONG_POLICY, ASSOCIATION_POLICY, BSS_TABLE_POLICY)
_SECTION_LEGENDS = tuple(pattern for policy in _POLICIES for pattern, _ in (
    *policy.pre_title_legends, *policy.legend_starts, *policy.post_footer_legend_starts))
_CONTINUATIONS = (_FLAG_EQ_CONT, _FLAG_COLON_CONT, _PHY_CONT)


class _SeparateBlock:
    """Count foreign rows without admitting any of them to the selected result."""

    def __init__(self, layout, title, local):
        self.layout = layout
        self.title = title
        self.local = local
        self.count = 0
        self.footer = self.legend = self.client_complete = False
        if local is not None:
            local.start_block(layout.columns, kind="separate")

    def complete(self):
        if self.title == "client table":
            return self.client_complete
        return self.footer or self.title == "arm neighbors"

    def consume(self, line, fail):
        stripped = line.strip()
        if _AUX_TOTAL.fullmatch(stripped):
            if not self.footer:
                digits = stripped.rsplit(":", 1)[1].strip().lstrip("0") or "0"
                if len(digits) > 9 or int(digits) != self.count:
                    fail("separate table count unconfirmed", "AMBIGUOUS_TABLE_BLOCKS")
            self.footer = True
            return
        if self.title == "client table":
            if re.match(r"^UAPSD:\s*\(", stripped, re.I):
                self.legend = True
            if self.legend:
                self.client_complete |= "ht_state" in stripped.lower() and "original capabilities" in stripped.lower()
                return
        if _match_any(line, _SECTION_LEGENDS):
            self.legend = True
            return
        if self.legend and _match_any(line, _CONTINUATIONS):
            return
        if self.footer or self.legend:
            fail("unrecognized data after separate table", "AMBIGUOUS_TABLE_BLOCKS")
        self.count += 1
        if self.local is not None:
            try:
                self.local.row(self.layout.cells(line))
            except AmbiguousColumnBoundary:
                pass


def _interior_command(raw, key):
    if "show " not in key and not key.endswith(("#", ">")):
        return False
    prompt, echo = parse_echo_line(raw)
    label = PROMPT.match(raw)
    command_line = _norm(raw[label.end():]) if label is not None else key
    return echo is not None or prompt is not None or command_line in ("show ap active", "show ap database")


def _inspect_table_lines(lines, title, footer_patterns):
    """Count syntactically matching footer lines even beyond a rejected block, never as join proof."""
    title_lines = []
    separators = 0
    footers = 0 if footer_patterns else None
    for number, raw in enumerate(lines, 1):
        key = _norm(raw)
        if key == title:
            title_lines.append(number)
        if ArubaTableParser.is_separator(raw):
            separators += 1
        if footers is not None:
            if _interior_command(raw, key):
                footers = None
            elif key.startswith(("total", "num")):
                if any(pattern.fullmatch(raw.strip()) for pattern in footer_patterns):
                    footers += 1
    return tuple(title_lines), separators, footers


def parse_cli_table(
    text: str,
    *,
    title: str,
    required: tuple[str, ...],
    footer: str,
    one_of: tuple[str, ...] = (),
    policy: TablePolicy,
    context: ParseContext | None = None,
    validate_layout=None,
) -> TableParseResult:
    """Parse an aligned ArubaOS 8 table sequentially with explicit boundary evidence."""
    diag = (
        context.diagnostics
        if context is not None
        else ParseDiagnostics(
            command_key=policy.command_key,
            source_kind="legacy",
            field_validated=False,
        )
    )
    diag.parser_contract = policy.profile_id
    if not diag.command_key:
        diag.command_key = policy.command_key
    diag.field_validated = False

    def fail(message, code, *, header_number=None):
        if diag.full_response_footer_count is not None:
            diag.stopped_header_number = header_number
        diag.reason_code = code
        diag.batch_complete = False
        raise TableScanError(message, code=code, diagnostics=diag)

    if not isinstance(text, str) or len(text) > 16_000_000:
        fail("invalid output size", "RESPONSE_INVALID")

    accepted_commands = (policy.command_key,)
    if policy.base_command and (context is None or context.evidence.command_key == policy.base_command):
        accepted_commands += (policy.base_command,)
    try:
        clean = (text if context is not None and context.evidence.source == "ssh"
                 else sanitize_cli_output(text, command=accepted_commands))
    except TerminalStructureUncertain:
        diag.structure = dict(diag.structure or {}, terminal_uncertain=True, collection_status="terminal_uncertain")
        fail("uncertain terminal edit", "CAPTURE_INCOMPLETE")
    except TerminalOutputLimit:
        fail("invalid expanded output size", "RESPONSE_INVALID")
    if not clean.strip():
        fail("empty response", "RESPONSE_EMPTY")
    if FAIL.search(clean):
        fail("CLI error", "CLI_ERROR_RESPONSE")
    if PAGER_LEFTOVER.search(clean) or "\x08" in clean:
        fail("incomplete paging", "PAGING_INCOMPLETE")

    reason = command_boundary_reason(context, accepted_commands)
    if reason is not None:
        fail("command boundary unconfirmed", reason)

    lines = clean.split("\n")
    # A copied transcript or a shorter command alias cannot establish the
    # single-command scope needed to join groups by their closing total.
    counted_reply = (policy.allow_unpaged_counted_headers and context is not None
                     and context.evidence.command_key == policy.command_key
                     and context.evidence.source in ("ssh", "synthetic"))
    pager_offsets = set()
    if context is not None and context.evidence.source in ("ssh", "synthetic") and clean == text:
        pager_offsets = set(context.evidence.pager_break_offsets)
    page_starts = set()
    if pager_offsets:
        # Map each observed transport boundary to its first nonblank line.
        offset = 0
        for index, line in enumerate(lines):
            if offset in pager_offsets:
                pos = index
                while pos < len(lines) and not lines[pos].strip():
                    pos += 1
                page_starts.add(pos)
            offset += len(line) + 1

    title_key = _norm(title)
    primary = re.compile(footer, re.I)
    inspect_footers = counted_reply and policy.command_key in COUNTED_TABLE_COMMANDS
    footer_patterns = (primary, *policy.primary_footer_aliases) if inspect_footers else ()
    title_lines, diag.dash_block_count, diag.full_response_footer_count = _inspect_table_lines(
        lines, title_key, footer_patterns)
    diag.title_count = len(title_lines)
    diag.title_line_numbers = title_lines
    diag.raw_row_count = diag.received_row_count = 0
    diag.declared_row_count = None
    diag.boundary_collision_count = 0
    diag.missing_columns = ()
    diag.header_count = diag.repeated_headers_accepted = diag.primary_footer_count = 0
    diag.secondary_totals_present = False
    diag.secondary_consistency = "not_present"
    if not title_lines:
        fail("table missing", "TABLE_TITLE_MISSING")

    aliases = dict(policy.column_aliases)
    local = getattr(context, "local_table", None)
    radio_source = None
    if (local is not None and policy is RADIO_SUMMARY_POLICY
            and context.evidence.source == "ssh" and hasattr(local, "radio_source")):
        from .ap_capture_source import RadioSource
        radio_source = local.radio_source = RadioSource()
    name_row_observer = getattr(context, "observe_name_row", None)
    target_fields = set(required).union(one_of).difference(("name", "ap name"))

    def matches(candidate):
        return _valid_header(candidate.columns, required, one_of) and (
            validate_layout is None or validate_layout(candidate.columns, set(required)))

    if local is not None:
        # Retain the strict header contract for a possible private preview.
        # The callback captures the schema alone, never the reply text.
        from .cli_preview import preview_rows
        local.preview_rows = partial(preview_rows, title=title, policy=policy, matches=matches)

    def distinct_schema(candidate):
        # Name alone occurs in many unrelated layouts. A shared target-specific
        # field, however, can indicate damage to the requested header.
        labels = candidate.columns
        if not _valid_header(labels, (), ()):
            return False
        fields = frozenset(labels)
        return fields in policy.auxiliary_schemas or fields.isdisjoint(target_fields)

    # A title can name both the requested view and a differently shaped subtable.
    # Only skip an incompatible titled layout when an actual matching one exists.
    titled = {}
    for number in title_lines:
        try:
            titled[number - 1] = ArubaTableParser.after_title(
                lines, number - 1, aliases, header_note_end=policy.header_note_end)
        except ValueError:
            pass
    has_target = any(matches(item) for _, item in titled.values())
    rows = []
    layouts = []
    columns = {}
    secondary_totals = {}
    secondary_groups = {}
    section_secondary = set()
    footer_alias_used = False
    layout = None
    footer_seen = False
    legend = False
    allow_cont = False
    client_uapsd = client_complete = False
    ended = False
    skipped = None
    left_section = False
    block_row_start = 0
    empty_group_seen = False
    repeats_awaiting_total = 0
    scanned_note_end = 0

    def header_at(index):
        """Return an actual target header, without mistaking the previous data row for its top half."""
        line = lines[index]
        if _norm(line) == title_key:
            try:
                return titled[index]
            except KeyError:
                fail("table title without header", "TABLE_TITLE_AMBIGUOUS" if layouts else "TABLE_HEADER_UNRECOGNIZED")
        for height in (1, 2):
            sep = index + height
            if sep >= len(lines):
                break
            if ArubaTableParser.is_separator(lines[sep]):
                try:
                    candidate = ArubaTableParser.from_header(lines[index:sep], lines[sep], aliases)
                except ValueError:
                    # The line being probed may be a data row or terminal legend.
                    continue
                if height == 1 or _valid_header(candidate.columns, required, one_of):
                    return sep, candidate
        return None

    index = 0
    while index < len(lines):
        raw = lines[index]
        location = index
        index += 1
        stripped = raw.strip()
        if not stripped:
            if layout is not None and diag.raw_row_count:
                ended = True
            continue
        key = _norm(raw)
        if _interior_command(raw, key):
            fail("interior command or prompt", "CLI_RESPONSE_MIXED")

        between_tables = layout is None or footer_seen or client_complete or (policy.optional_footer and ended)
        plain_title = (between_tables and _PLAIN_TITLE.fullmatch(stripped) and index + 1 < len(lines)
                       and ArubaTableParser.is_separator(lines[index + 1]))
        underlined = index < len(lines) and TITLE_UNDERLINE.fullmatch(lines[index]) and not ANY_SEP.fullmatch(raw)
        other_title = (key != title_key and (key in _DATA_TITLES or _AUX_SECTION.fullmatch(stripped)
                       or _SECTION.fullmatch(stripped) or underlined or plain_title))
        separate = None
        if other_title:
            try:
                separate = ArubaTableParser.after_title(lines, location, aliases)
            except ValueError:
                pass
        if (location in titled and has_target and not matches(titled[location][1])
                and distinct_schema(titled[location][1])):
            separate = titled[location]
        if skipped is not None and (key == title_key or separate is not None):
            if not skipped.complete():
                fail("preceding section incomplete", "AMBIGUOUS_TABLE_BLOCKS")
            skipped = None
        if separate is not None:
            if layout is not None and not (footer_seen or (policy.optional_footer and
                                             (not policy.client_legend or client_complete))):
                fail("target interrupted by another section", "AMBIGUOUS_TABLE_BLOCKS")
            left_section |= layout is not None
            separator, foreign_layout = separate
            skipped = _SeparateBlock(foreign_layout, key, local)
            index = separator + 1
            continue
        if skipped is not None:
            skipped.consume(raw, fail)
            continue

        # A documented note can decorate the next header or conclude the table.
        # Only step over it for the former; the header still must pass the
        # normal command, layout, continuation and closing-total checks.
        if (policy.header_note_end is not None and location >= scanned_note_end
                and not (footer_seen or legend or left_section)):
            following = policy.header_note_end(lines, location)
            # Legacy handling still sees every line if the next header is missing
            # or invalid. The same run of notes needs only one lookahead.
            scanned_note_end = following
            if location < following < len(lines):
                candidate = header_at(following)
                if candidate is not None and matches(candidate[1]):
                    if page_starts and any(pos in page_starts for pos in range(location, following)):
                        page_starts.add(following)
                    index = following
                    continue

        # Documented command legends can precede the title or follow its footer.
        if layout is None or footer_seen:
            is_pre, can_continue = _match_legend_start(raw, policy.pre_title_legends)
            if is_pre:
                allow_cont = can_continue
                continue
            if allow_cont and _match_any(raw, policy.pre_title_continuations):
                continue

        if layout is not None:
            count, alias = _match_primary_footer(stripped, primary, policy.primary_footer_aliases, fail)
            if count is not None:
                diag.primary_footer_count += 1
                if footer_seen:
                    fail("duplicate primary footer", "TABLE_FOOTER_AMBIGUOUS")
                diag.declared_row_count = (diag.declared_row_count or 0) + count
                if count != diag.raw_row_count:
                    fail("row-count mismatch", "TABLE_ROW_COUNT_MISMATCH")
                footer_seen = True
                footer_alias_used |= alias
                allow_cont = False
                continue

        candidate = header_at(location)
        if layout is None and key != title_key:
            if candidate is not None:
                if has_target and not matches(candidate[1]) and distinct_schema(candidate[1]):
                    separator, foreign_layout = candidate
                    skipped = _SeparateBlock(foreign_layout, "", local)
                    index = separator + 1
                    continue
                fail("another matching table before the requested title", "AMBIGUOUS_TABLE_BLOCKS")
            fail("unexpected preamble before table title", "UNEXPECTED_TRAILING_DATA")
        if candidate is not None:
            separator, new_layout = candidate
            record_layout(diag, new_layout)
            if not matches(new_layout):
                if local is not None:
                    local.start_block(new_layout.columns, kind="rejected")
                diag.header_column_count = len(new_layout.columns)
                missing = set(required).difference(new_layout.columns)
                if one_of and not set(one_of).intersection(new_layout.columns):
                    missing.update(one_of)
                diag.missing_columns = tuple(sorted(missing))
                fail("required columns missing or wrapped header", "TABLE_HEADER_UNRECOGNIZED",
                     header_number=diag.header_count + 1)
            if layout is not None:
                if client_uapsd and not client_complete:
                    fail("interrupted client completion legend", "TABLE_FOOTER_MISSING")
                paged = location in page_starts
                same_layout = new_layout == layout
                pager_confirmed = paged and same_layout
                empty_group_seen |= len(rows) == block_row_start
                # The WLC may resize columns between groups. Read each with
                # its own ruler; require the same ordered schema and one total.
                counted = (counted_reply and new_layout.columns == layout.columns
                           and (paged or not context.evidence.pager_break_offsets))
                # An empty printed group is harmless only while every repeat
                # is independently confirmed by its own actual page boundary.
                empty_counted_join = empty_group_seen and (repeats_awaiting_total or (counted and not pager_confirmed))
                if (left_section or footer_seen or legend or not policy.allow_paged_headers
                        or not (paged or counted) or empty_counted_join):
                    if local is not None:
                        local.start_block(new_layout.columns, kind="rejected")
                    fail("no evidence that both blocks form one table", "AMBIGUOUS_TABLE_BLOCKS",
                         header_number=diag.header_count + 1)
                if not same_layout and not counted:
                    fail("continuation layout changed at pager", "TABLE_HEADER_MISMATCH",
                         header_number=diag.header_count + 1)
                if pager_confirmed:
                    diag.repeated_headers_accepted += 1
                else:
                    # The proof is provisional until the one closing total covers all groups.
                    repeats_awaiting_total += 1
            block_row_start = len(rows)
            if local is not None:
                local.start_block(new_layout.columns, kind="repeated" if layouts else "selected")
                if radio_source is not None:
                    table_index = len(local.blocks)-1 if local.current is not None else None
                    radio_source.header(new_layout, lines, separator, table_index, aliases)
            layouts.append(new_layout)
            layout = new_layout
            columns.update(dict.fromkeys(layout.columns))
            diag.header_count += 1
            diag.header_column_count = len(layout.columns)
            footer_seen = legend = allow_cont = ended = False
            client_uapsd = client_complete = False
            index = separator + 1
            continue

        if policy.client_legend:
            if re.match(r"^UAPSD:\s*\(", stripped, re.I):
                if client_uapsd:
                    fail("duplicate client table legend", "TABLE_FOOTER_AMBIGUOUS")
                client_uapsd = legend = True
                continue
            if client_uapsd:
                if "ht_state" in key and "original capabilities" in key:
                    client_complete = True
                continue

        if footer_seen:
            sec_key, sec_raw = _match_secondary_total(stripped, policy.secondary_totals)
            if sec_key is not None:
                if sec_key in section_secondary:
                    fail("duplicate secondary count", "TABLE_FOOTER_AMBIGUOUS")
                if not re.fullmatch(r"[0-9]{1,9}", sec_raw):
                    fail("malformed secondary count", "UNEXPECTED_TRAILING_DATA")
                section_secondary.add(sec_key)
                secondary_totals[sec_key] = secondary_totals.get(sec_key, 0) + int(sec_raw)
                secondary_groups[sec_key] = secondary_groups.get(sec_key, 0) + 1
                diag.secondary_totals_present = True
                diag.secondary_consistency = "not_comparable"
                allow_cont = False
                continue
        legend_patterns = policy.post_footer_legend_starts if footer_seen else policy.legend_starts
        is_legend, can_continue = _match_legend_start(raw, legend_patterns)
        if is_legend:
            legend = True
            allow_cont = can_continue
            continue
        continuations = policy.post_footer_legend_continuations if footer_seen else policy.legend_continuations
        if allow_cont and _match_any(raw, continuations):
            continue
        # A secondary count is a documented boundary for footerless detail output.
        if policy.optional_footer and _AUX_TOTAL.fullmatch(stripped):
            ended = True
            continue
        if footer_seen:
            fail("unexpected trailing data after footer", "UNEXPECTED_TRAILING_DATA")
        if legend and UNKNOWN_LEGEND_SHAPE.match(raw):
            fail("unsupported legend before footer", "TABLE_LEGEND_UNSUPPORTED")
        if legend or ANY_SEP.fullmatch(raw) or (ended and location not in page_starts):
            fail("data outside the table body", "TABLE_ROW_LAYOUT")
        try:
            cells, collisions = layout.cells_with_collisions(raw)
        except AmbiguousColumnBoundary:
            diag.raw_row_count += 1
            diag.received_row_count = diag.raw_row_count
            diag.boundary_collision_count += 1
            diag.drop_reasons["AMBIGUOUS_COLUMN_BOUNDARY"] = diag.drop_reasons.get("AMBIGUOUS_COLUMN_BOUNDARY", 0) + 1
            continue
        if any(cells):
            if name_row_observer is not None and layout.columns[0] in ("name", "ap name"):
                name_row_observer(location, cells[0])
            if local is not None:
                local.row(cells)
                if radio_source is not None:
                    radio_source.row(location+1)
            rows.append(dict(zip(layout.columns, cells)))
            diag.raw_row_count += 1
            diag.received_row_count = diag.raw_row_count
            diag.boundary_collision_count += collisions
        ended = False

    if skipped is not None and not skipped.complete():
        fail("separate section incomplete", "AMBIGUOUS_TABLE_BLOCKS")
    if repeats_awaiting_total and (not footer_seen or len(rows) == block_row_start):
        fail("table continuation without rows or one matching total", "AMBIGUOUS_TABLE_BLOCKS")
    if layout is None or (policy.client_legend and not client_complete) or (
            not policy.optional_footer and not footer_seen):
        fail("missing footer or completion legend", "TABLE_FOOTER_MISSING")
    diag.reason_code = "AMBIGUOUS_COLUMN_BOUNDARY" if diag.drop_reasons else None
    if diag.reason_code:
        diag.dropped_row_count = sum(diag.drop_reasons.values())
        if not rows:
            fail("no row with a unique column boundary", diag.reason_code)
    diag.batch_complete = not diag.drop_reasons
    diag.repeated_headers_accepted += repeats_awaiting_total
    secondary_totals = {key: value for key, value in secondary_totals.items()
                        if secondary_groups[key] == diag.primary_footer_count}
    return TableParseResult(rows, tuple(columns), layouts[0].starts, secondary_totals, diag, footer_alias_used)
