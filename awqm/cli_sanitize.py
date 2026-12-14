"""Normalize Aruba terminal transcripts without changing fixed-width data cells."""
import re

from .cli_display import MAX_NORMALIZED_CHARS, TerminalStructureUncertain, render_terminal
from .collector import AP, AP_COMMANDS, BASE_COMMANDS, MAC, PROTECTED_CLUSTER_COMMANDS

PROMPT = re.compile(
    r"\A(?P<label>\([^()#>\[\]\x00-\x1f\x7f]{1,64}\)|\w[\w.-]{0,63})"
    r"[ \t]*(?:\^\*?|\*\^?)?[ \t]*(?:\[[^#>\[\]\x00-\x1f\x7f]+\][ \t]*)?"
    r"(?:\(config(?:-[\w-]+)?\)[ \t]*)?(?P<mode>[#>])[ \t]*"
)
from .cli_command_keys import ROLE_COMMANDS

_EXACT_COMMANDS = BASE_COMMANDS | PROTECTED_CLUSTER_COMMANDS | ROLE_COMMANDS | frozenset(("no paging",))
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


def normalize_terminal_body(raw_text, *, initial_column=0, max_chars=MAX_NORMALIZED_CHARS):
    """Replay the received bytes' terminal effects. Pager transitions belong to SSH."""
    return render_terminal(raw_text, initial_column=initial_column, max_chars=max_chars)


def normalize_terminal_body_pyte(raw_text, *, initial_column=0, max_chars=MAX_NORMALIZED_CHARS):
    """Cross-check a bounded ASCII transcript with an independent VT100 renderer.

    The existing renderer remains authoritative; pyte cannot widen its accepted
    control repertoire. Each input row is replayed on one non-scrolling screen,
    keeping blank lines, trailing cells, and source line indices intact.
    """
    from pyte import Screen, Stream

    if not raw_text.isascii() or initial_column != 0:
        raise TerminalStructureUncertain()
    reference = normalize_terminal_body(raw_text, max_chars=max_chars)
    source_rows = raw_text.replace("\r\n", "\n").split("\n")
    reference_rows = reference.split("\n")
    if len(source_rows) != len(reference_rows):
        raise TerminalStructureUncertain()
    result = []
    for line, expected in zip(source_rows, reference_rows):
        if line == expected:
            result.append(line)
            continue
        # Avoid wrapping or allocating an unbounded screen for cursor edits.
        # Cursor-forward overshoot can matter before a later CR/EL2 rewrite.
        width = len(line) * 8 + 1
        for token in re.finditer(r"\x1b\[([0-9]*)C", line):
            width += int((token[1] or "").lstrip("0") or "1")
            if width > 65536:
                break
        width = max(width, len(expected) + 1)
        if width > 65536:
            raise TerminalStructureUncertain()
        screen = Screen(width, 1)
        Stream(screen).feed(line)
        rendered = screen.display[0]
        value = rendered[:len(expected)]
        if value != expected or rendered[len(expected):].strip(" "):
            raise TerminalStructureUncertain()
        result.append(value)
    return "\n".join(result)


def sanitize_cli_output(raw_text: str, *, command=None) -> str:
    """Remove a copied command's verified outer frame after terminal replay."""
    if "--" in raw_text and ("\b" in raw_text or "\r\x1b[2K" in raw_text):
        source = raw_text.replace("\r\n", "\n").rstrip("\n")
        prefix, _, last = source.rpartition("\n")
        if PROMPT.fullmatch(ANSI.sub("", last)):
            last = prefix.rstrip("\n").rpartition("\n")[2]
        last = ANSI.sub("", last).lstrip(" \t")
        marker = _PAGER_TOKEN.match(last)
        tail = last[marker.end():] if marker else ""
        if ("\b" in tail or "\r" in tail) and not tail.strip("\b\r \t"):
            # A pager erased at EOF provides no evidence of a resumed page.
            raise TerminalStructureUncertain()
    text = normalize_terminal_body(raw_text)
    first, _, rest = text.lstrip("\n").partition("\n")
    echoed_label, echoed = parse_echo_line(first)
    last = text.rstrip(" \t\n")
    body, newline, tail = last.rpartition("\n")
    closing = PROMPT.fullmatch(tail)
    if closing and echoed_label in (None, closing["label"]):
        text = body if newline else ""
        rest = text.lstrip("\n").partition("\n")[2]
    if echoed is None:
        prompt = PROMPT.match(first)
        short = first[prompt.end():].strip() if prompt else first.rstrip()
        if short in _CAPTURE_COMMANDS:
            echoed = short
    expected = (command,) if isinstance(command, str) else command
    if echoed and (
        expected is None or echoed in expected or echoed.partition(" ap-name ")[0] in expected
    ):
        text = rest
    return text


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
            self.cursor += match[0][-1] in "ABCDEFGHIZ`adefsu"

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
