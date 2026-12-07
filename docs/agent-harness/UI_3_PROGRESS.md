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
