"""Stage 4: ArubaOS CLI table policies, footer/legend contracts, and validation helpers."""
from collections.abc import Callable
from dataclasses import dataclass
import re

from .cli_legend_notes import active_note_end, association_note_end, bss_note_end, inventory_note_end
from .cli_response import ParseDiagnostics
from .cli_table_columns import _norm

FAIL = re.compile(
    r"(?im)^\s*(?:%\s*(?:invalid|incomplete|ambiguous|error|permission)|"
    r"(?:%\s*)?(?:not authorized|authorization failed|unrecognized command|"
    r"permission denied|access denied|unknown command|command not found|"
    r"invalid command|error:))"
)
PAGER_LEFTOVER = re.compile(r"(?im)^[ \t]*--[ \t]*more[ \t]*--[ \t]*$")
UNKNOWN_LEGEND_SHAPE = re.compile(r"^\s*[A-Za-z][A-Za-z0-9 /_-]{0,30}:\s*\S")

_FLAG_EQ_CONT = re.compile(
    r"^\s*[A-Za-z0-9][+-]?\s*=\s*[^;=]+(?:;\s*[A-Za-z0-9][+-]?\s*=\s*[^;=]+)*;?\s*$"
)
_FLAG_COLON_CONT = re.compile(
    r"^\s*[A-Za-z0-9]\s*:\s*[^:,]+(?:,\s*[A-Za-z0-9]\s*:\s*[^:,]+)*,?\s*$"
)
_PHY_CONT = re.compile(r"^\s*(?:(?:HT|VHT|HE|EHT)\s*:|<n>ss\s*:)", re.I)

_RADIO_MODE_NOTES = (
    re.compile(r'ap followed by "\^" indicates that spe?ctrum monitoring is enabled? on the radio in ap mode'),
    re.compile(r'ap followed by "\?" indicates that spe?ctrum monitoring is enabled? on a radio that does not support it'),
)


def _radio_mode_note_end(lines, index):
    """Recognize the full ordered pair, allowing the spelling printed by older WLCs."""
    if index >= len(lines) or lines[index].lstrip()[:2].casefold() != "ap":
        return index
    pos = index
    for pattern in _RADIO_MODE_NOTES:
        if pos >= len(lines) or not pattern.fullmatch(_norm(lines[pos].rstrip().removesuffix(r"\r"))):
            return index
        pos += 1
        while pos < len(lines) and not lines[pos].strip():
            pos += 1
    return pos


class TableScanError(ValueError):
    """Structural table scan failure carrying only allowlisted code and diagnostics."""

    def __init__(self, message, *, code, diagnostics: ParseDiagnostics):
        super().__init__(message)
        self.code = code
        self.diagnostics = diagnostics


def command_boundary_reason(context, command_keys):
    if context is None:
        return None
    evidence = context.evidence
    if evidence.source in ("ssh", "synthetic") and evidence.prompt_status != "matched":
        return "CLI_BOUNDARY_UNCONFIRMED"
    if evidence.echo_status == "mismatch" or (evidence.command_key and evidence.command_key not in command_keys):
        return "CLI_RESPONSE_MIXED"
    return None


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
    auxiliary_schemas: tuple[frozenset[str], ...] = ()
    allow_unpaged_counted_headers: bool = False
    header_note_end: Callable[[list[str], int], int] | None = None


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
    auxiliary_schemas=(frozenset(("band", "count")),),
    allow_unpaged_counted_headers=True,
    header_note_end=_radio_mode_note_end,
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
    allow_unpaged_counted_headers=True,
    header_note_end=active_note_end,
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
    allow_unpaged_counted_headers=True,
    header_note_end=inventory_note_end,
    legend_starts=((re.compile(r"^\s*Flags\s*:", re.I), True),),
    legend_continuations=(_FLAG_EQ_CONT,),
)

ASSOCIATION_POLICY = TablePolicy(
    profile_id="aos8_association_v2",
    command_key="show ap association",
    column_aliases=(("ap name", "name"), ("phy cap", "phy_cap")),
    allow_paged_headers=True,
    allow_unpaged_counted_headers=True,
    header_note_end=association_note_end,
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
    allow_unpaged_counted_headers=True,
    header_note_end=bss_note_end,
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

_SECTION = re.compile(r"(?:AP Group|Group|Band|Radio|Controller|Section)(?::\s*[\w ./()-]+| +[\w.-]+)", re.I)
_AUX_TOTAL = re.compile(r"(?:Total|Num)\b[\w ()/-]*:\s*[0-9]+", re.I)
_AUX_SECTION = re.compile(r"(?:Summary|Totals|Statistics)(?: by (?:band|group|radio|AP type))?:?", re.I)
_PLAIN_TITLE = re.compile(r"[A-Za-z][\w/-]*(?: [\w/-]+){0,10}")
_DATA_TITLES = frozenset(("aps radios information", "active ap table", "ap database", "aruba ap bss table",
                          "association table", "client table", "arm neighbors"))
_POLICIES = (RADIO_SUMMARY_POLICY, ACTIVE_DETAILS_POLICY, DATABASE_LONG_POLICY, ASSOCIATION_POLICY, BSS_TABLE_POLICY)
_SECTION_LEGENDS = tuple(pattern for policy in _POLICIES for pattern, _ in (
    *policy.pre_title_legends, *policy.legend_starts, *policy.post_footer_legend_starts))
_CONTINUATIONS = (_FLAG_EQ_CONT, _FLAG_COLON_CONT, _PHY_CONT)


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
