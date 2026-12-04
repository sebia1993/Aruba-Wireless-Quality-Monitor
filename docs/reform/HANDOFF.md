# AWQM 순차 기능 개편 작업 인계 (HANDOFF)

## 현재 작업 지점

- **활성 도구**: none (S03 완료 · 사용자 승인 대기)
- **시작/갱신 시각 (KST)**: `2026-12-04T19:15:30+09:00`
- **전용 브랜치**: `feature/awqm-sequential-reform-20261204`
- **고정 기준선 SHA**: `9c67b237fe1c018734a2edd3264ef305bcc067cf`
- **직전 승인 단계**: `S02` (`APPROVED`, 제품 SHA `5b60d077e296d4e33cc8c39f0c822ee644a58acc`)
- **현재 단계 / 상태**: `S03` (RE-002 Radio 확인 대상 (B)) / **`AWAITING_APPROVAL`**
- **마지막 완료 체크포인트**: `S03-04`
- **최종 검증 제품 SHA**: `114d642ece78e491b5b02e9f2e0335eed0788353`
- **다음 단계 착수 허용 여부**: `next_stage_authorized: false` (**사용자 명시 승인 전 S04 착수 금지**)

## 다음 정확한 작업 1개

- **승인 대기**: 사용자의 명시적 **`S03 결과 승인, S04 시작 승인`**을 받은 뒤, `PROGRESS.md`에 승인 이력을 기록하고 `S04-01` (`RE-003 WLC 클러스터 관측 고정 표시 (B)` — `cluster.py`, `operations_overview.py`, `desktop_operations.py`, `device_web.py`, `diagnostic_view.py`, `static/unified.js`에서 등록 4대 중 카드 소실 및 논리 연결 소실 재현·원인 분석)부터 착수한다.

## S03 완료 요약 및 인계 주의사항

- **S03 구현 핵심**:
  - `awqm/radio_attention.py` 신규 추가: 기준선 임계치(사용률 `50/75%`, 간섭률 `10/30%`, NF `>-90/>-80 dBm`)를 명시적 **현장 미검증 참고 지표**(`reference_only=True`, `field_validated=False`)로 분리 평가. 실제 유효 필드만 사용하며 누락/비정상 필드를 절대 정상으로 간주하지 않음(`incomplete` / `partial_metrics` 분리).
  - `awqm/diagnostic_view.py` · `awqm/operations_overview.py`: 기존 `QualityLedger`·`Incidents`·`LiveClients`·`LiveNeighbors`·`risk_status` 필터 의미 및 `kpis["attention"]`/`attention` 호환성을 불변 유지하면서, 각 Radio 행에 읽기 전용 `observation_attention`과 종합 현황 `radio_attention` (`observation_candidates` vs `attested_policy`, 후보 합계 `candidate_total`과 최대 `12건` 표시 리스트 분리, 평가 coverage·사유 명시) 제공.
  - `awqm/static/unified.js` · `diagnostic.js` · `unified.css`: 5개 KPI 카드 구조 유지(5번째 카드에서 정식 승인 평가와 미승인 기준선 참고 건수 구분), `우선 확인 대상` 패널에 관측 기반 확인 후보와 현장 승인 정식 확인 대상을 분리 표시, Radio 상세 드로어에 관측 기반 기준선 참고 근거·시각·비정식 안내 표시.
- **검증 현황 (`114d642ece78e491b5b02e9f2e0335eed0788353`)**: 전체 Python 단위 테스트 `1,078건` (`1,077 pass / 0 fail / 1 non-Windows skip`), `t04_evidence` (`B 28/28, M 11/11`), `aos810_replay_validation`, S03 전용 Chromium UI 검증, `ui2_browser_validation` (8조합), `browser_validation` (14/14), `browser_device_validation` (27/27) 7개 전 게이트 1회 통과.
- **유지 제약**:
  - S04 이후에도 기존 엄격 분석/저장/보안/CLI 파서 계약, S01·S02·S03 계약을 약화하지 않는다.
  - 테스트는 저장소 외부 격리 venv(`requirements-browser.txt`, `PYTHONNOUSERSITE=1`)에서 실행한다.
  - `main` 병합·태그·릴리스·배포 금지. 현장 검증 상태는 `FIELD_UNVERIFIED`를 유지한다.
