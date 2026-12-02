"""Normalize Aruba terminal transcripts without changing fixed-width data cells."""
import re

from .cli_display import CURSOR_FORWARD, MAX_NORMALIZED_CHARS, expand_terminal_tabs
from .collector import AP, AP_COMMANDS, BASE_COMMANDS, MAC, PROTECTED_CLUSTER_COMMANDS

PROMPT = re.compile(
    r"\A(?P<label>\([^()#>\[\]\x00-\x1f\x7f]{1,64}\)|\w[\w.-]{0,63})"
    r"[ \t]*(?:\^\*?|\*\^?)?[ \t]*(?:\[[^#>\[\]\x00-\x1f\x7f]+\][ \t]*)?"
    r"(?:\(config(?:-[\w-]+)?\)[ \t]*)?(?P<mode>[#>])[ \t]*"
)
_EXACT_COMMANDS = BASE_COMMANDS | PROTECTED_CLUSTER_COMMANDS | frozenset(("no paging",))
_AP_ECHO = re.compile(
    r"^(" + "|".join(re.escape(c) for c in sorted(AP_COMMANDS)) + r") ap-name " + AP.pattern + r"$",
    re.ASCII,
)
_MAC_ECHO = re.compile(
    r"^(?:show ap association client-mac|show ap arm neighbors bssid|show ap client trail-info) "
    + MAC.pattern
    + r"$",
    re.ASCII,
)
_RADIO_STATS_ECHO = re.compile(
    r"^show ap debug radio-stats ap-name " + AP.pattern + r" radio [012] advanced$",
    re.ASCII,
)
_CLIENT_STATS_ECHO = re.compile(
    r"^show ap debug client-stats client-mac " + MAC.pattern + r" advanced$",
    re.ASCII,
)


def _match_allowlisted_command(stripped):
    if stripped in _EXACT_COMMANDS:
        return stripped
    if (
        _AP_ECHO.fullmatch(stripped)
        or _MAC_ECHO.fullmatch(stripped)
        or _RADIO_STATS_ECHO.fullmatch(stripped)
        or _CLIENT_STATS_ECHO.fullmatch(stripped)
    ):
        return stripped
    return None


def parse_echo_line(line):
    """Classify a standalone line as bare command, standalone prompt, or prompt + command."""
    stripped = line.strip()
    if not stripped:
        return None, None
    bare = _match_allowlisted_command(stripped)
    if bare is not None:
        return None, bare
    prompt = PROMPT.match(line)
    if prompt is None:
        return None, None
    rest = line[prompt.end():].strip()
    if not rest:
        return prompt["label"], ""
    echoed = _match_allowlisted_command(rest)
    if echoed is not None:
        return prompt["label"], echoed
    return None, None


ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
_MARKER = r"--[ \t]*more[ \t]*--"
_PAGER_TOKEN = re.compile(_MARKER, re.I)
_REVERSE_VIDEO = r"\x1b\[(?:[0-9]+;)*7(?:;[0-9]+)*m"
_RESET_VIDEO = r"(?:\x1b\[(?:0|27)?m)?"
_HIGHLIGHTED = _REVERSE_VIDEO + _MARKER + _RESET_VIDEO
_PAUSED_INLINE = re.compile(_HIGHLIGHTED + r"[ \t]*\Z", re.I)
_PAUSED_LINE = re.compile(r"^[ \t]*" + _MARKER + r"[ \t\b\n]*\Z", re.M | re.I)

# A confirmed live pager may erase itself with BS/spaces/BS, CR + clear-line,
# or a newline. Stop at the last control byte to retain the resumed indentation.
PAGER_ERASE = re.compile(r"\A(?:[ \t\b\r]*[\b\r]\n?|\n)")
_ERASED_MARKER = re.compile(
    r"(?:^[ \t]*)?" + _MARKER + r"(?:[ \t\x08]*\x08|\r(?!\n))(?:[ \t]*\r?\n)?", re.I | re.M
)
_HIGHLIGHTED_INLINE = re.compile(
    _HIGHLIGHTED + r"(?=[^\r\n\x1b])(?!(?:[ \t]*[\b\r])|[ \t]*(?:\n|\Z))", re.I
)
_COMPLETE_PAGE_LINE = re.compile(
    r"^[ \t]*" + _MARKER + r"[ \t]*\n(?=[ \t\n]*\S)", re.I | re.M
)
_SPLIT_NUMERIC = re.compile(r"(?<=[0-9a-f:.])--[ \t]+more[ \t]+--(?=[0-9a-f:.])", re.I | re.ASCII)
_OCTET = r"(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)"
_NUMERIC_FIELD = re.compile(
    r"(?<!\S)(?:"
    + _OCTET + r"(?:\." + _OCTET + r"){3}"
    + r"|[0-9a-f]{2}(?::[0-9a-f]{2}){5}"
    + r"|-\d{1,3}[ \t]*/[ \t]*\d{1,3}[ \t]*/[ \t]*\d{1,3})(?!\S)",
    re.I | re.ASCII,
)
_LINE_BREAK = re.compile(r"\r\n?|\n")
# These documented short forms also appear in copied output from manual queries.
_CAPTURE_COMMANDS = frozenset(("show ap active", "show ap database", *AP_COMMANDS))


def pending_pager_prefix(raw_page, visible):
    """Return text preceding a recognized interactive pager, or None."""
    line_marker = _PAUSED_LINE.search(visible)
    if line_marker:
        return visible[:line_marker.start()]
    highlighted = _PAUSED_INLINE.search(raw_page)
    if highlighted:
        for marker in _PAGER_TOKEN.finditer(visible, max(0, len(visible) - len(highlighted[0]))):
            if not visible[marker.end():].strip():
                return visible[:marker.start()]
    return None


def _repair_numeric_marker(marker):
    # Unstyled pager text can also occur in a name. Only join a split IPv4,
    # MAC or NF/U/I value when the complete, whitespace-delimited field fits.
    raw = marker.string
    start = max(0, marker.start() - 64)
    stop = min(len(raw), marker.end() + 64)
    left = ("!" if start else "") + raw[start:marker.start()]
    right = raw[marker.end():stop] + ("!" if stop < len(raw) else "")
    for field in _NUMERIC_FIELD.finditer(left + right):
        if field.start() < len(left) < field.end():
            return ""
    return marker[0]


def normalize_terminal_body(raw_text, *, completed_capture=False, initial_column=0, max_chars=MAX_NORMALIZED_CHARS):
    """Clean a body while preserving literal marker text and fixed-width spacing."""
    text = _HIGHLIGHTED_INLINE.sub("", raw_text)
    text = ANSI.sub(lambda m: m[0] if CURSOR_FORWARD.fullmatch(m[0]) else "", text)
    if "--" in text:
        # An erased marker at EOF still signals an incomplete capture. The
        # parser must see it even if a final CLI prompt follows immediately.
        trimmed = text.rstrip(" \t\r\n\b")
        end = len(trimmed)
        tail = trimmed.rfind("\n") + 1
        if PROMPT.fullmatch(trimmed[tail:]):
            end = len(trimmed[:tail].rstrip(" \t\r\n\b"))
        text = _ERASED_MARKER.sub(lambda match: "" if match.end() < end else match[0], text)
        text = _SPLIT_NUMERIC.sub(_repair_numeric_marker, text)
    text = text.replace("\r", "").replace("\b", "")
    if completed_capture and "--" in text:
        text = _COMPLETE_PAGE_LINE.sub("", text)
    return expand_terminal_tabs(text, initial_column=initial_column, max_chars=max_chars)


def sanitize_cli_output(raw_text: str, *, command=None) -> str:
    """Strip a copied command's outer frame and terminal artifacts before parsing."""
    text = raw_text.replace("\r\n", "\n")
    first, _, rest = text.lstrip("\n").partition("\n")
    visible = ANSI.sub("", first).replace("\r", "").rstrip()
    echoed_label, echoed = parse_echo_line(visible)
    last = text.rstrip(" \t\n")
    body, newline, tail = last.rpartition("\n")
    closing = PROMPT.fullmatch(ANSI.sub("", tail).replace("\r", ""))
    if closing and echoed_label in (None, closing["label"]):
        text = body if newline else ""
        rest = text.lstrip("\n").partition("\n")[2]
    if echoed is None:
        prompt = PROMPT.match(visible)
        short = visible[prompt.end():].strip() if prompt else visible
        if short in _CAPTURE_COMMANDS:
            echoed = short
    expected = (command,) if isinstance(command, str) else command
    if echoed and (
        expected is None or echoed in expected or echoed.partition(" ap-name ")[0] in expected
    ):
        text = rest
    return normalize_terminal_body(text, completed_capture=True)


CAPTURE_METRIC_NAMES = (
    "raw_line_count", "raw_max_line_length", "clean_line_count", "clean_max_line_length",
    "pager_count", "ansi_count", "raw_bytes", "cursor_ansi_count", "non_ascii_line_count", "tab_line_count",
)


class _LineShape:
    """Counts physical lines without retaining content across SSH page boundaries."""

    def __init__(self):
        self.completed = 0
        self.width = 0
        self.longest = 0
        self.ends_cr = False
        self.non_ascii = self.tabs = 0
        self.has_non_ascii = self.has_tab = False

    def _add_segment(self, text):
        self.width += len(text)
        self.has_non_ascii |= not text.isascii()
        self.has_tab |= "\t" in text

    def feed(self, text):
        if not text:
            return
        start = int(self.ends_cr and text.startswith("\n"))
        self.ends_cr = text.endswith("\r")
        for end in _LINE_BREAK.finditer(text, start):
            self._add_segment(text[start:end.start()])
            self.longest = max(self.longest, self.width)
            self.completed += 1
            self.non_ascii += self.has_non_ascii
            self.tabs += self.has_tab
            self.width = 0
            self.has_non_ascii = self.has_tab = False
            start = end.end()
        self._add_segment(text[start:])

    def shape(self):
        return self.completed + int(self.width > 0), max(self.width, self.longest)


class RawCaptureMetrics:
    """Aggregate numeric transport counters once per complete raw page."""

    def __init__(self):
        self.lines = _LineShape()
        self.pagers = 0
        self.ansi = 0
        self.cursor = 0
        self.raw_bytes = 0

    def add_page(self, raw, *, byte_count=None):
        self.lines.feed(raw)
        self.raw_bytes += (len(raw.encode("utf-8")) if byte_count is None else byte_count)
        self.pagers += sum(1 for _ in _PAGER_TOKEN.finditer(raw))
        for match in ANSI.finditer(raw):
            self.ansi += 1
            self.cursor += CURSOR_FORWARD.fullmatch(match[0]) is not None

    def finish(self, clean):
        after = _LineShape()
        after.feed(clean)
        return (*self.lines.shape(), *after.shape(), self.pagers, self.ansi, self.raw_bytes, self.cursor,
                self.lines.non_ascii + self.lines.has_non_ascii, self.lines.tabs + self.lines.has_tab)


def sanitization_metrics(raw_text: str, cleaned_text: str) -> tuple[int, ...]:
    """Return only the numeric capture counters in CAPTURE_METRIC_NAMES order."""
    metrics = RawCaptureMetrics()
    metrics.add_page(raw_text)
    return metrics.finish(cleaned_text)
