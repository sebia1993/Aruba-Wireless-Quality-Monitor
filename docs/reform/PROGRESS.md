# AWQM 순차 기능 개편 진행 상태 (PROGRESS)

```yaml
plan_version: v1.1
branch: feature/awqm-sequential-reform-20261204
baseline_sha: 9c67b237fe1c018734a2edd3264ef305bcc067cf
current_stage: S08
stage_status: IN_PROGRESS
current_checkpoint: S08-01
last_completed_checkpoint: S07-04
last_approved_stage: S07
active_agent: Antigravity
updated_at_kst: 2026-12-05T00:25:00+09:00
last_product_commit: 76af575d8182440850ce90c84164eb27fd8d904a
last_verified_product_commit: 76af575d8182440850ce90c84164eb27fd8d904a
last_verified_tests:
  - "S07 full unittest on 76af575d: python -m unittest discover -s tests -v (1100 ran: 1099 passed, 0 failed, 1 skipped)"
  - "S07 clean-SHA checks on 76af575d: t04_evidence (PASS, B 28/28, M 11/11), aos810_replay (PASS), S07 Chromium UI (PASS: Desktop+Service operator/admin, 0 page errors, 0 extra SSH)"
  - "S07 browser gates on 76af575d: ui2_browser_validation (8 displays), browser_validation (14/14), browser_device_validation (27/27)"
next_action: "S08-01~S08-05: RE-007 종합 현황 전역 필터/등록 WLC 선택 간소화, 대상별 즉시 필터(6GHz/미확인 포함), 일반 목록에서 수집 표·원문 분리 후 공통 수집 진단 통합 및 원문 ①②③·추가 SSH 0회 검증"
blockers: []
field_validation: FIELD_UNVERIFIED
next_stage_authorized: false
```

## 단계별 현황표

> 요구사항 확정률: 9/9 (RE-001~RE-009) · 구현 완료: 7/9 (RE-004, RE-001, RE-002, RE-003, RE-005, RE-009, RE-006) · 단계 검증 완료: 8/11 (S00~S07 승인) · 사용자 결과 승인: 8/11 (S00, S01, S02, S03, S04, S05, S06, S07)

| 단계 | 요구사항 | 상태 | 사용자 단계 승인 | 검증 증거 |
|---|---|---|---|---|
| S00 | 기준선/인계 체계 준비 | APPROVED | 결과 승인 (2026-12-04) | [S00.md](evidence/S00.md) |
| S01 | RE-004 | APPROVED | 결과 승인 (2026-12-04) | [S01.md](evidence/S01.md) |
| S02 | RE-001 | APPROVED | 결과 승인 (2026-12-04) | [S02.md](evidence/S02.md) |
| S03 | RE-002 | APPROVED | 결과 승인 (2026-12-04) | [S03.md](evidence/S03.md) |
| S04 | RE-003 | APPROVED | 결과 승인 (2026-12-04) | [S04.md](evidence/S04.md) |
| S05 | RE-005 | APPROVED | 결과 승인 (2026-12-04) | [S05.md](evidence/S05.md) |
| S06 | RE-009 | APPROVED | 결과 승인 (2026-12-04) | [S06.md](evidence/S06.md) |
| S07 | RE-006 | APPROVED | 결과 승인 (2026-12-05) | [S07.md](evidence/S07.md) |
| S08 | RE-007 | IN_PROGRESS | 시작 승인 (2026-12-05, 결과 승인 대기) | [S08.md](evidence/S08.md) (진행 중) |
| S09 | RE-008 | NOT_STARTED | 미승인 | 없음 |
| S10 | 전체 통합 검증 | NOT_STARTED | 미승인 | 없음 |

## 현재 단계 체크포인트 (S08 — RE-007 관측 필터 및 CLI 원문 간소화 (B, RE-009 반영))

- [ ] `S08-01`: 종합 현황은 통합 검색과 기본 WLC 선택만 제공. 전역 `관측 범위 적용`, `범위 초기화`, `SSID별 관측` 버튼 제거/이동. 현재 적용 범위와 전체값/선택값을 명시. WLC ID 직접 입력을 등록 장비 선택으로 변경.
- [ ] `S08-02`: WLC/AP/단말 및 해당 상세·보조 보기의 필요한 필터만 제공. 필터 선택 즉시 적용(텍스트 검색은 적절한 debounce 또는 Enter), 해당 필터 내부에 초기화 제공. 관련 없는 Radio 위험/장애 상태 필터 전파 방지. SSID별 관측은 AP 화면의 SSID 집계/상세 경로로 이동. 기존 대역(6GHz 및 미확인 포함)·정확한 SSID/BSSID·AP 검색 의미 보존. 지원하지 않는 필터를 임의 적용하지 않음.
- [ ] `S08-03`: WLC별 수집 출처 표, 구조 진단, 원문 보기 버튼을 일반 목록에서 분리. 상단 수집 상태/대상 상세에서 여는 수집 진단에 WLC·명령별 상태/시각/파싱 이유/최근 원문 제공. 기본 관제 화면에 펼쳐 보이지 않게 함. 실제 CLI 원문은 사용자 명시 클릭과 권한 확인 후만 표시.
- [ ] `S08-04`: 기존 원문 ①②③, 수집 시점 고정, 일반 중지 후 최근 원문 재열기, 계정/세션 변경 시 폐기 및 캡처 만료 사유를 보존. 필터 변경/원문 열기·닫기·탭 전환·자동 갱신에서 추가 SSH 0회 및 비밀 정보 비노출 테스트.
- [ ] `S08-05`: WLC 4대 및 다수 AP/단말에서 화면 가독성, 필터 조작, pagination·빈/오류 상태, 동일 범위 검색, 접근성/키보드/기존 화면 배율 브라우저 테스트.

## 사용자 승인 이력

| 날짜 (KST) | 단계 | 승인 구분 | 사용자 원문 (민감정보 제거) | 대상 기준/제품 SHA 및 증거 | 다음 단계 시작 허용 |
|---|---|---|---|---|---|
| 2026-12-04 | S00 | 단계 시작 승인 | `S00 시작 승인. 기준선과 전용 브랜치 및 인계 체계만 준비해.` | 기준 `9c67b237fe1c018734a2edd3264ef305bcc067cf` (제품 코드 변경 없음) · [S00.md](evidence/S00.md) | `false` (S01 미승인) |
| 2026-12-04 | S00 / S01 | S00 결과 승인 · S01 시작 승인 | `승인할게` → 명확화 선택: `S00 결과 승인, S01 시작 승인 (S01만 진행 후 종료 보고)` | S00 원격 HEAD `235dc4d97837a6d13edc1d646465bd9a2302a1a7` (기준선 `9c67b237fe1c018734a2edd3264ef305bcc067cf`) · [S00.md](evidence/S00.md) | `S01`만 시작 허용 (`S02` 미승인) |
| 2026-12-04 | S01 / S02 | S01 결과 승인 · S02 시작 승인 | `승인` → 명확화 선택: `S01 결과 승인, S02 시작 승인 (S02만 진행 후 종료 보고)` | S01 제품 SHA `0261185f45860fc2b5d65c2e3efd7ca5cb690a08` (원격 HEAD `c92be50412c20eec2d630f99eeb7750b346cf0be`) · [S01.md](evidence/S01.md) | `S02`만 시작 허용 (`S03` 미승인, `next_stage_authorized: false`) |
| 2026-12-04 | S02 / S03 | S02 결과 승인 · S03 시작 승인 | `S00 결과 승인, S03 시작 승인.` → 명확화 선택: `S02 결과 승인, S03 시작 승인 (S03만 진행 후 종료 보고)` | S02 제품 SHA `5b60d077e296d4e33cc8c39f0c822ee644a58acc` (원격 HEAD `1f4e5e3c73b8b9b364d08e0c6124e2c6dc090dad`) · [S02.md](evidence/S02.md) | `S03`만 시작 허용 (`S04` 미승인, `next_stage_authorized: false`) |
| 2026-12-04 | S03 / S04 | S03 결과 승인 · S04 시작 승인 | `S03 결과 승인, S04 시작 승인` | S03 제품 SHA `114d642ece78e491b5b02e9f2e0335eed0788353` (원격 HEAD `b501f328713e3d1173e1c06b3ec14c6c027f5dcd`) · [S03.md](evidence/S03.md) | `S04`만 시작 허용 (`S05` 미승인, `next_stage_authorized: false`) |
| 2026-12-04 | S04 / S05 | S04 결과 승인 · S05 시작 승인 | `S04 결과 승인, S05 시작 승인` | S04 제품 SHA `a6cd00ac2e31cd62fb0895fd0798f76635b55a57` (원격 HEAD `a4782ca575082df8f9946d9301e669e811c7196d`) · [S04.md](evidence/S04.md) | `S05`만 시작 허용 (`S06` 미승인, `next_stage_authorized: false`) |
| 2026-12-04 | S05 / S06 | S05 결과 승인 · S06 시작 승인 | `S05 결과 승인, S06 시작 승인` | S05 제품 SHA `d3c59149829eb5b71ef552f82a41b9e96d80c630` (원격 HEAD `124240e91355504a847c5a5e2095d0c70f3b25e8`) · [S05.md](evidence/S05.md) | `S06`만 시작 허용 (`S07` 미승인, `next_stage_authorized: false`) |
| 2026-12-04 | S06 / S07 | S06 결과 승인 · S07 시작 승인 | `결과 승인, s07 시작 승인.` | S06 제품 SHA `e8333be436b4b0a99e7998aef8360d16057382e2` (원격 HEAD `834b52e572892959e0fb80983314c2913e62da7a`) · [S06.md](evidence/S06.md) | `S07`만 시작 허용 (`S08` 미승인, `next_stage_authorized: false`) |
| 2026-12-05 | S07 / S08 | S07 결과 승인 · S08 시작 승인 | `S07 결과 승인, S08 시작 승인.` | S07 제품 SHA `76af575d8182440850ce90c84164eb27fd8d904a` (원격 HEAD `b11f2de3173e87fe24f1adc284843410e5775af2`) · [S07.md](evidence/S07.md) | `S08`만 시작 허용 (`S09` 미승인, `next_stage_authorized: false`) |

## 참조 문서

- 작업지시서 원본: [WORK_ORDER_KO.md](WORK_ORDER_KO.md) (`v1.1`, SHA-256: `A984A2357C3894C2B45557BA2BB0D0BE16644CE8EA0C7A34B9079AAB3FC688EF`)
- 인계 문서: [HANDOFF.md](HANDOFF.md)
- 단계별 증거: [evidence/S00.md](evidence/S00.md) · [evidence/S01.md](evidence/S01.md) · [evidence/S02.md](evidence/S02.md) · [evidence/S03.md](evidence/S03.md) · [evidence/S04.md](evidence/S04.md) · [evidence/S05.md](evidence/S05.md) · [evidence/S06.md](evidence/S06.md) · [evidence/S07.md](evidence/S07.md) · [evidence/S08.md](evidence/S08.md)
- 기존 저장소 지침·인계: [AGENTS.md](../../AGENTS.md) · [기존 인계](../agent-harness/HANDOFF.md) · [기능 맵](../agent-harness/FEATURE_MAP.md) · [영향 매트릭스](../agent-harness/IMPACT_MATRIX.md) · [미해결 항목](../agent-harness/KNOWN_ISSUES.md) · [CI 절차](../CI_WORKFLOW.md)
