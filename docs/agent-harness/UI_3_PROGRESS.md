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

### 2026-12-07 13:10 KST · Codex · 전체 완료 · 교대 가능

**PUBLISHED_VERIFIED** · 직전 원격 HEAD 및 검증한 제품 1.0.29의 SHA는 `f0e64fc88737c465b6961db9057b8f92c907f117`다. 아래 결과를 포함하는 후속 커밋은 문서와 합성 화면만 변경한다. 이 파일의 최신 Git 커밋이 마지막 원격 인계 지점이다. 위의 진행 중·미게시 기록은 해당 시각의 이력이다.

|Phase|상태|근거|
|---|---|---|
|0|VERIFIED|main 122e139 · 기준판과 배포 정책 50ca534 · [기능 추적표](../UI_3_FEATURE_MAP.md)|
|1|VERIFIED|d362c9b · [독립 HTML 시안](../design-previews/awqm-ui3-simplification.html) 4조합|
|2|VERIFIED|c86f9a3, 8c1a8be, b7ebb98 · T01–07·11. 설정 충돌·피어·역할, 96개 배치|
|3|VERIFIED|8c1a8be, 9d895fa · T08–13. 목록·범위·열·장애·증거 회귀|
|4|VERIFIED|8c1a8be, 9d895fa · T07·14–16. 원문·역할·NOC, 탐색 SSH 0|
|5|VERIFIED|fffe5be 및 후보 f0e64fc · [T01–22와 실제 명령·제한](../UI_3_VALIDATION.md), [후보 실측](../UI_3_PERFORMANCE.md)|
|6|VERIFIED|T19–22 · Windows 6/6, 설치·업데이트·서비스·감사 및 프리릴리스 재다운로드 완료|

[Windows 전체 검증](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/47745589998) 및 [게시 워크플로](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/47747181136) 모두 workflow_dispatch, attempt 1, 소스 `f0e64fc88737c465b6961db9057b8f92c907f117`에서 성공했다. [설치 파일 출처](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/47745589998/artifacts/16028526260) · [화면 증거](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/47745589998/artifacts/16028252021) · [각 job 및 해시 검증](../UI_3_VALIDATION.md). Windows unittest 1,150 성공, 1 제외, 실패·오류 0. Windows Server 자동 검증 범위다.

[v1.0.29-rc.1](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/releases/tag/v1.0.29-rc.1) · [AWQM.exe](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/releases/download/v1.0.29-rc.1/AWQM.exe) · 44,690,944바이트 · SHA-256 `c5fc85b2761035e2b57d11d25637a474af6b8ff04a214665ab4b06a43c1790cb`

**인계** · 승인 범위의 미완료 구현이나 재게시 작업은 없다. 다음 세션은 origin/feature/ui-3.0-simplification, 태그, 이 기록과 원격 실행을 대조한다. 본 인계 이후 제품이 변경되면 해당 SHA를 별도로 검증한다. main 병합·정식 전환·메일·별도 사이트 공개는 실행하지 않았다. 실제 WLC·AAA, 지표 승인, 72시간 연속 운영, 실제 Windows 11 트레이·DPI·로그오프·재부팅은 FIELD_UNVERIFIED / WINDOWS_TRAY_UNVERIFIED로 남는다.


## 2026-12-07 13:31 KST · Codex · REOPENED · Phase 2–5

소유자가 1.0.29 재검토 22건과 검증 사각지대 수정, 전용 브랜치 재검증과 새 프리릴리스를 승인했다. 기존 원격 3310bcb, main 122e139, 지시서 v1.1.0 및 이전 게시 기록을 대조했다. [22건 인수 조건](../UI_3_REVIEW.md). 5bfab02, 765b4ac, d3a557b에서 01·03·05–17·22를 통합했다. macOS Chromium 루프백에서 ui3_session_validation(관리자 CL02 20행 제거, 운영자 403, 쓰기 직전 쿠키 교체, 서버 폐기), ui3_columns_validation, ui3_settings_validation, ui3_navigation, ui3_topology_validation과 실제 이전 코드의 ui3_profile_rollback을 확인했다. ui3_read_actions의 라이트 앱/다크 OS 대비가 1.18에서 14.37로 바뀌었다. 9d8f7f9의 설치·왕복 시험은 Windows 대기 중이다.

다음은 02·04·18–21 장애·진단 통합, 독립 검토, 전체 회귀와 두 화면 장기 갱신, 1.0.30 버전 및 노트 고정, windows-build.yml 수동 실행과 자격 확인이다. 별도 숫자 버전은 이전 프리릴리스의 동일 버전 실행 경로를 피하기 위한 선택이다. 과거 1.0.29의 CI 근거는 신규 후보에 전용하지 않는다. main, latest, 메일은 승인 범위 밖이다.


## 2026-12-07 13:38 KST · Codex · Phase 5 확인 · Phase 6 후보 준비

[리뷰 22건](../UI_3_REVIEW.md) 구현 통합 완료. d01eae9·c173ea9 세션, f7fce83 요청량과 큐, c3e8cf7 0행 BSS·서비스 용량, b4c585f 과거 장애·수동 조사·원문·분석 복귀를 반영했다. 9aa02a2에 1.0.30과 릴리스 노트 및 세부 추적표가 있다. [재검증](../UI_3_VALIDATION.md)에서 macOS 전체 1,163건 중 1,124건 성공·39건 제외·실패 0, 실제 브라우저 회귀 통과. 새 후보에서 두 화면 장기 갱신과 동일 조건 성능 비교를 다시 수행한다.

다음 작업은 이 문서를 포함해 고정한 전용 브랜치 원격 HEAD에서 windows-build.yml workflow_dispatch의 SHA·6개 작업·동일 시도를 확인하고, 로컬 비교·설치 파일·출처 검사까지 성공하면 qualified-release.yml로 v1.0.30-rc.1을 게시하는 것이다. 후보 고정 후에는 원격 실행을 먼저 조회하고 게시·재다운로드 검증 전에는 HEAD를 이동하지 않는다. 기존 프리릴리스, main·latest는 유지한다.


## 2026-12-07 13:45 KST · Codex · Phase 5–6 재검증 · 후보 교체 · CI_PENDING

82a2573326d217c1b35c42dc0e1c36cb6b73b33c는 [47750737273](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/47750737273) browser-ui에서 수집 출처가 표시되지 않아 FAILED·STALE이다. 이 빌드의 게시·재사용을 금지한다. 별도로 macOS에서 관측→현황 전환 대기 초과가 1회 있었다. 최초 실패 원인은 미확정이다. Chromium에서 구조 진단 또는 편집기 요청을 각각 차단해 두 증상을 재현했다. 이제 구조 진단을 제공하지 못하면 안내와 함께 기본 수집 표를 보존하며, 편집기가 없으면 원문 요청을 차단하고 메뉴 이동을 유지한다. 루프백의 대기열을 24로 지정하고 처리 한도·시간 제한은 유지했다. 결함 주입 전 실패, 보완 후 browser_device_validation·ui3_incident_diagnostics·런타임 안정성 5건 통과.

다음은 이 기록을 포함한 전용 브랜치 새 HEAD로 전체 Windows 6개 작업과 로컬 검사를 재실행하는 것이다. 새 후보를 고정하고 해당 실행과 artifact만 판정한다. 모두 통과하면 v1.0.30-rc.1을 게시하고 재다운로드를 대조한다. 현장·Windows 셸 수동 확인은 별도다.

## 2026-12-07 14:17 KST · 작업 재개 · NOC 시험 확인

- 기준 `8b3f5f04db911cc9c1df82dabdf4afa3dc259ba1`의 [Windows #316](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/47751535335)은 5개 작업 성공, browser-ui 한 개 실패. 장시간 NOC 갱신 끝에서 `noc did not drain: 3 requests`. 실패 로그가 요청별 경로나 시작 시간을 남기지 않아 제품 요청 지연인지, 경계 이후 생긴 정상 폴링인지 아직 확정할 수 없다.
- 사용자 화면/운영 코드 불변. 검증에서 실행 중 수집과 화면 자동 폴링을 끄지 않고, 종료 기준점 전 요청들이 기존 5초 안에 모두 완료하는지 개별 추적한다. 이후 새 폴링도 전체 건수/동시 8개 한도와 10초 요청 상한 검사에 포함한다. 실제 지연은 API 경로와 대기 초(쿼리·토큰 없음)를 기록하고 실패한다.
- `test_ui3_request_probe.py` 합성 2건 통과 (정상 후속 폴링, 정리되지 않는 기존 요청 구분). 클라우드 Linux에서 Chromium 다운로드 경로가 열리지 않아 전체 브라우저 시험은 미실행. 다음은 동일 후보 SHA로 전체 Windows CI, 정확한 실패 증거 검토, 모두 통과한 경우에만 승인된 프리릴리스. main·정식 릴리스·메일 불변.

## 2026-12-07 14:38 KST · Phase 5–6 · Windows #317 실패 · NOT_PUBLISHED

- [Windows #317](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/47755397743)은 정확한 후보 `baf8ff24216a40ccad98fa401496526eb2a73eaa`에서 Windows 및 설치·일반사용자·서비스·의존성 5개 작업 통과, browser-ui 실패. NOC 진행 중 `/api/history` 한 건이 10.016초 미완료, 종료된 요청 중 최대 3.782초. 이전 5초 종료 경계 실패와 달리 이번 실패는 진행 중 요청 수명 판정이다.
- 이 로그만으로 DB·감사 저장·브라우저/전송 중 어느 단계가 지연됐는지는 확정할 수 없다. 합성 시험 내에서 이력 요청의 데스크톱 진입, 감사 기록, 조회·저장소 접근의 활성/최근 시간을 제한해서 기록한다. 값, 본문, 식별자, 토큰 및 예외 내용을 남기지 않는다. 운영 코드는 바꾸지 않았고, 10초 수명·5초 완료 대기·8개 동시 상한과 기존 통과 조건을 유지한다.
- 구간 관측과 개인정보 비기록 포함 합성 단위시험 2개 및 기존 요청 시험 2개 통과. #317 결과를 새 후보 자격으로 재사용하지 않는다. 정확한 후속 후보로 Windows 6개 작업을 모두 검증하고 통과해야 게시한다. 실장비·메일·main 작업 없음.

## 2026-12-07 15:04 KST · Phase 5–6 · 검증용 공개 게시 완료

- [Windows #318](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/47757871216) 시도 1의 6개 작업이 모두 같은 후보 `6347bdd42cc95a3bda100e03b4c1220cf8132d49`에서 통과했다. 브라우저 증거 `16032822964`의 관측·NOC를 각각 130초 이상 검증했다. 브라우저 오류 0, 최대 요청 수명 1.140초, 동시 3개, 수집 20,000개 중 누락·중복·저장 대기 0. 기준은 완화하지 않았다. #317 이력 지연은 재현되지 않았으며 원인은 미확정이다.
- [게시 #175](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/47760924165) 성공. [v1.0.30-rc.1](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/releases/tag/v1.0.30-rc.1)은 초안이 아닌 프리릴리스이고, 정확한 소스 태그와 [Windows x64 AWQM.exe](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/releases/download/v1.0.30-rc.1/AWQM.exe)를 확인했다. 공개 파일 44,712,448바이트를 다시 내려받아 후보 증거의 SHA-256 `2080ea49f35d67dbf80d8da0da41d577021f96aa2be57a21cb487dcd144d9887`과 일치함을 확인했다.
- 실장비·Windows 트레이 수동 확인은 미실행. 현장 NOC RF 이력 그래프 연속 갱신을 우선 확인한다. 정식 버전·main 병합·메일에는 변경이 없다.

## 2026-12-07 · 5개 메뉴 최종안 추가 구현 착수 · NOT_PUBLISHED

- 최종 MD/통합 HTML 동봉 자료의 범위로 착수했다. 원격 main `e1dc49ebc2a8427d75aeaab4d2e8d070858a81c2`, UI 시작 `42c06a4bc56d8cbe4fe5a8f7aaa8d917f6cd4561` (0 ahead/24 behind), 열린 대상 PR 없음. 등록된 프리릴리스 브랜치 `feature/ui-3.0-simplification`만 main 기준으로 fast-forward했다. 기존 작업 디렉터리는 변경하지 않았다.
- 재사용: 기존 다섯 메뉴·테마/열 설정·상세 드로어, NOC 그룹 고정/일시 정지/전체 화면, RF 클러스터 범위/이력/보고서, 수집 CLI 진단과 원문 접근 경계를 보존한다. v1.0.30-rc.1과 v1.0.32는 이전 작업의 증거로만 사용한다.
- 첫 단계: 실시간 메뉴의 초기 화면을 WLC가 아닌 Radio로 바꿨다. 로컬 기본/독립 주기 계산을 수집기와 조회 상태에 공유하고, 조회 전용 표·미리보기·유효 범위·취소를 추가했다. 서비스는 기존 스케줄러의 목표/유효 주기 및 상태를 현재 인증 범위에서 조회하며 입력 명령이나 별도 SSH를 수락하지 않는다. 단위 회귀 4건 및 JS 문법/차이 검사 통과. Windows 및 브라우저 인수 시험은 아직 미실행.
- 남은 차이: 로컬 부가·집중 대상의 실제 스케줄 상태; 종합 현황의 기간/대역 지표 및 한 줄 부하와 상세; 현재 RF 유효 후보와 동일 순위·동일 기준 링크, 그룹 이동 이력; 실시간 RF 이름·위치·정렬·집중 지정; 장애 관리의 AP 단위 상세 수집·상태·메모·종료 이력; WLC별 간결 진단·재시도와 단일 장비 예외 계정. 기존 근거와 인증·자격 경계를 재사용하며 샘플 데이터 자체를 제품에 넣지 않는다. 7개 인수 흐름을 브라우저와 합성 데이터로 확인하고 Windows 6개 작업을 고정된 최종 SHA에서 통과하기 전에는 프리릴리스를 발행하지 않는다. main·정식 릴리스·이메일에는 손대지 않는다.

### 최종 UI 2차 갭 반영 · 기능 브랜치 · NOT_PUBLISHED

- 종합 현황: WLC 구성 안에서 같은 그룹의 AP·단말 부하를 요약하고 한 개 표에서 Active/Standby와 분모·관측 시각을 대조한다. NOC는 요약만 남긴다. 서로 다른 멤버 구성·시각·출처의 집계는 섞지 않고, 동률·0대/비율 없음·미측정·AP 대체 근거를 구분한다. 명령·원문 진단은 수집 진단 경로에 남긴다.
- 5 GHz 기본, 2.4 GHz 전환을 노출하고 같은 대역을 범위 분석 링크에 넘긴다. 기존 클러스터 범위/태그 경계·다른 화면의 관측 대역·검색 범위와 별도로 동작한다. 현재/24시간 모든 RF 지표와 공통 후보 순위는 후속 구현이 남았다.
- 수집 진단: 상태별 WLC 개수와 확인 행 우선 정렬, 그룹 선택 및 해당 WLC로 이동, 공개 범위의 마지막 정상/연결 상태, 원문 선택 열람을 추가/정리했다. 로컬 장비 재수집은 해당 WLC의 기존 연결만 깨우며, 진행 중 요청을 중복하지 않는다. 끊긴 장비는 해당 장비 한 대만 기존 인증·키 검증으로 시작한다. 수집 중지/호스트 인계 보호, 권한 부족 명령, 현재 CPU 정책은 유지한다. 서비스 호스트의 WLC별 재시도 및 장비별 예외 계정은 미구현이다.
- 증거: 4+2 그룹 대조·동률·0·동시성/부하 대체 근거 Node 1건, 실제 합성 연결에서 재수집 격리 포함 DeviceMonitor 28건, 관측 허브 11건 통과. 브라우저 대역 전환 및 명령 진단 흐름을 Windows 검증 도구에 추가했으나 최종 브라우저/Windows는 아직 미실행.
- 다음 우선순위: 기존 RF 이력 스키마에는 사용률·단말만 있어 기간별 간섭률 서비스 Radio 지표 저장·집계의 호환 정책과 측정 시점별 그룹 귀속을 보완한다. 현재 유효 후보는 해당 경로의 3회 간격과 같은 Radio 기준으로 집계·시간 표시·이동을 묶는다. 이후 AP 전체 별표, 집중 관측 및 메모/종료 이력, 인증 예외 및 최종 테스트. 합성 값 및 시안 자체는 제품 데이터로 사용하지 않는다. 제품별 명령 주기의 서비스/기본값 진실성을 유지한다.

- 회귀 보완: 관리 슬롯에서만 수동 재수집 신호를 기다리고, 직접 주입된 스케줄러의 기존 대기·취소 동작은 보존했다. 결정적 주기·취소 시험 5건과 DeviceMonitor 28건 통과.

### 2026-12-07 23:57 KST · 최종 MD/HTML 기준 · 두 대역 RF 후보

- 전용 브랜치에서 종합 현황·NOC의 상위 5개와 장애 관리의 전체 페이지가 하나의 우선순위와 측정 시각을 공유하도록 연결했다. WLC/그룹 범위 안에서 5 GHz·2.4 GHz 서비스 Radio를 함께 평가하고, RF 요약의 대역 선택과 분리한다. 6 GHz·WIPS·현재 표본으로 입증되지 않은 행은 제외한다.
- 수집기가 성공한 표본의 실제 주기를 보존한다. 마지막 성공/DB 커밋이 같은 표본에서만 성공 시각부터 3회분을 허용한다(60초 주기: 180초 포함, 181초부터 제외). 재연결·수집 불능·주기 미확인은 후보 근거로 승격되지 않는다. 기존 정식 평가, 저장, 명령 동작은 그대로다.
- 합성 테스트: 53개 후보 목록의 두 대역 동일 순위 및 50+3 페이징, 시간 경계, 표본/커밋 불일치와 WIPS 차단 포함 Radio/정책 18개 통과. 최종 Windows·브라우저 검증과 게시 미실행. RF 현재/과거 간섭 집계, AP 집중 관측 흐름, 남은 설정/진단 작업은 다음 회차에서 계속한다.

### 2026-12-08 00:05 KST · 클러스터의 현재 관측과 24시간 기록 비교

- 양 대역의 선택된 클러스터별로 사용률·간섭률·단일 Radio 단말·그룹 동시 단말의 현재 열과 최근 24시간 열을 구성했다. Radio 값은 직접 열 수 있고, 기존 중복 서비스 Radio 순위 패널 대신 같은 그룹·대역을 유지하는 상세 순위로 간다.
- 간섭률은 새로 검증된 Radio 수집 표본에 한해 RF 저장소에 기록한다. 기존 사용률·단말 롤업이나 이전 저장 형식은 유지한다. 해당 표본의 소속이나 RF 근거가 충돌하거나 이전 버전에 간섭률이 저장되지 않았다면 미측정이다. 원본 RF 기록 삭제 시 보조 간섭률도 함께 삭제된다.
- 그룹 동시 단말은 현재 모든 소속의 가장 최신 회차가 정렬되고 그 회차에 모든 Radio 단말 관측이 있을 때만 현재 합계를 낸다. 24시간 피크는 당시 소속 컨트롤러만 평가하고 소속 변경을 사이에 둔 회차를 완전 표본으로 합치지 않는다. 과거 Radio 누락 여부는 기존 저장 범위 내에서만 판별된다.
- 직전 RF 후보 커밋 Linux 전체 회귀: 1,244건, 실패 0, 플랫폼 제외 39. 이번 그룹 요약은 RF·저장 마이그레이션·소속 이력·NOC 40개 로컬 테스트 통과, UI JS 문법 확인, Windows 브라우저 검증 미실행. 현 시점 main 미변경, 게시 없음.
- 남은 작업: 기간 순위의 간섭률·현재 채널 분포, 실시간 Radio 열·정렬·검색과 AP 집중 관측(제품의 승인된 수집기와 시범/미확인 상태를 분리), 진단·설정의 계정 예외와 조건부 주기. 승인 규칙·호스트 키·대상 범위는 그대로 유지한다.

### 2026-12-08 00:11 KST · 기간별 RF 순위·실시간 혼잡 현황

- 기간별 RF 분석에 간섭률 원본 평균·최대 순위와 그룹 현재 채널 분포를 추가했다. 단말 평균 정렬도 적용했다. 보존 중인 원본 간섭률만 사용하며 장기 이력에는 미측정 구간이 있음을 표시한다. 간섭률에 P95를 제공하지 않는다. XLSX/HTML은 동일한 승인 순위 스냅샷에서 네 번째 간섭률 표를 생성한다.
- 실시간 Radio는 목록이 먼저 보이고, 확인된 클러스터/대역과 서버 단위 전체 정렬을 지원한다. 동시 단말 열은 필수이며 실제 0과 미측정을 구분한다. 선택된 그룹이 만료된 경우 전체 범위로 바뀌지 않는다. 설치 위치 데이터 공급원은 현재 없어 AP명·WLC·대역·채널 검색만 제공한다.
- 그룹 표시 이름이 구조화된 설정 또는 구형 이름인 경우 모두 RF 카드에서 같은 그룹으로만 적용한다. 합성 4+2 그룹, RF 기간 순위·간섭률 내보내기 셀별 일치, 실시간 동시 단말 0/그룹 범위 등 45개 검사 통과. Chromium 동일 비교를 검증 도구에 추가했으나 이번 커밋으로 새 Windows 검증은 아직 하지 않았다.
- 다음: 승인된 공급원에서만 켜지는 AP 집중 관측과 종료·메모, 현장 설정 경로/SSH 계정 예외·수집 주기. 모든 MD 인수 조건과 Windows 6개 성공 전에는 게시하지 않는다.

### 2026-12-08 00:18 KST · AP 집중 관측, 종료·메모

- 실시간 서비스 Radio에서 ☆/★를 표시한다. 동일한 물리 AP의 두 대역은 하나의 활성 기록을 공유한다. 저장된 활동·종료 이력·메모는 로컬 PC에 유지한다. 종료 이력은 이름·설치 위치·메모 검색 및 상태 필터를 제공한다(설치 위치의 운영 데이터는 미등록 상태). 최신 메모의 서비스 영향 정정과 새 메모의 상태 상속을 검증했다.
- 호스트에 이미 구성된 승인 공급원이 있으면 물리 AP·컨트롤러 바인딩과 같은 세대만 시작/종료한다. 페이지를 여는 것만으로는 장비에 접속하지 않는다. 구성된 공급원용 기존 스케줄을 백그라운드에서 확인한다. 현장 승인 공급원이 없으면 **기록만** 만들며 수집 중이나 0 Mbps로 표시하지 않는다.
- 승인된 두 표본의 동일 경과 구간으로 AP 송·수신 및 대역·단말별 속도를 표시한다. 종료 시 마지막 유효 총합과 증상을 남긴다. 단말 원문은 기록하지 않으며, 수집 측정이 없는 경우 미측정 상태로 유지한다.
- 로컬 API 인증·동일 AP 두 대역·권한 없는 장비 요청 없음·처음부터 유효값 0/미측정 구분·메모 정정/종료, 23개 검사 통과. 기존 RF 단계 전체 1,246번 (39 플랫폼 제외) 통과. 테스트 공급원은 실장비 또는 AP 상세용 기본 공급원이 구성됐다는 의미가 아니다.
- 실제 기본 Windows 앱의 장비별 승인·바이트 방향 보정 및 외부 AP 수집 원본 바인딩은 이 커밋에서도 구성되지 않았다. 그 범위와 WLC 개별 인증 전환, 남은 조건부·보조 명령 스케줄, Windows 최종 검증은 별도 항목이다. 이번 상태에서 릴리즈하지 않는다.

### 2026-12-08 00:25 KST · WLC 개별 계정과 조건부 주기

- 공통 계정 실패가 실제 확인된 WLC 한 대에서만 다른 사용자 계정으로 명시적 연결 확인을 실행한다. 인증·CLI와 Host Key 확인이 성공하고 등록 개정 및 장비 범위가 그대로일 때만 개별 계정을 적용한다. 선택 장비의 실패는 다른 WLC의 공통 계정 보호 상태를 변경하지 않는다. 기존 보안 및 동시 로그인 제한을 사용한다.
- 개별 비밀번호는 현재 세션에서만 쓰거나 선택 시 이 Windows 사용자의 DPAPI로 저장한다. 주소·신뢰 설정·등록 ID가 바뀐 장비로 재사용하지 않는다. 해당 장비만 공통 계정으로 복귀시킬 수 있다. 인증 확인은 수집 성공이 아니며 이전 정상 관측 시각은 신규 데이터가 도착할 때까지 보존한다. 승인된 설정 화면과 WLC별 수집 진단 이동을 연결했다.
- 로컬 설정에 기존 보조 WLC/대표 부하 수집기의 목표·유효 주기와 대기/보호 표기를 연결했다. AP 조건부 명령은 승인된 공급원의 현재 지정 수와 설정 주기만 표시하고 공급원이 없다면 대기/미구성이다. 조회·미리보기로 SSH를 호출하지 않는다.
- 인증 실패/이전 시각 보존/다른 WLC 격리/복귀/등록 개정 충돌 및 실제 스케줄러 대조 대상 검사 54개 중 53개 통과, 네이티브 DPAPI 검사는 Linux에서 1개 제외. 직전 AP 집중 관측 전체 Linux 회귀 1,248건, 실패 0, Windows 전용 39개 제외. 아직 최종 Windows 6개 작업이나 프리릴리즈는 실행하지 않았다.

### 2026-12-08 00:30 KST · 물리 AP 위치 및 대기 요청 취소 보완

- 로컬 운영자가 물리 AP 상세에서 설치 위치를 등록·수정한다. 두 대역의 동일 AP가 위치를 같이 쓰며, 검증된 AP의 위치 검색은 Radio 결과를 페이지로 나누기 전에 적용한다. 활성 집중 기록은 위치 변경을 반영하고 종료한 기록은 당시 위치를 유지한다. 서비스에서는 로컬 운영자가 저장한 위치를 공개하지 않는다.
- 앞선 전체 회귀에서 발견한 대기 중 인증 요청 취소 오류를 수정했다. 사용자 인증 격리 플래그와 인증 결과 Future를 분리해 종료·재시작·등록 삭제 시 올바른 대기 요청만 취소한다. 해당 재현 시험과 WLC 예외 재검증 통과.
- 합성 API/검색/운영 검사와 Node 스크립트 검사 통과. 새 전체 Linux/Windows 검증은 별도 기록을 남긴다. 본 시험은 운영 장비 AP의 실제 송수신 방향과 상세 수집 연동을 검증하지 않는다. main 변경 및 프리릴리즈 게시 없음.

### 2026-12-08 00:33 KST · Windows 사전 검증과 새 화면 인수 시험

- Windows [#334](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/47854846883)를 `4bc80c907dd26c3d29b5e37c39af9d5dd5b39900` 에 수동 실행했다. 원격 후보 범위 Linux 1,251개 실행(1,212 성공, Windows 전용 39 제외). 실행 당시 #334는 대기 중이며 최종 배포 자격을 뜻하지 않는다.
- 데스크톱의 집중 관측·종료 탭과 실시간 Radio의 위치 검색·정렬에 맞춘 인수 시험을 갱신했다. 합성 승인 공급원으로 AP 별표→첫 표본→동일 구간 송·수신→메모→종료 검색을 실제 브라우저에서 검증하는 시험을 추가했다. 아래 커밋은 #334 대상이 아니므로 별도 검증이 필요하다.
- 남은 실운영 경계: AP-535/AOS 8.10의 실제 TX/RX 바이트 방향 및 D06 탐지 시각, 보안이 승인한 수집기와 정확한 물리 AP/BSS 바인딩은 제품 기본 경로에서 검증되지 않아 로컬 상세 수집은 미구성 상태다. 합성 값을 승인·실장비 데이터로 쓰지 않으므로 배포는 보류하고, main에는 병합하지 않는다.

### 2026-12-08 00:49 KST · Windows #335 결과 대조

- [#335](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/47855328520), `9e99dfcaadf051ca05169e9173738c44c33b3ec3`: 전체 6개 중 Windows 빌드·의존성·설치 앱·표준 사용자 실행·서비스 수명주기 5개 성공. browser-ui는 UI 3 이동 단일 검증에서 실패했고 RF, NOC 장시간, Chromium 10개 세션은 건너뛰었다. 이 실행을 배포 통과로 인정하지 않는다.
- 기존 검사가 WLC KPI를 선택하고 나서 메뉴로 돌아왔을 때도 Radio 탭이어야 한다고 가정한 부분을 수정했다. 첫 진입 시 Radio가 기본인지 따로 확인하고, KPI로 WLC를 선택한 뒤에는 선택 유지가 맞는지 확인한다. 운영 UI나 성능 한계는 변경하지 않는다.
- 실장비 AP 상세 수집 승인/데이터 경로 미구성은 CI와 별개의 미완료 항목이다. 이후 검증은 별도 브랜치에만 수행하며 태그·프리릴리즈와 main은 변경하지 않는다.

- Windows #336 (`f6e4203`): five jobs passed; browser scope validation timed out before selecting WLC-1 on Radio-first navigation. The Radio list omitted registered controller IDs, which the observation hub needs before opening the WLC or diagnostics views. Export the same published registered IDs from the Radio API independently of the selected group/page. The grouped RF integration test proves filtering to a single group does not remove other registered WLC options. Synthetic RF integration: 5 passed. AP live detail is still unqualified; no release.

- #337 at `97ecd8f`: Radio-first WLC selector now passed; browser profile test subsequently waited for WLC-specific column settings on a new page that was still showing Radio. Assert Radio default in that page, navigate to WLC and retain independent simultaneous preference saves as a required test. Version 1.0.33 is reserved here for a field-only prerelease subject to all 6 Windows qualification jobs passing. AP focus starts a local record; the genuine physical-device per-station / neighbor detail source is not integrated. No field validation, main merge or stable release.

### 2026-12-08 KST · Windows #339 Radio service fixture

- [#339](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/47944086550) at `d4939ec0efb8ff27ca6b32b4c99682fe217b0351`: 5/6; [browser-ui](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/47944086550/job/147064868170#step:9:1) reached `check_service_storage`. The synthetic Radio table had 12 headers, while the production schema has 14; the production width guard correctly omitted the column editor. The WLC fixture width (10) was already correct. The later NOC and ten-session Chromium steps did not run.
- Align the synthetic Radio headers with the schema and check both editor buttons at mount. Retain the column persistence, stale-session denial, reset, and migration assertions and all production behavior and CI gates. AP detail collection remains a field limitation. No main change.

### 2026-12-08 KST · Windows #340 재현과 미실행 브라우저 검사 점검

- [#340](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/47957179156) 기준 `17df2b035d7b1eb3b8e3753f638f0f3400c8ee77`에서 5/6 성공. [browser-ui 11단계](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/47957179156/job/147110017875#step:11:1)와 같은 30초 클릭 시간 초과를 합성 Chromium에서 재현했다. 편집기 로드를 차단한 새 페이지에서 WLC 필터는 빈 값이고 WLC-1의 `show cpuload` 버튼은 1개였다. 실패 시 `details.open=false`, 표시 안 됨, 활성 상태였다. 전체 명령을 펼치면 표시·활성 상태가 되어 같은 캡처로 오류 안내까지 도달했다.
- 하위 진단까지 포함하면 펼침 항목이 5개여서 두 진단 경로 모두 `#diag-all-commands > summary`를 클릭한다. 새로고침 안내, 빈 원문, 비활성 명령 선택, Esc로 닫기와 종합 현황 복귀를 확인했다. 페이지 예외·원문 API·추가 합성 SSH 요청은 모두 0건이었다.
- #340에서 건너뛴 검사도 재현 후 테스트만 보정했다. AP 별표 검사에서는 사용률순 첫 페이지에 없는 대상 AP를 검색하고 종료 이력 안에서 검색 버튼을 선택한다. 메모리 검사에서는 WLC 탭으로 이동한다. 10세션 검사는 AP 이름순을 직접 선택하고 요청의 `sort=name`까지 대조한다. 행·대역·동시성·2초 지연 한계 검사를 유지했다. 제품, 권한, 캡처 회차 분리, #339 열 설정, 워크플로는 변경하지 않았다.
- macOS Python 3.13.18, Playwright 1.65.2에서 합성 원문·필터 관련 단위 검사 40건과 게시 정책 8건을 통과했다. 브라우저에서 진단, 탐색·열·설정·세션, 프로필 복원, 화면 배치, 장비 설정, CLI 재생, RF, AP 상세, WLC 메모리, 10세션 동시 수집을 확인했다. 10세션에서 2회차 8,000건, 저장 완료부터 화면 반영까지 p95 1.19초였다. macOS에서는 Chrome과 Chromium을 사용했다. Edge는 Windows CI 대상이다.
- Mac의 기본 임시 경로에 심볼릭 링크가 있어 실제 디렉터리를 사용했다. 디스크 여유 공간 보호로 시작하지 못한 읽기 동작과 장시간 갱신은 저장소의 합성 디스크 옵션 `AWQM_BENCH_FIXTURE_DISK=1`로 재검증했다. CLI 3단계와 다운로드에서 추가 SSH 0건, 실시간 관측 130.022초와 NOC 130.044초에서 미처리 요청 정리 완료, 페이지 오류 0건이다.
- 이 기록은 Windows 실행 전 로컬 검증 결과다. 게시 조건은 해당 커밋의 Windows Full CI 단일 실행·동일 시도 6/6 성공이다. AP 별표는 관측 기록을 생성하지만 기본 Windows 앱의 실장비 상세 수집 연결은 미완료다. 실장비 TX/RX, 외부 AP 탐지 시각, 현장 WLC·AAA와 72시간 운영은 미검증이다. main 병합·정식 릴리스·안내 메일은 제외한다.

### 2026-12-08 KST · Windows #341 이후 실시간 관측 갱신 누락 수정

- [#341](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/47962500111) 기준 `67659ef7a4d79b702416c8c441659d871b4a2630`에서 5/6 성공. 원문과 장시간 갱신은 통과했다. [Chromium 10세션](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/47962500111/job/147128170488#step:19:1)은 로그인 10건과 동시 조회 50건 후 첫 수집의 `socket_and_visible_update`에서 실패했다. 기존 로그에 `ExceptionGroup`의 하위 예외가 없어 당시 직접 원인은 미확정이다.
- 실제 루프백 HTTPS 응답을 보류하고 그 사이에 WSS로 다음 게시 알림을 전달해 제품 결함을 재현했다. 기존 화면에서는 120ms 뒤 타이머가 갱신 대기 표시를 지운 상태에서 조회 중임을 확인하고 반환했다. 응답을 돌려줘도 후속 조회가 없었다. `diagnostic.js`에서 관측 본문이 조회 중이면 새 게시 알림을 보류하고, 연결된 현재 관측 화면의 최신 요청이 끝나면 한 번 다시 예약한다. RF 분석 하위 패널의 작업 상태는 본문 조회와 구분한다.
- `tools/browser_load_validation.py`에 이 순서를 고정한 회귀 검사를 추가했다. 같은 검사가 수정 전 제품에서 후속 요청 시간 초과, 수정 후 정상 조회로 판별됐다. 회차별 발행 여부, 알림 수신·화면 반영·소켓 종료 건수와 하위 예외 유형·검사 코드 줄 번호만 추가로 기록한다. 요청 내용과 예외 메시지는 기록하지 않는다. 10세션, 2회 수집, 2초 성능 상한과 권한 검사를 유지했다.
- macOS 합성 Chromium 최종 부하 검사에서 두 회차의 신규 Radio 관측 8,000건, 알림과 화면 반영 각각 20건, 저장 완료부터 화면 반영까지 p95 1.07초, 외부 HTTP 요청 0건을 확인했다. 알림·인증·HTTP·세션·게시 정책 단위 검사 25건, 원문 진단·열 설정·프로필·세션·RF·AP 상세·WLC 메모리·장비 설정·Chrome 표시 검사를 통과했다.
- 로컬 디스크 여유 공간 제한으로 읽기 동작과 장시간 검증에는 합성 디스크 설정을 사용했다. 실시간 관측 130.023초와 NOC 130.044초, 두 화면 모두 요청 정리 완료, 브라우저 오류 0건이다. Edge와 Windows 전체 검증은 이 기록을 포함한 후보의 단일 실행에서 판정한다. 기본 앱의 실장비 AP 상세 수집 연결, 실제 TX/RX와 외부 AP 탐지 시각, 현장 인수는 미검증이다.

### 2026-12-08 KST · Windows #342 지연 검사의 요청 구분

- [#342](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/47966780549) 후보 `4e67598d43d7e04d902fc23b8f20dac16c358d1a`에서 원문과 장시간 갱신을 통과했다. [19단계](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/47966780549/job/147142487899#step:19:1)는 첫 세션의 `publication_during_read`에서 관측 본문의 조회 중 상태를 확인하지 못했다. 10세션 본검사는 실행 전이었다.
- 초기 조회와 동일한 빈 검색을 겹치게 하면 이전 요청만 보류되고 최신 조회가 먼저 끝나 같은 221행에서 실패했다. 지연 대상과 후속 요청을 별도 합성 AP 검색어로 한정했다. 자동 입력 처리로 조회하고 같은 AP의 두 대역을 확인한 뒤 전체 목록을 복원한다. 제품과 성능 한계는 그대로 유지했다.
- macOS에서 겹치는 초기 조회를 넣은 비교 3회 통과. 변경 전 제품(`67659ef`)에서는 후속 조회가 없어 같은 검사가 실패했다. 수정 제품에서는 10세션, 동시 수집 2회차 8,000건, 알림·화면 반영 각 20건, 저장부터 반영까지 p95 1.21초로 통과했다. 이 커밋의 Windows 단일 실행 6/6만 게시 근거로 사용한다. 실장비 AP 상세 연결과 현장 인수는 미검증이다.

### 2026-12-08 KST · 기본 데스크톱의 승인된 AP 상세 수집 연결

- 작업 기준은 Windows [#343](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/47968452231)의 `64f0bb892924c341f3d383cf60e5c049dafece8b`이다. 기본 앱에서 승인 정보를 넣어도 별표가 `not_available`을 반환하던 경로를 합성 WLC로 재현했다. 이제 사용자가 지정한 AP를 기존 로그인 슬롯에서만 읽는다. [현장 관리자 승인](../AP_FOCUS.md)이 없으면 기록만 남긴다.
- 현재 등록·키·모델·펌웨어·연결 세대·담당 WLC·물리 AP를 확인하고 CPU와 명령 예산 안에서만 Client Table을 읽는다. 최근에 수집한 association·BSS 표를 재사용하고 필요하면 같은 세션에서 갱신한다. 전체 단말과 BSSID·SSID·Radio 및 연결 연속성을 대조한다. 바이트 방향이 미승인이면 패킷 활동만 표시한다. 60초 휴지기와 응답 지연을 고려해 첫 조회는 최근 5분으로 설정했으며 1분 선택은 유지한다.
- 독립 검토에서 재현한 이전 탭 취소, 별표 요청 도중 세션 변경, 승인 파일 복원 시 자동 재개, 버전 갱신 직후의 지정 소실을 회귀 검사로 고정했다. 이전 세션을 종료한 뒤 별표 이력 때문에 수집 객체가 남지 않는지도 확인했다.
- macOS Python 3.13.18에서 신규 검사 39건을 포함해 관련 검사 170건을 통과했다. Windows 사용자 DPAPI 1건은 이 환경에서 제외됐다. 호스트 디스크 보호로 기존 로컬 진단·수동 작업 12건은 시험용 용량을 주입했다. 모의 SSH 서버 종료 중 일부 연결 해제 예외가 기록됐으나 검사 실패는 없었다.
- Chromium 159에서 별도 제공자를 주입하지 않은 기본 앱으로 별표 클릭 → 기존 슬롯의 합성 SSH 응답 → 패킷 활동 표시 → 해제까지 확인했다. 상세 조회 2회, 종료 뒤 추가 조회 0회, 페이지 오류 0건이었다. 별도 합성 제공자를 사용한 방향·RF 화면 검사도 유지했다. 설정·열·원문 회귀와 읽기 동작을 통과했다. 10세션 2회차에서 신규 Radio 관측 8,000건, 알림·화면 반영 각각 20건, 저장 후 화면 반영 p95 1.175초였다.
- 합성 디스크 옵션으로 읽기 동작과 장시간 갱신을 확인했다. 실시간 관측 130.025초, NOC 130.033초에서 대기 요청 정리가 끝났고 브라우저 오류는 없었다. 이 기록은 Windows 실행 전 결과다. Windows 판정은 최종 SHA의 단일 실행·동일 시도 6개 작업을 기준으로 한다. 실장비 접속·설정 변경 없이 진행했으며 현장 TX/RX, 계정 매핑, 외부 AP 실제 탐지 시각, 72시간 인수는 미검증이다. 이 후속 변경의 릴리스·메일과 main 병합은 진행 범위에서 제외했다.

### 2026-12-08 KST · Windows #344 후속 검증

- [#344](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/47975102683) 기준 `8c019ac9e6a7181c9a29f06858b85e8784d4bd91`에서 5/6 성공. 기본 앱의 [AP 상세 검사](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/47975102683/job/147170470228#step:16:1)에서 합성 SSH 두 번, 해제 후 0건을 확인했다. 원문 진단과 NOC 장시간 갱신도 통과했다. [10세션 단계](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/47975102683/job/147170470228#step:19:1)에서 1회차 알림과 화면 반영 각 10건, 동시 읽기 37회 완료 후 정렬 검색이 HTTP 200 이외의 응답을 받았다. 당시 코드와 예외가 기록되지 않아 직접 원인은 미확정이다.
- macOS에서 동일 API에 대한 일반 WAL 동시 조회 5,000회와 쓰기 500회는 연결 풀 사용 여부에 관계없이 통과했다. 별도 합성 HTTPS에서 DB 배타 잠금으로 정렬 조회 503과 해제 후 200을 재현했다. 부하 도구에서만 서비스와 다르게 DB 연결 풀이 계속 닫히고 있었다. 서비스와 동일하게 수집·조회 동안 풀을 유지하고 서버 종료 뒤 닫는다. 오류를 재시도하지 않고 응답 상태, 예외 유형, 숫자 오류 코드만 남긴다. 제품과 모든 합격 기준은 그대로다.
- 합성 오류 주입 전·중·후 200/503/200 및 진단 비식별화를 확인했다. macOS에서 관련 검사 41건, 10세션 활성 수집 2회차 8,000건, 동시 조회 660건, 알림·화면 반영 각 20건, 저장부터 반영 p95 1.076초로 통과했다. 새 커밋의 Windows 검증은 단일 실행 6개 작업으로 다시 판정한다.

### 2026-12-08 KST · Windows #345 서비스 상태 파일 검사

- [#345](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/47977172257) 기준 `ef2faca2e19887432bbaacf23ee5d34d455aedd4`에서 5/6 성공. AP 신규 검사 39건과 원문·AP 상세·NOC 및 [Chromium 10세션](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/47977172257/job/147177322859#step:19:1)을 통과했다. 수집 2회차 8,000건, 알림·화면 반영 각 20건, 저장 후 반영 p95 1.606초였다.
- [서비스 검증 9단계](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/47977172257/job/147181723625#step:9:1)에서 이전 버전 시작·중지, 오프라인 업데이트, 기존 등록의 업데이트 실행까지 통과했다. 새 등록 직후 상태 파일이 존재했으나 읽기에서 PermissionError가 발생해 대기가 즉시 중단됐다. 파일 교체와 겹쳤는지 또는 지속적 접근 거부인지는 당시 로그로 확정할 수 없다.
- 검증 도구에서 상태 파일 미발견·접근 거부만 기존 대기 간격과 제한 시간 내에서 다시 확인한다. 서비스 실행 상태·시각·수집 일시정지·진행 명령 없음, 정상 중지, 실패 후 복구 검사는 계속 요구한다. 지속적 접근 거부, 잘못된 JSON과 별도 권한 오류는 실패다. 제품, 권한과 시간 한도는 변경하지 않았다. macOS 신규 3건과 기존 서비스 검사 18건 통과, Windows 전용 13건은 CI에서 확인한다. 최종 후보는 새 단일 실행의 6개 작업으로 판정한다.

### 2026-12-08 KST · Windows #346 NOC 이력과 동시 저장

- [#346](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/47979058401) 기준 `4c4759a6d45b6a3a8555a2c6d45a10212e9e2b26`에서 5/6 성공. 서비스 수명 주기와 기본 AP 상세 연결은 통과했다. [브라우저 18단계](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/47979058401/job/147183651053#step:18:1)에서 NOC 이력 요청은 감사 기록 2.546초, 이력 조회 7.719초 후 `503 storage_pending`으로 종료됐다. 이 요청의 서버 처리 시간은 10.281초, 전체 요청 중 최장 시간은 11.156초였다. 10세션은 미실행이다.
- 데스크톱의 읽기 전용 SQLite 연결을 사용해 다른 Radio 또는 조회 종료 시각 이후 표본만 저장 중이어도 이력 조회가 차단되는 문제를 재현했다. #346의 대기 행이 어느 Radio에 속했는지는 기록되지 않았다. 조회 중 같은 Radio의 저장이 시작되면 미완료 상태를 놓치던 문제도 확인했다.
- 데스크톱 원시 이력은 해당 Radio·시간 범위의 대기 행을 조회 전후로 확인한다. 일별 집계와 서비스 조회의 기존 보호를 유지한다. NOC·종합 현황의 추세는 표시된 마지막 관측 시각까지의 15분·1시간·3시간을 사용한다. 시간 제한이나 허용 오류 수는 변경하지 않았다. 여러 날짜에 걸친 동시 갱신 전체를 하나의 트랜잭션으로 보장하는 검증은 수행하지 않았다.
- macOS에서 이력·NOC·통합 동작 17건, AP 상세 기존 28건·신규 39건 및 합성 브라우저의 별표 연결을 확인했다. 시험용 디스크 용량으로 실행한 최종 브라우저 검사에서 실시간 관측 130.036초, NOC 130.031초 동안 대기 요청 정리 완료, 최장 요청 0.195초, HTTP·브라우저 오류 0건이었다. 4,000개 Radio의 5회차 원시 관측 20,000건에서 최신값 누락·중복·대기 행이 없었다. Windows 6개 작업은 이 변경이 포함된 단일 실행 결과로 판단한다.

### 2026-12-08 KST · Windows #347 HTTPS 동시 접속

- [#347](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/47981447957) 기준 `872085f5a80b8ec35b9fdcd83c94046bcd2dbc70`에서 5/6 성공. Windows 단위 검사 1,296건 중 비 Windows 전용 1건 제외, 신규 AP 39건 통과. 기본 앱 경로의 합성 SSH 조회 2회와 종료 후 0회, NOC 및 실시간 관측 각 130.031초를 확인했다. [10세션 검사](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/47981447957/job/147191463381#step:19:1)에서 초기 동시 조회 50건과 활성 수집 중 첫 회차 조회가 끝난 후 HTTP 200을 받았으나 217행에서 표 표시 확인의 제한 시간을 넘었다. 당시 응답 본문 수신 여부, 세션 확인 상태와 실제 행 수는 기록되지 않았다.
- 루프백 합성 시험에서 10개 WSS 연결을 유지하고 10개 Radio 조회·세션 확인을 겹쳤다. 응답 헤더에 190ms 지연을 넣은 2회차에서 세션 확인 20건 중 12건이 연결 종료로 실패했고 화면이 다음 확인까지 가려졌다. 이 현상이 #347의 원인이었는지는 미확정이다. TLS 수신 루프에서 작업자가 반환될 때까지 최대 200ms만 기다린다. 24개 작업자, 인증·세션 보호와 과부하 시 연결 종료를 유지한다. 검사 제한을 변경하지 않았다.
- 같은 부하에서 세션 확인 실패 0건을 확인했다. macOS 관련 검사 58건, 별도 HTTPS 50건과 WSS 10건 및 권한 검사를 통과했다. 브라우저 검사 도구에 전송 실패 횟수와 오류 시 화면 상태·표 행 수 진단을 추가했다. 존재하지 않는 합성 AP로 표 검사 실패와 검색어를 포함하지 않는 진단 출력을 확인했다.
- macOS 합성 Chromium 10세션에서 수집 2회차 8,000건, 동시 조회 660건, 알림과 화면 반영 각 20건, 저장 후 화면 반영 p95 1.197초로 통과했다. Windows 후보 평가는 새 단일 실행의 6개 작업을 사용한다.

### 2026-12-08 KST · 별도 승인 파일 없는 데스크톱 AP 집중 관측

- 기준은 [1.0.34-rc.1](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/releases/tag/v1.0.34-rc.1)의 `6cfa93ec5264900b794c5ce1cec84d8cce7fd59f`다. 새 데스크톱 프로필에 승인 파일이 없으면 ☆를 눌러도 기록만 남는 동작을 합성 SSH와 브라우저로 재현했다. 이전 설치판이 업데이트를 인식하도록 숫자 버전을 1.0.35로 올렸다.
- [집중 관측 안내](../AP_FOCUS.md)대로 현재 물리 AP를 지정하면 담당 WLC의 기존 인증 세션과 등록된 호스트 키를 대조하고 수집 회차에서 ArubaOS 8을 확인한다. 일반 점검과 화면 열기에는 이 명령을 추가하지 않는다. 기본 한도는 WLC당 1대, 전체 2대, 최소 60초 간격, 최대 1시간이다. 명시적 비활성·잘못된 설정은 차단하며 설정 변경·수집 중지·인증 상실 후 이전 지정을 재사용하지 않는다. 계속 차단하려면 ap-focus.json에 enabled=false를 유지한다. 파일이 없으면 다음 시작부터 기본 동작을 사용한다.
- 새 기본값은 혼잡 기반 자동 조사와 수동 예약, 원격 서비스 권한이나 검증된 품질 지표를 활성화하지 않는다. 바이트 방향 미확인 시 패킷 활동만 표시한다. 실제 WLC 접속과 설정 변경은 하지 않았다. 장비 지원, TX/RX 방향, 외부 AP 탐지 시각 및 72시간 현장 인수는 미검증이다.
- macOS Python 3.13에서 관련 검사 220건 통과, 1건 제외. 디스크 여유 공간이 적어 기존 로컬 진단·수동 예약 12건에 합성 용량을 적용했다. 합성 SSH 종료 중 EOF 기록이 있었으나 검사 실패는 없었다. Chromium에서 승인 파일 없이 AP를 열 때 상세 조회 0회, ☆ 지정 뒤 2회와 패킷 활동 표시, 해제 후 추가 0회, 화면 오류 0건을 확인했다. 기존 비활성 설정·검증 방향 화면과 설정 회귀도 통과했다. Windows 검증은 이 변경을 포함한 커밋에서 6개 작업을 한 번의 시도로 판정한다.

### 2026-12-09 KST · 승인 파일 없이 단말별 송신·수신 Mbps 확인

- [1.0.35-rc.1](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/releases/tag/v1.0.35-rc.1)의 `a2d35bfeb006aa4131f5565db22f0899c84b877d`에서 시작했다. 승인 파일 없는 합성 SSH에서 단말 8대 중 6대가 양방향 누적 바이트를 제공해도 Mbps가 모두 비어 있는 현상을 재현했다. 업데이트 판별용 버전은 1.0.36이다.
- [집중 관측 안내](../AP_FOCUS.md)에 따라 데스크톱 기본 경로는 같은 단말·연결의 연속된 Client Table에서 AP TX를 단말 수신, AP RX를 단말 송신으로 계산한다. 기본 방향 적용을 현장 검증으로 기록하지 않는다. 기존 명시적 방향과 비활성 정책, 인증, 조회 대상과 주기를 유지한다. 추가 장비 명령은 없다.
- macOS Python 3.13 관련 검사 232건 통과, Windows DPAPI 1건 제외. 이 중 로컬 진단·수동 예약 12건은 합성 여유 공간을 사용했다. 기본 설정의 61초 구간에서 단말 수신 6.4 Mbps, 송신 0.16 Mbps를 확인했고, 방향 반전 설정에서는 두 값이 바뀌었다. 유휴 단말 0 Mbps와 바이트 누락 2대의 미측정을 구분했다. 실제 장비의 카운터 제공 여부, 방향과 72시간 현장 인수는 미검증이다.
- Chromium 159에서 설정 파일 없는 데스크톱의 단말 8행, 첫 표본의 미측정, 두 번째 표본의 송신·수신 열, 계정 없는 단말과 유휴 단말을 확인했다. 상세 조회는 지정 후 2회, 해제 후 추가 0회였고 페이지 오류는 없었다. 명시적 비활성 및 방향 설정, Radio 열 설정과 원문 진단 회귀도 통과했다. Windows 판정은 이 커밋의 단일 전체 실행 6개 작업을 기준으로 한다.

### 2026-12-09 KST · 1.0.37 별도 승인 파일 없는 기본 수집

- 기준 커밋은 `36b3bc05d94ec09cc3f15e84d26046416a502991`이다. [기본 관측 안내](../OBSERVED_DEFAULTS.md)에 데스크톱과 진단 서비스의 관측 범위, 로컬 이력, 현장별 선택 설정을 정리했다.
- 등록한 ArubaOS 8 WLC의 인증 세션과 호스트 키를 확인한 뒤 Radio·단말 품질, 혼잡 조사와 수동 예약, AP·클러스터 상세, 가명 연결 이력과 원인 후보를 기본으로 수집한다. 증감량 비교에 필요한 두 표본을 기존 조회 한도 안에서 우선 배치한다. 실제 계정 권한, 명시적 비활성 설정, 부하 보호와 데이터 삭제 정책은 유지한다. CLI 일회 수집의 중복 확인 옵션은 생략할 수 있다.
- 자동 관측과 현장 검증을 구분한다. 현장에 따라 달라지는 기준과 물리 포트는 입력값이 있어야 평가한다. 실제 장비와 72시간 현장 인수는 미검증이다. 배포·태그·메일 발송은 이번 변경에 포함하지 않았다.
- macOS Python 3.13 전체 1,358건 중 1,318건 통과, 40건 제외. 로컬 디스크 잔여율이 약 3%라서 LocalDiagnostics의 기본 용량 조회에 시험용 여유 공간을 적용했다. Chromium 159 시나리오 14건과 열 설정·장애 진단·AP 상세·WLC 메모리 검사를 통과했다. 합성 SSH에서 별도 승인 파일 없이 송신 0.16 Mbps, 수신 6.4 Mbps, 관측 해제 후 추가 상세 조회 0회를 확인했다. Windows 판정은 최종 커밋의 동일 실행·시도에서 6개 작업을 기준으로 한다.
- Windows [#352](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/48198358441)에서 합성 서비스 저장소 6건이 SQLite 연결 종료 전에 임시 폴더를 삭제했고 한 건에서 1970년 초 장비 시각을 Windows 현지 시각으로 변환하지 못했다. 테스트 자원 해제 순서와 표본 기준일을 수정했다. 운영 중 변환할 수 없는 장비 시각은 미측정으로 처리한다. 해당 예외 재현 후 macOS 관련 검사 38건이 통과했고 DPAPI 1건은 제외됐다. 수정 커밋으로 Windows 전체 검증을 다시 시작한다.
- [Windows #353](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/48199321877)에서 단위 검사 1,358건 통과, 비Windows 전용 1건 제외. 브라우저·일반 사용자·의존성 검사는 성공했지만 설치본 SSH 모의 장비와 서비스 롤백 시험에서 새 기본 관측 경로가 누락됐다. 모의 장비에서 버전 및 제한된 읽기 명령을 명시하고, 서비스 복구 후 원래 DB와 새 이력이 섞이지 않고 새 DB 및 DPAPI 키가 각각 바이트 단위로 보존되는지 확인한다. 실제 서비스의 복구 보호 조건은 유지한다. 변경 후 전체 실행으로 다시 판정한다.
