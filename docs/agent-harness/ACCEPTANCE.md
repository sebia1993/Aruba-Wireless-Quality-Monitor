# Agent Harness 후보 인수 기록

2026-12-03에 최신 원격 main `846bf4db7f2ba37512587384e195c83f9313eaa7`을 작업지시서와 대조했다. 사이에 추가된 커밋은 0개였다. 1.0.9~1.0.13에 반영된 수집기와 표 파서 보호는 기존 시험으로 확인했다. 아래는 Windows 개발 PC의 격리된 합성 시험 결과다. SHA는 검증할 때 체크아웃한 커밋이며, dirty는 그때 미커밋 문서가 있었는지를 뜻한다.

| 단계 | 판정 | 실행과 관찰 | 증거 |
|---|---|---|---|
| AHE-001 | PASS | 기능 9개, 상대 경로 99개와 CI 명령 11개 확인. 범례 5개, 표 선택 24개 시험 통과. | [기능 맵](FEATURE_MAP.md) · `ahe001-readiness/map-check.json`, `map-inventory.json` |
| AHE-002 | PASS | 같은 합성 Radio 응답에서 분리·변환·SQLite·API 투영·Chromium 표시 각 2행. 최초 불일치 없음. 미확정 표와 2행/합계 3인 응답은 정식 RF 반영 각각 0건. | [검증 스킬](../../.agents/skills/awqm-verify/SKILL.md) · `verify-replay.json` |
| AHE-003 | PASS | 불완전 peer 식별 관련 4개, 부분 수집·저장 무결성 10개 통과. | [영향 매트릭스](IMPACT_MATRIX.md) · `impact-peer.json`, `impact-collection.json` |
| AHE-004 | PASS | 저장 검증기 대조군 4개 통과. 별도 검토자가 같은 DB에서 정상 → 합계 불일치 → RF 값까지 바꾼 불일치 → 합계 복구를 수집. 신규 쓰기 2/0/0/2건, 실패 때 기존 시각·값·이력 보존. 제보는 `UNPROVEN`. | [제보 상태](KNOWN_ISSUES.md) · `independent/result.json` |
| AHE-005 | PASS | 새 검토 세션이 Git에서 실제 SHA, 미커밋 상태, 다음 시험, 승인과 현장 인수 범위를 복원. 문서 링크 16개·6개 CI 작업·push 대상 3개 확인 및 새 로컬 복제본의 지정 SHA checkout 성공. | [재개 절차](HANDOFF.md) · `handoff-smoke.json`, `ahe005-policy-receipt.json` |
| AHE-006 | BLOCKED (일부 통과) | 스킬 등록, 명시 호출, 시나리오 결과와 호환성 제한을 개별 판정했다. 최종 Windows 후보와 현장 인수의 판정은 별도로 확인한다. | [호환성 및 사례](COMPATIBILITY.md) · [후보 확인 절차](../CI_WORKFLOW.md) |

### 로컬 증거 식별

기준 소스의 범례 시험은 clean, 단계 002·003·004의 작성 중 시험은 각각 `efabc10`, `48527b8`, `23a057d`의 문서 변경 상태였다. 독립 SQLite 검토는 clean `645575c`, 새 세션 재개는 같은 커밋의 문서 변경 상태였다. 다섯 스킬이 커밋된 clean `8c3f7a2`에서도 합성 replay, 표 선택 24개, SQLite 네 대조군을 다시 실행했다. 각 SHA는 이 브랜치에서 `git rev-parse <축약 SHA>`로 확인할 수 있다.

| 보관 대상 | SHA-256 |
|---|---|
| 초기 범례 시험 출력 | `9fe9bb019f3f769e558ec861a567b00eccde84812361a201a9f2ff0f1382b6c0` |
| AHE-002 Chromium replay 출력 | `03e1885e384a45b2ebc6ad5ff90385e5dbef552de7df86218c4e951f6ebed847` |
| 독립 SQLite 결과 JSON | `437b2aecce42557acb18a53f3f0bb57ca7a43e90bc49513fcf511e0e0b34dad9` |
| 8c3f7a2의 Chromium replay 출력 | `54c2688b44f6e102f6a1037c92fa1294a63c2156f23ec73a040df6b4c022c281` |

합성 시험 영수증에서 SHA·작업 트리·도구·OS, 대상·합성 여부, 실행 시각·소요 시간·명령·종료 상태, 기대값·실제값·해시와 한계를 확인할 수 있다. AHE-005의 최초 인계 smoke에는 명령별 시각·경과 시간이 없으며, 정책 점검 요약에는 링크·작업·브랜치·checkout 결과가 남아 있다. 후속 clean checkout 수동 재개 측정은 호환성 기록에 포함했다. 로컬 증거는 인계 보고서가 가리키는 저장소 밖의 경로에 있다. 최초 실패한 검증도 해당 시도의 범위와 함께 보존했다. 현장 데이터·원문이나 시험 stdout은 Git에 넣지 않는다.

### 최종 후보의 Windows 판정

[스킬을 등록한 커밋의 Windows 실행](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/46995796853)의 소스는 `8c3f7a2245f1de52a8d44820f723ca4c307c9371`다. 최종 후보는 이 문서까지 커밋한 별도 SHA에서 다시 검증한다. 최종 커밋의 SHA를 커밋 본문에서 자기 참조할 수 없으므로 `git rev-parse HEAD`, [브랜치의 전체 실행 목록](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/workflows/windows-build.yml?query=branch%3Afeature%2Fawqm-agent-harness)과 같은 실행의 `candidate.json.source_sha`로 식별한다. 소유자에게 전달하는 최종 보고서와 PR 초안에 그 SHA, 실행 ID, 6개 작업 결과, 테스트·skip 사유와 패키지 해시를 함께 기록한다.

패키지 판정에는 다운로드한 실제 설치 파일과 후보 영수증의 SHA-256, 같은 실행의 내부 ZIP 파일 목록·허용 운영 문서·정적 파일·frozen 모듈을 대조한다. 일반 사용자·설치 앱·서비스 시험이 소비한 후보의 식별값도 대조한다. 결과는 같은 실행에 한해 사용한다. [동일 후보 대조 절차](../VALIDATION.md)

### 사용자 현장 인수

실제 사내 WLC, AAA, 회사 Windows 11 설치·재부팅, 실운영 DB와 72시간 연속 운영은 사용자 담당 `FIELD_UNVERIFIED`다. 프로그램 버전은 1.0.13이며 PR 초안 이후의 병합·태그·릴리스·메일은 별도 승인 사항이다. [현장 검증](../FIELD_VALIDATION.md) · [승인 범위](DECISIONS.md)
