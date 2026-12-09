"""Independent fixed-width cell engines on one verified Aruba table envelope.

TextFSM schemas live in this importable module so PyInstaller does not need
external templates. The input is the original, normalized row with the
verified dash ruler, never a serialization of the legacy parser's output.
"""
from collections import deque
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from io import StringIO


@dataclass(frozen=True)
class CommandTemplate:
    required: frozenset[str]


# Command-specific schemas, including the detailed shape emitted by the
# approved show ap bss-table command. This is not a command allowlist.
_BSS = CommandTemplate(frozenset(("bss", "ess", "ap name", "cur-cl", "ch/eirp/max-eirp")))
TEMPLATES = {
    "show ap radio-summary": CommandTemplate(frozenset(("name", "band", "mode", "nf/u/i"))),
    "show ap bss-table": _BSS,
    "show ap bss-table details": _BSS,
    "show ap database long": CommandTemplate(frozenset(("name", "status", "wired mac address", "switch ip"))),
    "show user-table": CommandTemplate(frozenset(("mac", "ap name", "roaming", "essid/bssid/phy", "forward mode"))),
}


def count_matches(received, declared):
    """Only compare a total whose meaning has been established by its envelope."""
    return declared is None or received == declared


class CliTableEngine:
    def read(self, layout, line):
        raise NotImplementedError


class LegacyDashEngine(CliTableEngine):
    def read(self, layout, line):
        return layout.cells_with_collisions(line)


class TextFSMEngine(CliTableEngine):
    """Compile a command schema and the proved ruler into a bounded FSM."""

    def __init__(self, command):
        self.template = TEMPLATES[command]
        self._compiled = {}

    def read(self, layout, line):
        from textfsm import TextFSM

        starts = tuple(layout.starts)
        if (not line.isascii() or "\t" in line or len(line) > 4096
                or not 2 <= len(starts) == len(layout.columns) <= 64
                or not 0 <= starts[0] < starts[-1] < 4096
                or not self.template.required.issubset(layout.columns)):
            return None
        widths = tuple(right - left for left, right in zip(starts, starts[1:]))
        if any(width <= 0 for width in widths) or line[:starts[0]].strip():
            return None
        if starts not in self._compiled:
            if len(self._compiled) >= 32:
                return None
            values = [f"C{index}" for index in range(len(starts))]
            fields = [f"Value {name} (.{{{width}}})" for name, width in zip(values, widths)]
            fields.append(f"Value {values[-1]} (.*)")
            expression = f"^ {{{starts[0]}}}"
            expression += "".join("${" + name + "}" for name in values)
            self._compiled[starts] = TextFSM(StringIO(
                "\n".join(fields) + "\n\nStart\n  " + expression + "$$ -> Record\n"
            ))
        engine = self._compiled[starts]
        engine.Reset()
        records = engine.ParseText(line.ljust(starts[-1]))
        if len(records) != 1:
            return ()
        return tuple(cell.strip() for cell in records[0])


@dataclass(frozen=True)
class ShadowResult:
    command: str
    matched: int
    mismatched: int
    not_comparable: int


_shadow = ContextVar("awqm_table_shadow", default=None)


@contextmanager
def table_shadow():
    """Opt-in offline parity checks, keeping only at most 128 aggregate results."""
    observations = deque(maxlen=128)
    token = _shadow.set(observations)
    try:
        yield observations
    finally:
        _shadow.reset(token)


class TableShadow:
    def __init__(self, command, observations):
        self.command = command
        self.observations = observations
        self.engine = TextFSMEngine(command)
        self.matched = self.mismatched = self.not_comparable = 0

    @classmethod
    def for_command(cls, command):
        scope = _shadow.get()
        return cls(command, scope) if scope is not None and command in TEMPLATES else None

    def compare(self, layout, line, values, *, uncertain=False):
        alternate = self.engine.read(layout, line) if not uncertain else None
        if alternate is None:
            self.not_comparable += 1
        elif alternate != values:
            self.mismatched += 1
        else:
            self.matched += 1

    def finish(self):
        self.observations.append(ShadowResult(
            self.command, self.matched, self.mismatched, self.not_comparable,
        ))
        return self.mismatched == 0
