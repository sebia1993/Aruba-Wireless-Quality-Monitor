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
