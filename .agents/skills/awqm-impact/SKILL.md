---
name: awqm-impact
description: AWQM diff 또는 명시적인 가상 변경의 영향 범위와 회귀 시험을 고른다. CLI 필드가 저장·검색·권한·설치 경계를 거쳐 어디까지 전파되는지 판단할 때 사용한다.
---

# 변경 영향 판정

1. 실제 기준 커밋을 확인한다. `git diff --name-status <base>...HEAD`와 `git diff <base>...HEAD -- <path>`로 바뀐 심볼을 찾는다. 작업 트리 변경은 `git diff`와 `git diff --cached`로 별도로 확인한다. 가정으로 검토하는 파일은 수정하지 않는다.
2. 심볼을 읽거나 쓰는 경로를 `rg -n <symbol>`로 찾아 [영향 매트릭스](../../../docs/agent-harness/IMPACT_MATRIX.md)의 불변식에 대응한다. 한 호출에서 받은 원문, 파싱된 레코드, 저장한 관측, 화면에 표시한 행을 구별한다.
3. 직접 영향과 간접 영향마다 가장 작은 판별 시험과 기존 전체 게이트를 선택한다. [기능 맵](../../../docs/agent-harness/FEATURE_MAP.md)에서 입력과 실행 조건을 확인하고 하나 이상 실행한다. 공통 모듈·빌드·requirements·불명확한 diff는 전체 Windows 후보 검증에 포함한다.
4. 위치와 심볼, 기대한 불변식, 실행 명령·SHA·결과·증거, 아직 실행하지 않은 경로와 위험을 인계한다. 추론과 관찰을 나눠 기록한다. 실제 장비와 72시간 인수는 담당자 확인까지 FIELD_UNVERIFIED다.
