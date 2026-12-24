"""Native stopped-Desktop recovery admission before opening observation stores.

Only an already protected interrupted intent can be reviewed here. The UI
never supplies a path, a date range or arbitrary SQL; it cannot retry DELETE
or restore a different backup. Cancel and ambiguity keep the startup fence.
"""
from datetime import datetime,timedelta,timezone
from secrets import token_hex
import sys

from .manual_history_raw_candidate import require_raw_candidate_startup_clear
from .manual_history_plan import PlanRejected


_TITLE="AWQM 이전 수집 이력 정리 확인"
_UNCONFIRMED=("이전 정리 결과를 확인할 수 없습니다. AWQM 수집을 시작하지 않습니다. "
              "원본과 기존 백업을 임의로 삭제하거나 덮어쓰지 마세요.")


def review_startup_raw_recovery(state, *, ask, tell):
    try:
        require_raw_candidate_startup_clear(state)
        return True
    except PlanRejected:
        pass
    if sys.platform!="win32":
        return False

    from .desktop_app import service_state
    from .windows_security import current_sid
    from .windows_raw_coordinator import discover_protected_raw_recovery,recover_protected_windows_raw_candidate
    from .manual_history_backup_choice import _observe
    from .manual_history_raw_candidate import encode_raw_phase

    nonce=token_hex(32)
    active=True
    sid=None

    def quiescent():
        return (active and sid is not None and current_sid()==sid
                and service_state() in ("missing","stopped"))

    def owner():
        return nonce if active else None

    def discover():
        intent,saved,stage=discover_protected_raw_recovery(
            state=state,expected_sid=sid,owner=owner,quiescent=quiescent)
        encode_raw_phase(intent,"prepared")
        observed=_observe(saved)
        if (observed.folder!=saved or observed.identity!=intent.backup_id
                or observed.manifest[1]!=intent.backup_digest or not quiescent()):
            raise PlanRejected("startup saved point changed")
        return intent,saved,stage,observed.created

    try:
        sid=current_sid()
        if not quiescent():
            tell("AWQM 서비스 또는 수집 환경의 안전한 중지 상태를 확인할 수 없습니다. "+_UNCONFIRMED)
            return False
        if ask("이전 수집 이력 정리가 끝났는지 확인되지 않았습니다. 정리 대상과 기존 백업을 "
               "읽기 전용으로 확인할까요? 취소하면 수집을 시작하지 않습니다.") is not True:
            return False
        intent,saved,stage,created=discover()
        stamp=datetime.fromisoformat(created).astimezone(timezone(timedelta(hours=9)))
        days=", ".join(f"{t.day[:4]}-{t.day[4:6]}-{t.day[6:]}" for t in intent.targets)
        text=("이전 정리 대상: "+days+"\n"
              + "검증된 기존 백업 시각: "+stamp.strftime("%Y-%m-%d %H:%M:%S")+" KST\n\n"
              + "기존 작업의 반영 여부를 다시 확인하고, 검증된 경우 저장 방식과 완료 기록만 정리합니다. "
              + "삭제를 다시 실행하지 않으며 다른 백업으로 복원하지 않습니다.\n"
              + "이 작업을 별도로 승인하시겠습니까? 취소하면 수집이 중지된 상태로 남습니다.")
        if ask(text) is not True:
            return False
        if discover()!=(intent,saved,stage,created):
            raise PlanRejected("startup recovery review changed")
        outcome=recover_protected_windows_raw_candidate(intent,state=state,backup=saved,
                    expected_sid=sid,owner=owner,quiescent=quiescent,approved=True)
        if outcome not in ("committed","rolled_back") or not quiescent():
            raise PlanRejected("startup recovery result unavailable")
        require_raw_candidate_startup_clear(state)
        tell("기존 이력 정리가 반영된 상태임을 확인했습니다." if outcome=="committed" else
             "기존 이력 정리가 반영되지 않은 상태임을 확인했습니다.")
        return True
    except Exception:
        # Fail closed at this native startup boundary; never start DeviceWeb
        # on an incomplete/unknown result or automatically retry the writer.
        tell(_UNCONFIRMED)
        return False
    finally:
        active=False


def native_startup_raw_recovery(state):
    """One native prompt pair, default No. Caller holds the Desktop mutex."""
    import win32con as c
    import win32gui as g
    def ask(text):
        return g.MessageBox(0,text,_TITLE,c.MB_YESNO|c.MB_DEFBUTTON2|c.MB_ICONWARNING)==c.IDYES
    def tell(text):
        g.MessageBox(0,text,_TITLE,c.MB_OK|c.MB_ICONINFORMATION)
    return review_startup_raw_recovery(state,ask=ask,tell=tell)
