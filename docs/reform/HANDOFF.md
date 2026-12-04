# AWQM 순차 기능 개편 작업 인계 (HANDOFF)

## 현재 작업 지점

- **직전 작업 도구**: Antigravity (세션 종료 → `active_agent: none`)
- **갱신 시각 (KST)**: `2026-12-04T17:08:16+09:00`
- **전용 브랜치**: `feature/awqm-sequential-reform-20261204`
- **고정 기준선 SHA**: `9c67b237fe1c018734a2edd3264ef305bcc067cf` (`origin/main` 일치, `v1.0.21` 빌드 소스 `c57ac679e11891dc336017d94f43be38daaa0170`과 트리 차이 0건)
- **이전 체크포인트 커밋**: `18e4224ed9cf5f93c2717072baabc9b0d2d78941` (`S00-02` 초기 동기화)
- **현재 단계 / 상태**: `S00` (기준선 고정 및 공통 인계 체계) / **`AWAITING_APPROVAL`**
- **마지막 완료 체크포인트**: `S00-04`
- **마지막 승인 단계**: 없음 (`null`, S00 시작 승인만 존재하며 결과 승인 및 S01 시작 승인 대기 중)
- **제품 코드 변경 / 검증된 기준 소스 SHA**: 제품 변경 없음 (`last_product_commit: null`) / 검증 기준선 `9c67b237fe1c018734a2edd3264ef305bcc067cf`

## S00 완료 요약

1. **`S00-01`**: 저장소 원격, 작업 트리, 기존 `AGENTS.md`·`docs/agent-harness/`·`docs/CI_WORKFLOW.md`·`.agents/skills/` 규칙 및 기준선(`origin/main` = 문서 기준 = `v1.0.21` 트리) 일치 확인.
2. **`S00-02`**: 전용 브랜치 `feature/awqm-sequential-reform-20261204` 생성, 승인된 작업지시서 원문을 `docs/reform/WORK_ORDER_KO.md`에 무수정 보관, `PROGRESS.md`·`HANDOFF.md`·`evidence/S00.md` 작성 및 `docs/agent-harness/HANDOFF.md` 연결 추가(기존 이력 보존), 원격 동기화(`18e4224ed9cf5f93c2717072baabc9b0d2d78941`).
3. **`S00-03`**: 저장소 외부 격리 venv(`requirements-browser.txt` + `PYTHONNOUSERSITE=1`)에서 기준선 전체 단위 테스트 1,052건 실행 → **1,051건 통과, 0건 실패, 0건 오류, 1건 제외**(`test_non_windows`). `launcher.py --help`/`--runtime-info`, Playwright `1.65.2` + Chromium `159.0.8154.6` headless 기동, exact-SHA CI(`windows-build.yml` `workflow_dispatch`) 준비 상태 및 기존 사용자 설정·CLI 파서 보존 기준을 [evidence/S00.md](evidence/S00.md)에 기록.
4. **`S00-04`**: 제품 코드 무변경 확인 및 `AWAITING_APPROVAL` 상태로 원격 동기화 후 세션 종료.

## 다음 작업자(Codex / Antigravity)를 위한 재개 안내

- **현재 상태는 `AWAITING_APPROVAL`이다.** 다음 세션은 §0.1 분기표에 따라 사용자의 **실제 메시지에 `S00 결과 승인`과 `S01 시작 승인`이 모두 확인되기 전에는 개발을 시작하지 않는다.**
- 승인 확인 후 `S01` (RE-004 Radio 관측 상태 및 신선도 개선)에 착수할 때는:
  1. `docs/reform/PROGRESS.md`의 `S00` 상태를 `APPROVED`로 갱신하고 승인 이력을 추가한 뒤, `S01`을 `IN_PROGRESS` / `S01-01`로 기록·커밋·push한다.
  2. 로컬 테스트는 반드시 `PYTHONNOUSERSITE=1`과 `requirements-browser.txt`(`paramiko==5.1.0`, `cryptography==50.0.2`, `wsproto>=1.3.2,<2`, `pywin32`, `playwright==1.65.2`)가 설치된 **저장소 외부 격리 가상환경**에서 실행한다(시스템 전역 Python에는 사용자 site-packages의 `tests` 패키지 충돌 및 `wsproto` 누락·`paramiko 4.0.0` 불일치가 있음).
  3. 첫 체크포인트 `S01-01`: `awqm/device_monitor.py`, `worker.py`, `engine.py`, `diagnostic_view.py`, `operations_overview.py`, `local_diagnostics.py`, `service_runtime.py`의 실제 경로와 호출 관계를 확인하고 명령별 실행/마지막 성공/예정 시각/generation/AP 식별/DB 커밋/게시 상태 및 기존 유효기간 적용 지점을 분석한다.

## 주의사항 및 범위 제한

- S00에서는 제품 기능 코드를 1줄도 수정하지 않았다.
- `main` 병합, 태그, 릴리스 게시, 배포 메일은 본 작업 범위 밖이다.
- 실제 사내 WLC/AAA, 현장 Windows 11 프로필, 72시간 연속 운영은 `FIELD_UNVERIFIED`를 유지한다.
