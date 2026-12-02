"""State-based ArubaOS 8 CLI table structure parser and command policies (T3).

Parses fixed-width CLI tables sequentially (title -> header -> data -> legend/footer)
and permits repeated continuation headers ONLY when backed by transport pager
boundary evidence and an identical column layout.
"""
from dataclasses import dataclass
import re

from .cli_response import ParseContext, ParseDiagnostics
from .collector import MAC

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

_EQ_FLAG = r"[a-zA-Z0-9][+-]?\s*=\s*[^;=\s][^;=]*"
_COLON_FLAG = r"[a-zA-Z0-9]\s*:\s*[^:,\s][^:,]*"
_EQ_LIST = rf"{_EQ_FLAG}(?:;\s*{_EQ_FLAG})*;?\s*$"
_COLON_LIST = rf"{_COLON_FLAG}(?:,\s*{_COLON_FLAG})*,?\s*$"
_FLAG_EQ_CONT = re.compile(r"^\s*" + _EQ_LIST)
_FLAG_COLON_CONT = re.compile(r"^\s*" + _COLON_LIST)
_EQ_FLAGS_LEGEND = ((re.compile(r"^\s*Flags\s*:\s*" + _EQ_LIST, re.I), True),)
_COLON_FLAGS_LEGEND = ((re.compile(r"^\s*Flags\s*:\s*" + _COLON_LIST, re.I), True),)
_PHY_CONT = re.compile(r"^\s*(?:(?:HT|VHT|HE|EHT)\s*:|<n>ss\s*:)", re.I)
_HEADER_LABEL = re.compile(r"(?=[a-z0-9 /#_.()-]*[a-z])[a-z0-9#][a-z0-9 /#_.()-]*")
_CHANNEL_LEGENDS = (
    'channel followed by "*" indicates channel selected due to unsupported configured channel.',
    '"spectrum" followed by "^" indicates local spectrum override in effect.',
)
_RADIO_METRIC_LEGENDS = (
    (re.compile(r"^\s*NF\s*:\s*Noise Floor\s*\(dBm\)\s*;\s*U\s*:\s*Utilization\s*\(%\)"
                r"\s*;\s*I\s*:\s*Interference\s*\(%\)\s*$", re.I), False),
    (re.compile(r"^\s*TD(?:/TM/TC)?\s*:\s*Time used by data frames\s*\(%\)\s*;\s*"
                r"TM\s*:\s*time used by (?:mgnt|mgmt|management) frames\s*\(%\)\s*;\s*"
                r"(?:TC\s*:\s*)?time used by (?:ctrl|control) frames\s*\(%\)\s*$", re.I), False),
)


def _norm(value):
    return re.sub(r"\s+", " ", value.strip()).lower()


def _literal_legend(sentence):
    words = r"\s+".join(map(re.escape, sentence.split()))
    return re.compile(r"^\s*" + words + r"\s*$", re.I), False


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
    legend_starts=_RADIO_METRIC_LEGENDS + (
        (re.compile(r"^\s*Mode\s*:", re.I), False),
        (re.compile(r"^\s*AP\s+followed\s+by\b", re.I), False),
    ),
    post_footer_legend_starts=_RADIO_METRIC_LEGENDS,
)

ACTIVE_DETAILS_POLICY = TablePolicy(
    profile_id="aos8_active_details_v2",
    command_key="show ap active details",
    allow_paged_headers=True,
    legend_starts=_EQ_FLAGS_LEGEND + (
        (re.compile(r"^\s*Channel\s+followed\s+by\b", re.I), False),
        (re.compile(r'^\s*"?Spectrum"?\s+followed\s+by\b', re.I), False),
        (re.compile(r"^\s*AP\s+followed\s+by\b", re.I), False),
        (re.compile(r"^\s*Channel\s+flags\s*:", re.I), False),
        (re.compile(r"^\s*Cluster\s+Role\s*:", re.I), False),
    ),
    legend_continuations=(_FLAG_EQ_CONT,),
    primary_footer_aliases=(re.compile(r"^Total APs:\s*(\d+)$", re.I),),
    post_footer_legend_starts=_EQ_FLAGS_LEGEND + tuple(_literal_legend(line) for line in (
        *_CHANNEL_LEGENDS,
        "Channel flags: +/- = 40 MHz, E = 80 MHz, S = 160 MHz, E+E = 80 + 80 MHz (i.e. 36E+149E)",
        "Cluster Role: U = UAC, A = AAC, SU = Standby UAC , SA = Standby AAC",
    )),
    post_footer_legend_continuations=(_FLAG_EQ_CONT,),
)

DATABASE_LONG_POLICY = TablePolicy(
    profile_id="aos8_database_long_v2",
    command_key="show ap database long",
    allow_paged_headers=True,
    legend_starts=_EQ_FLAGS_LEGEND,
    legend_continuations=(_FLAG_EQ_CONT,),
    post_footer_legend_starts=_EQ_FLAGS_LEGEND,
    post_footer_legend_continuations=(_FLAG_EQ_CONT,),
)

ASSOCIATION_POLICY = TablePolicy(
    profile_id="aos8_association_v2",
    command_key="show ap association",
    allow_paged_headers=True,
    pre_title_legends=_COLON_FLAGS_LEGEND + (
        (re.compile(r"^\s*The\s+phy\s+column\s+shows\b", re.I), False),
        (re.compile(r"^\s*PHY\s+Details\s*:", re.I), True),
    ),
    pre_title_continuations=(_PHY_CONT, _FLAG_COLON_CONT),
    legend_starts=_COLON_FLAGS_LEGEND + (
        (re.compile(r"^\s*The\s+phy\s+column\s+shows\b", re.I), False),
        (re.compile(r"^\s*PHY\s+Details\s*:", re.I), True),
    ),
    legend_continuations=(_PHY_CONT, _FLAG_COLON_CONT),
    post_footer_legend_starts=_COLON_FLAGS_LEGEND,
    post_footer_legend_continuations=(_FLAG_COLON_CONT,),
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
    secondary_totals=(
        ("num_associations", re.compile(r"^Num Associations:\s*(.+)$", re.I)),
    ),
    post_footer_legend_starts=_EQ_FLAGS_LEGEND,
    post_footer_legend_continuations=(_FLAG_EQ_CONT,),
)


def _match_legend_start(entries, idx, patterns):
    line = entries[idx][3]
    if line.strip().lower() == "flags:":
        # A wrapped label needs the same flag-list grammar as a single line.
        following = idx + 1
        while following < len(entries) and not entries[following][3].strip():
            following += 1
        if following < len(entries):
            line += " " + entries[following][3].strip()
    for pattern, allows_cont in patterns:
        if pattern.match(line):
            return True, allows_cont
    return False, False


def _match_any(line, patterns):
    return any(pattern.match(line) for pattern in patterns)


def _parse_header_pair(hdr_line, sep_line, alias_map):
    spans = tuple(m.start() for m in re.finditer(r"-+", sep_line))
    if hdr_line[:spans[0]].strip():
        return spans, ()
    raw_cols = tuple(_norm(hdr_line[a:b]) for a, b in zip(spans, list(spans[1:]) + [None]))
    cols = tuple(alias_map.get(c, c) for c in raw_cols)
    return spans, cols


def _valid_header(cols, required, one_of):
    if not cols or "" in cols or len(cols) != len(set(cols)):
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


def _following_header(entries, start_idx, alias_map):
    if start_idx + 1 < len(entries) and COLUMN_SEP.fullmatch(entries[start_idx + 1][3]):
        sep_idx = start_idx + 1
        spans, cols = _parse_header_pair(entries[start_idx][3], entries[sep_idx][3], alias_map)
        return sep_idx, spans, cols
    return _locate_header_after_title(entries, start_idx, alias_map)


def _looks_like_following_table_block(entries, start_idx, alias_map):
    """Require recognizable aligned column labels in addition to a dashed line."""
    sep_idx, spans, cols = _following_header(entries, start_idx, alias_map)
    if not cols:
        return False
    header = entries[sep_idx - 1][3]
    return (len(set(cols)) == len(cols) and
            all(_HEADER_LABEL.fullmatch(col) and start < len(header)
                and not header[start].isspace() and (start == 0 or header[start - 1].isspace())
                for col, start in zip(cols, spans)))


def _bss_legend_end(entries, start):
    """Consume soft or hard line breaks only when the full vendor sentence matches."""
    furthest = start
    for sentence in _CHANNEL_LEGENDS:
        end = start
        remaining = sentence
        while end < len(entries):
            part = _norm(entries[end][3])
            if not part or not remaining.startswith(part):
                break
            remaining = remaining[len(part):]
            end += 1
            if not remaining:
                return end, True
            remaining = remaining.lstrip(" ")
        furthest = max(furthest, end)
    return furthest, False


def _skip_legend_lines(entries, idx, starts, continuations, *, bss_sentences=False):
    """Find the next substantive record outside a command's allowed legend."""
    allows_cont = False
    while idx < len(entries):
        raw = entries[idx][3]
        if raw.strip():
            if bss_sentences:
                end, complete = _bss_legend_end(entries, idx)
                if complete:
                    idx = end
                    allows_cont = False
                    continue
            matched, next_cont = _match_legend_start(entries, idx, starts)
            if matched:
                allows_cont = next_cont
            elif not (allows_cont and _match_any(raw, continuations)):
                break
        idx += 1
    return idx


def _trailer_continues(entries, idx, stage, policy, primary_re, allows_cont):
    """A page header in a trailer must lead to an actual record for that same stage."""
    while idx < len(entries) and not entries[idx][3].strip():
        idx += 1
    if idx == len(entries):
        return False
    if stage == "after_footer":
        # A fresh, empty main table can start with the same legends as a
        # legitimate trailer page. Its own primary footer disambiguates it.
        next_record = _skip_legend_lines(entries, idx, policy.legend_starts,
                                         policy.legend_continuations, bss_sentences=policy is BSS_TABLE_POLICY)
        if next_record < len(entries) and _match_primary_footer(
                entries[next_record][3].strip(), primary_re, policy.primary_footer_aliases)[0] is not None:
            return False
    raw = entries[idx][3]
    if policy is BSS_TABLE_POLICY and raw.lstrip().lower().startswith(("channel", '"spectrum"')):
        return _bss_legend_end(entries, idx)[1]
    if stage == "legend":
        if _match_primary_footer(raw.strip(), primary_re, policy.primary_footer_aliases)[0] is not None:
            return True
        starts, continuations = policy.legend_starts, policy.legend_continuations
    else:
        key, value = _match_secondary_total(raw.strip(), policy.secondary_totals)
        if key is not None:
            return re.fullmatch(r"\d+", value) is not None
        starts, continuations = policy.post_footer_legend_starts, policy.post_footer_legend_continuations
    return _match_legend_start(entries, idx, starts)[0] or (allows_cont and _match_any(raw, continuations))


def _aligned_bss_tail(entries, idx, raw, row, columns, spans, required, one_of, page_offsets):
    """Recover a single indented forwarding-mode tail with no missing or overlapping identity."""
    if row.get("fm") != "" or not MAC.fullmatch(row.get("bss", "")) or idx + 1 >= len(entries):
        return None
    forward_index = columns.index("fm")
    forward_start = spans[forward_index]
    identity = set(required).difference({"fm"}) | set(one_of).intersection(columns)
    if len(raw.rstrip()) > forward_start or not identity.issubset(columns[:forward_index]):
        return None
    if not all(row[col] for col in identity):
        return None
    _, _, tail_end, tail = entries[idx + 1]
    if not tail.startswith(" " * forward_start) or len(tail) <= forward_start:
        return None
    end = spans[forward_index + 1] if forward_index + 1 < len(spans) else None
    if not re.fullmatch(r"[TSDB][spban]*", tail[forward_start:end].rstrip()):
        return None
    if any(entries[idx][1] < position <= tail_end for position in page_offsets):
        return None
    return raw.rstrip().ljust(forward_start) + tail[forward_start:]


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
    diag.failure_stage = diag.failure_line = diag.failure_shape = None
    diag.table_block_evidence = None

    stage = None
    line_no = None

    def fail(message, code, shape="other", *, at_stage=None):
        diag.reason_code = code
        if stage:
            diag.failure_stage = at_stage or stage
            diag.failure_line = line_no
            diag.failure_shape = shape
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
    can_align_bss_tail = policy is BSS_TABLE_POLICY and not (
        context and context.evidence.pager_break_offsets and not pager_offsets
    )
    consumed_breaks = set()

    def available_pager_break(line_start):
        for break_idx, pos in enumerate(pager_offsets):
            if break_idx in consumed_breaks:
                continue
            if pos <= line_start and clean[pos:line_start].strip(" \t\n") == "":
                return break_idx
        return None

    def accept_header(break_idx):
        consumed_breaks.add(break_idx)
        diag.header_count += 1
        diag.repeated_headers_accepted += 1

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

    stage = "preamble"
    if diag.title_count == 0:
        line_no = None
        fail("table missing", "TABLE_TITLE_MISSING", "title")

    alias_map = dict(policy.column_aliases)
    primary_re = re.compile(footer, re.I)

    # State 0: WAIT_TITLE
    idx = _skip_legend_lines(entries, 0, policy.pre_title_legends, policy.pre_title_continuations)
    first_spans = None
    first_cols = None

    def fail_block(message, *, header_idx=None):
        if first_cols is None:
            diag.table_block_evidence = "before_target"
        else:
            _, spans, cols = _following_header(entries, idx if header_idx is None else header_idx, alias_map)
            same_header = cols == first_cols and spans == first_spans
            page = available_pager_break(entries[idx][1]) is not None
            if same_header:
                diag.table_block_evidence = "same_header_at_page" if page else "same_header_without_page"
            else:
                diag.table_block_evidence = "different_header_at_page" if page else "different_header_without_page"
        fail(message, "MULTIPLE_TABLE_BLOCKS", "table_block")

    if idx == len(entries):
        fail("table missing", "TABLE_TITLE_MISSING")
    line_no, _, _, raw = entries[idx]
    if _norm(raw) != title_norm:
        if _looks_like_following_table_block(entries, idx, alias_map):
            fail_block("multiple table blocks detected before target table")
        fail("unexpected preamble before table title", "UNEXPECTED_TRAILING_DATA")
    sep_idx, first_spans, first_cols = _locate_header_after_title(entries, idx, alias_map)
    if first_spans is not None:
        diag.header_column_count = len(first_spans)
    if sep_idx is None or not _valid_header(first_cols, required, one_of):
        if sep_idx is not None:
            line_no = entries[sep_idx - 1][0]
        fail("required columns missing or wrapped header", "TABLE_HEADER_UNRECOGNIZED", "header", at_stage="header")
    diag.header_count = 1
    idx = sep_idx + 1

    # State 1: IN_DATA -> State 2: IN_PRE_FOOTER_LEGEND -> State 3: AFTER_PRIMARY_FOOTER
    stage = "data"
    header_separator = entries[idx - 1][3].strip()
    while idx < len(entries) and not entries[idx][3].strip():
        idx += 1
    body_start = idx
    footer_line = None
    rows = []
    declared_total = None
    footer_alias_used = False
    secondary_totals = {}
    legend_allows_cont = False
    post_legend_allows_cont = False

    while idx < len(entries):
        line_no, start_char, _, raw = entries[idx]
        stripped = raw.strip()
        if not stripped:
            idx += 1
            continue

        # Keep the current trailer state when a verified page repeats its header.
        in_trailer = stage == "legend" or (stage == "after_footer" and declared_total == len(rows))
        if in_trailer and policy.allow_paged_headers and pager_offsets:
            is_header_pair = idx + 1 < len(entries) and COLUMN_SEP.fullmatch(entries[idx + 1][3])
            if _norm(raw) == title_norm or is_header_pair:
                break_idx = available_pager_break(start_char)
                if break_idx is not None:
                    sep_idx, spans, cols = _following_header(entries, idx, alias_map)
                    allows_cont = legend_allows_cont if stage == "legend" else post_legend_allows_cont
                    if (cols == first_cols and spans == first_spans and
                            _trailer_continues(entries, sep_idx + 1, stage, policy, primary_re, allows_cont)):
                        accept_header(break_idx)
                        idx = sep_idx + 1
                        continue

        if policy is BSS_TABLE_POLICY and stripped.lower().startswith(("channel", '"spectrum"')):
            end, complete = _bss_legend_end(entries, idx)
            if not complete:
                line_no = entries[min(end, len(entries) - 1)][0]
                if stage == "after_footer":
                    fail("unexpected trailing data after footer", "UNEXPECTED_TRAILING_DATA", "legend_continuation")
                fail("unrecognized BSS legend", "TABLE_LEGEND_UNSUPPORTED", "legend_continuation", at_stage="legend")
            if stage == "data":
                stage = "legend"
            legend_allows_cont = post_legend_allows_cont = False
            idx = end
            continue

        if stage == "data":
            total_val, alias_hit = _match_primary_footer(stripped, primary_re, policy.primary_footer_aliases)
            if total_val is not None:
                declared_total = total_val
                footer_alias_used = alias_hit
                diag.primary_footer_count += 1
                diag.declared_row_count = declared_total
                stage = "after_footer"
                footer_line = line_no
                idx += 1
                continue

            matched_legend, allows_cont = _match_legend_start(entries, idx, policy.legend_starts)
            if matched_legend:
                legend_allows_cont = allows_cont
                stage = "legend"
                idx += 1
                continue

            if _norm(raw) == title_norm:
                break_idx = available_pager_break(start_char) if policy.allow_paged_headers else None
                if break_idx is None:
                    fail("repeated table title without confirmed pager boundary", "TABLE_TITLE_AMBIGUOUS", "title")
                sep_idx, rep_spans, rep_cols = _locate_header_after_title(entries, idx, alias_map)
                if sep_idx is None or not _valid_header(rep_cols, required, one_of):
                    fail("repeated header unrecognized", "TABLE_HEADER_UNRECOGNIZED", "header")
                if rep_cols != first_cols or rep_spans != first_spans:
                    fail("repeated header column layout mismatch", "TABLE_HEADER_MISMATCH", "header")
                accept_header(break_idx)
                idx = sep_idx + 1
                continue

            if policy is BSS_TABLE_POLICY and idx == body_start and (
                TITLE_UNDERLINE.fullmatch(raw) or stripped == header_separator
            ):
                # Some layouts add one rule immediately below the verified header.
                # A rule in the data region is still ambiguous.
                idx += 1
                continue

            if idx + 1 < len(entries) and COLUMN_SEP.fullmatch(entries[idx + 1][3]):
                rep_spans, rep_cols = _parse_header_pair(raw, entries[idx + 1][3], alias_map)
                break_idx = available_pager_break(start_char) if policy.allow_paged_headers else None
                if break_idx is not None:
                    if not _valid_header(rep_cols, required, one_of):
                        fail("repeated header unrecognized", "TABLE_HEADER_UNRECOGNIZED", "header")
                    if rep_cols != first_cols or rep_spans != first_spans:
                        fail("repeated header column layout mismatch", "TABLE_HEADER_MISMATCH", "header")
                    accept_header(break_idx)
                    idx += 2
                    continue
                if rep_cols == first_cols:
                    fail("repeated header without confirmed pager boundary", "TABLE_TITLE_AMBIGUOUS", "header")
                line_no = entries[idx + 1][0]
                fail("unexpected separator", "TABLE_ROW_LAYOUT", "separator")

            if ANY_SEP.fullmatch(raw):
                fail("unexpected separator", "TABLE_ROW_LAYOUT", "separator")

            if raw[:first_spans[0]].strip():
                fail("data before first column", "TABLE_ROW_LAYOUT", "data_row")
            vals = [raw[a:b].strip() for a, b in zip(first_spans, list(first_spans[1:]) + [None])]
            row = dict(zip(first_cols, vals))
            if not row[first_cols[0]]:
                fail("invalid or wrapped data row", "TABLE_ROW_LAYOUT", "empty_first_column")
            if can_align_bss_tail and row.get("fm") == "":
                joined = _aligned_bss_tail(entries, idx, raw, row, first_cols, first_spans, required, one_of, pager_offsets)
                if joined is not None:
                    row = {col: joined[a:b].strip() for col, a, b in
                           zip(first_cols, first_spans, (*first_spans[1:], None))}
                    idx += 1
            if policy is BSS_TABLE_POLICY and row.get("fm") == "":
                fail("missing forwarding mode in data row", "TABLE_ROW_LAYOUT", "data_row")
            rows.append(row)
            diag.received_row_count = len(rows)
            idx += 1
            continue

        if stage == "legend":
            total_val, alias_hit = _match_primary_footer(stripped, primary_re, policy.primary_footer_aliases)
            if total_val is not None:
                declared_total = total_val
                footer_alias_used = alias_hit
                diag.primary_footer_count += 1
                diag.declared_row_count = declared_total
                stage = "after_footer"
                footer_line = line_no
                idx += 1
                continue

            matched_legend, allows_cont = _match_legend_start(entries, idx, policy.legend_starts)
            if matched_legend:
                legend_allows_cont = allows_cont
                idx += 1
                continue

            if legend_allows_cont and _match_any(raw, policy.legend_continuations):
                idx += 1
                continue

            if _norm(raw) == title_norm:
                if _looks_like_following_table_block(entries, idx, alias_map):
                    fail_block("table block restarted after legend")
                fail("repeated table title after legend", "TABLE_TITLE_AMBIGUOUS", "title")

            if UNKNOWN_LEGEND_SHAPE.match(raw):
                fail("unsupported legend line before footer", "TABLE_LEGEND_UNSUPPORTED", "legend_continuation")

            fail("unexpected data row after legend", "TABLE_ROW_LAYOUT", "legend_continuation")

        # State 3: AFTER_PRIMARY_FOOTER
        total_val, _ = _match_primary_footer(stripped, primary_re, policy.primary_footer_aliases)
        if total_val is not None:
            diag.primary_footer_count += 1
            fail("ambiguous footer", "TABLE_FOOTER_AMBIGUOUS", "footer")

        if _norm(raw) == title_norm:
            if _looks_like_following_table_block(entries, idx, alias_map):
                fail_block("multiple table blocks detected")
            fail("table ambiguous", "TABLE_TITLE_AMBIGUOUS", "title")

        sec_key, sec_raw = _match_secondary_total(stripped, policy.secondary_totals)
        if sec_key is not None:
            if sec_key in secondary_totals:
                fail("duplicate secondary total", "TABLE_FOOTER_AMBIGUOUS", "footer")
            if not re.fullmatch(r"\d+", sec_raw):
                fail("malformed secondary total", "UNEXPECTED_TRAILING_DATA", "footer")
            secondary_totals[sec_key] = int(sec_raw)
            diag.secondary_totals_present = True
            diag.secondary_consistency = "not_comparable"
            post_legend_allows_cont = False
            idx += 1
            continue

        matched_post, allows_cont = _match_legend_start(entries, idx, policy.post_footer_legend_starts)
        if matched_post:
            post_legend_allows_cont = allows_cont
            idx += 1
            continue

        if post_legend_allows_cont and _match_any(raw, policy.post_footer_legend_continuations):
            idx += 1
            continue

        # A known legend above a page boundary is not a title for the next page's header.
        if _looks_like_following_table_block(entries, idx, alias_map):
            fail_block("multiple table blocks detected")

        if policy.pre_title_legends:
            # Association and BSS print a legend before the title of a new response.
            next_record = _skip_legend_lines(entries, idx, policy.pre_title_legends, policy.pre_title_continuations)
            if (idx < next_record < len(entries) and _norm(entries[next_record][3]) == title_norm
                    and _looks_like_following_table_block(entries, next_record, alias_map)):
                fail_block("multiple table blocks detected", header_idx=next_record)

        if (TITLE_UNDERLINE.fullmatch(raw) or COLUMN_SEP.fullmatch(raw)) and not clean[entries[idx][2]:].strip():
            break

        fail("unexpected trailing data after footer", "UNEXPECTED_TRAILING_DATA")

    if declared_total is None:
        line_no = None
        fail("missing footer", "TABLE_FOOTER_MISSING", "footer")

    if declared_total != len(rows):
        line_no = footer_line
        fail("row-count mismatch", "TABLE_ROW_COUNT_MISMATCH", "footer")

    diag.reason_code = None
    return TableParseResult(
        rows=rows,
        columns=first_cols,
        spans=first_spans,
        secondary_totals=secondary_totals,
        diagnostics=diag,
        footer_alias_used=footer_alias_used,
    )
