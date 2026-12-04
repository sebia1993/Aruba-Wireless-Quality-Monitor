# AWQM 순차 기능 개편 작업 인계 (HANDOFF)

## 현재 작업 지점

- **활성 도구**: Antigravity (S01 진행 중)
- **시작/갱신 시각 (KST)**: `2026-12-04T17:59:03+09:00`
- **전용 브랜치**: `feature/awqm-sequential-reform-20261204`
- **고정 기준선 SHA**: `9c67b237fe1c018734a2edd3264ef305bcc067cf`
- **직전 완료 단계**: `S00` (`APPROVED`, 원격 HEAD `235dc4d97837a6d13edc1d646465bd9a2302a1a7`)
- **현재 단계 / 상태**: `S01` (RE-004 Radio 관측 상태 및 신선도 개선 (B)) / **`IN_PROGRESS`**
- **마지막 완료 체크포인트**: `S00-04`
- **현재 체크포인트**: `S01-01`
- **제품 코드 변경**: 아직 없음 (`last_product_commit: null`)

## 다음 정확한 작업 1개

- **`S01-01`**: `awqm/device_monitor.py`, `worker.py`, `engine.py`, `diagnostic_view.py`, `operations_overview.py`, `local_diagnostics.py`, `service_runtime.py` 및 관련 웹 UI·테스트를 분석해 기존 유효기간 적용 지점·원인 코드를 `docs/reform/evidence/S01.md` 표로 정리하고, 명령별 실행 시각/시도/마지막 성공/실제 예정 시각/generation/AP 식별/DB 커밋/게시 상태 추적 설계 및 구현을 진행한다.

## 주의사항 및 범위 제한

- 이번 세션은 **S01 (RE-004)만** 수행한다. S02~S10에 해당하는 변경은 섞지 않는다.
- 기존 엄격한 분석 계약(`worker.snapshot()`의 정식 분석/저장 정합성, `quality_ledger`의 현장 승인 요구, 실패 시 기존 DB 최신값 보존 및 신규 정식 쓰기 0건)을 절대 완화하지 않는다.
- 테스트는 저장소 외부 격리 venv(`C:\Anti\.venv-awqm`, `requirements-browser.txt`, `PYTHONNOUSERSITE=1`)에서 실행한다.
- 현장 검증 상태는 `FIELD_UNVERIFIED`를 유지한다.
