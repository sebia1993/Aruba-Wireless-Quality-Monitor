# AWQM 화면 개편 v1.1 기준선

2026-12-16 · 단계 0 · 기준 커밋 `1c9152e10e1e135749f135f9eb0057c56bab6c08`과 v1.0.44 태그의 파일 트리는 `f1e559f4f054ef9de7e1d6b2a830f82d2893d0dd`로 같다. 이전 릴리스 후보 검증은 새 후보에 승계하지 않는다.

## 실행으로 확인한 현상

macOS arm64, Python 3.13.18, Playwright 1.65.2 Chromium, 임시 프로필과 합성 장비만 사용했다.

* `tools.browser_device_validation.server`에 미등록 상태와 WLC 7대 등록 후 수집 상태를 순서대로 입력했다. 두 경우 모두 상단에 ‘점검 시작’이 나타났다. 수집 중에 #overview-start도 보였고 #cards에 7개 카드가 있었다. 기존 모의 트레이에는 이름이 누락되어 새 카드가 ID로만 나타났다.
* 높이 580px, 스크롤 0·25·50·75·100%에서 제목과 화면에 보이는 KPI 또는 WLC 카드 경계를 비교했다. 360·768·1280px 너비 순으로 한 번에 가린 최대 개수는 종합 현황 1·1·3, NOC 상세 1·2·0이었다. NOC는 전체 화면 진입 거부 시의 대체 화면에서 측정했다. 두 화면의 고정 규칙을 함께 조정한다.
* `python -m tools.ui3_navigation`에서 WLC 2대, 화면 복귀·키보드·이전 링크·세션 만료·추가 SSH 0회가 통과했다. 새 탐색 구성에서도 이 범위를 유지한다.
* 핵심 5개 모듈 47건 중 Service 권한 시험 1건에서 client_surge_reference가 누락됐다. 이 호스트에서 127.0.0.1의 역방향 이름 조회에 35초가 걸렸다. 합성 서버의 해당 이름만 localhost로 고정한 대조군은 단독 0.55초에 통과했다. 만료 판정은 변경하지 않는다. 임시 폴더는 심볼릭 링크 없는 경로를 사용했다.
* 위 대조 조건에서 아래 회귀 모듈 14개 99건이 3.019초에 통과했다. 오류·실패·건너뜀은 0건이다. Windows 결과와 실장비 근거는 포함하지 않는다.

```text
test_mm_collection test_observations_hub test_ap_filtered_statistics test_ui3_shell
test_v15_stage4 test_operator_private_bookmark test_operator_filter_presets
test_portable_settings_backup test_incidents test_s09_incidents_and_manual_investigation
test_auth test_report_session_scope test_local_observation_filters test_ap_stability_store
```

## 소스에서 확인한 경로와 다음 단계의 비교값

아래 표의 인수 조건은 변경 후 확인할 값이다. 위에서 따로 기록한 현상 외에는 기존 제품의 화면 재현 결과로 간주하지 않는다. JS 파일은 awqm/static 아래에 있다.

| REQ / 작업 | 기준 경로와 보존할 기능 | 합성 입력과 비교값 |
|---|---|---|
| 01 / 01 | device_web.py header_control → devices.js → v15-panels.js. 계정 저장과 장비별 제어 분리 | / 및 /devices, 등록 0·7대, 연속 클릭 1회, 중지 확인, 탭 종료 후 수집 유지 |
| 02 / 06 | device_monitor.py의 최초 배정과 시도, unified.js의 카드와 명령 창 | 활성 7개에서 5→6→7, 메모리 끄면 분모 6, 지연·보호·실패·재시작·시계 역행 |
| 03 / 02 | diagnostic.js의 화면 옵션과 바로가기, 개인 열 설정 | 저장과 취소 후 원래 표와 초점 복귀, Ctrl/Cmd+K 통과 |
| 04 / 03 | showOperatorDisplay가 고정 버튼에 의존 | 실패·같은 게시 시각에는 경고 유지, 새 관측에 해제 |
| 05 / 07 | _observation_status와 tray_status.py에서 무선 명령 기준 사용 | MM CPU만, 메모리 끔·거부, 역할 충돌, 복수 VRID 및 정상 BACKUP. 선택 수집 기본 꺼짐 |
| 06 / 04 | /api/interests, 임시 목록과 계정별 저장 목록 | 9번째 대상 해제·복원, 사용자 전환, 20개 한도 |
| 07 / 08 | unified.js에서 순위를 다시 정렬, cluster.py 멤버십 120초와 표시 360초 | 60·120·300초 전환, 리더·경고 변화에도 자리 유지, 오래된 값 판정 제외 |
| 08 / 09 | operatorOverviewPanel과 .operator-summary의 후보·메모·관심 경로 | 관측 3/4, 미확인 1. 위험 후보 0건은 전체 정상 근거로 사용하지 않음 |
| 09 / 10 | actions.hourly와 RF 보고서·피크·분포·주간 비교 | 47/60 평가 보류, 48/60 최소 충족. 탭별 지연 조회, 결측과 0 구별 |
| 10 / 05 | unified.css의 화면별 sticky 규칙 | 3개 너비, 확대, 스크롤, NOC 수동·15·30초와 키오스크 복귀 |
| 11 / 11 | operations_queries.py에서 AP·상세·SSID의 controller, Radio의 rf_group | A 4대·B 2대, 단독·MM·미확인, 동명·이동 AP. 교집합 적용 후 총계와 내보내기 비교 |
| 12 / 12 | diagnostic.js에서 AP·Radio·SSID 탭 분리, desktop_operations.py의 focus_id | 여러 AP의 동일 SSID·BSS 역검색, 정상 AP 집중 관측 시작·메모·종료 |
| 13 / 13 | devices.js와 local-capture.js의 저장 경고, 회차 고정 원문과 세션 검사 | 저장 실패·재개, 회차 만료 및 계정 변경 뒤 차단, 보이는 버튼으로 복귀 |
| 14 / 13 | filteredApStatistics와 선택 도구 결합, 응답의 filtered_statistics 유지 | 0·1·2·다수 선택, 정확히 두 대 비교, 고정·CSV 직전 선택 재확인 |
| 15 / 14 | observations_view.py의 long_down은 0초부터, 기존 설명은 1시간 | 0·3599·3600초, 11건 이상에서 보고와 고유 AP 분리 |
| 16 / 15 | aos8.py 연결 행을 device_monitor.py에서 집계, 기존 서비스 관리자 이력 별도 | 완전 MAC 일치, 로밍, 만료·폐기, 거부 0개·승인 최대 1개. 29·30·180·181초와 99·100회, 150/1000=15% |
| 17 / 16 | diagnostic.js 사건 선택 첫 50대, 두 Hang 원장과 가용성·집중 관측 | 51·2000번째와 과거 AP, 단일 AP 사건 2건, 부분 실패. 수동 조사 50 Radio 한도 별도 유지 |

## 호환성과 검증

Desktop은 로컬 출처와 세션을 확인한다. Service 운영자는 읽기 권한과 기존 사건 처리 범위, 관리자는 기존 수집 일시정지·재개와 관리 이력을 유지한다. NOC·키오스크는 수집 제어와 민감한 자료를 숨긴다. 미확인 소속을 단독으로 간주하지 않는다.

기존 ap·physical·radios·ssids·client·wlc·rf-cluster 경로의 유효 범위와 정렬, 개인 북마크의 계정 경계를 유지한다. 장애 공유 링크는 current·history만 받는다. 이전 내부 탭은 현재 또는 이력의 유형별 보기로 연결한다. 만료된 대상은 다시 선택하도록 하고 링크로 조사를 실행하지 않는다.

단계별 T-17은 선택 기능 시험과 회귀 시험을 함께 기록한다. 최종 후보에서는 AP 2,000대와 Radio 4,000대의 화면 완료 시간을 30회 이상 측정하고 24시간 안정성 결과를 구분한다. 같은 커밋·같은 시도의 Windows 전체 작업 6개, 후보 영수증, 설치 파일 해시와 공개 다운로드를 확인한다. 실제 장비는 FIELD_UNVERIFIED로 남긴다.
