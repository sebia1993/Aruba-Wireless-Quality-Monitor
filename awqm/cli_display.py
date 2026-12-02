"""Terminal cell widths, tab stops and bounded cursor-forward rendering."""
from io import StringIO
import re
import unicodedata


MAX_NORMALIZED_CHARS = 16_000_000
CURSOR_FORWARD = re.compile(r"\x1b\[([0-9]*)C")
_SPACING = re.compile(CURSOR_FORWARD.pattern + r"|\t")


class TerminalOutputLimit(ValueError):
    def __init__(self):
        super().__init__("terminal output size limit")


def cell_width(char: str) -> int:
    if char.isascii():
        return 1
    if unicodedata.category(char) in ("Mn", "Me", "Cf"):
        return 0
    return 2 if unicodedata.east_asian_width(char) in ("W", "F") else 1


def display_width(text: str) -> int:
    """Width of printable text on a single line after tab/CSI expansion."""
    return len(text) if text.isascii() else sum(map(cell_width, text))


def end_column(text, initial_column=0):
    newline = text.rfind("\n")
    if newline >= 0:
        return display_width(text[newline + 1:])
    return initial_column + display_width(text)


def expand_terminal_tabs(text: str, *, initial_column=0, max_chars=MAX_NORMALIZED_CHARS) -> str:
    """Expand tabs and CUF without allocating beyond a command's normal size limit."""
    if "\t" not in text and "\x1b[" not in text:
        if len(text) > max_chars:
            raise TerminalOutputLimit()
        return text
    out = StringIO()
    start = 0
    column = initial_column
    for match in _SPACING.finditer(text):
        plain = text[start:match.start()]
        column = end_column(plain, column)
        digits = match[1]
        if digits is None:
            width = 8 - column % 8
        else:
            # ECMA-48 CUF defaults to one column for a missing or zero argument.
            significant = digits.lstrip("0")
            if len(significant) > 8:
                raise TerminalOutputLimit()
            width = int(significant) if significant else 1
        if out.tell() + len(plain) + width > max_chars:
            raise TerminalOutputLimit()
        out.write(plain)
        out.write(" " * width)
        column += width
        start = match.end()
    if out.tell() + len(text) - start > max_chars:
        raise TerminalOutputLimit()
    out.write(text[start:])
    return out.getvalue()



class TerminalStructureUncertain(TerminalOutputLimit):
    """Terminal edits outside the verified single-line reconstruction model."""

    def __init__(self):
        ValueError.__init__(self, "terminal structure uncertain")


_FORMAT = re.compile(r"\x1b\[[0-9;]*m")
_EDIT = re.compile(r"\x1b\[(?:([0-9]*)C|(2)K)|[\r\b\t]")
_CONTROL = re.compile(r"[\x00-\x07\x0b\x0c\x0e-\x1a\x1c-\x1f\x7f-\x9f]")
_UNSUPPORTED_ESCAPE = re.compile(r"\x1b(?!\[(?:[0-9]*C|2K))")
# A physical editable terminal row is deliberately bounded independently of the
# whole transcript. Ordinary, already printable lines need no screen buffer.
_MAX_EDITABLE_CELLS = 65536


def _render_editable_line(line, origin, budget):
    cells = []
    cursor = origin
    # A page may resume mid-line. Its previous cells are outside this buffer.
    def pad_to(column):
        needed = column - origin
        if needed > min(_MAX_EDITABLE_CELLS, budget * 2):
            raise TerminalOutputLimit()
        if needed > len(cells):
            cells.extend([" "] * (needed - len(cells)))

    def write(plain):
        nonlocal cursor
        for char in plain:
            width = cell_width(char)
            index = cursor - origin
            if not width:
                # Joining zero-width or combined graphemes after a cursor edit
                # requires the device's grapheme rules, which are not known.
                raise TerminalStructureUncertain()
            pad_to(cursor + width)
            if cells[index] is None or (index + width < len(cells) and cells[index + width] is None):
                raise TerminalStructureUncertain()
            cells[index] = char
            if width == 2:
                cells[index + 1] = None
            cursor += width

    pos = 0
    for match in _EDIT.finditer(line):
        write(line[pos:match.start()])
        token = match[0]
        if token == "\r":
            if origin:
                raise TerminalStructureUncertain()
            cursor = 0
        elif token == "\b":
            if cursor == origin and origin:
                raise TerminalStructureUncertain()
            cursor = max(origin, cursor - 1)
        elif match[2]:
            if origin:
                raise TerminalStructureUncertain()
            cells.clear()  # EL2 clears the row, retaining the cursor location.
        else:
            digits = (match[1] or "").lstrip("0")
            if len(digits) > 8:
                raise TerminalOutputLimit()
            cursor += 8 - cursor % 8 if token == "\t" else int(digits or "1")
            if cursor - origin > min(_MAX_EDITABLE_CELLS, budget * 2):
                raise TerminalOutputLimit()
        pos = match.end()
    write(line[pos:])
    result = "".join(cell for cell in cells if cell is not None)
    if len(result) > budget:
        raise TerminalOutputLimit()
    return result


def render_terminal(text, *, initial_column=0, max_chars=MAX_NORMALIZED_CHARS):
    """Replay verified VT operations. Refuse unknown screen-changing sequences."""
    text = text.replace("\r\n", "\n")
    text = _FORMAT.sub("", text)
    if _UNSUPPORTED_ESCAPE.search(text) or _CONTROL.search(text.replace("\b", "")):
        raise TerminalStructureUncertain()
    if not any(token in text for token in ("\r", "\b", "\x1b[2K")):
        return expand_terminal_tabs(text, initial_column=initial_column, max_chars=max_chars)
    out = StringIO()
    start = 0
    while start <= len(text):
        stop = text.find("\n", start)
        line = text[start:None if stop < 0 else stop]
        budget = max_chars - out.tell()
        if "\r" in line or "\b" in line or "\x1b[2K" in line:
            rendered = _render_editable_line(line, initial_column if start == 0 else 0, budget)
        else:
            rendered = expand_terminal_tabs(line, initial_column=initial_column if start == 0 else 0,
                                            max_chars=budget)
        out.write(rendered)
        if stop < 0:
            return out.getvalue()
        if out.tell() >= max_chars:
            raise TerminalOutputLimit()
        out.write("\n")
        start = stop + 1
