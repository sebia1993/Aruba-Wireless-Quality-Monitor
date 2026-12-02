---
name: awqm-review
description: AWQM diff 또는 수집·DB·대시보드 결함 제보를 독립적으로 재현·검토하고 확인된 영향과 미입증 우려를 보고한다.
---

# 독립 검토

변경 작성자가 아닌 검토자에게 기준/후보 SHA, 작업 의도, 검토 대상 diff, 합성 시나리오를 전달한다. 읽기 전용 checkout 또는 독립 세션에서 `git status --short`, `git rev-parse HEAD`, `git diff <base>...HEAD`를 확인한다. 독립 환경을 확보하지 못하면 그 사실을 명시한다.

[기능 맵](../../../docs/agent-harness/FEATURE_MAP.md)에서 정상 대조군과 제보된 실패를 같은 경로로 실행한다. 예를 들어 SQLite 쓰기 제보라면 기존 두 행의 값·시각·이력을 보관한 후 합계만 어긋난 후속 응답을 수집해 신규 쓰기와 기존 상태를 각각 대조한다. `python -m tools.collect_once_validation "$app"`은 후보의 설치된 실행 파일과 격리된 Windows runner가 필요하다. 소스 재생 결과와 실제 frozen 수집 결과의 범위를 각각 적는다.

확인한 결함은 ID, 심각도·영향, 두 SHA, 파일과 줄, 실행 명령·환경·시간, 기대/실제, 재현 결과, 증거 위치, 검토자 및 한계와 함께 남긴다. 하나의 원인은 한 건으로 합친다. 재현에 실패한 주장은 `UNPROVEN`, 확인할 수 없었던 보안 우려는 잔여 위험으로 기록한다. 검증한 범위에서 결함이 없으면 `no verified findings`와 실행 범위를 기록한다. 검토 세션에서는 제품 변경이나 병합을 수행하지 않는다.
