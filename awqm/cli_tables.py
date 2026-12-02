"""State-based ArubaOS 8 CLI table structure parser and command policies (T3).

Parses fixed-width CLI tables sequentially (title -> header -> data -> legend/footer)
and permits repeated continuation headers ONLY when backed by transport pager
boundary evidence and an identical column layout.
"""
from dataclasses import dataclass
import re

from .cli_response import ParseContext, ParseDiagnostics

ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
FAIL = re.compile(
    r"(?im)^\s*(?:%\s*(?:invalid|incomplete|ambiguous|error|permission)|"
    r"(?:%\s*)?(?:not authorized|authorization failed|unrecognized command|"
    r"permission denied|access denied|unknown command|command not found|"
    r"invalid command|error:))"
)
PAGER_LEFTOVER = re.compile(r"(?im)^[ \t]*--[ \t]*more[ \t]*--[ \t]*$")
COLUMN_SEP = re.compile(r"\s*-+(?:\s+-+)+\s*")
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
    column_aliases=(("eirp/max eirp", "eirp/maxeirp"),),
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
    allow_paged_headers=True,
    legend_starts=((re.compile(r"^\s*Flags\s*:", re.I), True),),
    legend_continuations=(_FLAG_EQ_CONT,),
)

ASSOCIATION_POLICY = TablePolicy(
    profile_id="aos8_association_v2",
    command_key="show ap association",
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
        (re.compile(r"^\s*fm\s*\(forward mode\)\s*:", re.I), False),
        (re.compile(r"^\s*cluster\s*\(cluster role\)\s*:", re.I), False),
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


def _parse_header_pair(hdr_line, sep_line, alias_map):
    spans = tuple(m.start() for m in re.finditer(r"-+", sep_line))
    raw_cols = tuple(_norm(hdr_line[a:b]) for a, b in zip(spans, list(spans[1:]) + [None]))
    cols = tuple(alias_map.get(c, c) for c in raw_cols)
    return spans, cols


def _valid_header(cols, required, one_of):
    if "" in cols or len(cols) != len(set(cols)):
        return False
    col_set = set(cols)
    if not set(required) <= col_set:
        return False
    if one_of and len(col_set.intersection(one_of)) != 1:
        return False
    return True


def _locate_header_after_title(entries, title_idx, alias_map):
    """Locate (sep_idx, spans, cols) immediately following a title line.

    Only blank lines and at most one title underline are allowed between the
    title and the single-line column header + separator pair.
    """
    saw_underline = False
    limit = min(title_idx + 8, len(entries) - 1)
    idx = title_idx + 1
    while idx < limit:
        raw = entries[idx][3]
        if not raw.strip():
            idx += 1
            continue
        if not saw_underline and TITLE_UNDERLINE.fullmatch(raw) and not COLUMN_SEP.fullmatch(raw):
            saw_underline = True
            idx += 1
            continue
        # The first substantive line after title/underline must be the header line,
        # followed immediately by a multi-column separator line.
        if idx + 1 < len(entries) and COLUMN_SEP.fullmatch(entries[idx + 1][3]):
            spans, cols = _parse_header_pair(raw, entries[idx + 1][3], alias_map)
            return idx + 1, spans, cols
        return None, None, None
    return None, None, None


def _match_primary_footer(stripped, primary_re, alias_res):
    m = primary_re.fullmatch(stripped)
    if m:
        return int(m.group(1)), False
    for alias_re in alias_res:
        am = alias_re.fullmatch(stripped)
        if am:
            return int(am.group(1)), True
    return None, False


def _match_secondary_total(stripped, secondary_specs):
    for key, pattern in secondary_specs:
        m = pattern.fullmatch(stripped)
        if m:
            return key, m.group(1).strip()
    return None, None


def _looks_like_following_table_block(entries, start_idx, alias_map):
    """Check whether lines at start_idx open another table block (title+sep or hdr+sep)."""
    if start_idx + 1 < len(entries) and COLUMN_SEP.fullmatch(entries[start_idx + 1][3]):
        return True
    sep_idx, _, _ = _locate_header_after_title(entries, start_idx, alias_map)
    return sep_idx is not None


def parse_cli_table(
    text: str,
    *,
    title: str,
    required: tuple[str, ...],
    footer: str,
    one_of: tuple[str, ...] = (),
    policy: TablePolicy,
    context: ParseContext | None = None,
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

    clean = ANSI.sub("", text).replace("\r\n", "\n").replace("\r", "\n")
    if not clean.strip():
        fail("empty response", "RESPONSE_EMPTY")
    if FAIL.search(clean):
        fail("CLI error", "CLI_ERROR_RESPONSE")
    if PAGER_LEFTOVER.search(clean) or "\x08" in clean:
        fail("incomplete paging", "PAGING_INCOMPLETE")

    if context is not None and context.evidence.source == "ssh" and context.evidence.prompt_status != "matched":
        fail("SSH prompt boundary unconfirmed", "CLI_BOUNDARY_UNCONFIRMED")

    # Pager break offsets are only valid when transport recorded them on identical normalized text.
    pager_offsets = ()
    if (
        context is not None
        and context.evidence.source in ("ssh", "synthetic")
        and context.evidence.pager_break_offsets
        and clean == text
    ):
        pager_offsets = context.evidence.pager_break_offsets
    consumed_breaks = set()

    def available_pager_break(line_start):
        for break_idx, pos in enumerate(pager_offsets):
            if break_idx in consumed_breaks:
                continue
            if pos <= line_start and clean[pos:line_start].strip(" \t\n") == "":
                return break_idx
        return None

    # Build 1-based line table with exact character start/end offsets.
    entries = []
    char_pos = 0
    for line_no, raw_line in enumerate(clean.split("\n"), start=1):
        end_pos = char_pos + len(raw_line)
        entries.append((line_no, char_pos, end_pos, raw_line))
        char_pos = end_pos + 1

    title_norm = _norm(title)
    title_lines = tuple(ln for ln, _, _, raw in entries if _norm(raw) == title_norm)
    diag.title_count = len(title_lines)
    diag.title_line_numbers = title_lines
    diag.header_count = 0
    diag.repeated_headers_accepted = 0
    diag.primary_footer_count = 0
    diag.received_row_count = 0
    diag.secondary_totals_present = False
    diag.secondary_consistency = "not_present"

    if diag.title_count == 0:
        fail("table missing", "TABLE_TITLE_MISSING")

    alias_map = dict(policy.column_aliases)
    primary_re = re.compile(footer, re.I)

    # State 0: WAIT_TITLE
    idx = 0
    pre_legend_cont = False
    first_spans = None
    first_cols = None
    while idx < len(entries):
        _, _, _, raw = entries[idx]
        if not raw.strip():
            idx += 1
            continue
        if _norm(raw) == title_norm:
            sep_idx, spans, cols = _locate_header_after_title(entries, idx, alias_map)
            if spans is not None:
                diag.header_column_count = len(spans)
            if sep_idx is None or not _valid_header(cols, required, one_of):
                fail("required columns missing or wrapped header", "TABLE_HEADER_UNRECOGNIZED")
            first_spans = spans
            first_cols = cols
            diag.header_count = 1
            diag.header_column_count = len(cols)
            idx = sep_idx + 1
            break
        matched_pre, allows_cont = _match_legend_start(raw, policy.pre_title_legends)
        if matched_pre:
            pre_legend_cont = allows_cont
            idx += 1
            continue
        if pre_legend_cont and _match_any(raw, policy.pre_title_continuations):
            idx += 1
            continue
        if _looks_like_following_table_block(entries, idx, alias_map):
            fail("multiple table blocks detected before target table", "MULTIPLE_TABLE_BLOCKS")
        fail("unexpected preamble before table title", "UNEXPECTED_TRAILING_DATA")

    if first_cols is None:
        fail("table missing", "TABLE_TITLE_MISSING")

    # State 1: IN_DATA -> State 2: IN_PRE_FOOTER_LEGEND -> State 3: AFTER_PRIMARY_FOOTER
    state = "IN_DATA"
    rows = []
    declared_total = None
    footer_alias_used = False
    secondary_totals = {}
    legend_allows_cont = False
    post_legend_allows_cont = False

    while idx < len(entries):
        _, start_char, _, raw = entries[idx]
        stripped = raw.strip()
        if not stripped:
            idx += 1
            continue

        if state == "IN_DATA":
            total_val, alias_hit = _match_primary_footer(stripped, primary_re, policy.primary_footer_aliases)
            if total_val is not None:
                declared_total = total_val
                footer_alias_used = alias_hit
                diag.primary_footer_count += 1
                diag.declared_row_count = declared_total
                state = "AFTER_PRIMARY_FOOTER"
                idx += 1
                continue

            matched_legend, allows_cont = _match_legend_start(raw, policy.legend_starts)
            if matched_legend:
                legend_allows_cont = allows_cont
                state = "IN_PRE_FOOTER_LEGEND"
                idx += 1
                continue

            if _norm(raw) == title_norm:
                break_idx = available_pager_break(start_char) if policy.allow_paged_headers else None
                if break_idx is None:
                    fail("repeated table title without confirmed pager boundary", "TABLE_TITLE_AMBIGUOUS")
                sep_idx, rep_spans, rep_cols = _locate_header_after_title(entries, idx, alias_map)
                if sep_idx is None or not _valid_header(rep_cols, required, one_of):
                    fail("repeated header unrecognized", "TABLE_HEADER_UNRECOGNIZED")
                if rep_cols != first_cols or rep_spans != first_spans:
                    fail("repeated header column layout mismatch", "TABLE_HEADER_MISMATCH")
                consumed_breaks.add(break_idx)
                diag.header_count += 1
                diag.repeated_headers_accepted += 1
                idx = sep_idx + 1
                continue

            if idx + 1 < len(entries) and COLUMN_SEP.fullmatch(entries[idx + 1][3]):
                rep_spans, rep_cols = _parse_header_pair(raw, entries[idx + 1][3], alias_map)
                break_idx = available_pager_break(start_char) if policy.allow_paged_headers else None
                if break_idx is not None:
                    if not _valid_header(rep_cols, required, one_of):
                        fail("repeated header unrecognized", "TABLE_HEADER_UNRECOGNIZED")
                    if rep_cols != first_cols or rep_spans != first_spans:
                        fail("repeated header column layout mismatch", "TABLE_HEADER_MISMATCH")
                    consumed_breaks.add(break_idx)
                    diag.header_count += 1
                    diag.repeated_headers_accepted += 1
                    idx += 2
                    continue
                if rep_cols == first_cols:
                    fail("repeated header without confirmed pager boundary", "TABLE_TITLE_AMBIGUOUS")
                fail("unexpected separator", "TABLE_ROW_LAYOUT")

            if ANY_SEP.fullmatch(raw):
                fail("unexpected separator", "TABLE_ROW_LAYOUT")

            vals = [raw[a:b].strip() for a, b in zip(first_spans, list(first_spans[1:]) + [None])]
            row = dict(zip(first_cols, vals))
            if not row[first_cols[0]]:
                fail("invalid or wrapped data row", "TABLE_ROW_LAYOUT")
            rows.append(row)
            diag.received_row_count = len(rows)
            idx += 1
            continue

        if state == "IN_PRE_FOOTER_LEGEND":
            total_val, alias_hit = _match_primary_footer(stripped, primary_re, policy.primary_footer_aliases)
            if total_val is not None:
                declared_total = total_val
                footer_alias_used = alias_hit
                diag.primary_footer_count += 1
                diag.declared_row_count = declared_total
                state = "AFTER_PRIMARY_FOOTER"
                idx += 1
                continue

            matched_legend, allows_cont = _match_legend_start(raw, policy.legend_starts)
            if matched_legend:
                legend_allows_cont = allows_cont
                idx += 1
                continue

            if legend_allows_cont and _match_any(raw, policy.legend_continuations):
                idx += 1
                continue

            if _norm(raw) == title_norm:
                if _looks_like_following_table_block(entries, idx, alias_map):
                    fail("table block restarted after legend", "MULTIPLE_TABLE_BLOCKS")
                fail("repeated table title after legend", "TABLE_TITLE_AMBIGUOUS")

            if UNKNOWN_LEGEND_SHAPE.match(raw):
                fail("unsupported legend line before footer", "TABLE_LEGEND_UNSUPPORTED")

            fail("unexpected data row after legend", "TABLE_ROW_LAYOUT")

        # State 3: AFTER_PRIMARY_FOOTER
        total_val, _ = _match_primary_footer(stripped, primary_re, policy.primary_footer_aliases)
        if total_val is not None:
            diag.primary_footer_count += 1
            fail("ambiguous footer", "TABLE_FOOTER_AMBIGUOUS")

        if _norm(raw) == title_norm:
            if _looks_like_following_table_block(entries, idx, alias_map):
                fail("multiple table blocks detected", "MULTIPLE_TABLE_BLOCKS")
            fail("table ambiguous", "TABLE_TITLE_AMBIGUOUS")

        if _looks_like_following_table_block(entries, idx, alias_map):
            fail("multiple table blocks detected", "MULTIPLE_TABLE_BLOCKS")

        sec_key, sec_raw = _match_secondary_total(stripped, policy.secondary_totals)
        if sec_key is not None:
            if sec_key in secondary_totals:
                fail("duplicate secondary total", "TABLE_FOOTER_AMBIGUOUS")
            if not re.fullmatch(r"\d+", sec_raw):
                fail("malformed secondary total", "UNEXPECTED_TRAILING_DATA")
            secondary_totals[sec_key] = int(sec_raw)
            diag.secondary_totals_present = True
            diag.secondary_consistency = "not_comparable"
            post_legend_allows_cont = False
            idx += 1
            continue

        matched_post, allows_cont = _match_legend_start(raw, policy.post_footer_legend_starts)
        if matched_post:
            post_legend_allows_cont = allows_cont
            idx += 1
            continue

        if post_legend_allows_cont and _match_any(raw, policy.post_footer_legend_continuations):
            idx += 1
            continue

        fail("unexpected trailing data after footer", "UNEXPECTED_TRAILING_DATA")

    if declared_total is None:
        fail("missing footer", "TABLE_FOOTER_MISSING")

    if declared_total != len(rows):
        fail("row-count mismatch", "TABLE_ROW_COUNT_MISMATCH")

    diag.reason_code = None
    return TableParseResult(
        rows=rows,
        columns=first_cols,
        spans=first_spans,
        secondary_totals=secondary_totals,
        diagnostics=diag,
        footer_alias_used=footer_alias_used,
    )
