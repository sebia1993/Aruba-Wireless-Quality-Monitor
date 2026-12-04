# AWQM 순차 기능 개편 작업 인계 (HANDOFF)

## 현재 작업 지점

- **활성 도구**: none (S02 완료 · 사용자 승인 대기)
- **시작/갱신 시각 (KST)**: `2026-12-04T18:59:17+09:00`
- **전용 브랜치**: `feature/awqm-sequential-reform-20261204`
- **고정 기준선 SHA**: `9c67b237fe1c018734a2edd3264ef305bcc067cf`
- **직전 승인 단계**: `S01` (`APPROVED`, 제품 SHA `0261185f45860fc2b5d65c2e3efd7ca5cb690a08`)
- **현재 단계 / 상태**: `S02` (RE-001 최근 단말수 합계 (B)) / **`AWAITING_APPROVAL`**
- **마지막 완료 체크포인트**: `S02-04`
- **최종 검증 제품 SHA**: `5b60d077e296d4e33cc8c39f0c822ee644a58acc`
- **다음 단계 착수 허용 여부**: `next_stage_authorized: false` (**사용자 명시 승인 전 S03 착수 금지**)

## 다음 정확한 작업 1개

- **승인 대기**: 사용자의 명시적 **`S02 결과 승인, S03 시작 승인`**을 받은 뒤, `PROGRESS.md`에 승인 이력을 기록하고 `S03-01` (`RE-002 Radio 확인 대상 (B)` — `awqm/analysis.py`, `quality_ledger.py`, `diagnostic_view.py`, `operations_overview.py`, `static/unified.js`의 기준선 임계치·평가 조건 확인 및 관측 기반 확인 후보와 현장 승인 정식 품질 평가 분리 설계)부터 착수한다.

## S02 완료 요약 및 인계 주의사항

- **S02 구현 핵심**:
  - `awqm/client_count_aggregation.py` 신규 추가: 단일 표시 신선도 정책(`scheduled_interval + 30s`, `ASSOCIATION_DISPLAY_GRACE_SECONDS=30`)과 엄격 RF TTL(`150s`) 분리, WLC별 Association 상태 및 읽기 시점 `full` / `partial` / `stale_last_full` / `unavailable` / `scope_unsupported` 평가(`bss_count_distinct: True`, 원시 MAC/SSID/BSSID 비노출).
  - `awqm/worker.py` · `awqm/engine.py` · `awqm/service_runtime.py`: `worker.snapshot()`의 엄격 RF 계약(`150s`, `max_skew=45s`)과 `LiveClients`/`AssociationHistory` 입력(`aligned_tables`·`clients`)은 불변 유지하면서, 표시용 `inventory_tables`를 정책 연동 신선도 및 AP/Radio 식별과 독립적으로 집계하고 `last_full_client_aggregation`을 보존.
  - `awqm/diagnostic_view.py` · `awqm/operations_overview.py` · `awqm/static/unified.js` · `unified.css`: `kpis.clients`는 등록 전체 `full` 일치 시에만 반환(부분/지연값 혼입 금지, 정상 `0`대와 `None` 구분), 종합 현황/NOC에 `단말 집계 상태 (show ap association)` 패널 및 WLC별 상태 표 반영.
- **검증 현황 (`5b60d077e296d4e33cc8c39f0c822ee644a58acc`)**: 전체 Python 단위 테스트 `1,072건` (`1,071 pass / 0 fail / 1 non-Windows skip`), `t04_evidence` (`B 28/28, M 11/11`), `aos810_replay_validation`, S02 전용 Chromium UI 검증, `ui2_browser_validation` (8조합), `browser_validation` (14/14), `browser_device_validation` (27/27) 모두 통과.
- **유지 제약**:
  - S03 이후에도 기존 엄격 분석/저장/보안/CLI 파서 계약, S01 Radio 관측 상태, S02 단말 집계 계약을 약화하지 않는다.
  - 테스트는 저장소 외부 격리 venv(`requirements-browser.txt`, `PYTHONNOUSERSITE=1`)에서 실행한다.
  - `main` 병합·태그·릴리스·배포 금지. 현장 검증 상태는 `FIELD_UNVERIFIED`를 유지한다.
