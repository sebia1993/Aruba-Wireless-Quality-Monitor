# AWQM UI 2.0 통합 관제

## 출발점과 운영 흐름

`feature/ui-2.0-unified-operations`의 기준은 2026-12-03에 원격에서 확인한 main `ab7555d6e1144da42b44a7adc7c88d1ce9f81dd5`다. 정식 v1.0.18 태그의 제품 SHA는 `a2730f2b5847714df7c186c7918077166207c6fd`이며 GitHub 공개 자산과 Windows 검증을 확인했다. [기준 릴리스](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/releases/tag/v1.0.18) · [검증 실행](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/47085129947)

사용자는 AWQM을 실행하고 장비 설정에서 계정·WLC를 등록하여 명시적으로 점검을 시작한다. 같은 화면에서 최근 관측, 저장 이력, 분석 및 보고서로 이동한다. 브라우저나 관리 창을 닫는 동작은 앱 수집의 중지 신호가 아니다. 앱 종료 시 앱 소유 수집만 정리한다. 로그오프 뒤에도 수집할 필요가 있을 때 관리자가 기존 등록·인증 절차로 Windows 서비스를 선택한다.

## 단계 0에서 대조한 계약

| 경로 | 구현 시 보존할 계약 |
|---|---|
| `device_monitor.py`, `collection_owner.py` | 사용자 프로필·호스트 키 검사, 컨트롤러당 직렬 SSH, CPU 보호와 기본 Radio 60초, 최근 캡처의 수명, Windows 전역 소유권 |
| `service_runtime.py`, `engine.py`, `quality_ledger.py` | 서비스의 병합·저장·품질 판정 경로를 사용자 호스트도 사용한다. 현장 승인과 시각·물리 식별이 없으면 평가를 보류한다. |
| `storage.py`, `device_profiles.py`, `service_config.py` | 프로필·DPAPI 및 진단 이력은 서로 다른 저장소다. 사용자 데이터는 사용자 계정 범위, 서비스 데이터는 보호된 ProgramData 범위에서 읽고 쓴다. |
| `desktop_web.py`, `diagnostic_web.py` | 공통 조회는 같은 의미의 결과를 제공한다. 로컬은 loopback + 정확한 Host·Origin·세션 토큰, 원격은 기존 TLS·개인 계정·역할·CSRF·감사를 통과해야 한다. |
| `diagnostic_view.py`, `diagnostic_exports.py`, `local_capture.py` | 페이지의 행 수와 전체 집계를 구별한다. 이력·보고서·Incident 및 최근 원문의 저장·권한·보유 기간은 각각 기존 계약을 따른다. |
| 디자인 부록 | UTF-8 HTML 시안의 SHA-256은 `45e78e994f836057901a0239cc1e311b902195f23ba28ec2993b4bddfa3307a0`이다. 디자인·화면 전환을 참조하며 운영 수치와 갱신 주기는 실제 데이터 경로에서 결정한다. |

## 저장과 이전

사용자 프로필 파일은 `%LOCALAPPDATA%\AWQM\desktop\devices.sqlite3`, 사용자 진단 이력은 그 옆 `data` 디렉터리, 서비스 이력은 `%ProgramData%\AWQM\data`에 둔다. 설치 디렉터리는 데이터 경로와 별개다. 기존 프로필을 이력으로 변환하거나 서비스 DB를 사용자 경로로 자동 복사하지 않는다. 첫 유효 관측 이전의 이력은 빈 상태다. 계정 경계 간 이력이 필요하면 관리자가 백업·무결성·신뢰 경로·ACL·스키마·중복·롤백을 검증하는 별도의 승인된 이전 절차가 필요하다. 비밀번호 및 DPAPI 보호 자료를 계정 간 복제하지 않는다.

현재 검증 진행 상황은 실제 후보와 실행 증거를 기준으로 별도로 기록한다.
