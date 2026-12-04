# AWQM 순차 기능 개편 작업 인계 (HANDOFF)

## 현재 작업 지점

- **활성 도구**: Antigravity (S03 진행 중)
- **시작/갱신 시각 (KST)**: `2026-12-04T19:03:00+09:00`
- **전용 브랜치**: `feature/awqm-sequential-reform-20261204`
- **고정 기준선 SHA**: `9c67b237fe1c018734a2edd3264ef305bcc067cf`
- **직전 완료 단계**: `S02` (`APPROVED`, 제품 SHA `5b60d077e296d4e33cc8c39f0c822ee644a58acc`, 원격 HEAD `1f4e5e3c73b8b9b364d08e0c6124e2c6dc090dad`)
- **현재 단계 / 상태**: `S03` (RE-002 Radio 확인 대상 (B)) / **`IN_PROGRESS`**
- **마지막 완료 체크포인트**: `S02-04`
- **현재 체크포인트**: `S03-01`

## 다음 정확한 작업 1개

- **`S03-01`~`S03-02`**: `awqm/analysis.py`, `awqm/quality_ledger.py`, `awqm/model.py`, `awqm/diagnostic_view.py`, `awqm/operations_overview.py`의 기준선 임계치(사용률 50/75%, 간섭률 10/30%, NF >-90/>-80dBm) 및 평가 조건을 정리하고, 관측 기반 확인 후보와 현장 승인 정식 품질 평가를 별도 모델·API로 분리 구현한다.

## 주의사항 및 범위 제한

- 이번 세션은 **S03 (RE-002)만** 수행한다. S04~S10 변경은 섞지 않는다.
- `QualityLedger`, `Incidents`, `LiveClients`, `LiveNeighbors`, `DiagnosticView.page()`의 현장 승인 검증 계약·품질 점수·위험 상태 필터 의미는 절대 약화하거나 우회하지 않는다.
- 관측 기반 확인 후보는 현장 미검증 참고 지표로 명시하며, 누락된 필드를 정상으로 간주하지 않고 정식 Incident·원인 확정·자동 정밀 조회를 절대 일으키지 않는다.
- 테스트는 저장소 외부 격리 venv(`requirements-browser.txt`, `PYTHONNOUSERSITE=1`)에서 실행한다.
- 현장 검증 상태는 `FIELD_UNVERIFIED`를 유지한다.
