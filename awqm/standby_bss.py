"""V02 offline standby BSS table parser based on HPE ArubaOS 8 CLI reference.

Official reference:
https://arubanetworking.hpe.com/techdocs/CLI-Bank/Content/aos8/sh-ap-bss-table.htm
The `standby` option displays the BSS table for APs in standby mode using the
documented Aruba AP BSS Table layout. Actual AOS 8.10.0.24 standby layout
support remains unverified until field attestation.
"""
import re
from .aos8 import cleaned, ParseError
from .client import bss_table

COMMAND = "show ap bss-table standby"
MAX_TEXT = 2_000_000
ECHO = re.compile(
    r"(?:\([^()\r\n]{1,128}\)(?:\s*\[[^\[\]\r\n]{1,128}\])?(?:\s*\(config\))?\s*#\s*)?"
    r"show ap bss-table standby(?:\s+ap-name\s+[A-Za-z0-9_.-]{1,128})?",
    re.ASCII,
)


def standby_bss_table(text):
    if not isinstance(text, str) or len(text) > MAX_TEXT:
        raise ParseError("invalid standby BSS table size")
    raw = cleaned(text)
    if re.search(r"[^\x20-\x7e\t\n]", raw):
        raise ParseError("unsupported standby BSS table characters")
    lines = [line for line in raw.splitlines() if line.strip()]
    echo_matched = False
    if lines and ECHO.fullmatch(lines[0].strip()):
        echo_matched = True
        lines = lines[1:]
    rows = bss_table("\n".join(lines))
    return dict(
        command_id="V02",
        parser_contract="aos8-bss-table-standby-v1",
        row_count=len(rows),
        rows=rows,
        echo_matched=echo_matched,
        field_validated=False,
        standby_layout_verified=False,
        source_wlc_verified=False,
        sample_time_verified=False,
        service_impact_verified=False,
    )
