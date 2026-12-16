"""Shared CLI response metadata, receive evidence, and raw-free parse diagnostics.

This module intentionally holds only data structures, allowlisted reason codes,
diagnostics serialization, and the legacy session adapter. It must not import
SSH libraries or command-specific CLI parsers.
"""
from collections import deque
from dataclasses import dataclass, field
from enum import Enum
import inspect
import json

from . import __version__
from .cli_observation import new_run_id
from .cli_structure import inspect_structure, public_structure
from .cli_command_keys import AP_COMMANDS, BASE_COMMANDS, PROTECTED_CLUSTER_COMMANDS, ROLE_COMMANDS
from .cli_command_keys import MM_COMMANDS

class TerminalState(Enum):
    AUTH_BANNER = "auth_banner"
    OUTPUT = "output"
    PAGING = "paging"
    PROMPT_BOUNDARY = "prompt_boundary"
    QUIET_WINDOW = "quiet_window"


class TerminalStateMachine:
    """Receive-boundary states with a memory-only trace of enum values.

    The trace never receives terminal bytes, passwords, MACs, or identifiers.
    The caller remains responsible for verified prompt and pager recognition.
    """

    def __init__(self, trace_limit=64):
        self._trace = deque(maxlen=trace_limit)
        self._body_state = TerminalState.OUTPUT

    def _transition(self, state):
        if not self._trace or self._trace[-1] is not state:
            self._trace.append(state)

    def begin(self, *, prompt_only):
        self._body_state = TerminalState.AUTH_BANNER if prompt_only else TerminalState.OUTPUT
        self._transition(self._body_state)

    def candidate(self, *, pager):
        self._transition(TerminalState.PAGING if pager else TerminalState.PROMPT_BOUNDARY)
        self._transition(TerminalState.QUIET_WINDOW)

    def resume_body(self):
        self._transition(self._body_state)

    def trace(self):
        return tuple(self._trace)


VALID_SOURCES = frozenset(("ssh", "offline", "synthetic", "legacy"))
VALID_PROMPT_STATUS = frozenset(("matched", "absent", "lost"))
VALID_ECHO_STATUS = frozenset(("matched", "absent", "mismatch"))
VALID_NO_PAGING_STATUS = frozenset(
    ("completed_no_error", "denied", "unsupported", "not_attempted", "unknown")
)
VALID_SECONDARY_CONSISTENCY = frozenset(
    ("matched", "mismatched", "not_comparable", "not_present")
)

MAX_DIAGNOSTICS_BYTES = 16 * 1024
MAX_POSITION_ITEMS = 20

_COMMAND_KEYS = BASE_COMMANDS | AP_COMMANDS | PROTECTED_CLUSTER_COMMANDS | ROLE_COMMANDS | MM_COMMANDS | {
    "no paging", "show ap active", "show ap database", "show ap association client-mac",
    "show ap arm neighbors bssid", "show ap client trail-info", "show ap debug radio-stats",
    "show ap debug client-stats",
}
_CONTRACTS = {
    "aos8_radio_summary_v2", "aos8_active_details_v2", "aos8_active_details_total_alias_v2",
    "aos8_active_base_v2", "aos8_database_long_v2", "aos8_database_base_v2", "aos8_association_v2",
    "aos8_bss_table_v2", "aos8_bss_pre_8_9_v2", "aos8_bss_8_9_plus_v2", "aos8_cpuload_v1",
    "aos8_debug_client_table_v2", "aos8_arm_neighbors_v2",
}

PARSE_REASON_LABELS = {
    "RESPONSE_EMPTY": "장비 응답이 비어 있음",
    "RESPONSE_INVALID": "응답 크기 또는 자료형 오류",
    "CLI_ERROR_RESPONSE": "CLI 오류 응답",
    "PAGING_INCOMPLETE": "페이지 표시 또는 제어문자가 남음",
    "TABLE_TITLE_MISSING": "예상 표 제목 없음",
    "TABLE_TITLE_AMBIGUOUS": "반복 표의 연속성 미확인",
    "TABLE_HEADER_UNRECOGNIZED": "필수 열 누락 또는 표 머리글 줄바꿈",
    "TABLE_HEADER_MISMATCH": "반복 머리글의 열 구조 불일치",
    "TABLE_ROW_LAYOUT": "데이터 행 줄바꿈 또는 예상 밖의 구분선",
    "TABLE_FOOTER_MISSING": "표 끝의 합계 없음",
    "TABLE_FOOTER_AMBIGUOUS": "표 끝의 합계가 여러 번 나타남",
    "TABLE_SHADOW_MISMATCH": "검증 파서 간 표 해석이 다름",
    "TABLE_ROW_COUNT_MISMATCH": "합계와 수신한 행 수가 다름",
    "MULTIPLE_TABLE_BLOCKS": "여러 표 구획 감지",
    "UNEXPECTED_TRAILING_DATA": "알려진 범례·부가 통계 외의 데이터 감지",
    "TABLE_LEGEND_UNSUPPORTED": "미지원 범례 구조 감지",
    "CLI_RESPONSE_MIXED": "다른 명령 응답 혼입 감지",
    "CLI_BOUNDARY_UNCONFIRMED": "명령 응답 경계 미확인",
    "FIELD_INVALID": "필드 값 또는 단위를 해석할 수 없음",
    "CAPTURE_INCOMPLETE": "수집 완결성 미확인",
    "AMBIGUOUS_TABLE_BLOCKS": "반복 표의 연결 근거 부족",
    "AMBIGUOUS_COLUMN_BOUNDARY": "열 경계 불명확",
    "SCHEMA_VALIDATION_FAILED": "표에서 유효한 레코드를 변환할 수 없음",
    "PROMPT_TRUNCATION_SUSPECTED": "명령 응답이 프롬프트 경계에서 끊긴 것으로 추정",
}

WARNING_REASON_LABELS = {
    "BSS_SECONDARY_TOTAL_MISMATCH": "BSS 연결 수 합계 차이",
    "CLI_DELAY_EARLY_WARNING": "응답 지연 2회 연속",
    "PARSER_AFTER_FIRMWARE_CHANGE": "최근 ArubaOS 버전 변경 후 응답 해석 실패",
}

ALLOWED_DIAGNOSTIC_KEYS = frozenset((
    "parser_contract",
    "command_key",
    "reason_code",
    "warning_codes",
    "title_count",
    "title_line_numbers",
    "header_count",
    "header_column_count",
    "page_transition_count",
    "repeated_headers_accepted",
    "received_row_count",
    "primary_footer_count",
    "declared_row_count",
    "secondary_totals_present",
    "secondary_consistency",
    "prompt_status",
    "echo_status",
    "no_paging_status",
    "received_bytes",
    "elapsed_ms",
    "attempt_at",
    "last_success_at",
    "source_kind",
    "field_validated",
    "structure",
))


def _non_negative_int(value):
    return value if type(value) is int and value >= 0 else None


def _positive_int(value):
    return value if type(value) is int and value >= 1 else None


def _safe_command(value):
    if isinstance(value, str) and value in _COMMAND_KEYS:
        return value
    return ""


def _safe_contract(value):
    if isinstance(value, str) and value in _CONTRACTS:
        return value
    return ""


def _safe_reason(value):
    if isinstance(value, str) and value in PARSE_REASON_LABELS:
        return value
    return None


def _safe_warnings(values):
    if not isinstance(values, (list, tuple)):
        return []
    seen = set()
    out = []
    for item in values:
        if isinstance(item, str) and item in WARNING_REASON_LABELS and item not in seen:
            seen.add(item)
            out.append(item)
    return out


def _safe_positions(values):
    if not isinstance(values, (list, tuple)):
        return []
    out = []
    for item in values:
        pos = _positive_int(item)
        if pos is not None:
            out.append(pos)
            if len(out) >= MAX_POSITION_ITEMS:
                break
    return out


@dataclass(frozen=True)
class ReceiveEvidence:
    """Immutable transport-level provenance bound to a single CLI reply."""

    command_key: str
    source: str = "legacy"
    sequence: int | None = None
    received_bytes: int | None = None
    elapsed_ms: int | None = None
    pager_break_offsets: tuple[int, ...] = ()
    prompt_status: str = "absent"
    echo_status: str = "absent"
    no_paging_status: str = "unknown"
    sanitize_metrics: tuple[int, ...] = ()

    def __post_init__(self):
        if not isinstance(self.command_key, str):
            raise TypeError("command_key must be str")
        if self.source not in VALID_SOURCES:
            raise ValueError(f"unsupported evidence source: {self.source!r}")
        if self.prompt_status not in VALID_PROMPT_STATUS:
            raise ValueError(f"unsupported prompt_status: {self.prompt_status!r}")
        if self.echo_status not in VALID_ECHO_STATUS:
            raise ValueError(f"unsupported echo_status: {self.echo_status!r}")
        if self.no_paging_status not in VALID_NO_PAGING_STATUS:
            raise ValueError(f"unsupported no_paging_status: {self.no_paging_status!r}")
        for attr in ("sequence", "received_bytes", "elapsed_ms"):
            val = getattr(self, attr)
            if val is not None and (type(val) is not int or val < 0):
                raise ValueError(f"{attr} must be None or a non-negative int")
        offsets = tuple(self.pager_break_offsets)
        prev = 0
        for pos in offsets:
            if type(pos) is not int or pos < 0 or pos < prev:
                raise ValueError("pager_break_offsets must be non-decreasing non-negative ints")
            prev = pos
        object.__setattr__(self, "pager_break_offsets", offsets)


@dataclass(frozen=True)
class CliReply:
    """Immutable command body paired with its transport receive evidence."""

    text: str
    evidence: ReceiveEvidence

    def __post_init__(self):
        if not isinstance(self.text, str):
            raise TypeError("CliReply.text must be str")
        if not isinstance(self.evidence, ReceiveEvidence):
            raise TypeError("CliReply.evidence must be ReceiveEvidence")
        limit = len(self.text)
        for pos in self.evidence.pager_break_offsets:
            if pos > limit:
                raise ValueError("pager_break_offsets out of range for text")


@dataclass
class ParseDiagnostics:
    """Raw-free, identifier-free structural parse diagnostics for one command attempt."""

    parser_contract: str = ""
    command_key: str = ""
    reason_code: str | None = None
    warning_codes: tuple[str, ...] = ()
    title_count: int | None = None
    title_line_numbers: tuple[int, ...] = ()
    header_count: int | None = None
    header_column_count: int | None = None
    page_transition_count: int | None = None
    repeated_headers_accepted: int | None = None
    received_row_count: int | None = None
    primary_footer_count: int | None = None
    declared_row_count: int | None = None
    secondary_totals_present: bool | None = None
    secondary_consistency: str = "not_present"
    prompt_status: str = "absent"
    echo_status: str = "absent"
    no_paging_status: str = "unknown"
    received_bytes: int | None = None
    elapsed_ms: int | None = None
    attempt_at: int | None = None
    last_success_at: int | None = None
    source_kind: str = "legacy"
    field_validated: bool = False
    structure: dict | None = None
    dash_block_count: int | None = None
    full_response_footer_count: int | None = None
    stopped_header_number: int | None = None
    missing_columns: tuple[str, ...] = ()
    raw_row_count: int | None = None
    boundary_collision_count: int | None = None
    parsed_record_count: int | None = None
    dropped_row_count: int | None = None
    drop_reasons: dict[str, int] = field(default_factory=dict)

    collector_version: str | None = __version__
    batch_complete: bool | None = None
    optional_null_reasons: dict[str, int] = field(default_factory=dict)

    def add_warning(self, code):
        if code in WARNING_REASON_LABELS and code not in self.warning_codes:
            self.warning_codes = (*self.warning_codes, code)

    def to_dict(self):
        payload = {
            "parser_contract": _safe_contract(self.parser_contract),
            "command_key": _safe_command(self.command_key),
            "reason_code": _safe_reason(self.reason_code),
            "warning_codes": _safe_warnings(self.warning_codes),
            "title_count": _non_negative_int(self.title_count),
            "title_line_numbers": _safe_positions(self.title_line_numbers),
            "header_count": _non_negative_int(self.header_count),
            "header_column_count": _non_negative_int(self.header_column_count),
            "page_transition_count": _non_negative_int(self.page_transition_count),
            "repeated_headers_accepted": _non_negative_int(self.repeated_headers_accepted),
            "received_row_count": _non_negative_int(self.received_row_count),
            "primary_footer_count": _non_negative_int(self.primary_footer_count),
            "declared_row_count": _non_negative_int(self.declared_row_count),
            "secondary_totals_present": (
                self.secondary_totals_present if type(self.secondary_totals_present) is bool else None
            ),
            "secondary_consistency": (
                self.secondary_consistency
                if self.secondary_consistency in VALID_SECONDARY_CONSISTENCY
                else "not_present"
            ),
            "prompt_status": (
                self.prompt_status if self.prompt_status in VALID_PROMPT_STATUS else "absent"
            ),
            "echo_status": (
                self.echo_status if self.echo_status in VALID_ECHO_STATUS else "absent"
            ),
            "no_paging_status": (
                self.no_paging_status
                if self.no_paging_status in VALID_NO_PAGING_STATUS
                else "unknown"
            ),
            "received_bytes": _non_negative_int(self.received_bytes),
            "elapsed_ms": _non_negative_int(self.elapsed_ms),
            "attempt_at": _non_negative_int(self.attempt_at),
            "last_success_at": _non_negative_int(self.last_success_at),
            "source_kind": (
                self.source_kind if self.source_kind in VALID_SOURCES else "legacy"
            ),
            "field_validated": False,
            "structure": public_structure(self),
        }
        encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        if len(encoded) > MAX_DIAGNOSTICS_BYTES:
            payload["title_line_numbers"] = []
        return payload


def sanitize_diagnostics(value):
    """Return a strictly allowlisted, raw-free diagnostics dict or None."""
    if value is None:
        return None
    if isinstance(value, ParseDiagnostics):
        return value.to_dict()
    if not isinstance(value, dict):
        return None
    structure = value.get("structure")
    stage1 = structure.get("stage1") if isinstance(structure, dict) else None
    stage2 = structure.get("stage2") if isinstance(structure, dict) else None
    stage1 = stage1 if isinstance(stage1, dict) else {}
    stage2 = stage2 if isinstance(stage2, dict) else {}
    trace = structure.get("trace") if isinstance(structure, dict) else None
    diag = ParseDiagnostics(
        collector_version=trace.get("collector_version") if isinstance(trace, dict) else None,
        parser_contract=_safe_contract(value.get("parser_contract", "")),
        command_key=_safe_command(value.get("command_key", "")),
        reason_code=_safe_reason(value.get("reason_code")),
        warning_codes=tuple(_safe_warnings(value.get("warning_codes", ()))),
        title_count=_non_negative_int(value.get("title_count")),
        title_line_numbers=tuple(_safe_positions(value.get("title_line_numbers", ()))),
        header_count=_non_negative_int(value.get("header_count")),
        header_column_count=_non_negative_int(value.get("header_column_count")),
        page_transition_count=_non_negative_int(value.get("page_transition_count")),
        repeated_headers_accepted=_non_negative_int(value.get("repeated_headers_accepted")),
        received_row_count=_non_negative_int(value.get("received_row_count")),
        primary_footer_count=_non_negative_int(value.get("primary_footer_count")),
        declared_row_count=_non_negative_int(value.get("declared_row_count")),
        secondary_totals_present=(
            value.get("secondary_totals_present")
            if type(value.get("secondary_totals_present")) is bool
            else None
        ),
        secondary_consistency=(
            value.get("secondary_consistency")
            if value.get("secondary_consistency") in VALID_SECONDARY_CONSISTENCY
            else "not_present"
        ),
        prompt_status=(
            value.get("prompt_status")
            if value.get("prompt_status") in VALID_PROMPT_STATUS
            else "absent"
        ),
        echo_status=(
            value.get("echo_status")
            if value.get("echo_status") in VALID_ECHO_STATUS
            else "absent"
        ),
        no_paging_status=(
            value.get("no_paging_status")
            if value.get("no_paging_status") in VALID_NO_PAGING_STATUS
            else "unknown"
        ),
        received_bytes=_non_negative_int(value.get("received_bytes")),
        elapsed_ms=_non_negative_int(value.get("elapsed_ms")),
        attempt_at=_non_negative_int(value.get("attempt_at")),
        last_success_at=_non_negative_int(value.get("last_success_at")),
        source_kind=(
            value.get("source_kind")
            if value.get("source_kind") in VALID_SOURCES
            else "legacy"
        ),
        field_validated=False,
        structure=structure,
        dash_block_count=stage1.get("dash_block_count"),
        full_response_footer_count=stage1.get("full_response_footer_count"),
        stopped_header_number=stage1.get("stopped_header_number"),
        raw_row_count=stage1.get("raw_row_count"),
        boundary_collision_count=stage1.get("boundary_collision_count"),
        missing_columns=stage1.get("missing_columns", ()),
        parsed_record_count=stage2.get("parsed_record_count"),
        dropped_row_count=stage2.get("dropped_row_count"),
        batch_complete=stage2.get("batch_complete"),
        optional_null_reasons=stage2.get("optional_null_reasons", {}),
        drop_reasons=stage2.get("drop_reasons", {}),
    )
    return diag.to_dict()


class ParseContext:
    """Per-call parse context pairing receive evidence with a fresh diagnostics object."""

    def __init__(
        self,
        evidence: ReceiveEvidence,
        *,
        attempt_at: int | None = None,
        last_success_at: int | None = None,
    ):
        if not isinstance(evidence, ReceiveEvidence):
            raise TypeError("evidence must be ReceiveEvidence")
        self.local_table = None
        self.local_bss_totals = None
        self.observe_name_row = None
        self.evidence = evidence
        page_transitions = (
            len(evidence.pager_break_offsets)
            if evidence.source in ("ssh", "synthetic")
            else None
        )
        self.diagnostics = ParseDiagnostics(
            command_key=_safe_command(evidence.command_key),
            page_transition_count=page_transitions,
            prompt_status=evidence.prompt_status,
            echo_status=evidence.echo_status,
            no_paging_status=evidence.no_paging_status,
            received_bytes=evidence.received_bytes,
            elapsed_ms=evidence.elapsed_ms,
            attempt_at=_non_negative_int(attempt_at),
            last_success_at=_non_negative_int(last_success_at),
            source_kind=evidence.source,
            field_validated=False,
        )

    @classmethod
    def from_reply(cls, reply: CliReply, *, attempt_at=None, last_success_at=None):
        if not isinstance(reply, CliReply):
            raise TypeError("reply must be CliReply")
        context = cls(reply.evidence, attempt_at=attempt_at, last_success_at=last_success_at)
        context.diagnostics.structure = inspect_structure(reply.evidence.command_key, reply.text,
                                                          reply.evidence.sanitize_metrics)
        if context.diagnostics.structure is not None:
            context.diagnostics.structure["trace"] = {"run_id": new_run_id()}
        return context


def legacy_reply(command_key: str, text: str) -> CliReply:
    """Wrap a plain string from a legacy session without fabricating pager evidence."""
    return CliReply(
        text=text,
        evidence=ReceiveEvidence(
            command_key=command_key,
            source="legacy",
            sequence=None,
            received_bytes=None,
            elapsed_ms=None,
            pager_break_offsets=(),
            prompt_status="absent",
            echo_status="absent",
            no_paging_status="unknown",
        ),
    )


def offline_context(command_key: str, *, received_bytes=None, attempt_at=None) -> ParseContext:
    """Build a fresh ParseContext for offline local file inspection."""
    return ParseContext(
        ReceiveEvidence(
            command_key=command_key,
            source="offline",
            sequence=None,
            received_bytes=_non_negative_int(received_bytes),
            elapsed_ms=None,
            pager_break_offsets=(),
            prompt_status="absent",
            echo_status="absent",
            no_paging_status="unknown",
        ),
        attempt_at=attempt_at,
    )


def synthetic_context(
    command_key: str,
    *,
    pager_break_offsets=(),
    prompt_status="matched",
    echo_status="matched",
    no_paging_status="unknown",
    received_bytes=None,
    elapsed_ms=None,
    sequence=None,
    attempt_at=None,
) -> ParseContext:
    """Build a fresh ParseContext for deterministic synthetic transport tests."""
    return ParseContext(
        ReceiveEvidence(
            command_key=command_key,
            source="synthetic",
            sequence=sequence,
            received_bytes=received_bytes,
            elapsed_ms=elapsed_ms,
            pager_break_offsets=tuple(pager_break_offsets),
            prompt_status=prompt_status,
            echo_status=echo_status,
            no_paging_status=no_paging_status,
        ),
        attempt_at=attempt_at,
    )


def receive_reply(session, name, *, target=None, timeout=30, idle_timeout=10, capture=None) -> CliReply:
    """Execute one CLI command and always return a CliReply with accurate provenance.

    Prefers session.run_response when present; otherwise calls legacy session.run
    exactly once and attaches source='legacy' with unconfirmed evidence.
    """
    run_response = getattr(session, "run_response", None)
    if callable(run_response):
        options = dict(target=target, timeout=timeout, idle_timeout=idle_timeout)
        if capture is not None and "capture" in inspect.signature(run_response).parameters:
            options["capture"] = capture
        reply = run_response(name, **options)
        if not isinstance(reply, CliReply):
            raise TypeError("session.run_response must return CliReply")
        return reply
    run_fn = session.run
    kwargs = {}
    try:
        params = inspect.signature(run_fn).parameters
        has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
        if target is not None:
            kwargs["target"] = target
        if has_var_kw or "timeout" in params:
            kwargs["timeout"] = timeout
        if idle_timeout is not None and (has_var_kw or "idle_timeout" in params):
            kwargs["idle_timeout"] = idle_timeout
    except (TypeError, ValueError):
        if target is not None:
            kwargs["target"] = target
        kwargs["timeout"] = timeout
        if idle_timeout is not None:
            kwargs["idle_timeout"] = idle_timeout
    raw = run_fn(name, **kwargs)
    if isinstance(raw, CliReply):
        return raw
    if not isinstance(raw, str):
        raise TypeError("session.run must return str or CliReply")
    return legacy_reply(name, raw)
