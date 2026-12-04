# AWQM 순차 기능 개편 진행 상태 (PROGRESS)

```yaml
plan_version: v1.1
branch: feature/awqm-sequential-reform-20261204
baseline_sha: 9c67b237fe1c018734a2edd3264ef305bcc067cf
current_stage: S05
stage_status: IN_PROGRESS
current_checkpoint: S05-01
last_completed_checkpoint: S04-04
last_approved_stage: S04
active_agent: Antigravity
updated_at_kst: 2026-12-04T21:10:00+09:00
last_product_commit: a6cd00ac2e31cd62fb0895fd0798f76635b55a57
last_verified_product_commit: a6cd00ac2e31cd62fb0895fd0798f76635b55a57
last_verified_tests:
  - "S04 full unittest on a6cd00ac: python -m unittest discover -s tests -v (1083 ran: 1082 passed, 0 failed, 1 skipped)"
  - "S04 clean-SHA checks on a6cd00ac: t04_evidence (PASS, B 28/28, M 11/11), aos810_replay (PASS), S04 Chromium UI (PASS, 0 page errors)"
  - "S04 browser gates on a6cd00ac: ui2_browser_validation (8 displays), browser_validation (14/14), browser_device_validation (27/27)"
next_action: "S05-01~S05-05: RE-005 Active/Standby AP 및 단말 부하 분포 (B+C) — 동일 클러스터 대표 WLC 연계 수집, 다중 클러스터/부분 등록 분리, 진단·원문 캡처·마지막 유효값 보존, 중복 없는 Active AP 보조 집계 및 UI/회귀 검증"
blockers: []
field_validation: FIELD_UNVERIFIED
next_stage_authorized: false
```

## 단계별 현황표

> 요구사항 확정률: 9/9 (RE-001~RE-009) · 구현 완료: 4/9 (RE-004, RE-001, RE-002, RE-003) · 단계 검증 완료: 5/11 (S00·S01·S02·S03·S04 승인) · 사용자 결과 승인: 5/11 (S00, S01, S02, S03, S04)

| 단계 | 요구사항 | 상태 | 사용자 단계 승인 | 검증 증거 |
|---|---|---|---|---|
| S00 | 기준선/인계 체계 준비 | APPROVED | 결과 승인 (2026-12-04) | [S00.md](evidence/S00.md) |
| S01 | RE-004 | APPROVED | 결과 승인 (2026-12-04) | [S01.md](evidence/S01.md) |
| S02 | RE-001 | APPROVED | 결과 승인 (2026-12-04) | [S02.md](evidence/S02.md) |
| S03 | RE-002 | APPROVED | 결과 승인 (2026-12-04) | [S03.md](evidence/S03.md) |
| S04 | RE-003 | APPROVED | 결과 승인 (2026-12-04) | [S04.md](evidence/S04.md) |
| S05 | RE-005 | IN_PROGRESS | 시작 승인 (2026-12-04, 결과 승인 대기) | [S05.md](evidence/S05.md) (진행 중) |
| S06 | RE-009 | NOT_STARTED | 미승인 | 없음 |
| S07 | RE-006 | NOT_STARTED | 미승인 | 없음 |
| S08 | RE-007 | NOT_STARTED | 미승인 | 없음 |
| S09 | RE-008 | NOT_STARTED | 미승인 | 없음 |
| S10 | 전체 통합 검증 | NOT_STARTED | 미승인 | 없음 |

## 현재 단계 체크포인트 (S05 — RE-005 Active/Standby AP 및 단말 부하 분포 (B+C))

- [ ] `S05-01`: `show lc-cluster group-membership`, `show lc-cluster load distribution ap`, `show lc-cluster load distribution client` 실행 조건/대표 WLC 선정/명령 예산/응답 파싱 검증 및 실제 시간차를 합성 재현. 명령별 미실행·시간 정합성·멤버 구성·합계 불일치 이유 수집.
- [ ] `S05-02`: 동일 클러스터 그룹 단위로 대표 WLC에서 멤버십과 AP/Client load를 예산 내 연계 수집. 필요한 경우 AP/Client 수집을 각각 멤버십과 짝지어 분할; 30초 정합 조건을 무조건 완화하지 않는다. WLC당 직렬 실행·기본 수집 우선·CPU 보호·명령/시간 한도 유지. 예산 초과 시 보류 후 사유 및 재시도 계획 표시. 다중 클러스터/미완전 등록 시 전체를 하나의 클러스터로 강제 합산하지 않음.
- [ ] `S05-03`: 기존 파서의 self/peer, 멤버 IP, Total/행 합계 검증과 상충 판정을 유지. 마지막 유효 집계/출처/시간/범위를 보존. 권한 및 보유 조건 내 클러스터 명령의 진단 결과·원문 열람을 지원(추가 SSH 없이 기존 캡처 보호·한도 준수).
- [ ] `S05-04`: 기본 데이터는 cluster load 결과. 사용할 수 없을 때 `show ap active details`에서 검증된 활성 소유 AP만 중복 없이 보조 집계. 보조값을 cluster 공식 Total 또는 Standby/단말 수로 추정하지 않음. 서로 다른 출처/시간을 합산하지 않음. WLC별 Active/Standby AP·Client, 비율, 최대·최소 편차, 집계 범위 및 부분/갱신 지연 표시. `0`/미확인 명확히 구분.
- [ ] `S05-05`: 단일/다중 클러스터, 등록 일부, 시간차 30초 경계, 정상 load/불일치 Total, representative 교체, CPU 보호·시간 부족, 충돌·재접속, 보조 Active AP 중복, 필터 적용 및 마지막 성공값 검증. 정상 수집 사이에 불필요한 전체 빈 결과 방지.

## 사용자 승인 이력

| 날짜 (KST) | 단계 | 승인 구분 | 사용자 원문 (민감정보 제거) | 대상 기준/제품 SHA 및 증거 | 다음 단계 시작 허용 |
|---|---|---|---|---|---|
| 2026-12-04 | S00 | 단계 시작 승인 | `S00 시작 승인. 기준선과 전용 브랜치 및 인계 체계만 준비해.` | 기준 `9c67b237fe1c018734a2edd3264ef305bcc067cf` (제품 코드 변경 없음) · [S00.md](evidence/S00.md) | `false` (S01 미승인) |
| 2026-12-04 | S00 / S01 | S00 결과 승인 · S01 시작 승인 | `승인할게` → 명확화 선택: `S00 결과 승인, S01 시작 승인 (S01만 진행 후 종료 보고)` | S00 원격 HEAD `235dc4d97837a6d13edc1d646465bd9a2302a1a7` (기준선 `9c67b237fe1c018734a2edd3264ef305bcc067cf`) · [S00.md](evidence/S00.md) | `S01`만 시작 허용 (`S02` 미승인) |
| 2026-12-04 | S01 / S02 | S01 결과 승인 · S02 시작 승인 | `승인` → 명확화 선택: `S01 결과 승인, S02 시작 승인 (S02만 진행 후 종료 보고)` | S01 제품 SHA `0261185f45860fc2b5d65c2e3efd7ca5cb690a08` (원격 HEAD `c92be50412c20eec2d630f99eeb7750b346cf0be`) · [S01.md](evidence/S01.md) | `S02`만 시작 허용 (`S03` 미승인, `next_stage_authorized: false`) |
| 2026-12-04 | S02 / S03 | S02 결과 승인 · S03 시작 승인 | `S00 결과 승인, S03 시작 승인.` → 명확화 선택: `S02 결과 승인, S03 시작 승인 (S03만 진행 후 종료 보고)` | S02 제품 SHA `5b60d077e296d4e33cc8c39f0c822ee644a58acc` (원격 HEAD `1f4e5e3c73b8b9b364d08e0c6124e2c6dc090dad`) · [S02.md](evidence/S02.md) | `S03`만 시작 허용 (`S04` 미승인, `next_stage_authorized: false`) |
| 2026-12-04 | S03 / S04 | S03 결과 승인 · S04 시작 승인 | `S03 결과 승인, S04 시작 승인` | S03 제품 SHA `114d642ece78e491b5b02e9f2e0335eed0788353` (원격 HEAD `b501f328713e3d1173e1c06b3ec14c6c027f5dcd`) · [S03.md](evidence/S03.md) | `S04`만 시작 허용 (`S05` 미승인, `next_stage_authorized: false`) |
| 2026-12-04 | S04 / S05 | S04 결과 승인 · S05 시작 승인 | `S04 결과 승인, S05 시작 승인` | S04 제품 SHA `a6cd00ac2e31cd62fb0895fd0798f76635b55a57` (원격 HEAD `a4782ca575082df8f9946d9301e669e811c7196d`) · [S04.md](evidence/S04.md) | `S05`만 시작 허용 (`S06` 미승인, `next_stage_authorized: false`) |

## 참조 문서

- 작업지시서 원본: [WORK_ORDER_KO.md](WORK_ORDER_KO.md) (`v1.1`, SHA-256: `A984A2357C3894C2B45557BA2BB0D0BE16644CE8EA0C7A34B9079AAB3FC688EF`)
- 인계 문서: [HANDOFF.md](HANDOFF.md)
- 단계별 증거: [evidence/S00.md](evidence/S00.md) · [evidence/S01.md](evidence/S01.md) · [evidence/S02.md](evidence/S02.md) · [evidence/S03.md](evidence/S03.md) · [evidence/S04.md](evidence/S04.md) · [evidence/S05.md](evidence/S05.md)
- 기존 저장소 지침·인계: [AGENTS.md](../../AGENTS.md) · [기존 인계](../agent-harness/HANDOFF.md) · [기능 맵](../agent-harness/FEATURE_MAP.md) · [영향 매트릭스](../agent-harness/IMPACT_MATRIX.md) · [미해결 항목](../agent-harness/KNOWN_ISSUES.md) · [CI 절차](../CI_WORKFLOW.md)
