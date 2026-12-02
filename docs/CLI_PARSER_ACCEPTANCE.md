# AWQM CLI 응답 파서 개선 검증 및 인계 보고서 (AWQM-CLI-PARSE-PLAN-001)

- **대상 저장소:** `sebia1993/Aruba-Wireless-Quality-Monitor`
- **작업 브랜치:** `fix/cli-table-response`
- **기준 브랜치 / 커밋:** `feature/unified-launcher` (`28ccc9429750a0a9ca8d19e2acb5b6bd8430ffa8`, `1.0.0`)
- **후보 버전:** `1.0.1` (`VERSION.txt`, `awqm/__init__.py`)
- **계약 명세:** `docs/CLI_PARSER_CONTRACTS.md`, `docs/CLI_VALIDATION.md`
- **실장비 현장 검증 상태:** `미수행—사용자 담당` (`field_validated=false`)

> **검증 경계 고지:** 이 문서의 개발자 검증 결과는 HPE ArubaOS 8 공식 문서 기반 합성 자료(`tests/fixtures/aruba_cli/`)와 루프백 SSH/Chromium 모의 시험에 근거합니다. 실제 사내 WLC/AAA/현장 Windows 11 PC 검증은 포함되지 않았으며, 정식 릴리스 게시·태그·`main` 병합·배포 메일 발송은 소유자의 별도 승인이 필요합니다.

## 1. 구현 요약 (T1–T7 / FR-P01–FR-P07)

| 요구사항 | 구현 내용 | 주요 파일 |
|---|---|---|
| **FR-P01** (공식 문서 기반 6개 명령 형식 수용) | HPE ArubaOS 8 공식 문서([O1]–[O10]) 기반 27개 합성 fixture·manifest 구성 및 6개 기본 명령 계약 정립 | `docs/CLI_PARSER_CONTRACTS.md`, `tests/fixtures/aruba_cli/manifest.json`, `awqm/aos8.py`, `awqm/client.py`, `awqm/cli_tables.py` |
| **FR-P02** (수신 경계 및 페이징 증거 분리) | `ReceiveEvidence`/`CliReply`/`ParseDiagnostics`/`ParseContext` 및 단일 호출 `receive_reply` 어댑터 도입. `ShellSession.run_response()`가 `pager_break_offsets`, `no_paging_status`, `prompt_status`, `echo_status`, UTF-8 증분 플러시, 명령 전 잔여 바이트(`CLI_BOUNDARY_UNCONFIRMED`), 타 명령 에코/프롬프트 혼입(`CLI_RESPONSE_MIXED`) 기록 | `awqm/cli_response.py`, `awqm/ssh_shell.py` |
| **FR-P03** (상태 기반 표 파서 및 연속 페이지 제한 병합) | 7개 조건을 모두 만족하는 pager 경계 직후의 동일 열 구조 반복 머리글만 건너뛰도록 구현. 증거 없는 반복(`TABLE_TITLE_AMBIGUOUS`), 두 표 연결(`MULTIPLE_TABLE_BLOCKS`), 열 구조 변경(`TABLE_HEADER_MISMATCH`), 미지원 범례(`TABLE_LEGEND_UNSUPPORTED`), 예상 밖 후행 데이터(`UNEXPECTED_TRAILING_DATA`), 주 합계 누락/중복/불일치 거절 | `awqm/cli_tables.py`, `awqm/aos8.py`, `awqm/client.py` |
| **FR-P04** (BSS 의미 분리 및 부가 합계 일치성 검사) | `Num APs`를 BSS 행 수로 유지(물리 AP 수 오해석 금지), 8.9 전후(`phy` vs `band/ht-mode/bandwidth`) 프로파일 선택, `Num Associations`와 `cur-cl` 합계 대조(`matched`/`mismatched` + `BSS_SECONDARY_TOTAL_MISMATCH` 경고/`not_comparable`/`not_present`), 중복·비정수 부가 합계 거절 | `awqm/client.py`, `awqm/cli_tables.py` |
| **FR-P05** (로컬·서비스 수집 통합 및 오류 격리) | `diagnostic.py`, `worker.py`, `device_monitor.py`, `cli_capabilities.py`, `device_web.py` 모두 `receive_reply` + `ParseContext` + 동일 파서·사유 코드·구조 진단 사용. 파싱 오류 시 후속 명령 계속·이전 성공값 유지, 수신 경계 유실 시 회차 즉시 중단, CPU 보호(≥70%)·계정 보류·재접속 정책 유지 | `awqm/diagnostic.py`, `awqm/worker.py`, `awqm/device_monitor.py`, `awqm/cli_capabilities.py`, `awqm/device_web.py` |
| **FR-P06** (원문 없는 구조 진단 표시·복사·오프라인 검증) | 24개 허용 키(≤16KiB, 제목 줄 위치 최대 20개, `field_validated=false`)만 출력. 로컬 웹(`devices.html`/`devices.css`/`devices.js`) 및 운영자 매트릭스(`diagnostic.js`)에 `진단 상세` 펼침과 SSH/네트워크 재실행 없는 `진단 정보 복사` 추가. `awqm/probe.py --diagnostics` 추가(성공 종료 코드 0, 실패 종료 코드 2) | `awqm/probe.py`, `awqm/static/devices.html`, `awqm/static/devices.css`, `awqm/static/devices.js`, `awqm/static/diagnostic.js`, `docs/CLI_VALIDATION.md` |
| **FR-P07** (단일 EXE 패키징 보존 및 회귀 마감) | 버전 `1.0.1` 상향(`1.0.0` 대비 다운그레이드 방지), 합성 fixture 및 `tests/`/`tools/` 배포물 제외 확인(`tools/windows_runtime.py`), 전체 단위/SSH/브라우저/T04 검증 및 Windows `[awqm-full]` 후보 gate 수행 | `VERSION.txt`, `awqm/__init__.py`, `docs/CLI_PARSER_ACCEPTANCE.md` |

## 2. 필수 검증 매트릭스 (V01–V24)

| ID | 입력/상황 | 자동화 테스트 및 근거 | 개발자 검증 결과 |
|---|---|---|---|
| **V01** | 6개 명령의 정상 문서 기반 합성 응답 | `tests/test_aos8.py`, `tests/test_client.py`, `tests/test_cli_parse_diagnostics.py` (`cpu_normal_01`, `radio_doc_01`, `radio_eirp_space_01`, `active_6ghz_sparse_01`, `db_long_normal_01`, `assoc_normal_01`, `bss_pre89_phy_01`, `bss_89_810_01`, `bss_811_812_01`) | PASS |
| **V02** | 올바른 표·머리글·주 합계 0 | `tests/test_aos8.py`, `tests/test_cli_tables.py` (`active_empty_doc_01`, `assoc_empty_01`) | PASS |
| **V03** | 빈 응답·제목만 있는 응답 | `tests/test_cli_tables.py`, `tests/test_aos8.py` (`RESPONSE_EMPTY`, `TABLE_HEADER_UNRECOGNIZED`) | PASS |
| **V04** | pager 경계 뒤 같은 제목·머리글·구분선 | `tests/test_cli_tables.py::test_continuation_header_with_transport_evidence`, `tests/test_cli_response.py`, `tests/test_cli_parse_diagnostics.py` (`radio_paged_repeat_01`) | PASS |
| **V05** | pager 경계 뒤 제목 없이 같은 머리글 | `tests/test_cli_tables.py::test_continuation_header_with_transport_evidence` (`active_paged_headless_01`) | PASS |
| **V06** | 같은 제목 반복, pager 증거 없음 | `tests/test_cli_tables.py::test_repeat_without_evidence_is_ambiguous`, `tests/test_cli_parse_diagnostics.py` (`radio_repeat_no_evidence_01`, `TABLE_TITLE_AMBIGUOUS`) | PASS |
| **V07** | 완성된 표 두 개 연결 | `tests/test_cli_tables.py::test_second_complete_table_is_rejected` (`radio_two_tables_01`, `MULTIPLE_TABLE_BLOCKS`) | PASS |
| **V08** | 주 합계 누락·중복·행수 불일치 | `tests/test_cli_tables.py`, `tests/test_aos8.py`, `tests/test_cli_parse_diagnostics.py` (`db_vsg_count_mismatch_neg_01`, `TABLE_FOOTER_MISSING`/`TABLE_FOOTER_AMBIGUOUS`/`TABLE_ROW_COUNT_MISMATCH`) | PASS |
| **V09** | 같은 페이지의 행 중간에 제목 문자열 | `tests/test_cli_tables.py::test_title_in_data_is_not_table_start` (`radio_title_in_data_01`) | PASS |
| **V10** | 반복 머리글 순서/폭 변경·필수 열 누락·중복 열; 첫 머리글 정상 폭 차이 수용 | `tests/test_cli_tables.py::test_header_width_change_and_duplicate_columns`, `tests/test_aos8.py`, `tests/test_client.py` (`db_short_missing_mac_neg_01`, `radio_doc_horizontal_split_neg_01`, `bss_doc_horizontal_split_neg_01`) | PASS |
| **V11** | Flags 등 범례가 주 합계 앞에 존재 | `tests/test_cli_tables.py::test_legend_footer_and_trailing_records`, `tests/test_aos8.py` (`radio_doc_01`, `active_6ghz_sparse_01`, `db_long_normal_01`, `db_unknown_legend_neg_01`) | PASS |
| **V12** | 합계 뒤 알려진 부가 통계 / 알 수 없는 새 데이터 | `tests/test_cli_tables.py::test_legend_footer_and_trailing_records`, `tests/test_aos8.py`, `tests/test_client.py` (`assoc_normal_01`, `assoc_trailing_junk_neg_01`, `active_data_after_legend_neg_01`, `bss_secondary_dup_neg_01`, `bss_secondary_malformed_neg_01`) | PASS |
| **V13** | BSS 4행, 같은 AP명, `cur-cl` 합 2 | `tests/test_client.py` (`bss_89_810_01` — BSS 4행 보존, 물리 AP 4대로 오해석 금지) | PASS |
| **V14** | BSS 주 합계 정상·부가 합계 불일치 | `tests/test_client.py` (`bss_secondary_mismatch_warn_01` — 주 표 유지 + `BSS_SECONDARY_TOTAL_MISMATCH` 경고, `cur-cl` 비수정) | PASS |
| **V15** | 빈 Flags·Port·Radio·Role, 공백 포함 SSID | `tests/test_aos8.py`, `tests/test_client.py` (`active_6ghz_sparse_01`, `db_long_normal_01`, `assoc_normal_01`) | PASS |
| **V16** | 8.9 전후 BSS 머리글 및 추가 선택 열 | `tests/test_client.py` (`bss_pre89_phy_01`, `bss_89_810_01`, `bss_811_812_01`) | PASS |
| **V17** | ANSI/pager/UTF-8/프롬프트 청크 분할 | `tests/test_cli_response.py::test_split_pager_utf8_and_echo_offsets` | PASS |
| **V18** | `no paging` 거부·미지원·일반 모드 | `tests/test_cli_response.py::test_no_paging_outcomes`, `tests/test_scheduler.py::test_no_paging_rejection_and_user_mode_allow_paginated_collection` | PASS |
| **V19** | 다른 명령 에코·잔여 응답·수신 경계 유실 | `tests/test_cli_response.py::test_foreign_echo_and_pending_bytes`, `tests/test_diagnostic.py::test_boundary_loss_stops_round` | PASS |
| **V20** | radio 형식 오류 후 active 정상 | `tests/test_diagnostic.py::test_parse_failure_does_not_poison_following_command` | PASS |
| **V21** | 최신 수집 실패 + 이전 성공값 존재 | `tests/test_worker.py::test_failed_update_preserves_last_success`, `tests/test_device_monitor.py::test_failed_update_preserves_last_success_and_exposes_safe_diagnostics`, `tools/browser_device_validation.py` | PASS |
| **V22** | 두 수집 경로에 동일 입력 | `tests/test_worker.py::test_local_and_worker_share_parse_decision`, `tests/test_cli_capabilities.py::test_base_command_diagnostics_projected_safely_and_cleared_when_stale` | PASS |
| **V23** | 진단 복사/오프라인 출력 | `tests/test_cli_parse_diagnostics.py` (24키 허용 목록·≤16KiB·위치 ≤20·민감정보 무누출·종료 코드 0/2·`field_validated=false`), `tools/browser_device_validation.py` (복사 시 SSH/수집 미유발) | PASS |
| **V24** | 최종 Windows 후보 | GitHub Actions `AWQM Windows full qualification` (`windows-build.yml`, 6개 작업: `windows`, `standard-user-launch`, `installed-app`, `service-lifecycle`, `dependency-audit`, `browser-ui`) — 최종 커밋 SHA 기준 실행 결과와 `AWQM.exe` SHA-256은 `AWQM-candidate-evidence/candidate.json` 및 최종 인계 보고서에 기록 | 최종 SHA CI gate 실행 대상 |

## 3. 개발자 회귀 실행 기록 (Linux 개발 환경)

- `python3 -m compileall -q awqm tests tools launcher.py` — PASS
- `python3 -m unittest discover -s tests -v` — **800 tests OK** (Windows 전용 38개 skipped, 0 failures, 0 errors)
- `python3 -m tools.ssh_validation` — PASS (loopback SSH, pinned RSA-SHA2, changed key rejection before auth, bad password rejection, missing pin rejection)
- `python3 -m tools.browser_device_validation` — PASS (desktop 1280×800 & mobile 390×844, repeated header status, row-count mismatch + previous value, expandable diagnostics, local copy without collector requests)
- `python3 -m tools.browser_validation` — PASS (14/14 HTTPS Chromium service UI scenarios, operator & admin roles)
- `python3 tests/t04_evidence.py` — PASS (기존 T04 판정 유지)

## 4. 완료 / 미완료 구분 및 사용자 현장 시험 체크리스트

| 항목 | 개발 마감 조건 | 현장 확인 전 표시 |
|---|---|---|
| 공식 형식·합성 페이징 해석 | 개발자 시험 통과 | **개발 검증 완료** |
| Windows 설치/업데이트·단일 EXE | 최종 SHA Windows `[awqm-full]` 6개 작업 통과 | **후보 준비 완료 (CI 통과 후)** |
| 실제 v0.50.7 증상 해소 | 사용자 사내 실장비 시험 | **미수행—사용자 담당 (현장 미확인)** |
| 특정 WLC 모델/패치 호환 | 해당 조합의 현장 관측 | **미수행—사용자 담당 (미검증)** |
| `main` 병합·태그·GitHub Release·배포 메일 | 소유자 별도 승인 절차 | **미실행 (승인 대기)** |

### 사용자 사내 현장 시험 절차 (`미수행—사용자 담당`)

1. 기존 장비/계정 설정을 보존한 채 `1.0.1` 단일 `AWQM.exe` 후보로 업데이트합니다.
2. 기존 방식으로 점검을 시작하고 6개 기본 명령(`show cpuload`, `show ap radio-summary`, `show ap active details`, `show ap database long`, `show ap association`, `show ap bss-table`)의 최신 상태를 확인합니다.
3. 파싱/수신 실패가 남으면 원문을 외부로 내보내지 말고 로컬 화면의 `진단 상세` / `진단 정보 복사` 또는 오프라인 `.\AWQM.exe --validate-cli <종류> <파일> --diagnostics`의 구조 통계(사유 코드·숫자 통계)만 확인합니다.
4. 실제 장비의 AP·Radio·단말 규모와 수집 건수·갱신 시각이 설명 가능한지 확인합니다.
5. 정상 0건·미측정·이전 값·수집 실패가 화면에서 구분되는지 확인합니다.
6. 한 장비 또는 한 명령의 수집 실패가 다른 장비·다른 명령의 기존 정상값을 덮어쓰지 않는지 확인합니다.
7. 점검 중지 후 명령이 추가 실행되지 않고, 재시작 시 기존 공통 계정 및 SSH 호스트 키 정책을 따르는지 확인합니다.

### 복구 기준

후보에서 데이터 오인식이 발견되면 수집 결과 적용을 중지하고, 해당 정책 변경을 코드에서 되돌린 뒤 정상 설치 규칙으로 새 상위 버전으로 다시 빌드합니다. 운영 설정·DB를 삭제하거나 런처의 다운그레이드 방지 규칙을 우회하지 않으며, 원격 서비스 호스트가 있으면 기존 서비스 복구 절차(`--manager reverse-program` / `--manager rollback-data`)를 따릅니다.
