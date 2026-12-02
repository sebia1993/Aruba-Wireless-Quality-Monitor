"""Recognize documented explanatory blocks that can precede a counted AOS table header."""
import re


def _line(lines, index):
    if index >= len(lines) or len(lines[index]) > 4096:
        return ""
    return " ".join(lines[index].strip().removesuffix(r"\r").split()).casefold()


def _next(lines, index):
    while index < len(lines) and not lines[index].strip():
        index += 1
    return index


def _definitions(value, delimiter, pattern):
    fields = value.removesuffix(delimiter).split(delimiter)
    return all(pattern.fullmatch(field.strip()) for field in fields)


# A flag line contains a one-character flag (sometimes suffixed +/-), a
# definition operator and descriptive words. Data columns and arbitrary
# prose do not open or continue a Flags block.
_EQ_FLAG = re.compile(r"[a-z0-9][+-]?\s*=\s*[a-z0-9][a-z0-9 ./()+,%_-]*")
_COLON_FLAG = re.compile(r"[a-z0-9]\s*:\s*[a-z0-9][a-z0-9 ./()+%_-]*")
_FLAGS = re.compile(r"flags(?:\s*:\s*(.*))?")


def _flags(lines, index, delimiter, pattern):
    start = _FLAGS.fullmatch(_line(lines, index))
    if not start:
        return index
    value = start.group(1)
    seen = bool(value)
    if seen and not _definitions(value, delimiter, pattern):
        return index
    pos = _next(lines, index + 1)
    while pos < len(lines) and _definitions(_line(lines, pos), delimiter, pattern):
        seen = True
        pos = _next(lines, pos + 1)
    return pos if seen else index


_CHANNEL = 'channel followed by "*" indicates channel selected due to unsupported configured channel'
_SPECTRUM = '"spectrum" followed by "^" indicates local spectrum override in effect'
_ACTIVE = frozenset((
    _CHANNEL, _SPECTRUM,
    "channel flags: +/- = 40 mhz, e = 80 mhz, s = 160 mhz, e+e = 80 + 80 mhz (i.e. 36e+149e)",
    "cluster role: u = uac, a = aac, su = standby uac , sa = standby aac",
))
_BSS = frozenset((
    _CHANNEL, _SPECTRUM,
    "fm (forward mode): t-tunnel, s-split, d-decrypt tunnel, b-bridge "
    "(s-standard, p-persistent, b-backup, a-always), n-anyspot",
    "cluster (cluster role): u-uac, a-aac, su-standby uac, sa-standby aac",
))


def _known(lines, index, notes):
    pos = index
    while pos < len(lines) and _line(lines, pos).removesuffix(".") in notes:
        pos = _next(lines, pos + 1)
    return pos


def inventory_note_end(lines, index):
    return _flags(lines, index, ";", _EQ_FLAG)


def active_note_end(lines, index):
    pos = inventory_note_end(lines, index)
    return _known(lines, pos, _ACTIVE)


def bss_note_end(lines, index):
    pos = _known(lines, index, _BSS)
    return _flags(lines, pos, ";", _EQ_FLAG)


_PHY_INTRO = "the phy column shows client's operational capabilities for current association"
_PHY_TYPE = re.compile(r"(?:ht\s*:\s*high throughput|vht\s*:\s*very high throughput|"
                       r"he\s*:\s*high efficiency|eht\s*:\s*extremely high throughput)")
_PHY_OPTION = re.compile(r"(?:\d+(?:p\d+)?\s*:\s*\d+\s*mhz(?:\s*\+\s*\d+\s*mhz)?|"
                         r"t\s*:\s*turbo-rates\s*\(256-qam\))")


def _phy_definition(line):
    parts = [part.strip() for part in line.rstrip(";").split(";")]
    return (_PHY_TYPE.fullmatch(parts[0]) is not None
            and all(_PHY_OPTION.fullmatch(part) for part in parts[1:]))


def association_note_end(lines, index):
    pos = index
    if _line(lines, pos).removesuffix(".") == _PHY_INTRO:
        pos = _next(lines, pos + 1)
    pos = _flags(lines, pos, ",", _COLON_FLAG)
    heading = re.fullmatch(r"phy details\s*:\s*(.*)", _line(lines, pos))
    if heading and _phy_definition(heading.group(1)):
        pos = _next(lines, pos + 1)
        while _phy_definition(_line(lines, pos)):
            pos = _next(lines, pos + 1)
        if re.fullmatch(r"<n>ss\s*:\s*<n> spatial streams", _line(lines, pos)):
            pos = _next(lines, pos + 1)
    return pos
