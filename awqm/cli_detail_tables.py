"""Common layout and diagnostics for AOS detail tables without a declared row total."""
from contextlib import contextmanager
import re

from .aos8 import ParseError, _attach_field_diagnostics, cleaned, norm
from .cli_response import ParseDiagnostics
from .cli_sanitize import sanitize_cli_output
from .cli_tables import ArubaTableParser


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
        yield layout, lines[index + 1:], diag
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
