# 변경 영향과 검증 선택

실행 명령·준비물·격리 조건은 [기능 맵](FEATURE_MAP.md)에 있다. 아래에서 가장 가까운 변경 위치를 고른 뒤, 영향을 받는 소비자와 실패 경로까지 따라간다.

| 변경 위치 / 심볼 | 하류 경로와 보존할 동작 | 우선 실행 → 후보 검증 |
|---|---|---|
| `cli_tables.parse_cli_table`, `cli_legend_notes`, `cli_preview.preview_rows`, `aos8.radio_summary` | 구간별 구분선 → 타입/단위 → 동일 WLC/AP 식별 → 메모리와 SQLite → API와 화면. 최종 합계 2인 두 행은 채택하고 2행/합계 3이면 새 DB 샘플 0건. 미확정 행은 로컬 진단에서만 확인한다. | [CLI 표](FEATURE_MAP.md#cli-tables)의 표 선택·범례·미리보기 단위 시험 → Chromium replay → [수집 정합성](FEATURE_MAP.md#observation-integrity)의 frozen collector. |
| `worker`, `engine`, `controller_identity`, `diagnostic.collect_readings` | 늦게 응답한 peer의 신원 충돌이 다른 WLC의 잘못된 쓰기를 막아야 한다. Radio 부분 실패 시 직전 정상 이력 및 독립 단말/BSS 집계를 확인한다. | [정합성](FEATURE_MAP.md#observation-integrity)의 peer identity·collect-once integrity·cross-WLC 테스트 → 수집 fixture를 같은 DB에서 연속 실행. |
| `client.bss_table`, `ParseContext`, `local_capture.CaptureStore` | 전체 typed BSS 행과 같은 응답의 부가 합계가 고정 스냅샷 안에서만 만난다. 경고 단독은 parsed·마지막 성공·행별 값과 Radio/단말 집계를 보존한다. 이전 성공, 0, null, 행 탈락, 20자리 수, 잘린 표를 구분한다. | [BSS 비공개 값](../../tests/test_private_bss_totals.py) → [브라우저 비교·복사](../../tools/browser_bss_totals.py). |
| `device_web`, `local-capture.js`, `devices.js`, 실시간 관측 투영 | 원문 열람·재시도·필터 변경으로 추가 SSH 0회. 장비·계정·권한별 폐기와 기록 교체, 지연 응답 취소, 정확 SSID 선택과 페이지 보정, ② 검색·접기 및 ③ 표시 범위를 확인한다. | [로컬 진단](FEATURE_MAP.md#local-diagnostics)의 단위 시험 → 브라우저 → 설치 앱의 새 프로필. |
| `desktop_app` 트레이와 서비스 관리 창 | 서비스 미등록 로컬 점검, 관리 창 열기와 X로 숨기기, 트레이 등록 실패, 앱 종료와 서비스 수집 소유권 경계를 확인한다. | [트레이 검증](../../tools/tray_validation.py) → [Windows 서비스](../WINDOWS_SERVICE.md)의 후보 검증. |
| `storage.Store`, retention, rollback | 트랜잭션을 읽는 API·차트·서비스가 같은 의미의 최신값을 사용해야 한다. 중복 쓰기, 실패·동시 수집, 시간 경계, 보존·복구 뒤 이력을 대조한다. | [저장](FEATURE_MAP.md#storage-performance)의 lifecycle/unit → 대표 retained + lifecycle. 대규모 프로필의 자원 조건과 승인 확인. |
| auth, diagnostic web, report session | 권한 변동·세션 범위·요청 한도와 리포트/내보내기에 대한 접근을 확인한다. | [웹 권한](FEATURE_MAP.md#web-authorization)의 auth/session/bounds → 실제 합성 HTTPS와 브라우저. |
| launcher, Windows update, SCM, 의존성·빌드 | 일반 사용자 설치, DPAPI와 SSH pin, 서비스 계정·롤백, 단일 EXE에 개발 문서와 테스트가 들어가는지 확인한다. | [Windows](FEATURE_MAP.md#windows-install-service)와 [의존성](FEATURE_MAP.md#dependency-audit) → 격리 runner의 전체 게이트. |
| Markdown·저장소 스킬 | 현재 운영 절차와 과거 SHA의 실행 기록을 구분한다. 실제 UI 이름, 예시 명령, 링크와 설치물에서 개발 파일 제외를 확인한다. | 기능 맵·스킬·패키지 목록 대조 → 정확한 후보 SHA의 전체 Windows 검증. |

보고에는 `base/candidate, 파일·심볼, 직접/간접 영향, 기대값, 실행과 관찰, 증거, 미검증 위험`을 기록한다. `0`은 확인된 빈 결과, `partial`은 일부만 확인된 결과, `unknown`은 판정할 근거가 부족한 결과다.
