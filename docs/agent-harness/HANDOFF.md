# AWQM Agent Harness 인계

작업 브랜치는 `feature/awqm-agent-harness`이고 재확인한 기준 main은 `846bf4db7f2ba37512587384e195c83f9313eaa7`이다. 문서 기준과 원격 main의 차이는 0개 커밋이었다. 제품 소스 1.0.13의 수집·화면·SQLite 동작은 기존 자산이다. 작업 범위는 저장소용 Markdown 스킬과 개발 문서, 후보 검증, PR 초안 보고다.

### 처음 열었을 때

```powershell
git status --short --branch
git rev-parse HEAD
git diff --name-status 846bf4db7f2ba37512587384e195c83f9313eaa7...HEAD
gh run list --workflow windows-build.yml --branch feature/awqm-agent-harness --commit (git rev-parse HEAD) --event workflow_dispatch
```

실제 후보 SHA는 위의 HEAD다. 원격 후보의 `candidate.json.source_sha`와 해당 run의 `headSha`를 함께 대조한다. HEAD가 바뀌면 이전 PASS의 범위도 그 커밋까지다. [현재 CI 절차](../CI_WORKFLOW.md)

### 인계할 근거

| 단계 | 확인한 범위와 재개 위치 |
|---|---|
| 001 | [기능 맵](FEATURE_MAP.md). CLI/SSH, 수집, 로컬·공유 웹, 저장, RF·Windows 및 의존성 자산의 진입점과 전제. |
| 002 | [검증 스킬](../../.agents/skills/awqm-verify/SKILL.md). 합성 Radio 2행을 SQLite와 Chromium까지 비교한 replay. |
| 003 | [영향 분석](IMPACT_MATRIX.md). 변환·peer 식별·쓰기 보류·미리보기 경계를 관련 fixture로 검증한다. |
| 004 | [리뷰](../../.agents/skills/awqm-review/SKILL.md)와 [디버깅](../../.agents/skills/awqm-debug/SKILL.md). 독립 소스 시험에서 합계 불일치가 기존 DB를 바꾼다는 제보는 재현되지 않았다. [상태](KNOWN_ISSUES.md) |
| 005 | [결정 기록](DECISIONS.md)과 [재개 스킬](../../.agents/skills/awqm-handoff/SKILL.md). 새 세션은 Git에서 후보를 직접 확인한다. |
| 006 | [호환성](COMPATIBILITY.md)에서 4개 자동 선택 시도와 네이티브 실행 차단, 명시 호출, 체크표 재시험을 구별한다. [검증 기록](ACCEPTANCE.md)에서 단계별 결과와 SHA별 Windows 증거를 확인한다. |

다음 작업자는 위 명령으로 현재 HEAD에 해당하는 workflow_dispatch 실행을 찾아 6개 작업과 같은 실행의 패키지 해시를 인계 보고서와 대조한다. Antigravity는 격리된 시험 계정과 프로필에서만 목록·명시 호출·자연어 선택을 다시 확인한다. Codex의 읽기 전용 명령 실행이 가능한 환경에서는 같은 네 가지 운영 질문을 다시 실행한다.

현장 장비·실사용 DB와 72시간 인수는 사용자 담당인 FIELD_UNVERIFIED다. 자동 발견이 불가능한 제품은 해당 저장소의 SKILL.md를 직접 열어 같은 기능 맵으로 진행한다. [승인 범위](../../AGENTS.md) 밖의 main 병합·태그·릴리스 게시·메일은 별도 승인이 필요하다.
