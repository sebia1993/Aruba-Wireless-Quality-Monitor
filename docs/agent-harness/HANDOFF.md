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
| 006 | 다음 확인 지점은 스킬 발견·시나리오 평가와 정확한 HEAD의 Windows 6개 job 및 내부 패키지 목록이다. 후보 증거는 Git 밖에 보관한다. |

현장 장비·실사용 DB와 72시간 인수는 사용자 담당인 FIELD_UNVERIFIED다. 자동 발견이 불가능한 제품은 해당 저장소의 SKILL.md를 직접 열어 같은 기능 맵으로 진행한다. [승인 범위](../../AGENTS.md) 밖의 main 병합·태그·릴리스 게시·메일은 별도 승인이 필요하다.
