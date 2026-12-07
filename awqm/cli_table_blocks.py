"""Stages 1 & 2: line normalization, pager-offset mapping, and block/header discovery."""
import re

from .cli_display import TerminalOutputLimit, TerminalStructureUncertain
from .cli_sanitize import PROMPT, parse_echo_line, sanitize_cli_output
from .cli_table_columns import AmbiguousColumnBoundary, ArubaTableParser, _norm
from .cli_table_policies import (
    FAIL,
    PAGER_LEFTOVER,
    TableParseResult,
    _AUX_TOTAL,
    _CONTINUATIONS,
    _SECTION_LEGENDS,
    _match_any,
    _valid_header,
    command_boundary_reason,
)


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


def normalize_table_lines(text, *, policy, context, diag, fail):
    """Stage 1: validate envelope, sanitize terminal text, and map pager boundaries."""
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
    return lines, counted_reply, page_starts


def discover_titled_blocks(lines, title_lines, aliases, header_note_end):
    """Stage 2 helper: map each title line to its parsed column layout if present."""
    titled = {}
    for number in title_lines:
        try:
            titled[number - 1] = ArubaTableParser.after_title(
                lines, number - 1, aliases, header_note_end=header_note_end)
        except ValueError:
            pass
    return titled


def resolve_header_at(lines, index, *, title_key, titled, layouts, aliases, required, one_of, fail):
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


def finalize_table_result(
    *,
    rows,
    columns,
    layouts,
    secondary_totals,
    secondary_groups,
    diag,
    footer_alias_used,
    skipped,
    repeats_awaiting_total,
    footer_seen,
    block_row_start,
    layout,
    policy,
    client_complete,
    fail,
):
    """Stage 4: verify closing totals, completion legends, and dropped-row accounting."""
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
    filtered_secondary = {
        key: value for key, value in secondary_totals.items()
        if secondary_groups[key] == diag.primary_footer_count
    }
    return TableParseResult(rows, tuple(columns), layouts[0].starts, filtered_secondary, diag, footer_alias_used)
