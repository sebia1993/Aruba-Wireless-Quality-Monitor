"""Typed row conversion for Aruba tables, with value-free failure accounting."""
from collections import Counter
import re


class ParseError(ValueError):
    def __init__(self, message, *, code="FIELD_INVALID", rows=None, columns=None,
                 diagnostics=None, drop_reason="INVALID_FIELD_FORMAT"):
        super().__init__(message)
        self.code = code
        self.rows = rows
        self.columns = columns
        self.diagnostics = diagnostics
        self.drop_reason = drop_reason


def missing(value):
    return value is None or value.strip().lower() in ("", "n/a", "na", "-", "*", "down")


def required(value):
    if missing(value):
        raise ParseError("required field empty", drop_reason="REQUIRED_FIELD_EMPTY")
    return value


def optional_count(value):
    if missing(value):
        return None
    if not re.fullmatch(r"[0-9]{1,20}", value):
        raise ParseError("invalid counter", drop_reason="INVALID_NUMERIC_CAST")
    return int(value)


class OptionalFields:
    """Collect value-free reasons at the point each optional value is converted."""

    def __init__(self):
        self.reasons = Counter()

    def text(self, value):
        # A configured name such as "Down" can be a literal in a text column.
        return value if value is not None and value.strip() else self(value)

    def component(self, value, convert):
        """Accept null markers inside a required composite field; malformed encodings still fail."""
        return self(value) if missing(value) else convert(value)

    def __call__(self, value, convert=None, *args):
        if missing(value):
            reason = ("OPTIONAL_FIELD_ABSENT" if value is None else
                      "OPTIONAL_FIELD_EMPTY" if not value.strip() else "OPTIONAL_FIELD_SENTINEL")
        elif convert is None:
            return value
        else:
            try:
                return convert(value, *args)
            except ParseError:
                reason = "OPTIONAL_FIELD_INVALID"
        self.reasons[reason] += 1
        return None


def schema_records(rows, diagnostics, convert, *, identity=None):
    """Keep independently valid records. Ambiguous duplicate identities yield no evidence."""
    converted = []
    keys = []
    seen = Counter()
    reasons = Counter(diagnostics.drop_reasons)
    optional = OptionalFields()
    for row in rows:
        try:
            if identity is not None:
                key = identity(row)
                seen[key] += 1
            converted.append(convert(row, optional))
            if identity is not None:
                keys.append(key)
        except ParseError as exc:
            reasons[exc.drop_reason] += 1
    if identity is not None:
        unique = [item for key, item in zip(keys, converted) if seen[key] == 1]
        duplicates = len(converted) - len(unique)
        if duplicates:
            reasons["DUPLICATE_RECORD"] += duplicates
            converted = unique
    diagnostics.parsed_record_count = len(converted)
    diagnostics.dropped_row_count = sum(reasons.values())
    diagnostics.drop_reasons = dict(reasons)
    diagnostics.optional_null_reasons = dict(optional.reasons)
    diagnostics.batch_complete = not reasons
    if not converted and reasons:
        diagnostics.reason_code = diagnostics.reason_code or "SCHEMA_VALIDATION_FAILED"
        raise ParseError("no row passed schema validation", code=diagnostics.reason_code,
                         rows=diagnostics.received_row_count, columns=diagnostics.header_column_count,
                         diagnostics=diagnostics)
    return converted
