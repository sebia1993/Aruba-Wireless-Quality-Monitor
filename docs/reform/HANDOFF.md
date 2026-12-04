# AWQM 순차 기능 개편 작업 인계 (HANDOFF)

## 현재 작업 지점

- **활성 도구**: Antigravity (S00 진행 중 — 초기 체크포인트 동기화)
- **인계/갱신 시각 (KST)**: `2026-12-04T16:59:07+09:00`
- **전용 브랜치**: `feature/awqm-sequential-reform-20261204`
- **고정 기준선 SHA**: `9c67b237fe1c018734a2edd3264ef305bcc067cf` (`origin/main` 일치, `v1.0.21` 빌드 소스 `c57ac679e11891dc336017d94f43be38daaa0170`과 트리 차이 0건)
- **현재 단계 / 상태**: `S00` (기준선 고정 및 공통 인계 체계) / `IN_PROGRESS`
- **마지막 완료 체크포인트**: `S00-02`
- **다음 미완료 체크포인트**: `S00-03`
- **제품 코드 변경**: 없음 (`null`)

## 완료된 내용 (S00-01 ~ S00-02)

1. 저장소 원격(`https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor.git`), 작업 트리 clean 상태, 기존 `AGENTS.md`·`docs/agent-harness/`·`docs/CI_WORKFLOW.md`·`.agents/skills/` 규칙 확인.
2. 분석 기준(`9c67b237fe1c018734a2edd3264ef305bcc067cf`)과 실제 `origin/main` 및 `v1.0.21` 빌드 소스가 동일함을 확인하고 전용 브랜치 `feature/awqm-sequential-reform-20261204` 생성.
3. 승인된 작업지시서 원문을 `docs/reform/WORK_ORDER_KO.md`에 무수정 보관하고, `docs/reform/PROGRESS.md`, `docs/reform/HANDOFF.md`, `docs/reform/evidence/S00.md` 생성 및 `docs/agent-harness/HANDOFF.md` 연결 항목 추가(과거 이력 보존).

## 다음 정확한 작업 1개

- **`S00-03` 수행**: 기준선(`9c67b237fe1c018734a2edd3264ef305bcc067cf` 트리, 제품 코드 무변경)에서 `python -m unittest discover -s tests -v` 실행, Windows/Chromium 및 exact-SHA CI 실행 가능 여부 점검, 기존 사용자 설정과 CLI 파서 보존 기준을 `docs/reform/evidence/S00.md`에 기록.

## 주의사항 및 제약

- S00에서는 제품 기능 코드를 수정하지 않는다.
- S00 완료 후 `AWAITING_APPROVAL`로 기록·push·원격 확인 뒤 세션을 종료한다.
- 사용자의 명시적 결과 승인 및 S01 시작 승인 없이는 S01 이후 작업을 착수하지 않는다.
- `main` 병합, 태그, 릴리스 게시, 배포 메일은 본 작업 범위 밖이며 별도 승인 대상이다.
- 실제 사내 WLC/AAA·현장 Windows 11·72시간 운영은 `FIELD_UNVERIFIED` 상태를 유지한다.
