"""Field-gated, target-bound input contracts. No transport or command registration.

The envelopes below are contracts for a provider, not field-qualified AOS
layouts. In particular none is added to collector.command or the live worker.
D07 remains owned by the existing selected-AP service.
"""

import re
from types import MappingProxyType

from .ap_detail_target import binding_from_physical_id, current_ap_binding
from .cli_sanitize import sanitize_cli_output
from .collector import AP, DENIED, MAC, UNSUPPORTED

SOURCES = MappingProxyType(
    {
        "counters": "show ap debug counters",
        "lldp": "show ap lldp neighbors",
        "crash": "show ap debug crash-info",
        "system": "show ap debug system-status",
        "power": "show ap power-mgmt-statistics",
    }
)
_FIELDS = {
    "counters": {
        "Reboots": "reboots",
        "Bootstraps": "bootstraps",
        "Total": "total",
        "Boots Sent": "sent",
        "Boots Acked": "acked",
        "Crash": "crash",
    },
    "lldp": {"Chassis ID": "chassis", "Port ID": "port"},
    "crash": {"Signature": "signature"},
    "system": {"Reason": "direct"},
    "power": {"Requested mW": "requested", "Supplied mW": "supplied", "Temperature C": "temperature"},
}
_REASON = frozenset(("power", "tunnel", "watchdog", "thermal", "control", "planned"))


def _typed(key, value):
    if key == "crash" and value in ("Y", "N"):
        return value == "Y"
    if key == "chassis" and MAC.fullmatch(value):
        return value.lower()
    if key == "port" and re.fullmatch(r"[A-Za-z0-9_./-]{1,48}", value):
        return value
    if key == "signature" and value in ("kernel", "watchdog", "firmware"):
        return value
    if key == "direct" and value in _REASON:
        return value
    if key == "temperature" and re.fullmatch(r"-?[0-9]{1,3}", value):
        return int(value)
    if key in ("requested", "supplied", "reboots", "bootstraps", "total", "sent", "acked"):
        if re.fullmatch(r"[0-9]{1,20}", value) and int(value) < 2**64:
            return int(value)
    raise ValueError("unsupported_value")


def parse(key, target, raw, pages=1):
    """Fail closed on ambiguous identity, missing fields or unrecognized text."""
    if (
        key not in SOURCES
        or not isinstance(target, str)
        or not AP.fullmatch(target)
        or type(pages) is not int
        or not 1 <= pages <= 1000
        or not isinstance(raw, str)
        or len(raw.encode("utf-8")) > 128_000
    ):
        raise ValueError("invalid_envelope")
    body = sanitize_cli_output(raw)
    if DENIED.search(body):
        raise PermissionError("denied")
    if UNSUPPORTED.search(body):
        raise NotImplementedError("unsupported")
    lines = [s.strip() for s in body.splitlines() if s.strip()]
    fields = _FIELDS[key]
    if len(lines) != len(fields) + 1 or lines[0] != f"AP: {target}":
        raise ValueError("binding_or_layout")
    result = {}
    for line in lines[1:]:
        label, sep, value = line.partition(":")
        name = fields.get(label)
        if not name or not sep or name in result:
            raise ValueError("ambiguous_field")
        result[name] = _typed(name, value.strip())
    return result


def valid_target(row):
    try:
        binding_from_physical_id(row["uid"])
        return (
            row["uid"].rsplit(":", 6)[0] == row["site"]
            and isinstance(row.get("name"), str)
            and AP.fullmatch(row["name"]) is not None
        )
    except (KeyError, ValueError):
        return False


def binding(context, row, now):
    """Validate both current worker outcomes, not just a caller-supplied target."""
    if (
        not valid_target(row)
        or context.get("site") != row["site"]
        or not row.get("controller")
        or context.get("controller") != row["controller"]
        or context.get("role") != "WLC_VERIFIED"
        or context.get("trusted") is not True
        or context.get("peer_complete") is not True
    ):
        return None
    worker = context["worker"]
    target = row["name"]
    if current_ap_binding(worker, target, now) != binding_from_physical_id(row["uid"]):
        return None
    active = worker.latest["show ap active details"]
    inventory = worker.latest["show ap database long"]
    roles = next(a["roles"] for a in active.data if a["name"] == target)
    if roles != "A" and not (isinstance(roles, (tuple, list, set, frozenset)) and "A" in roles):
        return None
    if (
        getattr(worker, "controller", row["controller"]) != row["controller"]
        or not 0 <= now - active.observed_at <= 150
        or not 0 <= now - inventory.observed_at <= 660
        or not row.get("ip")
        or not any(a["name"] == target and a["ip"] == row["ip"] for a in active.data)
    ):
        return None
    return row["uid"], target, row["ip"], row["controller"], worker.generation


def guard(context, now):
    cpu = context.get("cpu")
    stamp = context.get("cpu_at")
    if (
        type(cpu) not in (int, float)
        or not 0 <= cpu < 70
        or context.get("protected") is not False
        or type(stamp) not in (int, float)
        or not 0 <= now - stamp <= 90
    ):
        return "cpu_protection"
    if (
        context.get("slot") is not True
        or context.get("budget") is not True
        or context.get("basic_due") is not False
    ):
        return "collection_priority"
    return ""


def permission(context, key, mode):
    if key not in SOURCES or key not in context.get("approved", ()):
        return "not_approved"
    if key == "system" and (mode != "manual" or context.get("support_case") is not True):
        return "not_approved"
    if key == "power":
        version = re.fullmatch(r"8\.([0-9]{1,2})(?:\.[0-9]+)*", str(context.get("aos")))
        model = re.fullmatch(r"(?:AP-)?5[35][0-9]", str(context.get("model")))
        if not version or int(version[1]) < 6 or not model:
            return "unsupported"
    return ""


def causes(row, evidence=None):
    """Only agreeing direct + independent evidence raises confidence."""
    e = evidence or {}
    db, active = row.get("db_flags") or "", row.get("active_flags") or ""
    direct = e.get("direct")
    cues = []

    def cue(code, category, facts, check):
        facts = [label for label, present in facts if present]
        if facts:
            confirmed = direct == code and not e.get("conflict")
            cues.append(
                dict(
                    code=code,
                    category=category,
                    fact=" · ".join(facts),
                    confidence="높음" if confirmed else "보통",
                    missing="" if confirmed else "직접 사유와 독립 근거 대조",
                    next=check,
                )
            )

    cue(
        "power",
        "전원·PoE",
        (
            ("DB r", "r" in db),
            ("Active p", "p" in active),
            ("공급 전력 부족", e.get("requested", 0) > e.get("supplied", 0) and "supplied" in e),
        ),
        "해당 시각 스위치의 전력 제한과 전원 단절 기록 비교",
    )
    cue(
        "tunnel",
        "유선 업링크·터널",
        (
            ("포트 상태 변화", e.get("port_change")),
            ("링크 오류 증가", e.get("link_errors")),
            ("터널 이상", e.get("heartbeat")),
        ),
        "링크 및 터널 이력 대조",
    )
    cue(
        "watchdog",
        "커널·펌웨어·워치독",
        (("Crash", e.get("crash") or row.get("new_crash")), ("서명", e.get("signature"))),
        "동일 버전과 서명 반복 확인 후 기술지원 기록 비교",
    )
    cue(
        "thermal",
        "온도·하드웨어",
        (("DB T/t", bool(set(db) & set("Tt"))), ("열 보호", e.get("thermal"))),
        "현장 냉각 상태와 과열 기록 대조",
    )
    cue(
        "control",
        "AP 인증·제어 경로·클러스터",
        (("DB F", "F" in db), ("담당 변경", row.get("moved"))),
        "AP 802.1X와 사용자 인증을 구분하고 담당 변경 확인",
    )
    cue(
        "planned",
        "계획 작업·관리자 조치",
        (
            (
                "작업 기록",
                row.get("exclusion")
                in ("MAINTENANCE_MODE", "PLANNED_UPGRADE", "ADMIN_INITIATED_REBOOT"),
            ),
        ),
        "승인 범위와 종료 후 복귀 확인",
    )
    if not cues or e.get("conflict") or (direct and not any(c["code"] == direct for c in cues)):
        return [
            dict(
                code="UNKNOWN_REBOOT_REASON",
                category="원인 미확인",
                confidence="미확인",
                fact="단서 부족 또는 상충",
                missing="독립 근거",
                next="담당 변경·수집 공백부터 확인",
            )
        ]
    return cues
