"""Identify, split and count fixed-width blocks within an ArubaOS command reply.

Orchestrates four modular stages while preserving all public symbols and schemas:
1. Line normalization & pager boundary mapping (``cli_table_blocks``)
2. Block splitting & repeated-header validation (``cli_table_blocks``)
3. Fixed-width column offset calculation (``cli_table_columns``)
4. Primary/secondary total & legend validation (``cli_table_policies`` + ``cli_table_blocks``)
"""
from functools import partial
import re

from .cli_response import ParseContext, ParseDiagnostics
from .cli_table_engines import LegacyDashEngine, TableShadow, count_matches
from .cli_structure import COUNTED_TABLE_COMMANDS, record_layout
from .cli_table_blocks import (
    _SeparateBlock,
    _inspect_table_lines,
    _interior_command,
    discover_titled_blocks,
    finalize_table_result,
    normalize_table_lines,
    resolve_header_at,
)
from .cli_table_columns import (
    ANY_SEP,
    COLUMN_SEP,
    TITLE_UNDERLINE,
    AmbiguousColumnBoundary,
    ArubaTableParser,
    _COUNTER_FIELDS,
    _FIELD_SHAPES,
    _cell_positions,
    _char_starts,
    _norm,
    _plausible,
)
from .cli_table_policies import (
    ACTIVE_DETAILS_POLICY,
    ASSOCIATION_POLICY,
    BSS_TABLE_POLICY,
    DATABASE_LONG_POLICY,
    FAIL,
    PAGER_LEFTOVER,
    RADIO_SUMMARY_POLICY,
    UNKNOWN_LEGEND_SHAPE,
    TableParseResult,
    TablePolicy,
    TableScanError,
    _AUX_SECTION,
    _AUX_TOTAL,
    _CONTINUATIONS,
    _DATA_TITLES,
    _FLAG_COLON_CONT,
    _FLAG_EQ_CONT,
    _PHY_CONT,
    _PLAIN_TITLE,
    _POLICIES,
    _RADIO_MODE_NOTES,
    _SECTION,
    _SECTION_LEGENDS,
    _match_any,
    _match_legend_start,
    _match_primary_footer,
    _match_secondary_total,
    _radio_mode_note_end,
    _valid_header,
    command_boundary_reason,
)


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
    engine = LegacyDashEngine()
    shadow = TableShadow.for_command(policy.command_key)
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

    # Stage 1: Line normalization & transport boundary mapping.
    lines, counted_reply, page_starts = normalize_table_lines(
        text, policy=policy, context=context, diag=diag, fail=fail,
    )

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
        labels = candidate.columns
        if not _valid_header(labels, (), ()):
            return False
        fields = frozenset(labels)
        return fields in policy.auxiliary_schemas or fields.isdisjoint(target_fields)

    # Stage 2: Discover titled blocks and scan sections/headers sequentially.
    titled = discover_titled_blocks(lines, title_lines, aliases, policy.header_note_end)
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

    def header_at(pos):
        return resolve_header_at(
            lines, pos, title_key=title_key, titled=titled, layouts=layouts,
            aliases=aliases, required=required, one_of=one_of, fail=fail,
        )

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

        if (policy.header_note_end is not None and location >= scanned_note_end
                and not (footer_seen or legend or left_section)):
            following = policy.header_note_end(lines, location)
            scanned_note_end = following
            if location < following < len(lines):
                candidate = header_at(following)
                if candidate is not None and matches(candidate[1]):
                    if page_starts and any(pos in page_starts for pos in range(location, following)):
                        page_starts.add(following)
                    index = following
                    continue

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
                if not count_matches(diag.raw_row_count, count):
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
                counted = (counted_reply and new_layout.columns == layout.columns
                           and (paged or not context.evidence.pager_break_offsets))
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
                    repeats_awaiting_total += 1
            block_row_start = len(rows)
            if local is not None:
                local.start_block(new_layout.columns, kind="repeated" if layouts else "selected")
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
        if policy.optional_footer and _AUX_TOTAL.fullmatch(stripped):
            ended = True
            continue
        if footer_seen:
            fail("unexpected trailing data after footer", "UNEXPECTED_TRAILING_DATA")
        if legend and UNKNOWN_LEGEND_SHAPE.match(raw):
            fail("unsupported legend before footer", "TABLE_LEGEND_UNSUPPORTED")
        if legend or ANY_SEP.fullmatch(raw) or (ended and location not in page_starts):
            fail("data outside the table body", "TABLE_ROW_LAYOUT")

        # Stage 3: Fixed-width column offset slicing.
        try:
            cells, collisions = engine.read(layout, raw)
        except AmbiguousColumnBoundary:
            diag.raw_row_count += 1
            diag.received_row_count = diag.raw_row_count
            diag.boundary_collision_count += 1
            diag.drop_reasons["AMBIGUOUS_COLUMN_BOUNDARY"] = diag.drop_reasons.get("AMBIGUOUS_COLUMN_BOUNDARY", 0) + 1
            continue
        if any(cells):
            if shadow is not None:
                shadow.compare(layout, raw, cells, uncertain=bool(collisions))
            if name_row_observer is not None and layout.columns[0] in ("name", "ap name"):
                name_row_observer(location, cells[0])
            if local is not None:
                local.row(cells)
            rows.append(dict(zip(layout.columns, cells)))
            diag.raw_row_count += 1
            diag.received_row_count = diag.raw_row_count
            diag.boundary_collision_count += collisions
        ended = False

    # Stage 4: Final total, completion legend, and dropped-row validation.
    result = finalize_table_result(
        rows=rows,
        columns=columns,
        layouts=layouts,
        secondary_totals=secondary_totals,
        secondary_groups=secondary_groups,
        diag=diag,
        footer_alias_used=footer_alias_used,
        skipped=skipped,
        repeats_awaiting_total=repeats_awaiting_total,
        footer_seen=footer_seen,
        block_row_start=block_row_start,
        layout=layout,
        policy=policy,
        client_complete=client_complete,
        fail=fail,
    )
    if shadow is not None and not shadow.finish():
        fail("CLI table engines disagree", "TABLE_SHADOW_MISMATCH")
    return result
