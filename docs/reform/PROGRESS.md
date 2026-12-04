# AWQM 순차 기능 개편 진행 상태 (PROGRESS)

```yaml
plan_version: v1.1
branch: feature/awqm-sequential-reform-20261204
baseline_sha: 9c67b237fe1c018734a2edd3264ef305bcc067cf
current_stage: S02
stage_status: IN_PROGRESS
current_checkpoint: S02-01
last_completed_checkpoint: S01-05
last_approved_stage: S01
active_agent: Antigravity
updated_at_kst: 2026-12-04T18:26:34+09:00
last_product_commit: 0261185f45860fc2b5d65c2e3efd7ca5cb690a08
last_verified_product_commit: 0261185f45860fc2b5d65c2e3efd7ca5cb690a08
last_verified_tests:
  - "S01 full unittest: python -m unittest discover -s tests -v (1062 ran: 1061 passed, 0 failed, 1 skipped)"
  - "S01 clean checks on 0261185f: test_radio_observation_status + test_windows_runtime (16/16), t04_evidence (PASS), aos810_replay (PASS), S01 Chromium UI (PASS)"
  - "S01 browser gates: ui2_browser_validation (8 displays), browser_validation (14/14), browser_device_validation (27/27)"
next_action: "S02-01: device_monitor.py, worker.py, engine.py, aos8.py(merge_association_tables), diagnostic_view.py, operations_overview.py, static/unified.js에서 Association 관측·coverage·충돌 경로 확인 및 표시용 단말수 집계와 RF 분석용 시간 정합성 계약 분리"
blockers: []
field_validation: FIELD_UNVERIFIED
next_stage_authorized: false
```

## 단계별 현황표

> 요구사항 확정률: 9/9 (RE-001~RE-009) · 구현 완료: 1/9 (RE-004) · 단계 검증 완료: 2/11 (S00·S01 승인) · 사용자 결과 승인: 2/11 (S00, S01)

| 단계 | 요구사항 | 상태 | 사용자 단계 승인 | 검증 증거 |
|---|---|---|---|---|
| S00 | 기준선/인계 체계 준비 | APPROVED | 결과 승인 (2026-12-04) | [S00.md](evidence/S00.md) |
| S01 | RE-004 | APPROVED | 결과 승인 (2026-12-04) | [S01.md](evidence/S01.md) |
| S02 | RE-001 | IN_PROGRESS | 시작 승인 (2026-12-04, 결과 승인 대기) | [S02.md](evidence/S02.md) (진행 중) |
| S03 | RE-002 | NOT_STARTED | 미승인 | 없음 |
| S04 | RE-003 | NOT_STARTED | 미승인 | 없음 |
| S05 | RE-005 | NOT_STARTED | 미승인 | 없음 |
| S06 | RE-009 | NOT_STARTED | 미승인 | 없음 |
| S07 | RE-006 | NOT_STARTED | 미승인 | 없음 |
| S08 | RE-007 | NOT_STARTED | 미승인 | 없음 |
| S09 | RE-008 | NOT_STARTED | 미승인 | 없음 |
| S10 | 전체 통합 검증 | NOT_STARTED | 미승인 | 없음 |

## 현재 단계 체크포인트 (S02 — RE-001 최근 단말수 합계 (B))

- [ ] `S02-01`: 명령별 마지막 정상 Association 관측/coverage/충돌의 경로 확인. 전체 단말수의 표시용 독립 집계와 RF 분석용 시간 정합성 계약을 분리.
- [ ] `S02-02`: 표시용 유효기간을 실제 수집 정책에 연동. 동일 연결 문맥에서 최신 완전 파싱 결과 활용, 중복 active MAC 제거 및 상충/로밍 단말 보류 표시. 0대·데이터 없음 구분.
- [ ] `S02-03`: 전체 집계(등록 전체 coverage), 부분 집계(관측된 범위/누락 WLC), 마지막 전체 성공값(갱신 지연 표시)을 분리. 부분값을 전체값으로 표기 금지. 선택 범위 집계가 불가능할 때 이유 표시. BSS 연결수와 고유 단말수를 혼동하지 않는다.
- [ ] `S02-04`: 4/4→3/4→0/4→복구, 정상 0대, 150/300초 경계, 600초 설정, AP 식별 실패, WLC 간 동일 단말/충돌, 파싱 오류, 재접속 및 중지 케이스 테스트.

## 사용자 승인 이력

| 날짜 (KST) | 단계 | 승인 구분 | 사용자 원문 (민감정보 제거) | 대상 기준/제품 SHA 및 증거 | 다음 단계 시작 허용 |
|---|---|---|---|---|---|
| 2026-12-04 | S00 | 단계 시작 승인 | `S00 시작 승인. 기준선과 전용 브랜치 및 인계 체계만 준비해.` | 기준 `9c67b237fe1c018734a2edd3264ef305bcc067cf` (제품 코드 변경 없음) · [S00.md](evidence/S00.md) | `false` (S01 미승인) |
| 2026-12-04 | S00 / S01 | S00 결과 승인 · S01 시작 승인 | `승인할게` → 명확화 선택: `S00 결과 승인, S01 시작 승인 (S01만 진행 후 종료 보고)` | S00 원격 HEAD `235dc4d97837a6d13edc1d646465bd9a2302a1a7` (기준선 `9c67b237fe1c018734a2edd3264ef305bcc067cf`) · [S00.md](evidence/S00.md) | `S01`만 시작 허용 (`S02` 미승인) |
| 2026-12-04 | S01 / S02 | S01 결과 승인 · S02 시작 승인 | `승인` → 명확화 선택: `S01 결과 승인, S02 시작 승인 (S02만 진행 후 종료 보고)` | S01 제품 SHA `0261185f45860fc2b5d65c2e3efd7ca5cb690a08` (원격 HEAD `c92be50412c20eec2d630f99eeb7750b346cf0be`) · [S01.md](evidence/S01.md) | `S02`만 시작 허용 (`S03` 미승인, `next_stage_authorized: false`) |

## 참조 문서

- 작업지시서 원본: [WORK_ORDER_KO.md](WORK_ORDER_KO.md) (`v1.1`, SHA-256: `A984A2357C3894C2B45557BA2BB0D0BE16644CE8EA0C7A34B9079AAB3FC688EF`)
- 인계 문서: [HANDOFF.md](HANDOFF.md)
- 단계별 증거: [evidence/S00.md](evidence/S00.md) · [evidence/S01.md](evidence/S01.md) · [evidence/S02.md](evidence/S02.md)
- 기존 저장소 지침·인계: [AGENTS.md](../../AGENTS.md) · [기존 인계](../agent-harness/HANDOFF.md) · [기능 맵](../agent-harness/FEATURE_MAP.md) · [영향 매트릭스](../agent-harness/IMPACT_MATRIX.md) · [미해결 항목](../agent-harness/KNOWN_ISSUES.md) · [CI 절차](../CI_WORKFLOW.md)
