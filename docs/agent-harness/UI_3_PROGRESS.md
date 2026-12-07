# AWQM UI 3.0 공통 진행 원장

- [지시서 v1.1.0](AWQM_UI_3.0_REDESIGN_INSTRUCTION_v1.1.0_KO.md) · [기능 추적과 실행 순서](../UI_3_FEATURE_MAP.md)
- 전용 브랜치 `feature/ui-3.0-simplification`, 최초 main `122e139b95295c9047fef61fd1e43f730c389598` (1.0.27)
- 2026-12-07 12:38 KST Codex · 진행 중. 새 기록은 아래 시간순으로 추가한다. 마지막 동기화는 다음 기록 또는 원격 로그로 확인한다.
- 최초 조회에서 원격 브랜치·원장·해당 CI 없음. 기존 v1.0.28-rc.1은 별도 개선 브랜치 fbb8f8f. 정식 latest v1.0.21. 후보 미고정, NOT_PUBLISHED. main 병합, 정식 전환, 배포 메일, 사내 WLC 시험 제외.

|Phase|상태|증거와 다음 실행|
|---|---|---|
|0 기준선|VERIFIED|아래 환경 차이와 게시 정책, 기능 추적표 확인|
|1 시안|IN_PROGRESS|docs/design-previews/awqm-ui3-simplification.html을 로컬 Chromium에서 2개 크기 × 2개 테마로 검증|
|2 공통 셸·WLC|NOT_STARTED|T01–07, T11. diagnostic.html, diagnostic.js, unified.js, 장비 프로필 및 그룹 설정 경계|
|3 실시간·분석|NOT_STARTED|T08–13. renderObservationsHub, 공통 표, 상세 및 이력|
|4 진단·설정·NOC|NOT_STARTED|T07, T14–16. openDiagnostics, 장비 패널과 서비스 역할 검사|
|5 회귀|NOT_STARTED|T01–22. 전체 unittest, 브라우저·규모·독립 검토|
|6 Windows·게시|NOT_STARTED|후보 SHA, run/attempt, 6개 job, artifact·EXE 해시 및 다운로드 미확보|

## 재개와 검증 기록

- 12:38 KST Codex. 최초 원격 main과 지시서 일치. 이전 인계는 다른 작업이다. 50ca5340289e7321dce509a5f81fc82b28559fa1에서 지정 브랜치의 수동 preview만 허용했다. `python -m unittest discover -s tests -p test_qualified_release_policy.py` 변경 전 미허용 실패, 변경 후 8/8. 실제 dispatch와 게시 권한은 실행 시 확인한다.
- macOS Python 3.13.18 · Playwright 1.65.2 · Chromium 159.0.8154.6. `python -m unittest discover -s tests -v` 기준선의 기본 임시 경로가 심볼릭 링크라 경로 보호 정책으로 실패했다. 실경로 TMPDIR 재실행에서 1,131건 중 1,077 성공, 15개 저장 공간 보호 오류, Windows 39 제외. 시스템 여유 공간 약 3.5%. 제품 임계값 변경 없음.
- 기준 main 합성 4 WLC / 2,000 AP / 4,000 Radio. 로컬 진단 저장소의 디스크 여유만 100/500 GiB 모의. 수집 슬롯 중앙 1.1820초, P95 1.5092초, 검색 16회 화면 P95 64.6ms, 분석 API 21회 P95 36.5ms. SSH 세션 4, 명령 36으로 탐색 전후 동일. 반복 측정과 무결성·장시간 시험은 Phase 5에서 수행한다.
- 다음 세션은 원격 HEAD와 이 파일의 마지막 항목, HANDOFF, CI 및 릴리스를 먼저 대조한다. 현장 시험은 FIELD_UNVERIFIED / WINDOWS_TRAY_UNVERIFIED.

- 2026-12-07 12:40 KST Codex · 동기화 확인 77a1d64, Phase 1 VERIFIED (d362c9bc7ff9ef1b8e8fabb3dc95692e64f451a0). [시안](../design-previews/awqm-ui3-simplification.html) file:// Chromium 159, 1366×768 및 1920×1080 × dark/light 4/4. 6가지 그룹 조합, 드로어·전체 분석, NOC, 메뉴·탭과 열 숨김, 페이지 오류·외부 요청 0. [합성 화면](../ui3-screens/). 시안의 상태·추세는 합성이며 제품과 분리한다.
- 기준 122e139 격리 Git 작업 트리에서 LocalDiagnostics의 usage 인자만 100/500 GiB로 모의하고 동일 unittest 재실행. 1,131 중 1,092 성공, 오류·실패 0, Windows 39 제외. Git 정보 없는 archive에서는 후보 영수증 시험이 별도로 실패하므로 Git checkout에서 실행한다.
- Phase 2 IN_PROGRESS. 다음 변경은 diagnostic.html의 메뉴 5개, diagnostic.js의 이전 경로·선택 복구, unified.js의 등록 WLC 그룹과 상세, HA 설정 시험이다. 후보·CI 미시작.

### 2026-12-07 12:50 KST · Codex · 진행 중

마지막 원격 대조 14ab8f3913cc0615910a05be372d7c4e767f2c8b. 전용 브랜치에서만 작업했다. 통합 구현은 의존하는 화면·탭·설정이 동시에 로드되므로 하나의 셸 커밋으로 묶었다.

|단계|상태|구현·증거|남은 확인|
|---|---|---|---|
|2 / T01–07·T11|IMPLEMENTED|c86f9a3acfb20148412a0f75d12724d78e618124 설정·권한, 8c1a8be5f49a21671c0e901b652b6068058796db 셸·그룹. 합성 배치 96개와 그룹 설정 CRUD 검사. b7ebb9866c50e22d5b788848fc54ff97f830d0ae SSH 인증 성공과 연결 종료 구분, 관련 unittest 21/21|최종 SHA 회귀|
|3 / T08–13|IMPLEMENTED|8c1a8be 관측 5탭·열·장애 전체 분석. Chromium에서 이전 요청 지연, 사용자 분리와 재실행 검사|서버·브라우저 전체 검증|
|4 / T07·T14–16|IMPLEMENTED|8c1a8be 진단·고정 CLI 단계·설정·NOC, 9d895facc77b32cd963357fc7f4e760144eeafc8 범위·포커스·만료·갱신 보완|설치본·서비스 게이트|
|5 / T01–22|IN_PROGRESS|fffe5be67641e026f02518e29a905a0fb5dd31d0 브라우저 검증 도구 및 Windows browser-ui 연결. UI 2 기존 7메뉴 검사 실패 후 5개 주 메뉴와 3개 이동 경로를 각각 검사. ui2_browser_validation 실제 12조합 통과. 설치본 T20 대기|전체 unittest, 통합 브라우저·성능·보안 증거 정리|
|6|NOT_STARTED|정식 v1.0.21, 다른 작업의 v1.0.28-rc.1 확인. v1.0.29-rc.1 미사용|버전·노트·후보 고정 전. NOT_PUBLISHED|

독립 검토에서 확인한 세션 만료 후 범위·저장 위치 잔류, 관측·진단 및 카드의 WLC 선택 불일치, 마지막 장비 삭제 후 선택지 잔류, 자동 갱신 중 카드·열 설정 포커스 유실, 범위 변경 후 상세 잔류, 로컬 관측 자동 갱신 누락을 수정했다. 합성 Chromium에서 각각 재확인했다. 다음은 `python -m tools.ui3_navigation`, `python -m tools.ui3_read_actions`, `python -m tools.ui3_performance --cycles 120 --soak-seconds 130` 및 전체 검증 보고를 대조하고 후보를 고정하는 작업이다. 실장비·Windows 11 인수는 미실행.

### 2026-12-07 12:54 KST · Codex · 후보 고정

마지막 원격 대조 f913dd76c6b9c1740b24d6793da2e000932eeede. Phase 0–4 구현 및 로컬 검증 완료. Phase 5 로컬 검증 완료, 설치본 T20–22와 Windows 부하·보안은 Phase 6으로 이어진다. [검증표 T01–22](../UI_3_VALIDATION.md)와 [성능 비교](../UI_3_PERFORMANCE.md), [운영 안내](../UI_3_OPERATIONS.md), [릴리스 노트](../releases/v1.0.29-rc.1.md)를 추가했다. 통합 fffe5be에서 unittest 1,112 성공, 39 Windows 제외, 0 실패·오류. 합성 12,000건 누락·중복 0, 탐색 SSH 추가 0.

Phase 6 IN_PROGRESS · NOT_PUBLISHED. 1.0.29, v1.0.29-rc.1 태그·릴리스 미사용을 확인했다. 이 항목이 추가된 커밋을 후보로 고정하고 origin과 일치하는지 확인한 뒤 windows-build.yml을 수동 실행한다. 실행 중 별도 푸시는 하지 않는다. 교대 시 동일 SHA의 run 및 태그부터 확인해 중복 dispatch를 방지한다. Windows 11 및 현장 미검증 유지.
