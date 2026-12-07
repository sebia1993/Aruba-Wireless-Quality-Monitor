# UI 3.0 검증 기록

## 1.0.30 재검증 · 후보 고정 전

[22건 인수표](UI_3_REVIEW.md)와 [세부 추적표](UI_3_FEATURE_MAP.md)를 기준으로 제품·시험·워크플로·노트가 포함된 `9aa02a2dd87b120cce84a478d2152e7e7845e5e3`의 깨끗한 작업 트리에서 실행했다. 아래 과거 버전 내역과 구분한다.

- macOS Python 3.13.18에서 전체 unittest 1,163건 중 1,124건 성공, 실패·오류 0건, Windows 환경 전용 39건 제외. 호스트 잔여율이 5% 미만이므로 임시 시험 프로세스에서만 LocalDiagnostics의 디스크 사용량 조회를 500 GiB 중 100 GiB 여유로 모의했다. 보호 임계값은 변경하지 않았다. pip check, launcher.py --help, 정적 JS 구문 검사와 Git 공백 검사 성공.
- 원래 오프라인 HTML 시안을 두 해상도와 두 테마에서 6개 구성으로 재확인했다. Chromium 159로 상위 도구 ui2_browser_validation, browser_device_validation, browser_validation(Chrome 표시 검사 포함), aos810_replay_validation을 실행했다. 서비스 시나리오 14개와 1366×768·1920×1080, 100·125·150% CSS 배율, 두 테마의 12조합을 확인했다. 주 화면 84장, 혼합 그룹 배치 검사 96건 및 대표 12장이다.
- ui3_navigation, ui3_settings_validation, ui3_topology_validation, ui3_columns_validation(관측 추가 회귀 포함), ui3_session_validation, ui3_incident_diagnostics, ui3_profile_rollback, ui3_read_actions를 실행했다. 명령은 `python -m tools.<이름>`이며 화면 출력 모듈에는 `--output <외부 경로>`를 준다. ui3_read_actions는 AWQM_BENCH_FIXTURE_DISK=1을 적용했다. 합성 4세션의 명령 전송이 36회로 유지됐고 3단계 원문·CSV·HTML·NOC를 확인했다. 표의 앱 테마 3종 × OS 테마 2종 × 홀짝 2종 명암비 최솟값은 11.07대 1이다.
- 독립 재현에서 확인한 503 중 정보 노출, 거절된 GET·POST의 세션 연장, 한 물리 AP의 복수 WLC 이름 혼입, 원시 이력 2천 건 제한 전 범위 누락, 캡처 선행 게시, BSS 0행의 불일치도 검증에 포함했다. 부가 요청을 매 갱신마다 20개 넣은 대조 실험에서는 관측 198건 및 동시 22건으로 새 요청 검사에 걸렸다. 정상 시험과 별개인 의도적 실패다.
- T05의 이전 코드 시험은 고정한 122e139 소스를 격리 실행했다. 장비 키 4건과 기존 쌍 1개를 보존하고 주소가 바뀐 쌍 1개를 제외했다. 실제 Windows 설치본 왕복, 장기 성능 및 공개 파일 검증은 후보별 기록에서 확인한다. 구버전의 5분·1시간 집계에는 당시 WLC 식별자가 없어 현재 소속 Radio의 이전 자료를 포함할 수 있다.

## 이전 1.0.29 기록


기준 main `122e139b95295c9047fef61fd1e43f730c389598`에서 전용 브랜치 `feature/ui-3.0-simplification`을 만들었다. 통합 구현 `fffe5be67641e026f02518e29a905a0fb5dd31d0`에서 아래 로컬 증거를 확보했다. [기능 추적표](UI_3_FEATURE_MAP.md)와 [진행 원장](agent-harness/UI_3_PROGRESS.md)에 변경 이력과 CI 단계를 구분한다. [대표 화면 10장과 시안 2장](ui3-screens/)은 모두 합성 자료다.

## macOS · 2026-12-07

Python 3.13.18, Playwright 1.65.2, Chromium 159.0.8154.6. 실제 임시 디렉터리를 사용했다. 디스크 잔여율 약 3.5%에서 기준판의 저장 보호가 동작해 15건에서 오류가 발생했다. 전체 unittest 비교는 별도 프로세스에서 LocalDiagnostics 생성자의 usage 기본 인자만 500 GiB 중 100 GiB 여유로 대체했다. 제품의 보호 임계값과 CI는 유지했다.

- `python -m unittest discover -s tests -v`의 동일 조건 비교에서 기준 1,131건 중 1,092건, 통합 1,151건 중 1,112건이 성공했다. 각각 Windows 전용 DPAPI·SCM·ACL·트레이 등 39건 제외, 실패·오류 0건. `python launcher.py --help`와 `python -m pip check` 성공.
- `python -m tools.ui2_browser_validation --output browser-unified`로 1366×768 및 1920×1080, CSS 배율 100·125·150%, 라이트·다크 12조합과 84개 화면을 확인했다. `python -m tools.browser_validation --output browser-validation --display-channels chrome` 서비스 시나리오 14건과 Chrome 표시 14건, `python -m tools.browser_device_validation --output browser-device-result.json` 로컬·모바일 흐름을 확인했다. 표시·필터·BSS·캡처 도우미는 상위 실행 도구에서 호출된다. 초기 병렬 브라우저 실행 중 로딩 오류가 1회 있었고 단독 및 순차 통합 실행에서 재현되지 않았다.
- 아래 도구는 모두 `python -m tools.<모듈명>`으로 실행했다. ui3_read_actions는 위 디스크 여유를 모의하는 AWQM_BENCH_FIXTURE_DISK=1을 사용했다. 화면 자료의 추가 캡처는 같은 검증 경로에서 screenshot 호출만 삽입했다.

|시험|실행한 모듈과 확인 결과|
|---|---|
|T01–06|ui3_topology_validation --output topology, ui3_settings_validation, test_ui3_topology 및 display_settings·service_groups 시험. 혼합·불완전·미소속 등 96개 배치, 외부 요청과 페이지 오류 0. 설정 충돌, 프로필 보존 및 피어 근거 확인.|
|T07–11|ui3_navigation, ui3_columns_validation, ui3_settings_validation, browser_device_validation. 5개 메뉴와 5개 관측 탭, 전체 화면 거절 시 복귀, 장비 삭제·늦은 응답, 사용자·버전별 열 복원, 기존 테마 확인.|
|T12–14|ui2_browser_validation, browser_validation, aos810_replay_validation 및 전체 incident·capture 시험. 전체 분석, CSV, 수동 조사, 누락·보류·합계 불일치, 원문 고정과 접근 제한 확인.|
|T15–16|서비스 역할·CSRF 및 만료 회귀, ui3_read_actions. 4세션, 전송 36→36회. CSV 720 B, HTML 2,180 B 및 CLI 세 단계, 예기치 않은 브라우저 오류 0.|
|T17–18|위 표시 조합과 키보드 조작, 포커스·Esc·스크롤 복원. 실제 OS DPI 또는 전면적인 접근성 인증을 의미하지 않는다.|
|T19|ui3_performance 및 [전후 비교](UI_3_PERFORMANCE.md). 합성 2,000 AP·4,000 Radio, 저장 12,000건, 누락·중복 0.|
|T20|일반 사용자·설치 앱·서비스·트레이는 아래 Windows 후보 검증 대상이다. 실제 Windows 11 인수는 별도다.|
|T21–22|자산 및 악성 문자열 회귀, 보고서 다운로드·관리자 흐름, [기능 경로](UI_3_FEATURE_MAP.md) 대조. 설치본과 의존성은 Windows 단계에서 별도 확인한다.|

## Windows 및 게시 판정 · 2026-12-07

[Windows 전체 검증](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/47745589998) 및 [게시 워크플로](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/47747181136) 모두 workflow_dispatch, attempt 1, 소스 `f0e64fc88737c465b6961db9057b8f92c907f117`에서 성공했다. Windows Server 2025에서 6개 작업 모두 동일한 run 47745589998 및 시도에 속한다. 이 후보의 macOS 전체 재실행도 1,151건 중 1,112 성공, 실패·오류 0, Windows 전용 39건 제외였다.

|작업과 실행 로그|결과|확인 범위|
|---|---|---|
|[browser-ui](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/47745589998/job/146386530489)|성공|서비스 14개 시나리오, Chrome·Edge 각각 14개 표시 조건, 주 화면 12조합, 그룹 배치 96건, CLI 3단계 및 다운로드에서 추가 SSH 0회. 10세션 동시 부하 통과.|
|[windows](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/47745589998/job/146386530820)|성공|Python 3.14.10 x64 전체 1,151건 중 1,150 성공, 실패·오류 0, 비Windows 전용 test_dpapi.test_non_windows 1건 제외. capacity·cadence·https·retained·lifecycle, 패키지·네이티브 트레이·DPAPI 통과.|
|[dependency-audit](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/47745589998/job/146390162529)|성공|빌드 의존성 목록에 대해 감사 도구가 보고한 알려진 취약점 0건.|
|[service-lifecycle](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/47745589998/job/146390162555)|성공|Windows Server 2025 SCM에서 0.42.0-dev의 오프라인 업데이트, 서비스 시작·정지, 계정 간 소유권, 자동 장애 복구, 롤백 및 복원 확인.|
|[installed-app](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/47745589998/job/146390162573)|성공|현재 사용자 설치·시작 메뉴와 합성 SSH 6대 연결, SQLite 저장, 프로필·수집 주기 복원, 키 변경 장비에 인증·명령 0회.|
|[standard-user-launch](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/47745589998/job/146390162584)|성공|일회용 표준 사용자로 설치·시작·재실행 및 v1.0.13, v1.0.18에서 업그레이드 검증.|

[브라우저 증거](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/47745589998/artifacts/16028252021)에서 PNG 96장과 JSON 4개의 ZIP 무결성을 확인했다. 만료 예정은 2026-12-10T03:59:47Z이다. 권한과 보관 기간에 따라 다운로드가 제한된다. [대표 화면](ui3-screens/) 중 5개 메뉴 및 NOC는 후보에서 데이터 로드 후 1920×1080으로 다시 캡처했다. 혼합 배치·두 상세 화면·CLI는 통합 구현과 동일한 합성 화면이다. [후보 성능 비교](UI_3_PERFORMANCE.md)를 별도로 기록했다.

### 설치 파일 확인

[v1.0.29-rc.1](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/releases/tag/v1.0.29-rc.1) · [AWQM.exe](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/releases/download/v1.0.29-rc.1/AWQM.exe) · 44,690,944바이트 · SHA-256 `c5fc85b2761035e2b57d11d25637a474af6b8ff04a214665ab4b06a43c1790cb`

1. [AWQM-unified-installer](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/47745589998/artifacts/16028526260)가 해당 run 및 SHA에서 유일하고 만료 전인지 확인했다. 만료 예정은 2026-12-14T04:05:07Z이다. 내려받은 ZIP의 SHA-256 `e80f8c58c5f4ad8583afdbcd8a0aec81bed2caebc0913539e8fe9ea89dcae066`이 GitHub API digest와 일치했다.
2. ZIP에는 AWQM.exe 하나만 있었다. ZIP CRC와 MZ·PE 서명 바이트, candidate.json의 버전·SHA·설치 파일 해시를 대조했다. PE 헤더 확인은 코드 서명 인증을 뜻하지 않는다.
3. 승인된 워크플로가 초안을 검사하고 게시했다. GitHub API에서 draft=false, prerelease=true, 태그가 후보 커밋과 일치하고 사용자용 자산이 1개임을 확인했다. 공개 URL에서 다시 내려받아 크기·SHA-256과 전체 바이트가 일치했다. 정식 latest는 v1.0.21이고 main은 122e139로 유지됐다.

GitHub Actions가 일부 액션에 Node.js 20 지원 종료 경고를 내고 Node.js 24로 실행했다. 이번 여섯 작업은 모두 성공했다. FIELD_UNVERIFIED · WINDOWS_TRAY_UNVERIFIED. 현장 WLC·AAA, 실제 장비 지표 승인, 72시간 연속 운전 및 실제 Windows 11의 DPI·트레이·Explorer 재시작·로그오프·재부팅은 수행하지 않았다.
