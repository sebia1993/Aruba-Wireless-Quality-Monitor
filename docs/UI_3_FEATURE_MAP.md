# UI 3.0 기능 추적과 검증 계획

기준 122e139b95295c9047fef61fd1e43f730c389598 (1.0.27). 세부 동작과 제한은 [원본 지시서](agent-harness/AWQM_UI_3.0_REDESIGN_INSTRUCTION_v1.1.0_KO.md), 시험 입력은 [기능 맵](agent-harness/FEATURE_MAP.md)을 따른다. 각 행의 검증 상태는 [원장](agent-harness/UI_3_PROGRESS.md)에 기록한다.

|기존 경로·기능|새 위치와 구현 지점|권한·보존 계약|회귀 시험|
|---|---|---|---|
|overview, /api/operations/overview, 부하·추세·분포|종합 현황 · unified.js|등록 장비 고정, 범위 집계와 게시 시각, 미수집 구분|T01–06, test_cluster_fixed_cards, test_client_count_aggregation|
|noc, 갱신 일시 중지|종합 현황 → NOC 모드|공통 스냅샷, 수집 소유권 유지|T07, T16–19, ui2_browser_validation|
|results, interest, 전역 조건|헤더 검색·관심 대상, diagnostic.js|계정별 목록, 관리자 전용 IP·그룹, 늦은 응답 폐기|T07–09, test_global_search, test_interest_ui_race|
|observations WLC, AP physical, radios, ssids, client|실시간 관측 동급 5탭 · /api/observations/*|정확 SSID, 미확인·6 GHz, 페이지 상한, masking 유지|T08–10, test_observations_hub, browser_observation_filters|
|장비·AP·Radio·단말·장애 바로가기, 상세 URL|공통 드로어 → 전체 분석, 기존 상세 링크|대상·과거 시점·세션 경계, 원문 자동 대체 없음|T06–09, T12–14, browser_validation|
|incidents 현재 이상·이력·수동 조사|장애 관리 · 기존 시계열과 검증 이력|관리자·운영자 범위, 예약·취소·중복·보호, 미승인 표시|T12–13, test_incident_as_of, test_local_manual_jobs|
|보고서 및 복사|상세 → HTML/CSV·주간 요약|기준 시각·마스킹·감사, 운영자 입력 분리|T12, T16, T22, test_incident_reports|
|진단 바로가기·명령 결과|수집 진단 → WLC·명령별 조회|서비스 원문 제한, 로컬 캡처 고정, BSS 불일치 보존|T13–16, browser_bss_totals, capture_presentation_validation|
|settings, /devices, 트레이|환경 설정 → 장비·그룹·계정|로컬 공통 SSH·DPAPI·키 신뢰, 서비스 호스트 승인 구성|T05, T07, T15, browser_device_validation|
|operations, Windows 서비스·업데이트|환경 설정 → 수집·데이터·고급|서비스 소유권·재인증, 백업·복구·보존|T15, T20, installed-app, service-lifecycle|
|admin, 정책·감사·CL02·선택 이력·예약|환경 설정 → 고급|서비스 관리자, 운영자 본인 예약만, CSRF·세션 종료|T15, T22, browser_validation|
|테마·목록 표시|화면 설정 / 표 열 설정|프로필·사용자별 분리, 기존 명시 선택 유지|T10–11, T17–18, T21|
|오프라인 자산과 설치|기존 Windows 단일 설치 파일|웹 허용 목록, 트레이, 설치·업데이트·롤백, 의존성|T19–22, windows-build.yml 전체 6 jobs|

## 실행 순서

1. 기준선과 배포 정책을 확인하고 독립 HTML의 메뉴, 혼합 그룹, 상세, 분석, 설정과 CLI를 Chromium으로 조작한다.
2. 공통 셸과 WLC 표시, 그룹 설정을 결합한다. 잘못된 링크, 구성 역할과 관측 역할, 저장 실패를 먼저 시험한다.
3. 관측 탭·열과 심층 분석을 연결하고 계정 경계와 조회 경쟁을 검증한다.
4. 수집 진단, 환경 설정과 NOC를 연결한 후 기존 브라우저 도구로 실제 경로를 확인한다.
5. 차이 검토와 전체 회귀 후에만 후보를 고정한다. 동일 SHA·실행·시도에서 여섯 작업을 검증하고 qualified-release 수동 경로만 사용한다.

## 1.0.30 재검토에서 확인하는 세부 경로

[개별 22건과 재현 조건](UI_3_REVIEW.md)은 상단 기능군과 함께 사용한다. 아래의 브라우저 시험은 `python -m tools.<이름>`으로 실행한다.

|기존 동작|현재 조작과 보존 범위|검증 경로|
|---|---|---|
|상단 검색·이전 상세 링크·KPI|일반 뒤로 가기는 기존 맥락을 복원한다. KPI는 선택한 WLC만 넘기고 별도 검색·대역과 수동 조사 선택을 초기화한다.|ui3_navigation, ui2_browser_validation|
|그룹과 장비 등록|장비 삭제와 주소 재사용 시 이전 선택과 무효 그룹을 뺀다. 유효 그룹은 프로필과 함께 복원한다.|ui3_settings_validation, ui3_profile_rollback, standard-user-launch|
|상호 확인·보류·장비 자원|상세에서 피어 보고와 자체 역할을 비교한다. 마지막 확인 시점과 CPU 측정 시점은 독립적으로 만료된다.|test_ui3_topology, ui3_topology_validation|
|물리 AP와 미식별 출처|선택 WLC의 Radio로 대표 이름과 상세를 구성한다. 미식별 표의 출처와 AP 이름은 숨길 수 없다.|test_s09_incidents_and_manual_investigation, ui3_observation_regressions|
|SSID 분포·검색·합계 차이|상위 100개와 전체 건수를 구분한다. 전체 선택 목록에서 정확한 SSID를 선택한다. 상세 합계는 로컬 원문 권한으로 확인한다.|ui3_observation_regressions, browser_device_validation|
|사용자 열 변경 및 초기화|서로 다른 표의 변경은 합치고 같은 표는 마지막 저장을 적용한다. 기존 단일 객체 형식을 읽는다. 사용자 전환 후 이전 탭 쓰기를 막는다.|ui3_columns_validation, ui3_session_validation|
|장애 과거 시점·수동 조사·보고서|WLC 조건을 서버와 CSV·HTML에 전달한다. 과거 WLC 정보가 없는 집계는 현재 소속 기준이라는 제한을 명시한다.|test_incident_as_of, test_s09_incidents_and_manual_investigation, ui3_incident_diagnostics|
|진단과 WLC 상세 바로가기|일반 명령·멤버십·AP/단말 부하의 각 시도와 원문 회차를 대조한다. 현재 보고된 행과 다른 회차가 있으면 구분하고 사용자가 선택할 때만 전환한다.|ui3_incident_diagnostics, ui3_read_actions|
|로컬 데이터 관리|저장 경로·용량 추정 기준, 백업 주기·보존과 복구 절차를 표시한다. 수집 전에는 확인되지 않은 시각을 채워 넣지 않는다.|ui3_settings_validation, ui3_read_actions|
|서비스 데이터 관리|관리자만 기존 승인된 경로와 용량, 유지보수 및 선택 이력 용량을 조회한다. 운영자는 안내만 본다.|ui3_session_validation|
|관리자 감사·상태·CL02·선택 이력|고급 설정에서 이력 페이지·커서와 페이지별 내보내기를 유지한다. 세션을 교체하면 이전 결과와 열린 열 편집기를 지운다.|browser_validation, ui3_session_validation|
|예약·취소·수집 보호와 재인증|기존 서버의 권한·CSRF·재인증 조건을 유지한다. 세션을 확인하는 요청은 유휴 시간을 연장하지 않는다.|browser_validation, test_auth, ui3_session_validation|
|유지보수·서비스 복구|웹은 조회만 제공한다. 트레이와 기존 관리자 절차가 시작·중지·업데이트를 담당한다.|service-lifecycle, installed-app, standard-user-launch|
