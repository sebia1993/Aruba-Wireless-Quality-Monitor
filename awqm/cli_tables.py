"""Identify, split and count fixed-width blocks within an ArubaOS command reply."""
from bisect import bisect_left
from array import array
from dataclasses import dataclass
import re

from .cli_response import ParseContext, ParseDiagnostics
from .cli_display import TerminalOutputLimit, cell_width, expand_terminal_tabs
from .cli_sanitize import parse_echo_line, sanitize_cli_output
from .cli_structure import record_first_row, record_layout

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
            for parts, left, right in zip(fragments, indices, (*indices[1:], None)):
                parts.append(line[left:right])
        labels = (_norm(" ".join(parts)) for parts in fragments)
        return cls(starts, tuple(aliases.get(label, label) for label in labels))

    @classmethod
    def after_title(cls, lines, title_index, aliases=None):
        """Find the first header, optionally stacked on two lines, after a title."""
        pos = title_index + 1
        limit = min(title_index + 8, len(lines))
        while pos < limit and not lines[pos].strip():
            pos += 1
        if pos < limit and TITLE_UNDERLINE.fullmatch(lines[pos]):
            pos += 1
        while pos < limit and not lines[pos].strip():
            pos += 1
        for count in (1, 2):
            separator = pos + count
            if separator >= len(lines) or not lines[separator - 1].strip():
                break
            if cls.is_separator(lines[separator]):
                return separator, cls.from_header(lines[pos:separator], lines[separator], aliases)
        raise ValueError("no column header following title")

    @staticmethod
    def _boundary(line, start, previous, following, positions, nominal):
        if start >= len(line) or line[start - 1].isspace() or line[start].isspace():
            return start
        # A left-aligned value can overrun to the right or start slightly early.
        # Keep one monotonic boundary for both neighbors, never split on inner spaces.
        candidates = []
        for delta in (1, 2):
            right = start + delta
            if right < min(len(line), following) and line[right].isspace():
                candidates.append((abs(positions[right] - nominal) if positions else delta, 0, right))
            left = start - delta
            if left > previous and line[left - 1].isspace():
                candidates.append((abs(positions[left] - nominal) if positions else delta, 1, left))
        if candidates:
            distance, _, best = min(candidates)
            if distance <= 2:
                return best
        tail = positions[-1] - nominal if positions else len(line) - start
        if 0 < tail <= 2 and following >= len(line):
            return len(line)
        return start

    def cells_with_collisions(self, line):
        if "\t" in line:
            line = expand_terminal_tabs(line)
        indices, positions = _char_starts(line, self.starts)
        bounds = [indices[0]]
        collisions = 0
        for index, start in enumerate(indices[1:], 1):
            following = indices[index + 1] if index + 1 < len(indices) else len(line)
            fixed = self._boundary(line, start, bounds[-1], following, positions, self.starts[index])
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
    legend_starts=((re.compile(r"^\s*Flags\s*:", re.I), True),),
    legend_continuations=(_FLAG_EQ_CONT,),
)

ASSOCIATION_POLICY = TablePolicy(
    profile_id="aos8_association_v2",
    command_key="show ap association",
    column_aliases=(("ap name", "name"), ("phy cap", "phy_cap")),
    allow_paged_headers=True,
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
_DATA_TITLES = frozenset(("aps radios information", "active ap table", "ap database", "aruba ap bss table",
                          "association table", "client table", "arm neighbors"))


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

    def fail(message, code):
        diag.reason_code = code
        raise TableScanError(message, code=code, diagnostics=diag)

    if not isinstance(text, str) or len(text) > 16_000_000:
        fail("invalid output size", "RESPONSE_INVALID")

    accepted_commands = (policy.command_key,)
    if policy.base_command and (context is None or context.evidence.command_key == policy.base_command):
        accepted_commands += (policy.base_command,)
    try:
        clean = (text if context is not None and context.evidence.source == "ssh"
                 else sanitize_cli_output(text, command=accepted_commands))
    except TerminalOutputLimit:
        fail("invalid expanded output size", "RESPONSE_INVALID")
    if not clean.strip():
        fail("empty response", "RESPONSE_EMPTY")
    if FAIL.search(clean):
        fail("CLI error", "CLI_ERROR_RESPONSE")
    if PAGER_LEFTOVER.search(clean) or "\x08" in clean:
        fail("incomplete paging", "PAGING_INCOMPLETE")

    live_reply = context is not None and context.evidence.source in ("ssh", "synthetic")
    if live_reply and context.evidence.prompt_status != "matched":
        fail("SSH prompt boundary unconfirmed", "CLI_BOUNDARY_UNCONFIRMED")
    if live_reply and context.evidence.echo_status == "mismatch":
        fail("mismatched command echo", "CLI_RESPONSE_MIXED")

    lines = clean.split("\n")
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
    title_lines = tuple(i + 1 for i, raw in enumerate(lines) if _norm(raw) == title_key)
    diag.title_count = len(title_lines)
    diag.title_line_numbers = title_lines
    diag.dash_block_count = sum(ArubaTableParser.is_separator(line) for line in lines)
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
    primary = re.compile(footer, re.I)
    rows = []
    layouts = []
    columns = {}
    secondary_totals = {}
    secondary_groups = {}
    section_secondary = set()
    footer_alias_used = False
    layout = None
    count_start = 0
    group_start = 0
    footer_seen = False
    legend = False
    allow_cont = False
    client_uapsd = client_complete = False
    ended = False
    auxiliary = False

    def header_at(index):
        """Return an actual target header, without mistaking the previous data row for its top half."""
        line = lines[index]
        if _norm(line) == title_key or _SECTION.fullmatch(line.strip()):
            try:
                return ArubaTableParser.after_title(lines, index, aliases)
            except ValueError:
                if _norm(line) == title_key:
                    fail("table title without header", "TABLE_TITLE_AMBIGUOUS" if layouts else "TABLE_HEADER_UNRECOGNIZED")
        for height in (1, 2):
            sep = index + height
            if sep >= len(lines):
                break
            if ArubaTableParser.is_separator(lines[sep]):
                candidate = ArubaTableParser.from_header(lines[index:sep], lines[sep], aliases)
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
            if layout is not None and len(rows) > group_start:
                ended = True
            continue
        key = _norm(raw)
        if key in _DATA_TITLES and key != title_key:
            fail("different command table in reply", "MULTIPLE_TABLE_BLOCKS")
        if "show " in key or stripped.endswith(("#", ">")):
            prompt, echo = parse_echo_line(raw)
            if echo is not None or prompt is not None or key in ("show ap active", "show ap database"):
                fail("interior command or prompt", "CLI_RESPONSE_MIXED")

        # Before the first title, and between complete same-command groups, Aruba
        # may print the same command-specific legend again.
        if layout is None or footer_seen:
            is_pre, can_continue = _match_legend_start(raw, policy.pre_title_legends)
            if is_pre:
                allow_cont = can_continue
                continue
            if allow_cont and _match_any(raw, policy.pre_title_continuations):
                continue

        if layout is not None and not auxiliary:
            count, alias = _match_primary_footer(stripped, primary, policy.primary_footer_aliases, fail)
            if count is not None:
                diag.primary_footer_count += 1
                if footer_seen:
                    fail("duplicate primary footer", "TABLE_FOOTER_AMBIGUOUS")
                diag.declared_row_count = (diag.declared_row_count or 0) + count
                if count != len(rows) - count_start:
                    fail("row-count mismatch", "TABLE_ROW_COUNT_MISMATCH")
                footer_seen = True
                footer_alias_used |= alias
                allow_cont = False
                continue

        if _AUX_SECTION.fullmatch(stripped) and (layout is None or footer_seen or policy.optional_footer and ended):
            try:
                sep, _ = ArubaTableParser.after_title(lines, location)
            except ValueError:
                pass
            else:
                auxiliary = True
                index = sep + 1
                continue
        candidate = header_at(location)
        if auxiliary:
            if key != title_key and (candidate is None or not _valid_header(candidate[1].columns, required, one_of)):
                continue
            auxiliary = False
        if layout is None and key != title_key:
            if candidate is not None:
                fail("another table before the requested title", "MULTIPLE_TABLE_BLOCKS")
            fail("unexpected preamble before table title", "UNEXPECTED_TRAILING_DATA")
        if candidate is not None:
            separator, new_layout = candidate
            record_layout(diag, new_layout)
            if not _valid_header(new_layout.columns, required, one_of) or (
                    validate_layout is not None and not validate_layout(new_layout.columns, set(required))):
                diag.header_column_count = len(new_layout.columns)
                missing = set(required).difference(new_layout.columns)
                if one_of and not set(one_of).intersection(new_layout.columns):
                    missing.update(one_of)
                diag.missing_columns = tuple(sorted(missing))
                fail("required columns missing or wrapped header", "TABLE_HEADER_UNRECOGNIZED")
            if layout is not None:
                independent = footer_seen or client_complete
                if client_uapsd and not client_complete:
                    fail("interrupted client completion legend", "TABLE_FOOTER_MISSING")
                if not policy.allow_paged_headers:
                    fail("repeated header not supported", "TABLE_TITLE_AMBIGUOUS")
                if not independent and location in page_starts and new_layout != layout:
                    fail("continuation layout changed at pager", "TABLE_HEADER_MISMATCH")
                if independent:
                    if policy.client_legend and not client_complete:
                        fail("client table completion unverified", "TABLE_FOOTER_MISSING")
                    count_start = len(rows)
                    section_secondary.clear()
                else:
                    diag.repeated_headers_accepted += 1
            layouts.append(new_layout)
            layout = new_layout
            columns.update(dict.fromkeys(layout.columns))
            diag.header_count += 1
            diag.header_column_count = len(layout.columns)
            group_start = len(rows)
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
        cells, collisions = layout.cells_with_collisions(raw)
        if any(cells):
            if not rows:
                record_first_row(diag, layout, cells)
            rows.append(dict(zip(layout.columns, cells)))
            diag.raw_row_count = diag.received_row_count = len(rows)
            diag.boundary_collision_count += collisions
        ended = False

    if layout is None or (policy.client_legend and not client_complete) or (
            not policy.optional_footer and not footer_seen):
        fail("missing footer or completion legend", "TABLE_FOOTER_MISSING")
    diag.reason_code = None
    secondary_totals = {key: value for key, value in secondary_totals.items()
                        if secondary_groups[key] == diag.primary_footer_count}
    return TableParseResult(rows, tuple(columns), layouts[0].starts, secondary_totals, diag, footer_alias_used)
