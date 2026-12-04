# AWQM 순차 기능 개편 작업 인계 (HANDOFF)

## 현재 작업 지점

- **활성 도구**: none (S04 완료 · 사용자 승인 대기)
- **시작/갱신 시각 (KST)**: `2026-12-04T19:42:00+09:00`
- **전용 브랜치**: `feature/awqm-sequential-reform-20261204`
- **고정 기준선 SHA**: `9c67b237fe1c018734a2edd3264ef305bcc067cf`
- **직전 승인 단계**: `S03` (`APPROVED`, 제품 SHA `114d642ece78e491b5b02e9f2e0335eed0788353`)
- **현재 단계 / 상태**: `S04` (RE-003 WLC 클러스터 관측 고정 표시 (B)) / **`AWAITING_APPROVAL`**
- **마지막 완료 체크포인트**: `S04-04`
- **최종 검증 제품 SHA**: `a6cd00ac2e31cd62fb0895fd0798f76635b55a57`
- **다음 단계 착수 허용 여부**: `next_stage_authorized: false` (**사용자 명시 승인 전 S05 착수 금지**)

## 다음 정확한 작업 1개

- **승인 대기**: 사용자의 명시적 **`S04 결과 승인, S05 시작 승인`**을 받은 뒤, `PROGRESS.md`에 승인 이력을 기록하고 `S05-01` (`RE-005 Active/Standby AP 및 단말 부하 분포 (B+C)` — `local_diagnostics.py`, `worker.py`, `scheduler.py`, `cluster.py`, `engine.py`, `device_monitor.py`, `operations_overview.py`, `static/unified.js`의 클러스터 멤버십 및 AP/Client load 연계 수집·시간차 30초 경계·파서/보조 집계 경로 조사 및 합성 재현)부터 착수한다.

## S04 완료 요약 및 인계 주의사항

- **S04 구현 핵심**:
  - `awqm/cluster.py` · `awqm/diagnostic_view.py`: 기존 엄격 `ClusterMonitor.report()`(`nodes`/`links`/`load`, IP 비노출) 계약을 불변 유지하면서 `last_confirmed_links`·`link_history`·`cross_check_status`·`last_membership_success_at` 및 `DiagnosticView.cluster_continuity()`를 추가해 게시 만료·일시 중지·멤버십 만료 중에도 등록 WLC 목록과 최근 확인 링크(`마지막 확인/현재 미확인`)를 보존.
  - `awqm/device_monitor.py` · `awqm/desktop_operations.py` · `awqm/diagnostic_web.py` · `awqm/operations_overview.py`: 등록 인벤토리(`profiles.list()` / `service_cfg.targets`)를 WLC 카드 고정 기준으로 사용(등록 삭제·권한 변경 외 카드 제거 금지), 호스트네임 및 허용 범위의 관리 IP(로컬 데스크톱 루프백, 서비스 `admin` 권한만), SSH 연결·CPU/메모리·멤버십·교차 확인·마지막 성공/다음 예정 분리, 필터 적용 시 전체 등록 카드 유지 + `matches_filter` 강조, 미등록 peer 비등록(`unknown_member_observations` 카운트만 노출), 관측·연결 부재의 WLC Down 오분류 금지(`outage_inferred: False`).
  - `awqm/static/unified.js` · `awqm/static/unified.css`: WLC 클러스터 카드에 고정 등록 표시·필터 일치/범위 외 배지·호스트네임/허용 관리 IP·분리 상태 항목과 논리 멤버십(현재 상호 확인 / 정합성 보류·상충 / 최근 확인·현재 미확인 / 미등록 peer 안내) 반영.
- **검증 현황 (`a6cd00ac2e31cd62fb0895fd0798f76635b55a57`)**: 전체 Python 단위 테스트 `1,083건` (`1,082 pass / 0 fail / 1 non-Windows skip`), `t04_evidence` (`B 28/28, M 11/11`), `aos810_replay_validation`, S04 전용 Chromium UI 검증, `ui2_browser_validation` (8조합), `browser_validation` (14/14), `browser_device_validation` (27/27) 7개 전 게이트 통과.
- **유지 제약**:
  - S05 이후에도 기존 엄격 분석/저장/보안/CLI 파서 계약, S01~S04 계약을 약화하지 않는다.
  - 테스트는 저장소 외부 격리 venv(`requirements-browser.txt`, `PYTHONNOUSERSITE=1`)에서 실행한다.
  - `main` 병합·태그·릴리스·배포 금지. 현장 검증 상태는 `FIELD_UNVERIFIED`를 유지한다.
