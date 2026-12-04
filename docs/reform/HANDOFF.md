# AWQM 순차 기능 개편 작업 인계 (HANDOFF)

## 현재 작업 지점

- **활성 도구**: Antigravity (S02 진행 중)
- **시작/갱신 시각 (KST)**: `2026-12-04T18:26:34+09:00`
- **전용 브랜치**: `feature/awqm-sequential-reform-20261204`
- **고정 기준선 SHA**: `9c67b237fe1c018734a2edd3264ef305bcc067cf`
- **직전 완료 단계**: `S01` (`APPROVED`, 제품 SHA `0261185f45860fc2b5d65c2e3efd7ca5cb690a08`, 원격 HEAD `c92be50412c20eec2d630f99eeb7750b346cf0be`)
- **현재 단계 / 상태**: `S02` (RE-001 최근 단말수 합계 (B)) / **`IN_PROGRESS`**
- **마지막 완료 체크포인트**: `S01-05`
- **현재 체크포인트**: `S02-01`

## 다음 정확한 작업 1개

- **`S02-01`**: `awqm/device_monitor.py`, `worker.py`, `engine.py`, `aos8.py` (`merge_association_tables`), `diagnostic_view.py`, `operations_overview.py`, `static/unified.js` 및 관련 테스트(`test_association_inventory.py` 등)를 조사해 Association 관측·coverage·충돌 경로와 RF 상관분석용 시간 정합성 계약의 경계를 정리하고 분리 설계를 구현한다.

## 주의사항 및 범위 제한

- 이번 세션은 **S02 (RE-001)만** 수행한다. S03~S10 변경은 섞지 않는다.
- RF 상관분석(`worker.snapshot()`의 `max_skew=45`, `150s` aligned association, `LiveClients`, `AssociationHistory`)의 기존 엄격한 신선도·증거 계약은 절대 완화하지 않는다.
- 부분 집계를 전체 집계로 표기하지 않으며, 집계 실패/미수집을 0대로 변환하지 않고, BSS 연결수와 고유 단말수를 혼동하지 않는다.
- 테스트는 저장소 외부 격리 venv(`requirements-browser.txt`, `PYTHONNOUSERSITE=1`)에서 실행한다.
- 현장 검증 상태는 `FIELD_UNVERIFIED`를 유지한다.
