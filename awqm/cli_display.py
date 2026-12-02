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
