"""Stage-one layouts for ARM neighbors and AP client detail tables."""
from contextlib import contextmanager
from dataclasses import replace
import re

from .aos8 import ParseError, _attach_field_diagnostics
from .cli_tables import TablePolicy, TableScanError, parse_cli_table


_CLIENT = TablePolicy(
    profile_id="aos8_debug_client_table_v2", command_key="show ap debug client-table",
    optional_footer=True, client_legend=True,
)
_NEIGHBORS = TablePolicy(
    profile_id="aos8_arm_neighbors_v2", command_key="show ap arm neighbors", optional_footer=True,
    pre_title_legends=((re.compile(r"^\s*(?:BSSID|ESSID|Channel|phy-type|SNR|Tx-Power|PL(?: \(dB\))?"
                                   r"|AP Flags|Last Update(?: \(Total updates\))?)\s*:", re.I), False),),
)


@contextmanager
def detail_table(text, title, required, *, command, contract, context, aliases=None, validate_layout=None):
    if title == "Client Table":
        policy, footer = _CLIENT, r"Total\s+clients\s*:\s*([0-9]+)"
    else:
        policy, footer = _NEIGHBORS, r"Total\s+neighbors\s*:\s*([0-9]+)"
    policy = replace(policy, command_key=command, profile_id=contract, column_aliases=tuple((aliases or {}).items()))
    try:
        parsed = parse_cli_table(text, title=title, required=tuple(sorted(required)), footer=footer,
                                 policy=policy, context=context, validate_layout=validate_layout)
    except TableScanError as exc:
        raise ParseError(str(exc), code=exc.code, rows=exc.diagnostics.received_row_count,
                         columns=exc.diagnostics.header_column_count, diagnostics=exc.diagnostics) from None
    try:
        yield parsed.rows, parsed.diagnostics
    except ParseError as exc:
        _attach_field_diagnostics(exc, parsed.diagnostics)
