# AWQM 순차 기능 개편 작업 인계 (HANDOFF)

## 현재 작업 지점

- **활성 도구**: Antigravity (S04 진행 중)
- **시작/갱신 시각 (KST)**: `2026-12-04T19:21:00+09:00`
- **전용 브랜치**: `feature/awqm-sequential-reform-20261204`
- **고정 기준선 SHA**: `9c67b237fe1c018734a2edd3264ef305bcc067cf`
- **직전 완료 단계**: `S03` (`APPROVED`, 제품 SHA `114d642ece78e491b5b02e9f2e0335eed0788353`, 원격 HEAD `b501f328713e3d1173e1c06b3ec14c6c027f5dcd`)
- **현재 단계 / 상태**: `S04` (RE-003 WLC 클러스터 관측 고정 표시 (B)) / **`IN_PROGRESS`**
- **마지막 완료 체크포인트**: `S03-04`
- **현재 체크포인트**: `S04-01`

## 다음 정확한 작업 1개

- **`S04-01`~`S04-03`**: `awqm/cluster.py`, `awqm/diagnostic_view.py`, `awqm/desktop_operations.py`, `awqm/diagnostic_web.py`, `awqm/device_monitor.py`, `awqm/operations_overview.py`, `awqm/static/unified.js`에서 등록 WLC 고정 인벤토리 카드 유지, SSH/CPU·메모리/멤버십/교차확인/일정 분리, 최근 확인 링크(`마지막 확인/현재 미확인` 구분) 및 미등록 peer 비등록 계약을 구현한다.

## 주의사항 및 범위 제한

- 이번 세션은 **S04 (RE-003)만** 수행한다. S05~S10 변경은 섞지 않는다.
- `ClusterMonitor.report()` 및 `DiagnosticView.page()["cluster"]`에 원시 관리 IP를 절대 노출하지 않는다 (`test_cluster.py` 계약 유지). 관리 IP는 허용 범위(로컬 데스크톱 루프백, 서비스 `admin` 권한)에서만 표시한다.
- 최근 확인된 링크는 반드시 `마지막 확인 / 현재 미확인`으로 별도 표기하며 현재 `connected_observed` 연결 확정으로 위장하지 않는다.
- 관측·연결 부재를 실제 WLC Down으로 오분류하지 않으며, 미등록 peer는 카드나 링크에 임의 등록하지 않는다.
- 테스트는 저장소 외부 격리 venv(`requirements-browser.txt`, `PYTHONNOUSERSITE=1`)에서 실행한다.
- 현장 검증 상태는 `FIELD_UNVERIFIED`를 유지한다.
