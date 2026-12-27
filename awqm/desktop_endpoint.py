"""Read-only compatibility check. Never connect to, change or start a legacy installation."""

LEGACY_REGISTRATION = r"SYSTEM\CurrentControlSet\Services\AWQM"


def legacy_installation_notice(registry=None):
    if registry is None:
        import winreg as registry
    try:
        with registry.OpenKey(registry.HKEY_LOCAL_MACHINE, LEGACY_REGISTRATION, 0,
                              registry.KEY_READ | registry.KEY_WOW64_64KEY):
            return ("이 PC에 구버전 AWQM 서비스가 등록되어 있습니다. 중복 수집을 막기 위해 "
                    "실행을 중단했습니다. 관리자에게 기존 서비스 등록 해제를 요청한 후 다시 실행하세요. "
                    "기존 데이터는 변경하지 않았습니다.")
    except FileNotFoundError:
        return None
    except OSError:
        return "기존 AWQM 설치 상태를 확인하지 못했습니다. 관리자에게 확인한 뒤 다시 실행하세요."
