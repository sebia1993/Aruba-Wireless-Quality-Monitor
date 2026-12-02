"""Row-positive previews of a single bounded, attributable local reply.

These rows are for the private diagnostic view. They never enter the observation
pipeline or establish the completeness or identity of an observation.
"""
import re

from .aos8 import _active_record, _association_record, _inventory_record, _radio_record
from .cli_sanitize import PROMPT, parse_echo_line
from .cli_schema import OptionalFields
from .cli_tables import (ArubaTableParser, TITLE_UNDERLINE, _AUX_SECTION,
                         _DATA_TITLES, _FIELD_SHAPES, _SECTION, _norm)
from .client import _bss_record, _client_record
from .rf_neighbors import _neighbor_record


_CONVERTERS = {
    "show ap radio-summary": _radio_record,
    "show ap active details": _active_record,
    "show ap database long": _inventory_record,
    "show ap association": _association_record,
    "show ap bss-table": _bss_record,
    "show ap debug client-table": _client_record,
    "show ap arm neighbors": _neighbor_record,
}


def _positive(command, cells, columns):
    """Use the same required-field and unit checks as the command's typed adapter."""
    source = dict(zip(columns, cells))
    try:
        record = _CONVERTERS[command](source, OptionalFields())
    except ValueError:
        return False
    if command == "show ap database long":
        return bool((record["mac"] or record["ip"])
                    and re.fullmatch(_FIELD_SHAPES["status"], record["status"], re.I))
    if command == "show ap active details":
        nonserving = any(key.startswith("radio ") and value.partition(":")[0].casefold() in
                         {"am", "spectrum", "disabled", "down", "off", "monitor"}
                         for key, value in source.items())
        model_and_uptime = (re.fullmatch(r"(?:AP-)?[0-9]{2,4}[A-Z]?", source.get("ap type", ""), re.I)
                            and re.fullmatch(r"(?:[0-9]+[wdhms]:)*[0-9]+[wdhms]", source.get("uptime", ""), re.I))
        return bool(record["roles"] or record["radios"] or record["band_radios"] or nonserving or model_and_uptime)
    return True


def preview_rows(text, *, title, policy, matches):
    """Recover independent rows with the same ordered columns as the first target header."""
    if policy.command_key not in _CONVERTERS:
        return None
    lines = text.split("\n")
    # Check all lines, including anything after the footer. The main transport
    # has already independently checked the physical input and stripped framing.
    for line in lines:
        prompt = PROMPT.match(line)
        command_line = line[prompt.end():] if prompt else line
        if parse_echo_line(line) != (None, None) or command_line.lstrip().lower().startswith("show "):
            return None
    title = _norm(title)
    aliases = dict(policy.column_aliases)
    titled = False
    layout = None
    block = None
    blocks = []
    for index, line in enumerate(lines):
        label = _norm(line)
        if not label:
            continue
        if label == title:
            titled = True
            block = None
            continue
        if not titled:
            continue
        if (label in _DATA_TITLES or re.match(r"(?:num|total)\b[\w ()/-]*:", label)
                or _SECTION.fullmatch(label) or _AUX_SECTION.fullmatch(label)):
            break
        if index + 1 < len(lines) and TITLE_UNDERLINE.fullmatch(lines[index + 1]):
            break  # A differently titled section starts here.
        if TITLE_UNDERLINE.fullmatch(line):
            continue
        if ArubaTableParser.is_separator(line):
            candidate = None
            for height in (1, 2):
                if index >= height and all(part.strip() for part in lines[index-height:index]):
                    try:
                        heading = ArubaTableParser.from_header(lines[index-height:index], line, aliases)
                    except ValueError:
                        continue
                    if matches(heading):
                        candidate = heading
                        break
            if candidate is None or (layout is not None and candidate.columns != layout.columns):
                break
            # Each printed ruler gives the offsets for the rows below it.
            layout = candidate
            block = {"kind": "preview", "columns": layout.columns, "rows": []}
            continue
        if block is None:
            continue
        try:
            cells = layout.cells(line)
        except ValueError:
            continue
        if _positive(policy.command_key, cells, layout.columns):
            if not block["rows"]:
                blocks.append(block)
            block["rows"].append(cells)
    return {"blocks": blocks}
