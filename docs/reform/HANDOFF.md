# AWQM 순차 기능 개편 작업 인계 (HANDOFF)

## 현재 작업 지점

- **직전 작업 도구**: Antigravity (S01 완료 후 세션 종료 → `active_agent: none`)
- **갱신 시각 (KST)**: `2026-12-04T18:22:43+09:00`
- **전용 브랜치**: `feature/awqm-sequential-reform-20261204`
- **고정 기준선 SHA**: `9c67b237fe1c018734a2edd3264ef305bcc067cf`
- **최종 검증 제품 커밋 SHA**: `0261185f45860fc2b5d65c2e3efd7ca5cb690a08`
- **현재 단계 / 상태**: `S01` (RE-004 Radio 관측 상태 및 신선도 개선 (B)) / **`AWAITING_APPROVAL`**
- **마지막 완료 체크포인트**: `S01-05`
- **마지막 승인 단계**: `S00` (`S01` 결과 승인 및 `S02` 시작 승인 대기 중)

## S01 (RE-004) 완료 요약

1. **단일 표시 신선도·상태 모델 도입 (`awqm/radio_observation_status.py`)**:
   - 9개 관측 상태(`observed`, `delayed`, `failed`, `protection_withheld`, `permission_denied`, `not_run`, `unidentified`, `storage_failed`, `publication_delayed`)와 3개 현장 품질 검증 상태(`attested`, `unattested`, `not_evaluated`)를 직교 차원으로 분리.
   - 예정 수집 주기(로컬 60~600s, 서비스 safe/standard/보호 2배) + 허용 지연(`DISPLAY_GRACE_SECONDS=30`) + 연결 generation + 시각 역전(`clock_skew`) 방어 기반의 표시용 신선도 계산을 단일 모듈에 집중.
2. **수집·식별·DB 커밋·게시 파이프라인 추적 (`scheduler.py`, `worker.py`, `aos8.py`, `device_monitor.py`, `local_diagnostics.py`, `engine.py`, `service_runtime.py`)**:
   - 기존 `worker.snapshot()`, `merge_radios()`, `Store`, `QualityLedger`, `Incidents`의 엄격 분석·저장·승인 계약은 변경하지 않음.
   - 락프리 `radio_pipeline_snapshot`, 데스크톱 주기/보호 동기화, DB 커밋 시각 추적, `DashboardPublication` 상태 전이 즉시 게시를 추가.
3. **API 투영 및 미식별 참고 격리 (`diagnostic_view.py`, `operations_overview.py`)**:
   - 기존 `freshness`/`quality`/`risk_status`/`kpis` 호환성을 유지하면서 `radio_observation`(명시적 분모·집계 기준, WLC별 파이프라인 추적, 물리 Radio 관측 vs 검증 별도 집계, `display_error_not_outage: true`)과 참고 전용 `unidentified_reference`(MAC/IP/`radio_id` 제거, 물리 집계·DB·위험 평가 완전 격리)를 제공.
4. **UI 반영 (`static/unified.js`, `static/diagnostic.js`, `static/unified.css`)**:
   - 종합 현황/NOC/RF 및 AP 품질 관측 화면에 **Radio 관측 및 검증 상태** 패널, 분리된 `관측 상태`·`품질 검증` 열, 상세 드로어 WLC 추적, 미식별 원본 Radio 참고 표, 게시 지연/저장 실패 비장애 안내를 반영.
5. **검증 완료 (`tests/test_radio_observation_status.py` + 전체 회귀)**:
   - 전체 단위 테스트 1,062건 중 1,061건 통과(1건 비Windows 제외), `t04_evidence.py` clean SHA 통과, Chromium 4종(`ui2_browser_validation`, `browser_validation`, `browser_device_validation`, `aos810_replay_validation`) + S01 전용 UI 검증 모두 통과.

## 다음 작업자(Codex / Antigravity)를 위한 재개 안내

- **현재 상태는 `AWAITING_APPROVAL`이다.** 다음 세션은 §0.1 분기표에 따라 사용자의 **실제 메시지에 `S01 결과 승인`과 `S02 시작 승인`이 모두 확인되기 전에는 개발을 시작하지 않는다.**
- 승인 확인 후 `S02` (RE-001 최근 단말수 합계 (B))에 착수할 때는:
  1. `docs/reform/PROGRESS.md`에서 `S01`을 `APPROVED`로 갱신·승인 이력을 기록하고 `S02`를 `IN_PROGRESS` / `S02-01`로 기록·커밋·push한다.
  2. 로컬 검증은 `PYTHONNOUSERSITE=1`과 `requirements-browser.txt`가 설치된 저장소 외부 격리 venv에서 실행한다.
  3. 첫 체크포인트 `S02-01`: `device_monitor.py`, `worker.py`, `engine.py`, `aos8.py` (`merge_association_tables`), `diagnostic_view.py`, `operations_overview.py`, `static/unified.js`에서 명령별 마지막 정상 Association 관측/coverage/충돌 경로를 확인하고, 표시용 독립 단말수 집계와 RF 분석용 엄격 시간 정합성 계약을 분리 설계한다.

## 주의사항 및 범위 제한

- `S02`~`S10` 및 `main` 병합·태그·릴리스 게시·배포 메일은 별도 사용자 승인 대상이다.
- 실제 사내 WLC/AAA, 현장 Windows 11, 72시간 연속 운영은 `FIELD_UNVERIFIED`를 유지한다.
