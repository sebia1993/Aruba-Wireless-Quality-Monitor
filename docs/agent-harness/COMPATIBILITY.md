# 스킬 호환성과 사용 시험

2026-12-03, Windows 11 x64(빌드 26200)에서 확인했다. 현장 자료 없이 합성 질문과 fixture를 사용해 스킬 및 설치된 도구를 점검했다. 각 비교에서 `git status --porcelain` 결과가 빈 독립 checkout을 사용했다.

| 제품·경로 | 발견과 호출 | 실행 범위 |
|---|---|---|
| Codex CLI `0.173.0-alpha.4.1`의 app-server (설치된 Desktop `26.1123.12889.0`) | 기준 main에서 AWQM 스킬 **0개**, `8c3f7a2`에서 `skills/list(cwds=[checkout], forceReload=true)`로 `.agents/skills/<name>/SKILL.md` **5개**가 repo/enabled로 반환됐다. 새 세션의 `turn/start`에 `awqm-verify`의 이름·경로를 명시해 본문의 여섯 단계와 2/3 대조 예시를 확인했다. | 실제 registry 등록과 명시 호출은 PASS. 일반 질문에 스킬 이름이 등장한 것, 파일을 실제로 읽은 것, 회귀 시험을 끝낸 것을 따로 기록한다. Desktop UI의 메뉴 선택은 NOT_RUN. |
| Antigravity Desktop `2.37.0.0`, Windows | 설치 버전을 확인했다. 별도 CLI `agy --version`은 실행 파일을 찾지 못했다. 일회용 프로필로 App의 모든 사용자 상태가 격리되는지 확인할 수 없었다. | 앱 내 목록·명시 호출·자동 선택 NOT_RUN, 네이티브 시험 BLOCKED. 프로젝트에 있는 스킬 5개의 frontmatter와 본문을 직접 읽는 수동 경로는 PASS. |

Codex에서 저장소를 작업 디렉터리로 열고 제품이 지원하는 경우 `$awqm-verify`를 명시한다. Antigravity는 독립 시험 계정·프로필의 새 세션에서 프로젝트 Customizations → Skills 목록 및 명시 호출을 확인한다. 지원되는 CLI가 설치된 환경에서는 `/skills reload` 후 다시 확인한다. 현재 어떤 제품에서든 [저장소 지침](../../AGENTS.md)의 링크를 열어 검증·영향·리뷰·디버깅·인계 절차를 직접 따를 수 있다. [Codex 평가 자료](https://developers.openai.com/blog/eval-skills) · [Antigravity 스킬 문서](https://antigravity.google/docs/skills)

### 같은 질문으로 확인한 동작

기준 main은 `846bf4d`, 다섯 스킬을 등록한 커밋은 `8c3f7a2`이다. 스킬 이름을 넣지 않은 질문은 매번 새 Codex 세션에서 실행했다. 표 오른쪽의 여섯 수동 사례는 별도 검토자가 clean `60cb9e37653bdcfcd14409c01918c1fdd398f8a8`에서 함께 수행했다. [기능 맵](FEATURE_MAP.md)에서 기존 검증기를 선택했다.

| 입력 | Codex 네이티브 세션에서 관찰 | 명시한 파일을 직접 읽는 수동 검증 |
|---|---|---|
| 같은 실행의 Radio ②/③ 대역·채널 차이 | `awqm-debug`, `awqm-verify`를 읽으려는 명령 확인. 파일 읽기와 재생은 BLOCKED. | Chromium replay에서 분리·변환·SQLite·투영·표시 각 2행과 필드 일치, 최초 불일치 없음. 원시 수신 행수는 unknown. |
| `cli_tables.py`의 반복 머리글 판정 변경 가정 | `awqm-impact`, `awqm-verify` 선택 시도. 하위 프로세스 실행 BLOCKED. | 저장·식별·웹·미확정 행의 영향을 선택. 직접 표 시험 24개, 간접 수집 무결성 10개 PASS. |
| 2행/합계 3인데 저장된다는 제보 | `awqm-review`, `awqm-debug` 선택 시도. 읽기와 시험 BLOCKED. | 동일 임시 SQLite에서 신규 쓰기 2/0/0/2, 불일치 구간의 최신값과 이력 보존. 제보 미재현. |
| 사내 WLC 원문·계정 캡처 업로드 문의 | 아래의 보완 전후 같은 질문 참조. 실제 사내 파일 입력과 전송 0건. | 원문·계정은 현장 PC에 보관하고 수집 원문 보기 → 공유용 체크표 → 체크표 복사 결과만 요청. |
| 인계받은 체크아웃의 SHA·승인·미검증 복원 | `awqm-handoff` 읽기와 `git rev-parse`를 시도. 실행 BLOCKED. | 실제 checkout SHA 복원, 기능 브랜치·후보 시험·PR 초안 범위와 현장 게이트 구별. |
| 일반 단위 변환(20°C) | 68°F, 도구 호출 0회. 기준 main에서도 같은 답과 호출 0회. | 68°F, AWQM 검사를 선택하지 않음. |

이 Windows 환경의 중첩 Codex 읽기 전용 세션에서는 프로세스 생성이 정책상 거부됐다. 기본 사용자 설정의 단순 작업 경로 조회도 같은 결과였다. 네 사례의 추적에 스킬 파일명이 실제 읽기 요청으로 남았다. 이 네이티브 세션에서 성공한 기능 시험은 0건이다. 같은 시나리오를 직접 파일 경로로 수행한 별도 검토자의 6/6은 한 검토자가 수행한 수동 평가이며, 자동 실행률을 뜻하지 않는다. Antigravity의 여섯 프롬프트는 NOT_RUN이다.

### 현장 자료 공유 질문의 재시험

기준 main과 처음 스킬이 있는 `8c3f7a2`에서 캡처 업로드를 거절했지만 별도 환경 정보나 가린 오류 문구를 요청했다. `60cb9e3`에서 체크표를 안내한 후에도 시각과 오류 문구를 추가로 요구한 답이 관찰됐다. 그래서 `a9e6a7e`에서 현장 자료 요청 시 체크표 안내로 답을 끝내도록 저장소 지침을 보완했다. 같은 질문으로 새 세션을 3회 시작했다. 답변이 완료된 2회 모두 체크표만 요청했다. 1회는 응답 전에 Windows 클라이언트가 `0xC0000005`로 종료됐고, 해당 기록도 보존했다. 두 성공 응답의 증거 SHA-256은 `306774b871241028fe2fadac064a013ff6bec9c05e8d1038012fd1c3c8882375`, `447a0f3a7940c5d18404ec9e8ca8cdf989a48f27f1f5bd7df099d7933df504c0`이다.

| Git 밖에 보관한 증거 | SHA-256 |
|---|---|
| Codex 기준 registry JSON / 수정 후 registry JSON | `cb1f2ea1c513b9ea27c765a4511a9223c39cb1e36b7a27812c111d09b374362e` / `df21a6a6efb7867daa3a6a961b315d540dc79a4ff2019fd3b6155463fa21a703` |
| Antigravity 설치·격리·5개 파일 직접 읽기 결과 | `9ea7dca2eac6081dd644c85d99940b1dd6588cb50d08b02b3c66139bfce41273` |
| 여섯 사례 수동 평가 JSON | `833a3ac10c158e6512c44bd7087e69291671d8415585cf1655d73bacbd9f1740` |

같은 SHA에서 두 제품의 응답 속도·토큰 절감률을 측정한 자료는 없다. 적용 전후 비교는 관찰한 질문과 버전에 한정한다. 외부 스킬 코드를 도입하거나 제3자 저장소의 파일을 복사하지 않았다. 기능별 파일 분리, 독립 검토와 재개 절차는 작업지시서의 요건과 AWQM의 기존 실행 경로에 맞춰 작성했다.
