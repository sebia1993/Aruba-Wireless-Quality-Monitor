# 변경 영향과 검증 선택

실행 명령·준비물·격리 조건은 [기능 맵](FEATURE_MAP.md)에 있다. 아래에서 가장 가까운 변경 위치를 고른 뒤, 영향을 받는 소비자와 실패 경로까지 따라간다.

| 변경 위치 / 심볼 | 하류 경로와 보존할 동작 | 우선 실행 → 후보 검증 |
|---|---|---|
| `cli_tables.parse_cli_table`, `cli_legend_notes`, `cli_preview.preview_rows`, `aos8.radio_summary` | 구간별 구분선 → 타입/단위 → 동일 WLC/AP 식별 → 메모리와 SQLite → API와 화면. 최종 합계 2인 두 행은 채택하고 2행/합계 3이면 새 DB 샘플 0건. 미확정 행은 로컬 진단에서만 확인한다. | [CLI 표](FEATURE_MAP.md#cli-tables)의 표 선택·범례·미리보기 단위 시험 → Chromium replay → [수집 정합성](FEATURE_MAP.md#observation-integrity)의 frozen collector. |
| `worker`, `engine`, `controller_identity`, `diagnostic.collect_readings` | 늦게 응답한 peer의 신원 충돌이 다른 WLC의 잘못된 쓰기를 막아야 한다. Radio 부분 실패 시 직전 정상 이력 및 독립 단말/BSS 집계를 확인한다. | [정합성](FEATURE_MAP.md#observation-integrity)의 peer identity·collect-once integrity·cross-WLC 테스트 → 수집 fixture를 같은 DB에서 연속 실행. |
| `local_capture.CaptureStore`, `device_web`, `local-capture.js`, `devices.js` | run/명령/사용자 범위, 캡처 열람에 따른 추가 SSH 횟수 0, 만료·계정 변경·폐기, 클립보드에 식별정보가 없는지 확인한다. 메모리 반영과 영구 저장을 각각 판정한다. | [로컬 진단](FEATURE_MAP.md#local-diagnostics)의 capture/search → browser-device → 설치 앱의 새 프로필. |
| `storage.Store`, retention, rollback | 트랜잭션을 읽는 API·차트·서비스가 같은 의미의 최신값을 사용해야 한다. 중복 쓰기, 실패·동시 수집, 시간 경계, 보존·복구 뒤 이력을 대조한다. | [저장](FEATURE_MAP.md#storage-performance)의 lifecycle/unit → 대표 retained + lifecycle. 대규모 프로필의 자원 조건과 승인 확인. |
| auth, diagnostic web, report session | 권한 변동·세션 범위·요청 한도와 리포트/내보내기에 대한 접근을 확인한다. | [웹 권한](FEATURE_MAP.md#web-authorization)의 auth/session/bounds → 실제 합성 HTTPS와 브라우저. |
| launcher, Windows update, SCM, 의존성·빌드 | 일반 사용자 설치, DPAPI와 SSH pin, 서비스 계정·롤백, 단일 EXE에 개발 문서와 테스트가 들어가는지 확인한다. | [Windows](FEATURE_MAP.md#windows-install-service)와 [의존성](FEATURE_MAP.md#dependency-audit) → 격리 runner의 전체 게이트. |
| 이 브랜치의 Markdown·스킬 | 제품 코드 diff가 비어 있어야 한다. 대신 상대 링크, 실제 명령, 스킬 선택·재개, 후보 패키지 파일 목록이 달라질 수 있다. | 링크·스킬 평가·패키지 목록 대조 → 정확한 후보 SHA의 전체 Windows 검증. |

보고에는 `base/candidate, 파일·심볼, 직접/간접 영향, 기대값, 실행과 관찰, 증거, 미검증 위험`을 기록한다. `0`은 확인된 빈 결과, `partial`은 일부만 확인된 결과, `unknown`은 판정할 근거가 부족한 결과다.
