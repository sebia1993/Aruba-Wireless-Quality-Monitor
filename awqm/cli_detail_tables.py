"""Common layout and diagnostics for AOS detail tables with optional row totals."""
from contextlib import contextmanager
import re

from .aos8 import ParseError, _attach_field_diagnostics, cleaned, norm
from .cli_response import ParseDiagnostics
from .cli_sanitize import sanitize_cli_output
from .cli_tables import ArubaTableParser


_PRIMARY_TOTAL = {
    "Client Table": re.compile(r"\s*Total\s+clients\s*:\s*([0-9]+)\s*", re.I),
    "ARM Neighbors": re.compile(r"\s*Total\s+neighbors\s*:\s*([0-9]+)\s*", re.I),
}


def _next_nonblank(lines, pos):
    while pos < len(lines) and not lines[pos].strip():
        pos += 1
    return pos


def _check_optional_total(lines, title, diag):
    # No documented primary footer is required. Accept an explicit count only
    # at the data boundary, before any legend or unrelated section.
    pos = _next_nonblank(lines, diag.received_row_count)
    if pos == len(lines):
        return
    pattern = _PRIMARY_TOTAL[title]
    match = pattern.fullmatch(lines[pos])
    if not match:
        return
    diag.primary_footer_count = 1
    digits = match[1].lstrip("0") or "0"
    if len(digits) > 9:
        raise ParseError("invalid declared row count", code="TABLE_ROW_COUNT_MISMATCH")
    diag.declared_row_count = int(digits)
    following = _next_nonblank(lines, pos + 1)
    if following < len(lines) and pattern.fullmatch(lines[following]):
        diag.primary_footer_count = 2
        raise ParseError("ambiguous detail total", code="TABLE_FOOTER_AMBIGUOUS")
    if diag.declared_row_count != diag.received_row_count:
        raise ParseError("detail row-count mismatch", code="TABLE_ROW_COUNT_MISMATCH")


@contextmanager
def detail_table(text, title, required, *, command, contract, context, aliases=None):
    diag = context.diagnostics if context is not None else ParseDiagnostics(command_key=command)
    diag.parser_contract = contract
    diag.received_row_count = 0
    try:
        if context is not None and context.evidence.source == "ssh" and context.evidence.prompt_status != "matched":
            raise ParseError("SSH prompt boundary unconfirmed", code="CLI_BOUNDARY_UNCONFIRMED")
        if not isinstance(text, str) or len(text) > 16_000_000:
            raise ParseError("invalid output size", code="RESPONSE_INVALID")
        lines = cleaned(sanitize_cli_output(text)).splitlines()
        starts = [i for i, line in enumerate(lines) if norm(line) == norm(title)]
        diag.title_count = len(starts)
        diag.title_line_numbers = tuple(i + 1 for i in starts)
        if not starts:
            raise ParseError("table missing", code="TABLE_TITLE_MISSING")
        if len(starts) != 1:
            raise ParseError("table ambiguous", code="TABLE_TITLE_AMBIGUOUS")
        try:
            index, layout = ArubaTableParser.after_title(lines, starts[0], aliases)
        except ValueError:
            raise ParseError("missing or wrapped detail header", code="TABLE_HEADER_UNRECOGNIZED") from None
        diag.header_count = 1
        diag.header_column_count = len(layout.columns)
        if "" in layout.columns or len(set(layout.columns)) != len(layout.columns) or not required.issubset(layout.columns):
            raise ParseError("detail header lacks required fields", code="TABLE_HEADER_UNRECOGNIZED")
        body = lines[_next_nonblank(lines, index + 1):]
        yield layout, body, diag
        _check_optional_total(body, title, diag)
    except ParseError as exc:
        _attach_field_diagnostics(exc, diag)


def detail_rows(layout, lines):
    for index, line in enumerate(lines):
        if not line.strip() or re.fullmatch(r"\s*(?:Total|Num)\b[\w ()/-]*:\s*\d+\s*", line, re.I):
            break
        if re.fullmatch(r"[\s-]+", line) or (
            index + 1 < len(lines) and ArubaTableParser.is_separator(lines[index + 1])
        ):
            break
        yield layout.row(line)
