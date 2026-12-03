---
name: awqm-verify
description: AWQM 수집·CLI 파싱·관측 저장·대시보드·Windows 패키지 변경에 대해 기존 합성 검증 도구를 선택하고 실행 증거로 후보를 판정한다.
---

# AWQM 변경 검증

### Launch

[기능별 진입점](references/features/README.md)에서 변경한 동작과 그 결과를 사용하는 경로를 고른다. 정확한 명령·입력·부작용은 [기능 맵](../../../docs/agent-harness/FEATURE_MAP.md)에서 확인한다. 결과가 화면에 나타나는 문제면 패키지나 브라우저의 실제 사용자 경로까지 연다. 웹 표, 로컬 메모리, SQLite 최신값과 이력은 각각 증명이 필요하다.

### Doctor

저장소 루트에서 `git rev-parse HEAD`, `git status --short`, `python --version`, `python -m pip check`로 소스와 인터프리터를 기록한다. 실행할 카드가 요구하는 브라우저·버전·플랫폼, 새 외부 증거 경로, 루프백 주소와 빈 포트, 격리된 테스트 프로필을 확인한다. 설치·서비스는 disposable Windows runner에서 수행한다. 운영 장비·계정·실사용 DB를 시험 입력으로 선택하지 않는다.

### Drive

실행 전에 fixture에서 기대값을 정한다. 예를 들어 Radio는 두 구간에 한 행씩, 마지막 합계가 2인 경우와 같은 두 행에 합계만 3인 경우를 대조한다. 기존 replay와 packaged collector에서 같은 실행의 구분선·필드, 저장 행과 값, API 및 브라우저 행을 따라간다. CLI 필드 변경은 해당 명령의 카드로 시작한다. 성능/권한 문제는 각각 저장·웹 카드의 실제 진입점으로 이동한다.

### Evidence

작업별 외부 경로에 base/candidate SHA와 dirty, 도구 버전·OS, 실행 명령, 시작 시각과 경과, 종료 코드, 대상·입력(synthetic), 기대/관찰, artifact SHA-256 또는 정확한 CI run/job, 한계를 기록한다. 보고에는 비식별 요약만 넣는다. 해당 기대값을 실제 관찰하면 `PASS`, 다르면 `FAIL`, 선행 조건 부족은 `BLOCKED`, 근거 있는 적용 제외는 `SKIP`, 아직 시도하지 않은 항목은 `NOT_RUN`이다. 사내 실장비·72시간은 합성 결과와 독립적으로 `field_validated=false` 및 `FIELD_UNVERIFIED`로 유지한다.

### Cleanup

스스로 연 브라우저, 루프백 fixture, 임시 프로필만 종료한다. SHA에 묶인 증거는 보존하고 작업 트리 상태를 다시 확인한다. 일반 점검 기본 명령의 최근 원문은 로컬 프로세스 메모리에만 유한 보관하며(32 MiB/128 snapshot, 정밀 추가 명령 Client/Neighbors는 명시적 1회 실행 전용), 현장 원문·식별자·비밀은 DB·로그·체크표·Git·CI·채팅으로 옮기지 않는다.

### Escalation

실행 환경이나 설치 권한이 없으면 실패한 선행 조건, 대체로 실행한 범위, 남은 정확한 명령을 적는다. 기준이 모호하거나 원문 반출이 필요해 보이는 경우, 로컬에서만 확인 가능한 항목과 비식별 체크표로 전환한다. 운영 장비 인수 및 제품 변경·게시 결정은 소유자의 별도 범위다.
