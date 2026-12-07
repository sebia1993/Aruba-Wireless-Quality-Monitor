# AWQM 지속 개선 기록

- 작업 브랜치: `feature/awqm-continuous-improvement`
- 시작 기준: `9b90cc8057a793fc599081a7d720346f5a594728` (검증용 v1.0.25의 전달 기록)
- 운영 원칙: 한 번에 한 개선을 검증한다. 이 작업에서 `main`에 병합하지 않는다. 릴리스는 별도 요청이 있을 때만 발행한다.
- 개선 목표: 기능 추가나 외형 변경보다 데이터 정확성과 안정성을 우선한다. 값 오류·누락, 잘못된 성공 표시, 저장·표시 불일치, 실패 후 복구, 기존 정상 동작의 회귀를 찾는다. 근거가 있고 변경 전후를 테스트로 비교할 수 있는 작은 수정만 반영한다.
- 사내 원문, 현장 시스템 정보, 접근 정보, 개인 정보는 기록하지 않는다.

## 운영 기준 및 재개 상태

- 운영 기준: SERVANT-SIL-001 v1.0.1 (2026-12-04 KST). 기존 전용 브랜치와 결과를 이어받는다. 30분 간격, 회차 상한 없음, 한 회차에 독립 과제 한 건. P0 데이터 무결성과 P1 기능 정확성·운영 안정성 우선.
- 시작 전 같은 합성 입력과 합격 기준을 고정한다. 수정 전후 및 기존 정상 회귀를 비교하고 ACCEPTED / REJECTED / BLOCKED / NEEDS_USER를 구분한다. 필수 검증을 못 한 변경은 합격으로 표시하지 않는다.
- 같은 근본 원인에 3회 연속 실패하면 해당 과제를 보류한다. 무개선 2회에서 탐색 관점을 전환한다. 전환 이후 완료 회차 3회 연속 무개선 또는 적격 과제 소진 시 반복을 종료한다. INTERRUPTED·환경 대기·예산 초과는 완료/실패 회차와 분리하며 동일 환경 BLOCKED 3회에서 대기한다. 기본 브랜치 대비 미병합 15커밋 이상 또는 순변경 1,000줄 이상이면 안정화 및 통합 검증만 수행한다. 소유자 중단은 명시 재개로만 풀린다.
- 프리릴리스는 별도 요청 시에만, 검증된 후보 SHA·자산 기준으로 준비한다. 사용자 검증과 명시적 병합 승인 없이는 main에 합치지 않는다. 실제 데이터 및 내부 자료는 기록하지 않는다.

### 2026-12-07 · main(v1.0.27) 통합 및 v1.0.28 후보 검증 준비

- 상태: INTEGRATED_FOR_PRERELEASE (`origin/main` `122e139b95295c9047fef61fd1e43f730c389598` 기준 `v1.0.27` 통합 완료, Windows Full CI 및 `v1.0.28-rc.1` 프리릴리스 검증 진행).
- 통합 범위: 소유자 확인에 따라 `main`의 7메뉴 개편(`RE-001~RE-009`) 및 안정성·동시성·유지보수성 개선(`Phase 1~4`, `v1.0.27`)을 그대로 유지하고, 기존 하위 기반 계층(`feature/ui2-four-screen-console` 4화면 콘솔 UI `1.0.22~1.0.25` 및 종속 시험 `tests/test_ap_capture_scope.py`)은 제외했다.
- 반영된 지속 개선 항목:
  - `awqm/maintenance.py` (`6066089`): 백그라운드 유지보수 5분 쿨다운을 시스템 시각 보정(NTP 점프·역행)에 독립적인 `time.monotonic` 경과 시간 기준(`cadence_clock`, `Maintenance.due()`)으로 전환하면서 `main`의 `restore_new` 스코프 정리(`with Store(...)`)를 보존.
  - `main` 호환 무결성·수명주기 회귀 테스트 8종 통합: `tests/test_background_maintenance.py`, `tests/test_maintenance.py`, `tests/test_diagnostic_history.py`(5건 추가), `tests/test_operations_overview_client_coverage.py`(신규), `tests/test_private_bss_totals.py`, `tests/test_report_jobs.py`, `tests/test_storage_lifecycle.py`, `tests/test_update_snapshot.py`.
  - 후보 버전 `1.0.28` 상향(`VERSION.txt`, `awqm/__init__.py`)으로 기존 `v1.0.21`~`v1.0.27-rc.1`에서 다운그레이드 거부 없이 직접 업데이트 가능.
- 승인 범위: 프리릴리스(`v1.0.28-rc.1`) 발행 및 소유자 지정 알림까지만 수행하며 `main` 병합과 정식 릴리스 전환은 현장 검증 후 별도 승인 대상이다.

### 체크포인트 · 2026-12-05 KST

- 상태: STABILIZING / BLOCKED (정확한 후보의 Windows 자격 검증 대기). 소유자 요청으로 기존 브랜치에서 재개 후 안정화 회귀를 실행했다. 기준 main `9c67b237fe1c018734a2edd3264ef305bcc067cf` 확인. 개선 계보 시작 및 19:00 회차는 아래 참조.
- 마지막 완료 회차: `2026-12-05T01:00+09:00`, `AWQM-RAW-CAPTURE-RETENTION-REVIEW`. 기존 합성 시험 32개 통과. 원문 보관 한도와 파싱·발췌 상태 구분을 재확인했다.
- 무개선 연속: 3. 과제별 실패 연속: 없음. 기존 전체 Linux 스위트 의존성 부족과 Windows CI 미실행은 미검증 제한이며 동일 대기/환경 문제를 연속 실패로 집계하지 않는다.
- 동결 후보 없음. 최근 브랜치 비교 기준 시각: 2026-12-05 01:00 KST. 다음: 정확한 후보의 Windows CI 실행 가능 여부·새 증거 확인. 필수 검증 한계 또는 드리프트 상한을 우회해 신규 기능을 추가하지 않는다.

### 2026-12-05 · 지침 v1.1.0 전환과 안정화

- 프로젝트 범위만 갱신. 기존 브랜치 및 다른 에이전트의 변경을 보존. 비교 기준 `main` `9c67b237fe1c018734a2edd3264ef305bcc067cf` → 전환 직전 개선 HEAD `caef840061bcc4c4473e8439c33d36e3473e49ea`: 48커밋 앞, 0 뒤, 86개 파일 / 추가·삭제 합계 4,995줄. 개선 루프 시작점 `9b90cc8057a793fc599081a7d720346f5a594728` 기준은 별도: 25커밋, +377 / -0, 기록 및 테스트 5개 파일만. 상한 판정은 지침대로 main 비교를 쓰며, 상한 15커밋에 도달해 안정화로 전환했다.
- 그대로 보존: 이전 무개선 3회(이전 지침에서 완료한 기록), 과제별 실패 0, 현 회차는 정책 전환·통합 회귀 확인이며 새 기능 개선으로 세지 않는다. 전략 전환 이후 카운터는 이전 회차에 소급해 적용하지 않는다. 무인 예산은 일 12개 완료 작업 이하·회차 15분 목표, 유료 호출 없음. 플랫폼에서 지원하지 않는 엄격한 토큰·시간 제한은 보장하지 않는다. 저장소 로그를 체크포인트·실험 이력으로 쓰고 압축 전 원본 이력은 Git에 보존한다.
- 검증 커밋 `caef840061bcc4c4473e8439c33d36e3473e49ea`, Linux Python 3.12.16. `python -m unittest discover -s tests -p test_<항목>.py`로 aggregation_concurrency(4), ap_capture_scope(9), cli_tables(6), collect_once_integrity(10), counted_table_legends(8), diagnostic(8), diagnostic_history(11), local_row_preview(11), operations_overview_client_coverage(1), private_bss_totals(6), recent_capture(12), storage_lifecycle(14): 총 100개 통과. `git diff --check` 통과. 제품 수정 없음.
- 필수 Windows CI 및 설치·현장 검증 미실행. 전용 브랜치 자동 CI 대상 아님. 정확한 비교 커밋의 Windows 결과 없이 프리릴리즈 합격 처리하지 않는다. 제품 코드·main·릴리즈·동결 자산 변경 없음. 사용자 요청 전 프리릴리즈를 게시하지 않는다.

## 기준 검증

### 2026-12-04 (KST) · 첫 회차 기준 점검

- 범위: AP 원문 대조, 반복 표 파싱, 미리보기 행 매핑. 제품 코드는 변경하지 않았다.
- 실행 기준: `5a2caeab6eb30a9d6d62c030788ea8d87e9b8317` / Linux / 합성 입력.
- 실행 결과: `python -m unittest discover -s tests -p test_ap_capture_scope.py` 8개, `-p test_cli_tables.py` 6개, `-p test_local_row_preview.py` 11개, 총 25개 통과.
- 기존 검증 범위: 동일 이름·다른 주소, 반복 헤더, 다른 회차의 결과를 잘못 연결하는 경우가 이미 포함되어 있어 같은 테스트를 추가하지 않는다.
- 다음 점검: 기존 브라우저 및 저장→API→표 검증과 대조하여 아직 검증되지 않은 값 누락 사례를 찾는다. 이 회차의 Windows CI, 브라우저 E2E 및 실장비는 미실행.

## 개선 내역

### 2026-12-05 01:00 회차(KST) · 원문 보관 한도 및 파싱 성공 상태 검토

- 문제 ID: `AWQM-RAW-CAPTURE-RETENTION-REVIEW` (P1 검토). 기준 `1fb7796b04aa33db8b07a1966b32d41383966d71`. 기존 시험은 원문 삭제 또는 보관 범위 밖의 행을 선택한 Radio로 표시하지 않기, 검증된 형제 Radio만 유지하기, 잘림과 파싱 상태 구분, 같은 회차 고정을 이미 확인한다.
- 기준 main과 최근 개편 브랜치 `497222095a2d8495a04ee25caae321a64e9fe196`은 직전과 동일. 열린 PR #2는 구형 패키징 범위. 이식·병합 없음.
- 판정: REJECTED (추가 수정 불채택). Linux `python -m unittest discover -s tests -p test_ap_capture_scope.py` 9개, `-p test_recent_capture.py` 12개, `-p test_local_row_preview.py` 11개, 총 32개와 `git diff --check` 통과. 기준 SHA Actions 없음. Windows·브라우저·현장 미실행.
- 연속 무개선 3회로 SERVANT-SIL-001 v1.0.1 종료 조건 충족. 과제별 실패·동결 후보 없음. 제품·main·릴리스 변경 없음. 설정된 반복 점검을 중지하고 소유자에게 한 번 알린다.

### 2026-12-05 00:30 회차(KST) · 집계일 무효화와 중단 후 복구 검토

- 문제 ID: `AWQM-HISTORY-AGGREGATE-REBUILD-REVIEW` (P1 검토). 기준 `6d2dd87c155af2b58eea656cc49c24492f6fa17a`. 가설: 늦은 표본으로 하루를 다시 집계할 때 정상 이웃 날짜가 사라지거나 반쪽 집계를 내보낼 수 있다.
- 기존 `test_invalidated_day_never_bridged` 및 `test_mixed_duplicate_and_late_sample_invalidates_only_new_day`는 정상 이웃 날짜 유지와 누락 날짜 복원을 다룬다. `test_cancelled_partial_rebuild_stays_hidden_and_restarts`는 5분 집계 직후 중단에서 부분 결과를 숨기고 원시 자료를 보존한 다음 두 집계를 재작성하는 경로를 검증한다.
- [개편 브랜치 비교](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/compare/b11f2de3173e87fe24f1adc284843410e5775af2...497222095a2d8495a04ee25caae321a64e9fe196)는 S08 기록 문서만 변경. 열린 PR #2는 무관. 병합·이식 없음.
- 판정: REJECTED (추가 수정 불채택). 기존 검증에서 새 결함이 확인되지 않았다. Linux `python -m unittest discover -s tests -p test_aggregation_concurrency.py` 4개, `-p test_diagnostic_history.py` 11개, `-p test_storage_lifecycle.py` 14개, 총 29개 및 `git diff --check` 통과. 기준 SHA Actions 없음. Windows·브라우저·실장비 미실행, 제품·릴리스 변경 없음.
- 무개선 연속 2, 과제별 실패 없음, 동결 후보 없음.

### 2026-12-05 00:00 회차(KST) · 내보내기 행 제한 및 커버리지 검토

- 문제 ID: `AWQM-HISTORY-EXPORT-ROW-LIMIT-REVIEW` (P1 검토). 기준 `f9fce21fdfac749a21445211704b8e5b4c4f2045`. 가설: 결과가 잘려도 보고서가 전체 범위를 읽은 것처럼 보이거나 제외된 표본을 반환 수에 포함할 수 있다.
- 기존 `test_export_truncation_describes_returned_rows_not_complete_coverage`에서 합성 원시 표본 2,001개를 공급하여 반환·CSV 2,000행, 제한 초과, 반환 표본만 집계를 확인한다. 별개 시험은 정상 CSV·HTML 커버리지와 빈 범위를 확인한다. 저장소 원시·집계 한도 전달과 화면 조회 모델의 추가 1행 검출은 코드 대조했다. 전체 한도의 브라우저 E2E는 미실행.
- 브랜치 확인: 전용 기록 반영 외 원격 브랜치 변경 없음. 개편 브랜치 `b11f2de3173e87fe24f1adc284843410e5775af2` 유지, 열린 PR #2는 이력 내보내기와 무관하다.
- 판정: REJECTED (추가 수정 불채택). 기존 시나리오와 중복이고 별도 동작 결함이 확인되지 않았다. Linux `python -m unittest discover -s tests -p test_diagnostic_history.py` 11개, `-p test_storage_lifecycle.py` 14개 통과. `git diff --check` 통과. 기준 SHA Actions 없음. Windows·브라우저·실장비 및 제품·릴리스 변경 없음.
- 무개선 연속 1, 과제별 실패 없음, 동결 후보 없음.

### 2026-12-04 23:30 회차(KST) · 채널 변경 전후 집계와 보고 분리

- 문제 ID: `AWQM-HISTORY-CHANNEL-CONTEXT-EXPORT` (P1). 기준 `f309f7a03078221ab7ad988d620eb3d289dea8e7`. 기존 원시 자료의 문맥 ID 및 SQLite의 집계 분리 시험에 더해, 같은 5분·1시간 구간의 채널 변경이 조회 및 보고서에서 분리되는지 확인했다.
- 최근 브랜치: [개편 브랜치 비교](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/compare/9000a3e849b277b83f7f4dd4fd0511b326a427ff...b11f2de3173e87fe24f1adc284843410e5775af2)에 진단 화면과 브라우저 검증 변경이 있으나 이번 SQLite→진단 이력→CSV·HTML 경로의 시험과 중복되지 않는다. 열린 PR #2는 구형 패키징 범위. 병합·이식 없음.
- 합격 기준: 동일 Radio/시간 묶음에서 44번 채널 3/3 관측과 48번 채널 1/2 유효 관측(실제 0, 미측정 1)이 섞이지 않는다. 원시 이력의 별도 문맥 ID가 두 집계 및 CSV와 HTML에도 유지된다.
- 판정: ACCEPTED (테스트 보강만). `tests/test_diagnostic_history.py` 1개 추가. [변경 커밋](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/commit/cb36e596a11415a4c422d92f61cfefa00103dbc0). 제품·릴리스 변경 없음.
- Linux 3.12.16, `python -m unittest discover -s tests -p test_diagnostic_history.py` 10→11개, `-p test_storage_lifecycle.py` 14개, 총 25개 및 `git diff --check` 통과. 정확한 SHA Actions 없음. 브라우저 그래프·Windows·실장비 미실행.
- 무개선 연속 0, 과제별 실패 없음, 동결 후보 없음.

### 2026-12-04 23:00 회차(KST) · 월 경계 인접 이력 조회 및 CSV 검증

- 문제 ID: `AWQM-RAW-HISTORY-KST-MONTH-BOUNDARY` (P1). 기준 `933bf0df5e5432e7480d4b9744ba94aaaad3e407`. 기존 시험은 집계 파티션의 월 경계와 오래된 값·0·미측정을 따로 검증했다. 이 회차는 KST 자정 양쪽의 서로 맞닿는 원시 조회 범위를 나누어 합쳐도 동일 시각이 두 번 나오지 않는지 검증했다.
- 참조: [개편 브랜치 변경](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/compare/49cf757fa9c35aa8c2ff880b4f61e8cce6ed5137...9000a3e849b277b83f7f4dd4fd0511b326a427ff)에는 관측 허브·조회 및 화면 변경이 있으나 원시 이력 저장·월 경계 시험 변경은 없다. 비교만 수행하고 병합·이식하지 않았다.
- 합격 기준: 10/31 23:59:59의 미측정은 앞 범위에만, 11/1 00:00:00의 원래 값과 직후 0은 뒤 범위에만 나오며 다른 Radio의 같은 시각 값은 제외한다. CSV의 시각과 값이 조회 결과와 일치하고 미측정은 빈칸으로 남는다.
- 판정: ACCEPTED (테스트 보강만). `tests/test_diagnostic_history.py` 1개 추가. [변경 커밋](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/commit/a2442448dc4e5d827ef270ff51aede6aed07b07f). 제품·릴리스 변경 없음.
- Linux: `python -m unittest discover -s tests -p test_diagnostic_history.py` 9→10개, `-p test_storage_lifecycle.py` 14개, 총 24개 통과 및 `git diff --check` 통과. 정확한 SHA Actions 없음. 실제 화면·Windows·실장비 미실행.
- 연속 무개선 0, 과제별 실패 없음, 동결 후보 없음. 다음: 이력 여러 문맥(채널 변경 등)의 묶음이 조회·보고에서 섞이지 않는지 기존 증거를 확인한다.

### 2026-12-04 22:30 회차(KST) · 수집 중단과 이전 성공값 처리 검토

- 문제 ID: `AWQM-FAILED-POLL-RETAINED-SUCCESS` (P1 검토). 기준 SHA `3eb376302c497c95c060ea0650999e3e1fd6508f`. 수집 제한·실패에서 이전 성공 시각과 이전 행을 새 성공으로 표시할 가능성을 검사했다.
- 기존 `test_failed_update_preserves_last_success_and_exposes_safe_diagnostics`와 `test_parse_failure_cpu_gate_and_unattributable_preserve_previous_observations_and_relations`가 이미 정상 → 파싱 실패 → CPU 보호 → 출처 미확인 및 이전 캡처 유지/이전 값 표기를 다룬다. 해당 PC 모니터 시험은 `paramiko`가 필요한 범위여서 이번 회차 재실행하지 않았다. 별도로 실행한 Linux 합성 시험 `python -m unittest discover -s tests -p <파일>`: `test_recent_capture.py` 12개, `test_diagnostic.py` 8개, `test_collect_once_integrity.py` 10개, 총 30개 통과. `git diff --check` 통과.
- 참조 브랜치: 개편 브랜치가 `49cf757fa9c35aa8c2ff880b4f61e8cce6ed5137`로 갱신. [이전과 비교](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/compare/062b6f539043bd458ad548cd10c63fbdff049d35...49cf757fa9c35aa8c2ff880b4f61e8cce6ed5137)에서 S05 부하와 S06 수집 진단 동선을 확인했다. 개편에서 진행 중인 공통 진단 화면은 중복 구현하지 않는다. 다른 브랜치에서 변경을 가져오지 않았다.
- 판정: REJECTED (추가 수정 불채택). 현재 근거상 같은 시나리오를 다시 추가할 이유 없음. 기준 SHA Actions 실행 없음. Windows·브라우저·현장 미검증.
- 무개선 연속 1, 과제별 실패 없음, 동결 후보 없음. 다음: 읽기 전용 이력을 정렬·조회할 때 시간 범위 경계나 값 누락을 잘못 해석하는 독립 사례가 있는지 본다.

### 2026-12-04 22:00 회차(KST) · 부분 수집·미측정과 실제 단말 0대 구분

- 문제 ID: `AWQM-OVERVIEW-CLIENT-COVERAGE` (P1). 기준 `f375fb9bab80c3761ab5841531d2ff381670b829`. 기존 현황 시험의 단일 WLC 정상/빈 상태 외에 여러 WLC에서 집계할 때 부분 응답의 0과 전체 응답에서 확인된 0을 조회 모델이 구분하는지 검증했다.
- 비교: 직전 이후 전용 브랜치 외 원격 헤드 변경 없음. [개편 S02 증거](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/blob/062b6f539043bd458ad548cd10c63fbdff049d35/docs/reform/evidence/S02.md)의 기준 제품 SHA는 `5b60d077e296d4e33cc8c39f0c822ee644a58acc`. 이 브랜치에는 해당 개편의 부분 집계/마지막 전체 성공 표시를 가져오지 않았다. 그 브랜치의 브라우저·Windows 결과도 이 브랜치 통과로 세지 않았다. 여기서 보는 association 고유 단말 수는 BSS 커맨드의 행별 연결 합계와 별개다.
- 합격 기준: 전체 4/4의 16대는 16, 부분 3/4 및 0/4의 0은 미확인(null), 전체 4/4의 실제 0대만 정수 0, 필터 또는 전체 발행 만료 시 전체 단말 값은 숨긴다.
- 판정: ACCEPTED (테스트 보강만). `tests/test_operations_overview_client_coverage.py`에 SQLite와 기존 조회 요약 모델을 직접 쓰는 합성 시험 1개 추가. [변경 커밋](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/commit/d472c745dc86f9bbbcc6e0d82fc5e622d4cfc0a9). 제품·릴리스 변경 없음.
- Linux: `python -m unittest discover -s tests -p test_operations_overview_client_coverage.py` 1개, `-p test_diagnostic_history.py` 9개, `-p test_collect_once_integrity.py` 10개, 총 20개 통과. `git diff --check` 및 신규 파일 공백 검사 통과. 전체 현황 웹 시험은 현 환경에 `wsproto`가 없어 실행되지 않음. 정확한 SHA Actions 없음. Windows·브라우저·실장비와 실제 Association 수집 주기는 이 회차 미확인.
- 연속 무개선 0, 과제별 실패 없음, 동결 후보 없음. 다음: 수집 중 0/미측정 외에 제한·권한 거부·일시 장애 후에도 과거 값이 새 성공으로 보이지 않는지 기존 테스트와 대조한다.

### 2026-12-04 21:30 회차(KST) · 연속 BSS 수집에서 정상 합계와 중단 결과 분리

- 문제 ID: `AWQM-BSS-TOTALS-AFTER-TIMEOUT` (P1). 기준 `85e52b6cafdb93f1053d9f65d4bdc4bf8dc773fb`. 기존 시험은 완전 응답의 일치·불일치·비교 불가와 관련 없는 다음 명령의 실패를 검증했다. 이번에는 같은 BSS 명령의 다음 수집만 중단될 때 이전 합계가 새 결과로 잘못 보이는지를 검증했다.
- 최근 브랜치 참고: UI 1.0.25 `feature/ui2-four-screen-console` `9b90cc8057a793fc599081a7d720346f5a594728`에는 같은 합계 구현·기존 테스트가 있다. 연속 개편 `feature/awqm-sequential-reform-20261204` `062b6f539043bd458ad548cd10c63fbdff049d35`와 표 이어읽기 `fix/ui2-counted-table-continuations` `e3ad0a7bd6c6ea19d4d33b47c30ba10ac9515400`의 관련 파일 차이를 확인했다. 이 테스트와 중복 없음. 열린 PR #2는 구형 Windows 패키징 범위로 이 사례와 무관하다. 읽기만 했으며 변경을 가져오지 않았다.
- 합격 기준: 이전 수집은 행별 합계 3과 장비 합계 3이 일치. 다음 응답이 종료 전 끊기면 해당 명령은 통신 실패, 새 원문에 이전 합계나 추정값 없음. 이미 열린 이전 원문은 그 수집의 합계 그대로 유지.
- 판정: ACCEPTED (테스트 보강만). `tests/test_private_bss_totals.py`에 합성 SSH 채널 기반 테스트 1개 추가. [변경 커밋](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/commit/696094193325df292bfaef0ac8fe9af6753ffef7). 제품 코드·릴리스 변경 없음.
- Linux에서 `python -m unittest discover -s tests -p test_private_bss_totals.py` 5→6개, `-p test_client.py` 9개, `-p test_counted_table_legends.py` 8개 통과. 총 23개 및 `git diff --check` 통과. 정확한 SHA에 Actions 실행 없음. 브라우저와 실장비 합계 집계 기준은 별도 미확인.
- 연속 무개선 0, 과제별 실패 없음, 동결 후보 없음. 다음: SSID/BSSID뿐 아니라 집계가 불완전할 때 운영 대시보드에서 미확인을 0으로 보이지 않는지 기존 검증부터 대조한다.

### 2026-12-04 21:00 회차(KST) · 설정 변경 전후 원문 상태 대조

- 문제 ID: `AWQM-CAPTURE-RECONFIG-COVERAGE` (P1 검토). 기준 `e030e335b7a31d9c9ce50fff4c159a97c752a2b8`. 가설: 장비 또는 공통 설정을 바꾼 뒤 이전 수집이 계속 보이거나, 정상 중지에서 이미 수집한 결과까지 사라질 수 있다.
- 기존 시험은 정상 중지 시 완료 원문 유지와 진행 중 수집 취소, 설정 변경 시 기존 원문 제거, 이전 작업의 뒤늦은 저장 무시, 전역 초기화, 같은 이름 장비 범위 구분을 각각 검사했다. Linux에서 `python -m unittest discover -s tests -p test_recent_capture.py` 12개, `python -m unittest discover -s tests -p test_ap_capture_scope.py` 9개 통과. 이 검토는 브라우저나 장비 설정 경로 자체를 다시 시험한 것은 아니다.
- 판정: REJECTED (추가 수정 불채택). 합성 테스트에서 결함이 드러나지 않았고 동일 시나리오를 다시 구현할 근거가 없다. 제품·테스트·릴리스 변경 없음. 기준 SHA Actions 없음, Windows·실장비 미실행.
- 무개선 연속 1, 과제별 실패 없음, 동결 후보 없음. 다음: 기존 SSID/BSSID 단말 합계 불일치 방어와 불완전 값 처리에서 아직 확인되지 않은 동작을 검토한다.

### 2026-12-04 20:30 회차(KST) · 일부 WLC의 이전 관측과 현재값 분리

- 문제 ID: `AWQM-PARTIAL-WLC-READOUT` (P1). 기준 `5b3956aa3c73319aaede66d5ee14fbdc52670edc`. 기존 수집기 시험은 부분 응답과 합계를, 화면 시험은 단일 장비의 만료를 검증한다. 동시에 표시되는 두 WLC 중 한 곳만 갱신됐을 때의 조회를 따로 확인한다.
- 합격 기준: 이름과 0% 값이 같은 두 물리 AP에서 관측 WLC 비율이 1/2이고, 미갱신 쪽은 이전 시각·별도 소속이 유지되며 최신 목록에서는 제외된다.
- 판정: ACCEPTED (테스트 보강만). `tests/test_diagnostic_history.py`에 합성 회귀 시험 1개 추가. [변경 커밋](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/commit/40608e4c9cd0ae859e649d1c5578413dd04dbd1e). 제품·릴리스 변경 없음.
- Linux에서 `python -m unittest discover -s tests -p test_diagnostic_history.py` 8→9개 통과, `python -m unittest discover -s tests -p test_storage_lifecycle.py` 14개 통과. `git diff --check` 통과. 이 시험은 SQLite와 창에 데이터를 제공하는 조회 모델에서 검증했으며 전체 Linux, Windows, 브라우저, 실장비는 미실행. 변경 SHA의 자동 Actions 실행 없음.
- 무개선 연속 0, 과제별 연속 실패 없음, 후보 동결 없음. 다음: 상태 변경 전 발행에서 설정 변경 전후 관측이 같은 장비/범위로 잘못 이어질 가능성과 기존 검증을 대조한다.

### 2026-12-04 20:00 회차(KST) · 저장 중단 시 이전 값 보존 및 복구 검증

- 문제 ID: `AWQM-STORAGE-PENDING-PUBLICATION` (P0, 데이터 무결성). 기준 SHA `e22816aa43d976b865c83f6c7025ef4b22aba4f8`. 기존 시험은 첫 저장 실패와 SQLite 복구를 따로 검증했다. 저장된 값이 이미 화면에 있을 때 다음 쓰기가 중단되는 경우, 이전 값·시각과 현재 데이터 사용 가능 여부가 함께 정확한지 검증한다.
- 합격 기준: SQLite 대기열에 0% 표본이 남고 원시 저장 완료 전에는 이전 55% 값과 시각이 미확인으로 남는다. 최신 필터와 업데이트 알림은 현재값이 없음을 알린다. 복구 후 같은 0%가 새 정상값으로 보이며 대기열은 비워진다.
- 판정: ACCEPTED (테스트 보강만). `tests/test_diagnostic_history.py`에 합성 회귀 테스트 1개 추가. [변경 커밋](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/commit/e11bb60214abf86ce3af5c197bac5488841cb9df). 제품 코드·릴리스 변경 없음.
- Linux Python 3.12.16: `python -m unittest discover -s tests -p test_diagnostic_history.py` 7→8개 통과, `python -m unittest discover -s tests -p test_storage_lifecycle.py` 전후 각 14개 통과. `git diff --check` 통과. 임시 DB 및 저장 단계 강제 중단 사용. 정확한 SHA에서 Actions 실행 없음(브랜치 자동 실행 대상 아님). 전체 스위트, Windows·브라우저·현장과 실제 장애 복원은 이 회차에서 확인하지 않았다.
- 연속 무개선 0, 과제별 연속 실패 없음, 동결 후보 없음. 다음: 여러 WLC 중 한 곳만 부분 수집된 경우 조회 화면에서 공통 상태와 개별 출처가 혼동되지 않는지 기존 증거를 확인한다.

### 2026-12-04 19:30 회차(KST) · 늦게 도착한 관측이 최신 표시를 덮지 않는지 검증

- 문제 ID: `AWQM-STORAGE-LATE-RADIO-VALUES` (P1). 기준 `0759b8843529ce38b13df756cd3c22aedae00997`. 기준 코드의 기존 시험 6개를 먼저 실행했다. 기존 브라우저 합성 시험은 한 SSH 수집의 저장·API·표를 대조하지만, SQLite에 뒤늦게 들어온 0과 미측정 값이 조회에서 구분되고 최신값을 덮지 않는 경우는 별도 보강했다.
- 합격 기준: 늦게 들어온 0과 미측정은 시각순 이력에 각각 남고, DB를 다시 열어도 최신 관측의 시각·80% 값은 유지되며 늦은 수집을 최신 관측으로 표시하지 않는다.
- 판정: ACCEPTED (테스트 보강만). `tests/test_diagnostic_history.py`에 회귀 테스트 1개를 추가했다. 제품 코드·릴리스 변경 없음. [변경 커밋](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/commit/338803368d2e629d16b3c3094d1236c9592e85f7).
- 실제 검증: `python -m unittest discover -s tests -p test_diagnostic_history.py` 7개, `python -m unittest discover -s tests -p test_storage_lifecycle.py` 14개, 총 21개 통과. `git diff --check` 통과. `tools.aos810_replay_validation`은 현재 환경에 `paramiko`가 없어 시작하지 못했다. 해당 SHA의 Actions 실행 미발견. Windows·브라우저 E2E·실장비 미검증.
- 연속 무개선 0, 과제별 연속 실패 없음, 후보 동결 없음. 다음: 합성 CLI 데이터의 수집 실패 상태가 저장된 마지막 정상값과 나란히 정확하게 보이는지 기존 검증과 대조한다.

### 2026-12-04 19:00 회차(KST) · 선택 Radio가 보관 한도 밖인 경우

- 기존 검증은 두 Radio가 모두 남거나 둘 다 범위 밖인 경우를 포함했다. 한 행만 남았을 때는 남은 행을 선택한 Radio로 오인하거나, 반대로 확인 가능한 행까지 숨기지 않는지 추가 검증했다.
- 변경: `tests/test_ap_capture_scope.py`에 합성 회귀 테스트 1개 추가. 선택한 2.4 GHz 행은 보관 범위 밖, 같은 AP의 5 GHz 행만 남은 조건에서 부분 수집, 선택 표시, 원문과 정규화 줄을 대조한다. 제품 코드는 바뀌지 않았다.
- Linux 합성 테스트: `python -m unittest discover -s tests -p <파일명>`으로 AP 발췌 9개, 최근 수집 12개, CLI 표 6개, 행 미리보기 11개, 총 38개 통과. `git diff --check` 통과.
- [테스트 커밋](/sebia1993/Aruba-Wireless-Quality-Monitor/commit/3f49314e0ace2314fd7979305cf3f02cc3bd1a69). 이 브랜치의 해당 SHA에서 GitHub Actions 실행은 아직 발견되지 않았다. Linux 전체 스위트는 `paramiko`, `wsproto` 등 환경 의존성 누락으로 통과 확인 불가. Windows·브라우저 E2E·실장비는 이 회차에서 미검증.
- 다음: 저장→로컬 API→표에서 같은 회차의 값이 섞이거나 빠지는 사례의 검증 공백을 확인한다.

## 기록 양식

### 날짜(KST) · 항목 제목

- 상태:
- 개선 이유와 재현 조건:
- 변경 요약 및 파일:
- 검증 명령과 실제 결과:
- 제품 변경 커밋 및 CI 링크:
- 현장 미검증 범위 및 다음 점검:
