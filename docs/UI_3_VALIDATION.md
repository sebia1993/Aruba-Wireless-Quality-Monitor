# UI 3.0 검증 기록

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

## Windows 및 게시 판정

제품 1.0.29를 포함한 정확한 커밋의 windows-build.yml 수동 실행과 여섯 작업의 동일 시도 성공을 요구한다. 게시 전 단일 EXE와 출처를 확인하고 qualified-release.yml 수동 경로만 사용한다. 실행 결과는 검증한 SHA를 변경하지 않도록 후속 인계 기록에서 추가한다. FIELD_UNVERIFIED · WINDOWS_TRAY_UNVERIFIED. 실제 WLC·AAA, 지표 승인, 72시간 운영, Windows 11 트레이·로그오프·재부팅·DPI는 수행하지 않았다.
