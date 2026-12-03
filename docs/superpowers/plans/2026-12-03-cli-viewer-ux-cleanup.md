# AWQM 원문 보기·반복 표 파싱·관측 필터 — Codex 통합 확정 작업지시서

> **For agentic workers:** 이 작업은 Codex에서 수행한다. 설치돼 있다면 `superpowers:subagent-driven-development` 또는 `superpowers:executing-plans`를 사용해 아래 task를 순서대로 실행한다. 미설치 스킬 도입을 작업 선행 조건으로 만들지 않는다. 체크박스는 실제 완료한 경우에만 표시한다.

**Goal:** ① SSH 수신 원문을 보존하면서 ② 2-A 라인 에디터와 가역적 반복 구간 접기, ③ 3-A 데이터 그리드를 구현하고, 반복 표의 열 너비 차이에 따른 파싱 실패를 개선하며, 실시간 관측표에 단일 대역·SSID 필터를 추가한다. 창 바깥 클릭 닫기와 두 불필요한 기능 삭제도 함께 완료한다.

**Architecture:** Python의 최근 snapshot 수집·보관·grant 계약을 재사용한다. 파서는 각 반복 구간의 구분선에서 열 위치를 읽고 하나의 종료 합계와 명령 경계로 연결을 검증한다. ②의 접기는 원래 정규화 문자열과 분리한 표시 모델이며, 관측 필터는 기존 메모리 관측에서 페이지 분할 전에 적용한다. Vanilla JS/CSS와 native dialog를 확장하고 삭제 UI 전용 API만 정리한다.

**Tech Stack:** 기존 Python, HTML5 `<dialog>/<details>`, Vanilla JavaScript, CSS, unittest, Playwright 기반 저장소 검증 도구. 새 프레임워크·CDN·대형 편집기/그리드 의존성 없음.

**Spec:** [디자인·범위 명세](../specs/2026-12-03-cli-viewer-ux-cleanup-design.md). 이 작업지시서에도 실행에 필요한 요구·후보·경계·완료 조건을 함께 기록한다.

작성일·통합 확정일: **2026-12-03 KST** · 문서 개정: **통합 확정 v3 · Codex 인계용** · 지시서 상태: **2-A + 3-A 및 추가 선택 4개 모두 A안 확정 / 제품 구현 전**

**사용자 확정 기록:** 기존 “2-A, 3-A로 계획 확정”에 이어 사용자가 **“1. A안 / 2. A안 / 3. A안 / 4. A안”**을 선택했다. 각각 **② 반복 구간 접기 / 대역 단일 선택 / 검색 가능한 SSID 단일 선택 / 실시간 관측표에만 필터 적용**을 뜻한다. ③에는 대역·SSID 필터를 추가하지 않는다. 이미 요청한 `AMBIGUOUS_TABLE_BLOCKS` 개선을 포함해 Codex는 Task 0–6을 진행하며 선택을 다시 요청하지 않는다.

## 0. 저장소·브랜치·실행 범위

| 항목 | 값 |
|---|---|
| 저장소 | https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor |
| 분석 기준 main | `85cf2f3feed573dcb3faa00686472d38b2c40daa` |
| 기준 tree | `8251d39af5ddb7e2ba8c9032fa605134b0ed2ce9` |
| 기준 제품 버전 | `1.0.16` (`VERSION.txt` 확인값) |
| 생성한 작업 브랜치 | `feature/cli-viewer-ux-cleanup-20261203` |
| 구현 담당 | Codex |
| 디자인 비교 | [HTML 시안](../../design-previews/2026-12-03-cli-viewer-options.html) |
| 확정 조합 | **② 2-A 라인 에디터형 + ③ 3-A 데이터 그리드형 — 사용자 선택 완료** |
| 추가 확정 | **정리 A / 대역 A / SSID A / 적용 범위 A — 4개 모두 사용자 선택 완료** |
| 문서 개정 시작 HEAD | `101b630fd9482d82d113f4949bc4b91dcda57785` — 제품 구현 커밋이 아님 |

현재 브랜치의 문서 커밋을 이어서 사용한다. 이름이 같은 다른 브랜치를 새로 만들거나 main에서 바로 구현하지 않는다. 기존 작업 트리가 있으면 먼저 확인하고 보존한다. 브랜치에서 문서·시안을 준비한 상태를 제품 개발 완료로 표현하지 않는다.

```bash
git status --short --branch
git fetch origin
git switch feature/cli-viewer-ux-cleanup-20261203
# 로컬에 아직 없으면 위 switch 대신 아래 명령 사용
# git switch --track origin/feature/cli-viewer-ux-cleanup-20261203
git rev-parse HEAD
git log -5 --oneline
git diff --stat origin/main...HEAD
```

원격 main에 후속 변경이 있으면 해당 diff와 충돌 범위를 먼저 기록한다. 기존 작업을 덮어쓰는 reset/force push를 하지 않는다. 병합·릴리스·메일에 관한 과거 다른 작업의 승인을 이 작업에 전용하지 않는다. 이번 인계는 작업 브랜치의 구현·검증·커밋과 결과 보고를 위한 것이다.

**Codex 시작·재개 지침:** `AGENTS.md`와 `docs/agent-harness/HANDOFF.md`, 이 작업지시서와 디자인 명세를 읽고 현재 브랜치·작업 트리·후속 변경을 확인한다. 관련 저장소 스킬은 필요한 범위에서 사용한다. 이미 구현된 항목은 근거를 확인하고 나머지 Task 0–6을 구현·검증·커밋한다. 작업을 나눠 진행할 때는 완료 항목·남은 항목·실행한 검증·정확한 SHA를 `HANDOFF.md`에 갱신한다. 실행할 수 없는 검증은 차단 원인과 미검증 범위를 기록하고, 실행 가능한 작업은 계속 진행한다.

## 1. Global Constraints — 확정 요구사항

- **① SSH 수신 원문: 수정 없음.** `renderRawConsole()`·원문 selector·현재 표시 문자열을 보존한다.
- **②는 2-A 라인 에디터형 + 정리 A(반복 구간 접기), ③은 3-A 데이터 그리드형으로 확정한다.** 디자인 B/C와 정리 B/C는 미채택이다. 제품에 테마 선택기·전체/정리 비교 패널을 추가하지 않는다.
- **②의 기준 문자열과 파서 입력은 보존한다.** 접기는 표시 구간만 가리며 반복 데이터 행·합계·필드 값·공백·페이지 offset을 삭제하거나 재작성하지 않는다.
- **실시간 관측표만 필터링한다.** 대역 A는 전체/2.4 GHz/5 GHz, SSID A는 검색 가능한 정확값 단일 선택이다. Radio는 대역만, SSID/BSSID는 대역+SSID를 적용한다. ①②③·CPU·AP 인벤토리·명령 실행 상태·운영 대시보드에 새 필터를 전파하지 않는다.
- 창 바깥 클릭으로 닫기를 추가한다. 기존 닫기 버튼과 Escape도 유지한다.
- **현장 결과 공유용 체크표를 삭제한다.** UI만 숨기지 않고 전용 코드·상태·현재 안내를 정리한다.
- **선택 장비 1회 관측 기능을 삭제한다.** 해당 fieldset의 정밀 진단·추가 명령·AP 선택·1회 실행을 함께 제거한다.
- 일반 점검·자동 수집·원문 재열람·최신 snapshot 전환·현재 결과 표시를 유지한다.
- 기존 loopback/Origin/token 인증, raw 보관 한도, TTL, 계정 변경 폐기, 원문 복사 제한을 유지한다.
- 파싱 변경은 **Task 0의 반복 구간 연결 정책과 진단 사유 보완**으로 한정한다. 정규화 삭제 방식으로 오류를 우회하지 않는다. 데이터베이스 스키마, 60초 기본 주기, 트레이·설치·업데이트 구조를 새로 설계하지 않는다.
- 실장비 원문·계정·운영 IP·캡처를 개발 자료로 제출하도록 요구하지 않는다. 시안과 시험은 합성 fixture를 사용한다.

## 2. 확정 디자인과 이전 비교 기록

### 2.1 ② 정규화 후 텍스트

| 코드 | 디자인 | 구성과 장점 | 선택 시 고려 |
|---|---|---|---|
| **2-A · 사용자 확정** | 라인 에디터형 | 밝은 slate 본문 + 별도 줄번호 + 고정폭 + 검색 강조 + 줄바꿈 토글. 특정 줄·반복 헤더·열 정렬 대조에 적합 | soft wrap 시 줄번호가 논리적 원본 줄에 맞아야 함 |
| **2-B · 미채택 비교 기록** | 다크 로그형 | charcoal 배경과 밝은 문자, 절제된 줄번호, 현재 검색 강조. 어두운 화면을 선호할 때 적합 | 이번 구현 범위에 포함하지 않음 |
| **2-C · 미채택 비교 기록** | 문서 검토형 | 밝은 본문 + 수집 명령·줄 수·상태를 보여주는 좁은 요약 영역. 처리 문맥을 함께 확인 | 이번 구현 범위에 포함하지 않음 |

확정된 2-A는 `result.normalized` 전체를 기준 데이터로 보존한다. 정리 A는 확인된 반복 머리글·구분선·설명문을 원래 줄 범위가 있는 접기 표시로 바꾸며 언제든 전체를 펼칠 수 있다. 검색은 접힌 부분까지 포함한 원래 문자열을 대상으로 하고 결과 이동 시 해당 구간을 펼친다. 기본 줄바꿈 OFF, ON은 soft wrap이다. 본문 삭제·정렬·공백 정리·재파싱·원문 복사/다운로드는 추가하지 않는다.

### 2.2 ③ 파싱된 표

| 코드 | 디자인 | 구성과 장점 | 선택 시 고려 |
|---|---|---|---|
| **3-A · 사용자 확정** | 데이터 그리드형 | 고정 헤더 + 줄무늬 행 + 블록 종류/표시 행 수 + 독립 가로 스크롤. 여러 행·열 비교에 적합 | 정렬·필터·셀 편집 없이 기존 순서·값 유지 |
| **3-B · 미채택 비교 기록** | 요약+표형 | 제공된 블록/행 수와 변환 상태를 위에 요약하고 아래에 compact table | 이번 구현 범위에 포함하지 않음 |
| **3-C · 미채택 비교 기록** | 표+상세형 | 행 선택 시 오른쪽에 같은 행의 필드 전체를 세로로 표시. 열이 많은 응답에 적합 | 이번 구현 범위에 포함하지 않음 |

**확정안의 설계 근거:** 2-A는 기존 ①의 어두운 콘솔과 처리 단계를 분명하게 구분한다. 3-A는 현재 표 구조에서 변경 폭이 작고 AP/Radio 행 비교에 유리하다. 모두 값의 의미를 바꾸지 않는 표시 개선으로 제한하기 쉽다.

HTML 시안은 합성 데이터만 사용한 독립 비교 도구다. 시안의 ②/③ 선택 탭이나 옵션 버튼을 제품 전체 구조로 그대로 복사하지 않는다. 제품의 ①→②→③ 열린 details 구조와 ① 콘솔을 유지한다.

**선택 기록:** ② **2-A 라인 에디터형** / ③ **3-A 데이터 그리드형** 및 아래 추가 A안 네 가지 — **2026-12-03 KST 사용자 확정**. HTML은 기존 기본 디자인의 합성 시안이며 추가 확정 동작의 작동 데모를 의미하지 않는다. 구현 기준은 이 문서와 디자인 명세다.

### 2.3 추가 확정 선택과 적용 범위

| 사용자 응답 번호 | 확정 | 구현 내용 | 미채택 범위 |
|---|---|---|---|
| 1 | 정리 A | ②의 확인된 반복 구간 접기·펼치기, 원래 줄번호와 전체 검색 | 별도 정리 모드, 나란히 비교, 실제 정규화 삭제 |
| 2 | 대역 A | 전체/2.4 GHz/5 GHz 단일 선택 버튼 | 복수 대역 선택, 대역별 비교 화면 |
| 3 | SSID A | 전체 SSID 또는 정확한 SSID 한 개를 검색해 선택 | 복수 선택, SSID별 비교·집계 화면 |
| 4 | 적용 범위 A | 실시간 Radio·SSID/BSSID 관측표에 해당 필터 적용 | ③ 필터, AP/Radio 간 새 SSID 관계 추론, 운영 화면 전역 필터 |

대역 `전체`에는 6 GHz와 미확인 행도 포함한다. SSID 선택은 일반 검색의 부분 일치와 별개인 정확값 비교이며 기존 파싱값의 대소문자·내부 공백을 유지한다. 필터 변경은 기존 관측 조회만 수행하고 SSH/수집/파싱을 새로 시작하지 않는다.

구현 순서는 **Task 0 파서 → Task 1 기능 삭제 → Task 2 닫기·열람 상태 → Task 3 텍스트·접기 → Task 4 표 디자인 → Task 5 관측 필터 → Task 6 통합 검증·문서**다. 현장 자료의 외부 제출이나 추가 선택을 진행 조건으로 만들지 않는다.

## 3. 현재 구현과 직접 수정할 위치

| 파일 | 현재 역할 | 변경 방향 |
|---|---|---|
| `awqm/static/devices.html` | `#capture-controls`, `#capture-view`, 공유용 체크표 fieldset | 삭제할 두 영역 제거, 실시간 관측 도구줄에 필터 추가 |
| `awqm/static/local-capture.js` | showData, raw console, 최근 열람 grant, 정밀 1회 실행, 체크표 | 삭제 코드 정리, ②③ renderer 분리, backdrop 닫기 |
| `awqm/static/devices.css` | 장비/원문 화면과 ① 전용 CSS | ②③ 전용 scoped CSS 추가, 삭제 fieldset 규칙 제거 |
| `awqm/device_web.py` | capture API, read/search와 100행 페이지 | 전용 삭제 형식 정리, 관측 조건·옵션·건수를 페이지 분할 전에 계산 |
| `awqm/static/devices.js` | 관측 선택·검색·페이지·갱신 | 기억한 선택과 표별 실효 필터 구분, SSID 선택기, 지연 응답 방어 |
| `awqm/device_monitor.py` | 관측값을 표시 tuple로 투영 | 표시 문자열 변환 전 필터용 값·상태를 행과 함께 생성·게시 |
| `awqm/local_observation_filters.py` (신규) | 실시간 관측용 순수 필터 helper | 허용값 검증·정확 비교·전체 범위 SSID 옵션, 수집 I/O 없음 |
| `awqm/cli_tables.py`, `awqm/cli_legend_notes.py` | 표 연결·명령별 범례 | 각 구간 ruler 인정, 검증된 연결 조건과 명령별 설명문 경계 보존 |
| `awqm/cli_response.py`, `awqm/cli_structure.py`, `awqm/static/cli-structure.js` | 공개 구조 진단 | 허용된 고정 세부 사유를 직렬화·재정제·표시까지 전달 |
| `awqm/local_capture.py` | 최근 snapshot·legacy lease 보관 | 기본은 계약 보존. 죽은 전용 구현 정리는 호출 관계를 증명한 범위만 |
| `tools/browser_device_validation.py` | 원문 UI·권한·스냅샷·스타일 시험 | 삭제 기능을 전제로 한 준비 절차를 routine 수집으로 교체, 새 동작 검증 |
| `tools/aos810_replay_validation.py` | AOS fixture 재생 + UI 검증 | 삭제 버튼 의존 제거, 기존 파싱 기대값 유지 |
| `tools/device_settings_validation.py` | 설치본 원문/표 검증 | legacy start/view 대신 routine snapshot 경로로 전환 |
| `tests/test_local_capture.py` | local-capture API와 비공개 보관 검증 | 제거 형식 거절·부작용 0 시험, recent 보존 |
| `tests/test_recent_capture.py` | 최근 보관·grant·폐기 계약 | 기존 회귀 유지 |
| `tests/test_desktop_alerts.py` | 수집 실패/알림 fixture | 삭제 API에 의존하는 시험 준비만 변경 |

`window.localCapture.open/clear/update/checkLease` 인터페이스와 별도 **진단 정보 복사** 기능을 유지한다. `cli-structure.js`는 Task 0의 허용된 세부 사유 표시만 보완하고 기존 진단 의미를 바꾸지 않는다. 필터용 메타데이터는 표시 tuple로부터 추측하지 않으며 원문·정규화·capture API에 싣지 않는다.

## 4. Review Focus — 반드시 증명할 다섯 경계

1. **유효한 폭 변경과 손상된 열 경계의 혼동:** 같은 열의 구간별 일관된 폭 변경은 읽고, 구분선만 이동한 손상·완료된 별개 응답·불일치 합계는 거절한다. → Task 0.
2. **닫기·열람·필터의 늦은 응답:** 옛 요청·finally가 새 dialog/grant/선택/페이지를 덮어쓰지 않는다. → Task 2·5.
3. **정리로 인한 증거 손실:** 접힌 내용·반복 데이터·실패 지점·원래 줄번호를 보존하고 검색으로 접근한다. ③에는 필터가 없으며 preview는 저장 성공이 아니다. → Task 3·4.
4. **필터의 표시값 충돌과 페이지 누락:** 100행 밖의 SSID, 빈 SSID와 실제 이름 '미확인', 6 GHz·대역 미확인, 0건 선택을 정확히 처리한다. → Task 5.
5. **기능 삭제와 수집 수명주기:** 잔여 DOM 참조·유효 API의 인증 검증 손실·설치본의 일회 SSH 자동 종료 기대를 정리한다. → Task 1·6.

## 5. Task 0 — 반복 표의 열 너비 차이로 인한 파싱 오거절 수정

**확정 목표:** ① SSH 원문과 파서 입력인 정규화 본문을 보존하면서, 같은 명령 응답의 반복 표가 열 너비·들여쓰기만 달라졌다는 이유로 거절되는 경로를 개선한다.
**실행 담당:** Codex. 이 Task는 구현 지시이며, 이번 문서 작성으로 제품 코드·파서·시험을 수정하거나 제품 구현을 완료한 것은 아니다.
**선행 관계:** Task 1–6과 같은 작업 브랜치에서 진행하되, 표시 개선·대역 필터로 파싱 실패가 해결됐다고 판정하지 않는다.

### 0.1 기준과 이미 확인한 사실

- 분석한 제품 소스는 main `85cf2f3feed573dcb3faa00686472d38b2c40daa`, tree `8251d39af5ddb7e2ba8c9032fa605134b0ed2ce9`이다.
- 해당 기준에서 `ArubaTableParser`의 동일성에는 열 이름·순서와 구분선 시작 위치가 모두 포함된다.
- 기본 표 명령 다섯 개 모두 페이지 및 무페이지 반복 헤더 정책을 사용하지만, 다른 폭을 허용하는 `resized_radio` 분기는 `RADIO_SUMMARY_POLICY` 객체에만 적용된다.
- `show cpuload`는 이 표 파서의 대상이 아니다. CPU 성공을 나머지 표의 연결 검증 성공으로 해석하지 않는다.
- 저장소 fixture를 이용한 5명령 × 6조건, 총 30조건의 읽기 전용 합성 재현에서 아래 차이를 확인했다. 임시 재현 파일은 작업지시서의 실행 전제나 배포물로 삼지 않는다.

| 합성 조건 | 기준 Radio | 기준 나머지 네 명령 | 개선 후 기대 |
|---|---|---|---|
| 단일 원래 표 | 성공 | 성공 | 동일 레코드·수치 유지 |
| 같은 배치 반복, pager 없음 | 성공 | 성공 | 동일 레코드·수치 유지 |
| 후속 헤더·구분선·행 모두 3칸 이동, pager 없음 | 성공 | `AMBIGUOUS_TABLE_BLOCKS` | 다섯 명령 성공 |
| 같은 배치 반복, 합성 수신증거의 pager 경계 제공 | 성공 | 성공 | 동일 레코드·수치 유지 |
| 후속 구간 모두 3칸 이동, 합성 수신증거의 pager 경계 제공 | 성공 | `TABLE_HEADER_MISMATCH` | 다섯 명령 성공 |
| 각각 완결된 응답 두 개 연결 | 거절 | 거절 | 계속 거절 |

- 기존 `PYTHONPATH=.:tests python -m unittest test_cli_table_selection test_cli_stage_blocks test_counted_table_legends`는 36개 통과 기록이 있다. 이는 수정 전 기준 코드의 관찰이다.
- 30조건 재현과 기존 36개 통과는 **합성 검증**이다. 새 구현의 통과 증거나 실제 WLC에서의 원인 확정·현장 인수를 대신하지 않는다.
- 같은 오류 코드는 별개 섹션 미완료, 종료된 표 재개, 미확인 범례, 최종 합계 부재에서도 발생한다. 열 너비 문제를 모든 현장 오류의 원인으로 단정하지 않는다.
- 실제 원문·캡처·로그는 현장 PC에 보관한다. 외부 제출 요청을 개발 착수나 완료의 blocking gate로 두지 않는다. 현장 확인 전에는 `FIELD_UNVERIFIED`, `field_validated=false`를 유지한다.

### 0.2 파일과 인터페이스

| 구분 | 정확한 파일 | 책임 |
|---|---|---|
| 수정 | `awqm/cli_tables.py` | `TablePolicy`에 허용 여부 추가, `parse_cli_table()`의 radio 전용 분기를 정책으로 교체 |
| 수정 | `awqm/cli_response.py` | `ParseDiagnostics`, `ALLOWED_DIAGNOSTIC_KEYS`, 직렬화·재정제에 고정 세부 사유 추가 |
| 수정 | `awqm/cli_structure.py` | `public_structure()`에서 동일 세부 사유를 허용 목록으로만 공개 |
| 수정 | `awqm/static/cli-structure.js` | `cliStructureLines()`에 고정 한국어 세부 사유 표시 |
| 생성 | `tests/test_resized_counted_headers.py` | 다섯 명령의 기준/개선/거절 행렬과 opt-in 범위 검증 |
| 수정 | `tests/test_local_row_preview.py` | 새로 채택되는 정상 반복 표와 계속 미확정인 표의 기대값 분리 |
| 수정 | `tests/test_cli_parse_diagnostics.py`, `tests/test_table_v2_structure.py` | 세부 사유의 공개·재정제·구버전 호환과 비식별성 |
| 확장 | `tests/test_counted_table_legends.py`, `tests/test_aos810_observation.py` | 명령별 알려진 범례와 typed partial/이전 성공값 보존 |
| 확장 | `tools/aos810_replay_validation.py` | 정상적인 폭 변경을 다섯 명령으로 확장해 수신→변환→API/화면 경로 대조 |
| 수정 | `docs/CLI_PARSER_CONTRACTS.md`, `docs/DIAGNOSTIC.md` | 새 반복 헤더 계약·진단 설명·현장 미검증 경계 |
| 수정 | `docs/agent-harness/FEATURE_MAP.md`, `docs/agent-harness/IMPACT_MATRIX.md` | 새 회귀 명령과 downstream 불변식 연결 |

**추가 인터페이스:** `TablePolicy.allow_resized_counted_headers: bool = False`.
다섯 정책 `RADIO_SUMMARY_POLICY`, `ACTIVE_DETAILS_POLICY`, `DATABASE_LONG_POLICY`, `ASSOCIATION_POLICY`, `BSS_TABLE_POLICY`에만 명시적으로 `True`를 설정한다.
기본값·다른 정책·Client/Neighbors에는 자동 확장하지 않으며, 정책 복사에도 객체 identity 대신 해당 필드가 적용되어야 한다.
파서의 기존 호출 시그니처·반환 타입과 정상 레코드 스키마를 유지한다.
`aos8.py`, `client.py`, `cli_schema.py`, `diagnostic.py`, `local_capture.py`, `cli_preview.py`, `ssh_shell.py`, `cli_sanitize.py`는 연결 계약 확인 대상이다. 이 개선만을 이유로 입력·변환·저장 경로를 재설계하지 않는다.

### 0.3 Step 1 — 기준 코드에서 먼저 재현하고 실패 회귀를 만든다

- [ ] 실제 Git checkout에서 HEAD·작업 트리와 기준 SHA의 제품 diff를 기록한다. 후속 제품 변경이 있으면 분리된 기준 checkout에서 비교하며, 기존 작업을 reset/덮어쓰지 않는다.
- [ ] 저장소 루트에서 아래 기준 명령을 실행한다. 계획 작성 시점의 36개 기록과 실행자의 결과를 별도 증거로 남긴다.

~~~bash
git rev-parse HEAD
git status --short
git diff 85cf2f3feed573dcb3faa00686472d38b2c40daa -- awqm tests tools
python -m unittest discover -s tests -p 'test_cli_table_selection.py' -v
python -m unittest discover -s tests -p 'test_cli_stage_blocks.py' -v
python -m unittest discover -s tests -p 'test_counted_table_legends.py' -v
~~~

- [ ] `tests/test_resized_counted_headers.py`에 다음 다섯 fixture와 기존 실제 parser 함수를 직접 사용한다. 원래 파일은 수정하지 않고 파생 입력을 메모리에서 만든다.

| 명령 / parser | `tests/fixtures/aruba_cli/` 아래 fixture | 정상 행 수 / 주 합계 |
|---|---|---|
| `show ap radio-summary` / `aos8.radio_summary` | `radio_doc_01.txt` | 3 / Total Radios |
| `show ap active details` / `aos8.active_details` | `active_6ghz_sparse_01.txt` | 2 / Num APs |
| `show ap database long` / `aos8.inventory` | `db_long_normal_01.txt` | 3 / Total APs |
| `show ap association` / `aos8.associations` | `assoc_normal_01.txt` | 2 / Num Clients |
| `show ap bss-table` / `client.bss_table` | `bss_89_810_01.txt` | 2 / Num APs (BSS 행 수) |

- [ ] 각 fixture의 실제 다중 열 구분선을 찾아 첫 행 뒤에 반복 헤더·구분선을 삽입한다. 두 번째 구간의 헤더·구분선·남은 행을 함께 0칸/3칸 이동하고, 전·후 범례와 주·부가 합계는 보존한다.
- [ ] `synthetic_context(command)`와 두 번째 구간 시작 문자 위치를 넣은 `pager_break_offsets` 조건을 분리한다. 단일 표, 두 완결 응답 연결을 포함해 위 30조건을 만든다.
- [ ] 정상 반복 입력은 단일 표의 전체 반환값과 같아야 한다. 폭 변경뿐 아니라 열을 한 칸 더 넓히고 좁힌 일관된 ruler/행 조합도 추가한다.
- [ ] 새 회귀를 수정 전 코드에서 실행해 네 명령의 무페이지·pager 폭 변경 기대가 실패하고 정상 대조군이 성공하는지 확인한다. 기대 실패를 일반 통과 기록으로 쓰지 않는다.

~~~bash
python -m unittest discover -s tests -p 'test_resized_counted_headers.py' -v
~~~

### 0.4 Step 2 — 정책 확장과 기존 연결 검증을 함께 유지한다

- [ ] radio 전용 identity 조건을 새 정책 필드로 교체한다. 열 이름·순서는 기존 alias 정규화 후 정확히 같아야 하며, 필수 열 검증을 완화하지 않는다.
- [ ] 각 반복 구간의 헤더와 대시 구분선에서 자신의 열 위치를 읽는다. 첫 구간의 위치를 재사용하거나 정규화 본문에서 반복 헤더·구분선·데이터 행을 삭제하지 않는다.
- [ ] 정확한 명령 귀속, SSH/synthetic 출처, 확인된 종결 프롬프트, 다른 명령/프롬프트 혼입 거절을 유지한다. offline/no-context 출력에 새 예외를 부여하지 않는다.
- [ ] 무페이지 응답과 실제 pager 경계 경로를 구분한다. 수신 횟수나 `page_transition_count > 0`만으로 임의 헤더를 이어 붙이지 않는다.
- [ ] 반복되는 각 구간에 행이 있고 하나의 최종 **주 합계**가 전체 변환 전 대상 행 수와 맞아야 채택한다. 이미 완료된 표·별개 섹션·빈 반복 구간은 합치지 않는다.
- [ ] 정상 단일 표의 0행/주 합계 0은 계속 성공한다. Association의 대역별 부가 통계와 BSS의 Num Associations는 주 합계를 대체하지 않는다.
- [ ] 알려진 범례는 유효한 다음 헤더 앞에서만 연결 보조로 사용한다. 알 수 없는 문구, terminal legend 뒤 재개, 범례 일부만 맞는 경우를 무조건 건너뛰지 않는다.
- [ ] 숫자·단위·필수 필드·중복 신원과 기존 typed 변환을 유지한다. 유효 행이 일부 있어도 dropped row가 있으면 `partial`/`batch_complete=false`이며 정상 관측·성공 시각으로 승격하지 않는다.

### 0.5 Step 3 — 고정된 세부 사유만 공개한다

- [ ] 기존 `reason_code`를 유지하고 `ParseDiagnostics.table_block_reason: str | None = None`을 추가한다. 아래 고정 enum 또는 `None`만 허용한다.
- [ ] `to_dict()`의 최상위 같은 키, `public_structure()`의 같은 키, `sanitize_diagnostics()`의 복원 경로를 함께 연결한다. 구버전에서 필드가 없으면 `None`이다.

| 고정 값 | 실제 실패 조건 |
|---|---|
| `HEADER_LAYOUT_CHANGED` | 해당 정책·경계에서 허용되지 않는 반복 열 배치 변경 |
| `CONTINUATION_AFTER_FOOTER` | 완료된 대상 표 뒤 다시 헤더 등장 |
| `CONTINUATION_AFTER_LEGEND` | terminal legend 뒤 대상 표 재개 |
| `CONTINUATION_EVIDENCE_MISSING` | 동일 명령·구간을 연결할 허용된 증거 부족 |
| `SEPARATE_SECTION_UNCONFIRMED` | 별개 섹션의 합계·종결·전환을 확정할 수 없음 |
| `TARGET_TITLE_UNCONFIRMED` | 요청 제목 이전의 일치 헤더 등 대상 선택 불확실 |
| `CLOSING_TOTAL_MISSING` | 합계 확인을 기다리는 반복 표에 마지막 주 합계 없음 |
| `EMPTY_CONTINUATION_BLOCK` | 반복 표의 마지막 구간이 비어 있음 |

- [ ] 실제 거절 분기에 해당하는 값만 넣는다. footer/legend/별개 섹션 때문에 거절된 입력을 단지 폭도 다르다는 이유로 `HEADER_LAYOUT_CHANGED`로 보고하지 않는다.
- [ ] 공개 세부 사유는 표 연결 오류에만 사용한다. 원문·예외 메시지·헤더 자유문구·열 offset·셀 내용/길이·장비명·IP·경로를 추가하지 않는다.
- [ ] 임의 문자열·악성 snapshot의 값을 allowlist에서 제거하고 JSON 크기 제한, 허용 키 검사, 구버전 재정제를 검증한다. UI도 고정 사전에 있는 설명만 표시한다.

### 0.6 Step 4 — 정책 변경 기대값과 손상 입력 거절을 구분한다

- [ ] `test_local_row_preview.py::test_reprinted_columns_use_each_groups_ruler_for_all_five_commands`의 radio만 verified인 기대를 갱신한다. 다섯 명령 모두 **known_notes + 정상 ruler/행 + 일치 합계**면 parsed, selected/repeated가 되어야 한다.
- [ ] 같은 시험의 `Unrecognized vendor message.`는 parse_error와 preview를 유지한다. 미리보기의 행 존재를 정식 관측 채택의 근거로 쓰지 않는다.
- [ ] `test_counted_table_legends.py`의 “changed columns”는 헤더·행을 두고 구분선만 옮긴 손상 입력이다. 정상 구간 폭 변경과 구분하고 기존 거절 기대를 유지한다.
- [ ] 열 재배열·중복 열·필수 열 누락, 두 완결 응답, wrong command/echo, lost prompt, offline 반복, 실제 경계 밖 pager, 빈 중간/마지막 구간, 미확인 범례, 합계 누락/불일치가 계속 거절되는지 검증한다.
- [ ] BSS의 `bss_pre89_phy_01.txt`, `bss_811_812_01.txt`에서도 각 형식 내 폭 변경을 검증하되, 서로 다른 열 형식을 하나로 병합하지 않는다.
- [ ] 최신 실패/partial이 이전 정상값을 0·AP Down·새 성공 시각으로 덮어쓰지 않는지 확인한다. routine capture는 원래 canonical 본문과 실패 상태를 유지하고, 실패한 신규 관측의 저장이 없어야 한다.
- [ ] 합계·수치 검증은 화면의 행 제한이나 필터 후 행 수가 아니라 전체 대상 데이터로 수행한다. 전체 반환값·변환/탈락 개수·accepted repeat 개수를 함께 대조한다.

### 0.7 Step 5 — 필요한 회귀와 통합 검증을 실행하고 계약을 갱신한다

- [ ] 아래 명령은 저장소 루트, 해당 후보의 의존성이 준비된 Python에서 실행한다. import/브라우저 의존성 실패는 `BLOCKED`로 기록하고 통과로 세지 않는다.

~~~bash
python -m unittest discover -s tests -p 'test_resized_counted_headers.py' -v
python -m unittest discover -s tests -p 'test_cli_tables.py' -v
python -m unittest discover -s tests -p 'test_cli_table_selection.py' -v
python -m unittest discover -s tests -p 'test_cli_stage_blocks.py' -v
python -m unittest discover -s tests -p 'test_counted_table_legends.py' -v
python -m unittest discover -s tests -p 'test_cli_schema_stages.py' -v
python -m unittest discover -s tests -p 'test_cli_response.py' -v
python -m unittest discover -s tests -p 'test_cli_parse_diagnostics.py' -v
python -m unittest discover -s tests -p 'test_table_v2_structure.py' -v
python -m unittest discover -s tests -p 'test_local_row_preview.py' -v
python -m unittest discover -s tests -p 'test_aos810_observation.py' -v
python -m unittest discover -s tests -p 'test_recent_capture.py' -v
python -m tools.aos810_replay_validation
~~~

- [ ] 합성 replay에서 다섯 명령의 정상 resized 구간, 기존 명령별 범례, 값/행 수, 미확정 preview, 실패 시 신규 저장 없음과 이전 정상값 보존을 확인한다. 삭제 UI/API에 의존하는 준비 절차는 Task 1·6의 routine start→wait→view 경로로 함께 이행한다.
- [ ] `CLI_PARSER_CONTRACTS.md` §3.2의 radio만 폭 변화 허용 문구와 §4의 공개 진단 계약을 구현에 맞게 수정한다. 현장 미검증 안내와 정식 결과/preview 구분은 유지한다.
- [ ] 진단·기능 맵·영향 매트릭스에 새 명령과 고정 세부 사유를 반영한다. 체크표/원문 외부 제출·삭제된 1회 실행을 새 절차로 되살리지 않는다.
- [ ] 같은 최종 후보 SHA에서 Task 6의 전체 unit/browser/Windows 후보 게이트를 수행한다. 기존 합성 통과를 그 후보의 설치·현장 검증으로 전용하지 않는다.
- [ ] Task 0 변경과 근거를 검토한 뒤 작업 브랜치에 커밋한다. main 병합·태그·릴리스·메일은 이 지시서의 실행 범위가 아니다.

**완료 판정:** 다섯 명령의 검증된 폭/들여쓰기 변형이 단일 표와 같은 typed 결과를 만들고, 손상·불완전·혼합 응답은 계속 거절된다. ① 원문·canonical 본문·공용 수집·미확정/이전 정상값 경계가 유지되며, 공개 정보만으로 거절 유형을 구분할 수 있다. 현장 원문 제공 없이 합성 검증과 구현을 완료하고, 현장 인수 상태는 별도로 보고한다.


## 6. Task 1 — 두 기능과 전용 진입점 제거

**Files:** `devices.html`, `devices.css`, `local-capture.js`, `device_web.py`, `tests/test_local_capture.py`, 관련 browser/AOS/설치본 시험 도구, `tests/test_desktop_alerts.py`.

**Interfaces:** `window.localCapture = {open, clear: reset, update, checkLease}`와 recent snapshot API는 유지한다. 제거된 요청 형식은 기존 로컬 API의 일반 오류(현재 HTTP 400 매핑)로 거절하며 SSH/수집/lease 생성 0회를 보장한다.

- [ ] 삭제 전 API 시험에 `start`, `targets`, snapshot_id 없는 `view/check` 요청이 거절되고 부작용이 없다는 기대를 추가한다. 일반 `open/view/check/close` 성공 시험은 그대로 둔다.
- [ ] `#capture-controls` 전체를 제거한다. 하위 `capture-enable`, `capture-detail-label`, `capture-detail`, `capture-target-label`, `capture-target`, `capture-start`, `capture-hint`를 함께 제거한다.
- [ ] 공유용 체크표 fieldset과 `capture-pattern`, `capture-copy`, `capture-copy-status`를 제거한다.
- [ ] `phases`, `checklist`, `populateChecklist()`, `copyChecklist()` 및 모든 초기화·호출·이벤트를 제거한다. `commands`와 `kinds`는 실제 열람/표 렌더링에도 사용하므로 보존한다.
- [ ] `targets()`, `start()`, `detailLease`, `detailTimer`, `starting`, `targetOrder`와 이들에만 연결된 reset/update/check/load/visibilitychange 분기를 정리한다. 사라진 DOM에 optional chaining만 붙여 죽은 기능을 남겨 두지 않는다.
- [ ] `capture_request()`에서 `start/targets` 및 snapshot_id 없는 legacy detail `check/view` 분기를 제거한다. `close` → handoff/owner 검사 → recent open/check/view의 기존 의미를 보존한다.
- [ ] `reset()/clearDialog()/update()/checkLease()`를 routine 열람에 맞게 정리한다. 계정 변경·장비 삭제·handoff·pagehide와 연동된 정리는 유지한다.
- [ ] `emptyNotice()`와 HTML을 상태별로 갱신한다. 실행 중이며 실제 다음 수집이 예정된 명령만 대기를 안내한다. 미시작/중지, 권한 부족, 미지원, CPU 보호/예산 보류, 보관 제거, 일반 수집 대상 밖을 구분한다. Client/Neighbors를 일반 목록에 새로 추가하거나 삭제한 정밀 실행을 권하지 않는다.
- [ ] browser/AOS/설치본 시험의 데이터 준비를 **일반 점검 시작 → 해당 명령의 새 run_id와 snapshot_id 완료 대기 → open/view/check/close**로 바꾼다. 합성 컨트롤러 응답을 바꾼 경우 이전 실행과 다른 run_id가 완료된 것을 확인한다.
- [ ] 설치본 시험의 일회 실행 종료 가정도 바꾼다. `start_all` 재호출은 이미 실행 중인 장비의 새 주기를 보장하지 않는다. 응답 fixture를 바꾸는 격리 시나리오는 명시적 stop과 SSH 종료 확인 후 정상 start로 새 run을 기다린다. 원문 창 close 직후에는 grant만 해제되고 routine SSH는 유지됨을 검증하며, 시험 종료 stop 뒤에만 SSH 종료를 기대한다. 120초 주기를 45초 제한으로 무조건 기다리는 구조를 남기지 않는다.
- [ ] 삭제 액션의 400 시험과 별도로 **유효한 recent open/view/check/close**에 잘못된 Host/Origin/token의 403, no-store, 비공개 원문 격리를 옮긴다. 제거할 start 요청만 이용해 인증 시험이 겉으로 통과하게 만들지 않는다.
- [ ] 삭제 전용 CSS와 이벤트를 정리한 뒤 첫 로드·새로고침·명령 전환·계정 변경에 `pageerror`가 0개임을 확인한다.
- [ ] 이 범위를 독립 커밋으로 기록한다. 제안 메시지: `refactor: remove local checklist and selected one-shot controls`.

### API 경계표

같은 `POST /api/desktop/local-capture` endpoint를 유지한다. 모든 요청에는 기존 인증이 적용된다.

| 처리 | 요청 필드 집합 |
|---|---|
| 유지: open | `action, id, snapshot_id, view` |
| 유지: check | `action, id, snapshot_id, run_id, view` |
| 유지: view | `action, id, snapshot_id, run_id, command, view` |
| 유지: close | `action, view` |
| 제거: start | `action, id, view, detail, target` |
| 제거: targets | `action, id` |
| 제거: legacy check | `action, id, run_id, view` |
| 제거: legacy view | `action, id, run_id, command, view` |

UI 삭제 때문에 `DeviceMonitor.start(..., once=...)`, CLI `--collect-once`, 정규화/Client/Neighbors 파서를 일괄 삭제하지 않는다. `_oneshot_kinds`에는 연결 시험 probe 상태도 사용되므로 통째로 제거하지 않는다. DeviceWeb의 죽은 observe_once 전용 분기나 legacy CaptureStore 메서드 정리는 살아 있는 호출과 fixture를 확인한 범위에서만 한다.

## 7. Task 2 — 창 바깥 클릭 닫기·읽기 상태와 수명주기 보존

**Files:** `local-capture.js`, 필요 시 dialog 여백에 한정한 `devices.css`, `tools/browser_device_validation.py`.

**Interfaces:** `closeViewer()`를 유일한 사용자 닫기 진입점으로 사용한다. 기존 `clearDialog()`의 requestOrder 증가, grant 해제, timer 정리, DOM 비우기를 유지한다. 최근 snapshot 저장소의 폐기는 호출하지 않는다.

- [ ] browser 시험에 `backdrop_close_reuses_cleanup`, `inside_pointer_does_not_close`, `pending_response_after_close_is_ignored`, `rapid_reopen_keeps_new_viewer`에 해당하는 독립 행동 검증을 추가한다.
- [ ] dialog의 `getBoundingClientRect()` 기준으로 좌표가 밖인지 판정하는 작은 helper를 둔다. 내부 여백이나 dialog 자신이 event target인 경우도 좌표가 안쪽이면 내부다.
- [ ] primary pointerdown의 ID·좌표·외부 여부를 기록한다. 같은 pointer의 외부 종료, 이동 8 CSS px 이내, 취소되지 않은 클릭/탭에서만 `closeViewer()`를 호출한다. pointercancel/완료 시 후보 상태를 초기화한다.
- [ ] 내부 클릭·본문 선택·내부에서 시작한 외부 드래그·표 가로/세로 스크롤·스크롤바 조작으로는 닫히지 않게 한다. 오른쪽 클릭과 외부 swipe는 닫기 동작으로 취급하지 않는다.
- [ ] 닫기 버튼과 `cancel`(Escape)의 기존 경로를 유지한다. 불필요한 native `close` listener를 추가해 과거 close 이벤트가 새 창을 지우는 경로를 만들지 않는다.
- [ ] 닫고 재열기, 닫기 후 계정 변경, open/view 응답 지연, 서로 다른 탭의 grant를 검증한다. 늦게 성공한 open의 grant는 회수하며 이미 닫힌 DOM을 다시 채우지 않는다.
- [ ] 열기 버튼의 포커스 복귀와 360px 폭에서도 남는 바깥 여백을 확인한다. focus는 ① 내부에 새로 강제하지 않는다.
- [ ] 닫기·재열기만으로 SSH 실행 횟수가 늘지 않고, 일반 수집이 계속되며, 원문 재열람이 되는 것을 검증한다.
- [ ] open/view 중 기존 안내 영역에 `저장된 수집 결과를 여는 중…`과 결과 영역의 aria-busy를 표시한다. 닫기는 계속 가능하고 같은 요청의 재시도 중복 실행만 차단한다.
- [ ] 일시적인 열람 실패에는 `다시 불러오기`를 제공한다. 현재 고정 snapshot에 새 grant를 발급해 읽기만 재시도하고 SSH·수집·재로그인을 시작하지 않는다. 폐기/만료/인증 변경은 기존 정책의 별도 안내로 처리하고 파싱 실패 자체를 재시도 대상 네트워크 오류로 취급하지 않는다.
- [ ] 로딩·실패·재시도의 finally와 결과 적용도 requestOrder 및 viewer identity로 보호한다. 같은 snapshot 읽기 재시도, 닫기 후 옛 finally, 명령 전환 후 지연 실패를 browser fixture로 확인한다.
- [ ] 제안 커밋: `fix: dismiss capture viewer from backdrop safely`.

`closedby="any"`만 추가하거나 `dialog.close()`만 직접 호출하는 구현은 위 cleanup·호환성·race 검증을 대신하지 못한다. native modal의 기본 light dismiss 여부는 [MDN dialog 문서](https://developer.mozilla.org/en-US/docs/Web/HTML/Reference/Elements/dialog)를 참고한다.

## 8. Task 3 — ② 2-A 라인 에디터형과 정리 A 반복 구간 접기

**Files:** `local-capture.js`, `devices.css`, `tools/browser_device_validation.py`.

**Interfaces:** `renderNormalizedText(result) -> HTMLElement`와 순수 helper `buildNormalizedSegments(result) -> NormalizedSegment[]`를 `local-capture.js`에 추가한다. Segment는 `{startLine, endLine, kind, foldable}`이며 줄번호는 1부터 시작하고 두 끝을 포함한다. 각 segment는 원래 `result.normalized`의 연속 범위를 가리키고 전체를 중복·누락 없이 덮는다. 별도 렌더링 모델에 접힘 상태를 두며 원래 문자열·capture 응답·파서 입력을 수정하지 않는다. `showData()`의 ② content만 반환값으로 교체한다.

- [ ] 사용자 확정안인 **2-A 라인 에디터형**을 구현하고 인계 기록에도 같은 선택을 명시한다.
- [ ] 빈 줄, 마지막 개행, 긴 줄, `<img onerror=...>` 같은 문자, 기존 제어문자 가시화 표현을 시험한다. 기준 문자열과 segment 복원값, **모두 펼친 데이터 본문**이 입력과 정확히 같아야 한다. 줄번호·접기 마커·도구줄 문구는 데이터 본문 비교에서 분리한다.
- [ ] 2-A wrapper에 `capture-normalized` 전용 class를 사용한다. 줄번호 gutter는 `aria-hidden` 장식으로 분리하고 본문 문자열을 오염시키지 않는다.
- [ ] 밝은 slate, 시스템 고정폭, 줄 높이 약 1.65, 독립 스크롤을 구성한다. 모바일 텍스트는 읽을 수 있는 크기를 유지한다.
- [ ] 검색은 대소문자를 구분하지 않는 리터럴 substring 강조로 구현하고 이 동작을 입력 안내에 명시한다. 이전/다음은 원래 문자열의 일치 순서대로 이동한다. 정규식 실행·행 필터는 사용하지 않으며 검색 결과가 없어도 모든 텍스트가 남는다.
- [ ] 첫 머리글은 펼쳐 둔다. 명령·표 구조가 확인되고 **원래 공백을 포함해 동일한** 반복 머리글+구분선 및 명령별로 인식한 완전한 반복 설명문만 자동 접기 후보로 삼는다. 데이터 행, 합계, 제목이 다른 별개 표, 열 위치가 바뀐 구간, 불명확한 문구는 접지 않는다. 단순 Set/동일 문자열 빈도만으로 중복을 제거하지 않는다.
- [ ] 파싱 실패/partial·표 제한·구조 미확인 응답은 진단을 위해 기본 모두 펼침으로 둔다. 이 상태에서 미확인 구간을 자동 접지 않는다. 정상 응답의 확인된 반복 구간만 초기 접힘이며 각 마커에서 펼치고 다시 접을 수 있다.
- [ ] 접힘 마커는 예를 들어 `반복 머리글 · 정규화 원문 120–122줄 · 3줄 접힘`으로 표시하고 키보드로 펼칠 수 있게 한다. `모두 펼치기`와 `확인된 반복 구간 접기`를 제공한다. 원래 줄번호를 다시 매기지 않으며 긴 줄 wrap과 접힘이 함께 있어도 다음 줄의 번호가 정확해야 한다.
- [ ] 검색은 접힌 범위도 포함한 전체 기준 문자열에서 수행한다. `현재 / 전체 건수`, 빈 검색어, 0건 상태를 표시하고 해당 결과로 이동할 때만 필요한 구간을 펼친다. Enter/Shift+Enter는 다음/이전 이동이며 한글 IME 조합 중에는 처리하지 않는다. Escape는 기존 창 닫기로 유지한다.
- [ ] 검색 input의 copy/cut/contextmenu 등 일반 편집만 허용한다. 기존 capture-data 공통 이벤트 제한이 새 input을 막지 않게 경계를 좁히되 ①·② 본문·③ 셀의 기존 제한은 유지한다.
- [ ] 같은 WLC의 열린 창에서 명령/최근 snapshot 전환 시 검색어·wrap은 유지하고 결과 위치·segment·접힘·스크롤은 새 본문 기준으로 다시 계산한다. 백그라운드 일반 갱신은 고정된 본문과 위치를 움직이지 않는다. 닫기/다른 WLC에서는 검색·접힘 상태를 비우고 wrap OFF로 시작한다. 영구 저장은 하지 않는다.
- [ ] 줄바꿈 OFF/ON에서 원 문자열을 유지한다. 한 논리적 줄이 여러 화면 줄로 바뀌는 경우 gutter 높이를 맞추거나 잘못된 줄번호가 표시되지 않는 설계를 사용한다.
- [ ] 기존 `TEXT_LIMIT=131072`문자 수준의 fixture에서 닫기/검색/스크롤이 정상인지 확인한다. 문자마다 DOM node를 만드는 구현을 피하고 새 외부 편집기 의존성을 넣지 않는다.
- [ ] 원문 복사 제한과 ①의 기존 computed style·DOM이 변하지 않았는지 확인한다.
- [ ] browser 검증에 반복 데이터/합계 보존, 2번째 구간의 다른 폭 미접기, 접힌 검색 결과 이동, 전부 펼친 문자열 동일성, 오류 응답 기본 펼침, 재열기 상태 초기화를 추가한다. 접기/펼치기로 새 fetch/SSH나 파싱 상태 변경이 발생하지 않음을 확인한다.
- [ ] 제안 커밋: `feat: improve normalized CLI text readability`.

## 9. Task 4 — ③ 3-A 데이터 그리드형 적용

**Files:** `local-capture.js`, `devices.css`, `tools/browser_device_validation.py`; fixture 필요 시 기존 합성 fixture 사용.

**Interfaces:** `renderParsedTables(result) -> HTMLElement`를 추가한다. `result.table.blocks`를 읽기 전용으로 렌더링한다. `showData()`는 기존 `#capture-snapshot-diagnostics`, `#capture-page-context`, `shownSnapshot` 연결을 유지해 ③ wrapper에 결합한다.

- [ ] 사용자 확정안인 **3-A 데이터 그리드형**을 구현하고 인계 기록에도 같은 선택을 명시한다.
- [ ] selected/repeated/separate/rejected/preview가 함께 있는 fixture로 블록 종류·순서·열명·각 셀 문자열이 보존되는지 검증한다. 0개 블록·0행·불완전한 열 수·truncated 상태도 포함한다.
- [ ] block별 caption, 종류 문구, `thead/tbody`, `th scope="col"`, 독립 scroll wrapper를 만든다. `capture-parsed` namespace로 CSS를 제한한다.
- [ ] 3-A는 sticky header·줄무늬 행·값을 숨기지 않는 가로 스크롤을 구현한다. 첫 열 고정은 한 열 표·좁은 화면에서 가독성을 해치지 않는 경우 적용한다.
- [ ] 숫자 표시 정렬은 스타일만 적용한다. `-`, 빈 문자열, `01`, IP/MAC, 단위를 바꾸거나 missing을 0으로 표시하지 않는다. 정렬/필터/편집 기능은 추가하지 않는다.
- [ ] `preview` 경고를 색상과 문구로 표시한다. selected를 성공/저장 완료 배지로 바꾸지 않는다. `table.truncated`이면 제공 범위만 표시한다는 안내를 붙인다.
- [ ] block.rows.length 또는 그 합계는 **표시 행**이라고 명시한다. 별도의 trace 값이 없으면 저장·전체 관측 수치를 추정하지 않는다. 3-B 요약 카드와 3-C 행 상세 패널은 이번에 구현하지 않는다.
- [ ] 고정 snapshot 진단과 현재 페이지 문맥의 분리를 유지한다. run_id가 다른 새 상태를 오래된 snapshot 진단에 섞지 않는다. CPU 정상 응답의 `CPU (%)` 1열·측정값 1행 블록도 그대로 표시한다. 명령 종류와 무관하게 blocks가 비었을 때만 “확인된 표 블록 없음”을 보여 주고, 빈 표 자체를 오류로 새로 해석하지 않는다.
- [ ] `적용 범위 A`에 따라 ③에 대역/SSID 필터를 넣거나 메인 관측 조건을 암묵적으로 적용하지 않는다. 필요하면 기존 문맥 안내에 `관측표는 선택 조건 적용 / 수집 원문은 전체 응답`을 표시한다. 원문 블록 수·파서 합계는 필터된 관측 행 수로 바꾸지 않는다.
- [ ] ① 콘솔과 ② 문자열에 회귀가 없고, 여러 표에서 헤더·내용이 누락되지 않는지 확인한다.
- [ ] 제안 커밋: `feat: improve parsed CLI table readability`.

## 10. Task 5 — 실시간 관측 대역·SSID 필터

**목표:** 기존 메모리 관측을 대역과 SSID로 좁혀 본다. 필터 조작은 SSH·명령 실행·파싱·관측 저장을 유발하지 않는다.
**적용 범위:** 대역은 `Radio`, `SSID / BSSID`; SSID는 `SSID / BSSID`에만 적용한다. ③ 파싱된 표에는 필터를 추가하지 않는다.
**주요 파일:** `awqm/device_monitor.py`, `awqm/device_web.py`, 신규 `awqm/local_observation_filters.py`, `awqm/static/devices.html`, `awqm/static/devices.js`, `awqm/static/devices.css`.
**시험 파일:** 기존 `tests/test_local_observation_search.py`, `tests/test_device_monitor.py`와 새 `tests/test_local_observation_filters.py`, 기존 브라우저 검증 도구.

**Interfaces:** 순수 모듈 `local_observation_filters.py`는 `validate_observation_filters(value, table) -> dict`와 `select_observation_rows(items, filters, table) -> dict`를 제공한다. 앞 함수는 전달된 객체의 타입·키·지원 범위를 검증한다. dispatcher는 filters 키가 생략된 legacy 요청에만 명시적인 all 객체를 기본값으로 전달하며, 전달된 null을 생략으로 취급하지 않는다. 뒤 함수의 items는 scope/query가 이미 적용된 `(slot_id, display_row, filter_key)` 목록이며 결과는 `{items, ssid_options, base_total, total}`이다. 지원 표의 filter_key는 아래 값이고 미지원 표에서는 None이다. I/O·수집·파싱 호출을 넣지 않는다.

`DeviceMonitor`의 state key는 `row_filter_keys`로 통일하며 표 이름별 메타데이터 배열을 담는다. `_tables()`는 `(tables, row_filter_keys)`를 반환하고 두 자료를 같은 `_publish()` 호출로 게시한다. `DeviceWeb._snapshot(id, table, page, *, query=None, filters=None)`는 검증된 filters를 사용하며 내부 생략만 all이다. source tuple의 열 순서는 그대로 유지한다.

### 5.1. 요청·반환 계약을 먼저 고정한다

- [ ] 대역은 단일 선택 `all`, `2.4GHz`, `5GHz`만 허용한다. 숫자 문자열 `2.4`, `5`로 변환하지 않는다.
- [ ] SSID는 `{"kind":"all"}` 또는 `{"kind":"exact","value":string}`만 허용한다. `value:""`는 실제 빈 SSID다.
- [ ] `read`는 기존 `{action,id,table,page}` 또는 여기에 `filters` 하나만 추가한 키 집합을 허용한다.
- [ ] `search`는 기존 `{action,table,query,page}` 또는 여기에 `filters` 하나만 추가한 키 집합을 허용한다.
- [ ] `filters` 생략은 두 항목 모두 `all`이다. 전달했다면 정확히 `band`, `ssid` 두 키를 요구한다.
- [ ] 중첩 객체의 추가 키, 잘못된 타입·enum·kind는 400이다. 기존 id/table/query/page 검증도 유지한다.
- [ ] `kind:all`에 `value`를 붙이거나 `kind:exact`의 `value`를 생략하면 400이다.
- [ ] SSID 값은 기존 요청 본문 크기 제한 안에서 그대로 비교한다. 임의의 새 32-byte 제한을 만들지 않는다.
- [ ] SSID에 trim, casefold, Unicode 정규화, 부분 문자열 일치, 정규식을 적용하지 않는다.
- [ ] 미지원 표에 해당 차원의 active filter를 직접 보낸 요청은 서버가 400으로 거절한다.
- [ ] 추가 필터를 변경·시작·삭제 등 다른 action의 허용 키로 확장하지 않는다.

```json
{"action":"read","id":"WLC-1","table":"SSID / BSSID","page":0,"filters":{"band":"5GHz","ssid":{"kind":"exact","value":""}}}
```

- [ ] `table.filters`는 실제 적용된 정규화 필터를, `table.filter_capabilities`는 `{band:boolean,ssid:boolean}`을 반환한다.
- [ ] `table.ssid_options`는 `[{"kind":"exact","value":string}, ...]` 형태의 고유한 실제 선택지를 반환한다. 전체 선택은 UI가 별도로 만든다.
- [ ] `table.base_total`은 scope+query를 적용한 필터 전 행 수, 기존 `table.total`은 band+SSID까지 적용한 행 수다.
- [ ] `rows`, `page_size=100`, `scope`, `source_slots` 등 기존 반환 의미와 출처 열은 유지한다. 새 반환 키는 기존 클라이언트가 무시할 수 있는 추가 필드다.

### 5.2. 표시 문자열과 별도로 원래 필터 값을 보존한다

- [ ] `_display("") == "미확인"`이므로 화면 셀에서 SSID 값을 역산하지 않는다. 실제 문자열 `"미확인"`과 빈 SSID를 구분한다.
- [ ] `_radio_rows`, `_bss_rows`에서 표시 행과 행별 필터 메타데이터를 같은 분기에서 함께 생성한다.
- [ ] 메타데이터는 `{band: string|null, ssid: string|null}`의 불변 항목으로 구성하고, 각 표의 표시 행과 1:1 순서를 유지한다.
- [ ] Radio 기본 행은 원래 radio의 band, active-only 보완 행은 원래 active radio의 band를 사용한다.
- [ ] BSS 기본 행은 원래 `b["band"]`, `b["ssid"]`를 사용한다. association-only 행도 키에 있는 SSID를 그대로 보존한다.
- [ ] association-only 행의 band는 `null`이다. AP 이름·BSSID나 다른 행의 값으로 대역을 추정하지 않는다.
- [ ] 원래 값 `6GHz`와 `null`은 대역 `all`에 포함한다. `2.4GHz` 또는 `5GHz` 선택에서는 일치하는 행만 포함한다.
- [ ] 빈 SSID `""`는 exact 선택지에 포함한다. 원래 SSID 값이 없는 `null`은 전체에만 포함하며 빈 문자열로 바꾸지 않는다.
- [ ] `_tables`가 표시 tables와 메타데이터 sidecar를 함께 반환하도록 하고, 유일한 생산 호출부에서 둘을 같이 받는다.
- [ ] `_publish`의 같은 state 교체에 tables와 sidecar를 함께 넣는다. API 조회 시 별도로 history를 다시 읽어 붙이지 않는다.
- [ ] `_initial`, 이전 관측을 유지하는 시작 경로, 중지·지연 표시, forget/설정 변경의 폐기 경로에서도 두 자료의 수명을 맞춘다.
- [ ] 특히 현재 `start`가 `previous["tables"]`를 복원하는 경로에서 이전 sidecar도 함께 복원한다.
- [ ] 현재 scope의 비어 있지 않은 지원 표에 메타데이터가 없거나 행 수가 다르면 무결성 오류로 처리한다. 정확한 필터 불가를 알리고 결과를 정상처럼 반환하지 않는다.
- [ ] `zip`의 짧은 쪽 잘림, 표시 문자열 재해석, 임의 `all` fallback으로 위 오류를 감추지 않는다. 정상 초기 빈 표는 빈 sidecar와 함께 허용한다.

### 5.3. 기존 조회 범위 안에서 필터·선택지·페이지를 계산한다

- [ ] query 없는 `read`는 기존처럼 선택 WLC의 관측만 사용한다. 필터만 선택했다고 전체 WLC 조회로 바꾸지 않는다.
- [ ] 유효한 query가 있는 `search`는 기존처럼 전체 등록 WLC의 관측을 검색한다. 빈 query를 전체 조회용으로 허용하지 않는다.
- [ ] 현재 `_search_rows`의 출처 WLC/호스트·식별자 검색, MAC 검색 정규화, 갱신 지연·수집 상태 표시를 보존한다.
- [ ] 표시 행과 메타데이터를 같은 state에서 짝지어 유지하고, 검색 중에도 `(slot, row, metadata)` 관계를 잃지 않는다.
- [ ] 동일 AP/BSSID가 여러 WLC에 있더라도 행을 병합하지 않는다. sidecar를 AP 이름이나 BSSID 단독 키로 매핑하지 않는다.
- [ ] 처리 순서는 `scope → 기존 query → base_total → band → SSID 옵션 → exact SSID → total → 100행 페이지`로 고정한다.
- [ ] SSID 옵션은 현재 scope/query/band에 해당하는 전체 메모리 행에서 만든다. 현재 선택한 SSID 조건은 옵션 생성에 적용하지 않는다.
- [ ] 옵션은 페이지의 100행에서 추출하지 않고, 같은 원래 문자열만 중복 제거해 Unicode 코드포인트 오름차순으로 반환한다. 옵션 정렬은 원래 관측 행 순서를 바꾸지 않는다.
- [ ] 옵션 목록을 임의 100개로 자르지 않는다. 목록 검색 UI가 필요하면 이미 받은 전체 옵션에 대한 브라우저 내 검색으로 한정한다.
- [ ] 필터 결과에만 `total`을 적용하고, 페이지의 실제 행으로 기존 `page_by_slot`을 만든다.
- [ ] 자동 갱신으로 행 수가 줄면 페이지를 자르기 전에 `page = min(requested_page, max(0, (total - 1) // PAGE_SIZE))`로 보정하고 실제 페이지를 기존 `table.page`에 반환한다. 이 보정은 read/search 공통이며 유효한 페이지의 기존 결과는 동일하다. 0건의 page는 0이다.
- [ ] 검색 결과의 출처 열을 붙이기 전 원래 표시 행을 `page_by_slot`에 유지하여 `projected_row_count`가 기존 열 위치를 사용하게 한다.
- [ ] `source_slots`는 현재 페이지에 실제 남은 행의 WLC만 포함한다. 결과가 없으면 빈 목록이다.
- [ ] 0건이어도 기존 수집 상태와 시각을 확인할 수 있게 한다. 전체 WLC search에서 source_slots가 비었을 때 선택 WLC 하나의 상태만 전체 검색 상태처럼 표시하지 말고, 현재 scope의 등록 WLC별 관련 명령 상태를 보여 준다. 필터 0건과 파싱 실패를 별도로 표시한다.
- [ ] 원본 수신 행·저장 행·전체 projected 행 수를 필터 결과 수로 덮어쓰지 않는다. `displayed_rows`만 기존 run/command 검증을 거친 현재 페이지 기여 행 수로 계산한다.

### 5.4. 화면의 기억한 선택과 실제 적용 조건을 분리한다

- [ ] 대역·SSID를 각각 단일 선택으로 제공하고 기존 텍스트 검색과 AND로 결합한다.
- [ ] SSID 선택기 내부의 부분 검색은 후보 탐색에만 사용한다. 입력 중에는 실제 필터를 바꾸지 않고 옵션 선택/Enter 확정 때 정확값을 적용한다. 방향키 이동·Enter 선택·Escape 목록 닫기·포커스 복귀를 검증하고, 값/라벨은 안전한 text node로 표시한다. 본문 원문 dialog의 Escape와 서로 다른 영역으로 처리한다.
- [ ] 미지원 표에서는 해당 control을 비활성화하고 “이 표에는 적용하지 않음”을 표시한다. 행이 0개라는 이유로 지원 여부를 바꾸지 않는다.
- [ ] UI가 기억한 선택은 유지하되 요청 전에는 미지원 차원만 `all`로 정규화한다. 지원 표로 돌아오면 기억한 선택을 다시 적용한다.
- [ ] 서버가 반환한 실효 `all`로 비활성 control의 기억한 선택을 덮어쓰지 않는다.
- [ ] `(빈 SSID)`와 실제 SSID `미확인`, `전체`가 별도 선택이 되게 한다. option의 표시 라벨을 API 값으로 재사용하지 않는다.
- [ ] option 값은 tagged 객체를 손실 없이 매핑한다. 문자열 연결 구분자나 `""` 하나로 전체/빈 값/실제 값을 겸용하지 않는다.
- [ ] 선택한 exact SSID가 새 옵션에 없으면 선택을 유지하고 “현재 범위 0건” 상태를 표시한다. 자동으로 전체 선택으로 바꾸지 않는다.
- [ ] 필터 변경 시 page를 0으로 돌리고 기존 `sequence` 응답 순서 보호를 사용해 이전 필터 응답이 새 화면을 덮지 못하게 한다.
- [ ] 최신 응답을 채택할 때 클라이언트 page도 `table.page`로 맞춘 뒤 표·페이지 번호·이전/다음 버튼을 그린다. 갱신으로 범위를 벗어난 페이지를 필터 0건으로 표시하지 않는다. 페이지 보정은 서버의 같은 snapshot 계산에서 끝내고 추가 SSH나 재조회 반복을 만들지 않는다.
- [ ] `refresh()`의 read/search payload에만 필터를 붙인다. poll·새로고침·검색 해제 후에도 해당 화면의 실효 조건을 함께 보낸다.
- [ ] 현재 `act()`는 mutation 결과를 snapshot에 설치하지 않고 마지막에 `refresh()`한다. 이 패턴을 유지해 변경 작업 후 무필터 결과가 잠깐 표시되지 않게 한다.
- [ ] 성공한 `configure`/`configure_start` 및 계정·권한 경계 변경에서는 기억한 대역/SSID, 후보 검색어·옵션·열린 목록·page를 초기화하고 이전 요청을 무효화한다. 다른 탭에서 바뀐 계정/등록 장비 구성을 `refresh()`에서 감지하는 초기화는 입력 편집 여부와 분리한다. 인증 거절/세션 폐기에서도 후보·선택·표시 상태를 정리한다. 비밀값을 상태 key로 추가하지 않는다. 일반 표 전환·poll·start_all/stop에서는 선택을 유지한다.
- [ ] 필터 조회 실패를 0건으로 표시하거나 이전 무필터 자료로 바꾸지 않는다. 적용 조건과 결과 상태를 일치시킨다.
- [ ] ③ 파싱된 표의 블록·행·셀, 원문 검색 강조, 원문 창의 snapshot 고정 동작은 이 필터 상태와 연결하지 않는다.

### 5.5. 판별 회귀 시험과 완료 조건

- [ ] 기존 local observation search 시험을 유지하고 필터 누락 요청의 scope·검색·유효한 100행 페이지·출처·trace가 동일함을 확인한다. 범위를 벗어난 page는 위 보정 계약의 기대값으로 명시한다.
- [ ] 새 `test_local_observation_filters.py`에서 legacy/확장 요청, 모든 중첩 invalid 입력, 미지원 active filter 400을 검증한다.
- [ ] `all`, `2.4GHz`, `5GHz` 조합에 `6GHz`·미확인 대역을 넣어 전체에서는 유지되고 특정 대역에서는 제외되는지 검증한다.
- [ ] `""`, `"미확인"`, `"전체"`, 대소문자 차이, 앞뒤 공백이 있는 SSID를 별개 exact 값으로 검증한다.
- [ ] 101행 이후에만 있는 SSID, 여러 WLC의 중복 SSID, query와 band로 달라지는 옵션, 선택 SSID 0건 유지 사례를 넣는다.
- [ ] 선택 WLC read와 전체 WLC search 모두에서 `base_total/total/rows/source_slots` 및 페이지별 source trace를 함께 검증한다.
- [ ] band/SSID 필터 요청이 SSH·연결 시험·수집 시작·파서·저장 함수를 호출하지 않는지 mock 호출로 확인한다.
- [ ] DeviceMonitor 시험에서 BSS/association-only·Radio/active-only의 sidecar 정합성, 초기 빈 상태, 이전 관측 재시작, 중지·forget 수명을 확인한다.
- [ ] 의도적으로 메타데이터 누락·길이 불일치를 넣어 정확한 필터 불가가 표시되고 조용한 전체 fallback이 없음을 확인한다.
- [ ] 브라우저 검증에 지원 표 전환/비활성 선택 기억, 0건 옵션, 101행 페이지, poll·mutation 후 조건 유지, 늦은 응답 역전을 추가한다.
- [ ] 동일 조건에서 `101 → 1 → 0행`으로 갱신해 실제 page·행·버튼이 함께 보정되는지 확인한다. 선택 SSID는 유지한다. 계정/권한 변경 및 configure 성공은 후보·선택을 초기화하고, 일반 poll/표 전환은 유지하는 별도 회귀를 넣는다.
- [ ] 360/768/1280 폭에서 라벨·단일 선택·현재 조건·0건 상태를 확인하고 ③ 원문 표에 필터가 생기지 않았음을 확인한다.
- [ ] 실행한 소스 SHA·입력 synthetic·결과와 미실행 범위를 기록한다. 현장 장비 검증과 합성 시험 결과를 구분한다.

```bash
python -m unittest discover -s tests -p 'test_local_observation_filters.py' -v
python -m unittest discover -s tests -p 'test_local_observation_search.py' -v
python -m unittest discover -s tests -p 'test_device_monitor.py' -v
python -m tools.browser_device_validation --output ../awqm-cli-viewer-evidence/browser-device.json
```

새 시험에서 페이지 뒤에만 있는 SSID·표시 라벨 충돌·미지원 active filter·수명 불일치의 기대를 먼저 고정하고, 필요한 helper/API가 없는 기준 코드에서 실패를 확인한 뒤 구현한다. 같은 시험이 통과한 것을 확인하고 `feat: filter local observations by band and exact SSID` 등으로 작업 브랜치에 독립 커밋한다. HTTP 인증과 요청 크기 제한은 기존 경로를 그대로 사용한다.

**완료 기준:** 원래 관측의 의미·출처·시각을 유지하면서 현재 scope 안의 메모리 행만 정확히 좁혀 보이며, 선택지·합계·페이지·trace가 같은 필터 조건을 설명한다.

## 11. Task 6 — 운영 지침과 통합 검증 경로 정리

**Files:** `AGENTS.md`, `README.md`, `docs/DIAGNOSTIC.md`, `docs/CLI_PARSER_CONTRACTS.md`, `docs/agent-harness/{DECISIONS,FEATURE_MAP,IMPACT_MATRIX,HANDOFF}.md`, `.agents/skills/awqm-debug/SKILL.md`, `.agents/skills/awqm-verify/SKILL.md`, `.agents/skills/awqm-verify/references/features/local-diagnostics.md`, 필요한 관련 시험.

**Interfaces:** 삭제된 UI로 안내하는 현재 문구를 제거한다. 과거 SHA에서의 검증 사실과 지금의 동작을 구분한다.

- [ ] “수집 원문 보기 → 공유용 체크표 → 체크표 복사” 안내를 현행 지침에서 제거한다. 사용자 요청에 의해 해당 기능이 삭제되었다는 결정 근거를 남긴다.
- [ ] 대체 안내는 사내 자료를 현장 PC에 보관하고 그 PC의 원문 보기에서 확인한다는 원칙으로 작성한다. 체크표 대신 원문·스크린샷·운영 로그 제출을 새로 요구하지 않는다.
- [ ] 선택 장비 1회 관측·정밀 checkbox를 쓰는 현재 절차를 일반 점검의 최근 원문 보기로 갱신한다. 별도 승인 CLI 일회 수집 절차는 유지한다.
- [ ] 과거 `COMPATIBILITY.md`, `HANDOFF_ROUTINE_RAW_VIEWER.md`의 당시 기록은 지우지 말고 이번 변경으로 대체된 부분을 표시한다. 인계는 현재 브랜치의 `HANDOFF.md` 한 건을 갱신한다.
- [ ] 원문 API·렌더링·스크롤/배율·snapshot 경계에 맞는 기능 맵과 검증 결과를 기록한다. 테스트를 새 코드에 맞추기 위해 기대값을 무조건 삭제하지 않는다.
- [ ] Task 0의 명령별 폭 변경 정책·고정 세부 사유, Task 3의 canonical 보존·접기·검색, Task 5의 정확 필터·페이지 순서를 계약에 기록한다. 확정된 적용 범위 A를 인계하고 ③ 필터나 비교 화면을 남은 필수 작업으로 등록하지 않는다.
- [ ] 아래 검증을 관련 범위부터 실행하고, 후보 전체 게이트가 필요한 시점에 같은 SHA의 full CI로 확인한다.

```bash
python -m unittest discover -s tests -p 'test_local_capture.py' -v
python -m unittest discover -s tests -p 'test_recent_capture.py' -v
python -m unittest discover -s tests -p 'test_desktop_alerts.py' -v
python -m unittest discover -s tests -p 'test_local_observation_filters.py' -v
python -m unittest discover -s tests -p 'test_local_observation_search.py' -v
python -m tools.browser_device_validation --output ../awqm-cli-viewer-evidence/browser-device.json
python -m tools.aos810_replay_validation
```

증거 디렉터리는 저장소 밖의 작업별 새 경로를 쓰고 원문·민감값을 커밋하지 않는다. 위 `../awqm-cli-viewer-evidence`가 이미 있으면 새 이름을 사용한다. 브라우저 의존성과 실행 환경은 기존 `requirements-browser.txt` 및 `docs/VALIDATION.md`를 따른다. 설치본 검증은 해당 후보 EXE에 대해 기존 `tools/device_settings_validation` 경로를 실행한다. 최종 후보 게이트는 `docs/CI_WORKFLOW.md`와 `.github/workflows/windows-build.yml`을 기준으로 한다.

계획 작성 환경에서는 제품 변경이 없으며 전체 제품 시험을 완료하지 않았다. 기존 기준의 recent-capture unit 12개, 반복 표 관련 기존 unit 36개 통과 및 합성 파서 30조건의 현상 재현을 제한적으로 확인했다. 별도 local-capture/관측 검색 unit의 전체 모듈 실행은 기본 Python의 `paramiko` 누락으로 import 단계에서 차단된 기록이 있다. 이 기록을 새 구현의 통과 증거로 사용하지 않는다. 실제 Windows 설치본·브라우저·현장 WLC 및 72시간 인수는 Codex의 해당 후보 검증 및 사용자 인수 기록으로 구분한다.

## 12. 최종 인수 체크표

아래 표는 개발 인수 항목이며 삭제 요청한 제품의 ‘현장 결과 공유용 체크표’를 다시 만드는 기능이 아니다.

| ID | 시나리오 | 합격 기준 |
|---|---|---|
| AC-01 | ① 보존 | renderRawConsole/전용 CSS/표시 문자열 동일, 기존 콘솔 스타일 회귀 통과 |
| AC-02 | 두 기능 삭제 | 삭제 DOM 0개, 키보드 진입 0개, 오래된 JS 참조 오류 0개 |
| AC-03 | 제거 API | start/targets/legacy view/check 거절, SSH·수집·grant 생성 부작용 0 |
| AC-04 | 일반 원문 열람 | 점검 중·일반 중지 후 open/view/check/close로 재열람, 추가 SSH 0 |
| AC-05 | 바깥 클릭 | 외부 click/tap은 닫히고 내부 클릭/스크롤/선택/드래그는 유지 |
| AC-06 | Escape·버튼 | 두 경로 정상, 열기 버튼 포커스 복귀, 반복 호출에 안전 |
| AC-07 | 지연 응답 | 닫기/재열기 뒤 늦은 응답이 화면·새 grant를 되살리거나 덮어쓰지 않음 |
| AC-08 | 정규화 텍스트 | 기준 문자열·전체 복원·모두 펼친 본문 동일; 검색·wrap·접기로 원본 값 변경 0 |
| AC-09 | 파싱된 표 | 모든 block kind/순서/헤더/셀 및 CPU 1열·1행 보존; preview 저장 안 됨과 truncation 표시 |
| AC-10 | snapshot 문맥 | 고정 진단과 현재 페이지 문맥 분리, 최신 전환은 명시 버튼으로만 |
| AC-11 | 동시·폐기 | 다중 탭 격리, 장비/계정/키 변경·handoff·만료의 기존 폐기 정책 유지 |
| AC-12 | 화면/접근성 | 360/768/1280px 및 Windows 확대 배율에서 읽기·조작 가능, 표 안 외 가로 넘침 없음 |
| AC-13 | 주변 기능 | 일반 수집·연결 시험·진단 정보 복사·트레이·결과 표시 유지 |
| AC-14 | 문서 | 현재 지침에 삭제 기능 사용 권유 없음, 과거 기록은 당시 SHA와 구분 |
| AC-15 | 반복 표 폭 변경 | 다섯 기본 표 명령의 유효한 들여쓰기·폭 변경은 단일 표와 같은 typed 결과; 손상·혼합·불완전 응답은 거절 |
| AC-16 | 파싱 상태 | 폭 변경 수용과 field 검증은 별개, partial/preview/이전 정상값/성공 시각을 혼동하지 않음; 세부 사유는 허용 enum만 |
| AC-17 | 반복 구간 접기 | 동일한 확인된 구조만 접고 데이터·합계·폭 변경·오류 응답을 가리지 않음; 원래 줄번호·검색 자동 펼침·전체 복원 정상 |
| AC-18 | 대역 A | 전체에는 6 GHz·미확인 포함; 2.4/5는 정확 일치; Radio/BSS 관측표 외 적용 없음 |
| AC-19 | SSID A | 정확값 단일 선택; 대소문자·공백·빈 값·실제 '미확인' 이름 구분; 현재 페이지 밖의 SSID 선택 가능 |
| AC-20 | 필터·페이지 | 전체 캐시 조건 적용 뒤 total·페이지 계산; 필터 변경 page 0·갱신 시 페이지 보정·옛 응답 무시·0건 선택 유지; 계정/권한 변경은 후보·선택 초기화 |
| AC-21 | 범위 A | ①②③·CPU·AP·명령 상태는 메인 필터로 변하지 않음; 미지원 control의 이유·선택 복원 정상 |
| AC-22 | 열람 상태·복구 | 로딩/일시 열람 실패/원문 없음/필터 0건 구분; retry·필터·접기로 추가 SSH 0 |
| AC-23 | 시험 이관 | recent 유효 요청의 인증 검증 유지; close 후 routine 연결 유지·명시적 stop 뒤 종료 확인 |

## 13. Codex 최종 보고 형식

1. 작업 브랜치와 최종 commit SHA, 기준 main과의 차이.
2. 사용자 확정 조합 **2-A + 3-A + 정리 A + 대역 A + SSID A + 적용 범위 A**의 구현 결과와 일치 여부.
3. 변경 파일과 각각의 이유, 삭제한 UI/API 형식, 보존한 일반 수집 경로.
4. 같은 합성 입력의 ① 보존·② 접기/검색·③ 전체 표시, 관측 대역/SSID 조건·0건/페이지 및 바깥 클릭 시연.
5. 위 인수 항목별 결과 및 실제 실행한 테스트 명령·환경·SHA·증거 경로.
6. 다섯 명령의 파서 폭 변경 지원·거절 행렬과 세부 사유, 미실행/차단/현장 미검증을 분리한 상태와 남은 작업.
7. 후속 배포가 요청되면 기존 단일 `AWQM.exe` 정책과 후보 SHA 검증을 따름. 이번 지시서 자체로 main 병합·태그·신규 릴리스·발송을 실행하지 않음.

## 14. Codex에 그대로 전달할 시작 프롬프트

```text
저장소: https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor
작업 브랜치: feature/cli-viewer-ux-cleanup-20261203
작업지시서: docs/superpowers/plans/2026-12-03-cli-viewer-ux-cleanup.md
디자인 명세: docs/superpowers/specs/2026-12-03-cli-viewer-ux-cleanup-design.md
디자인 시안: docs/design-previews/2026-12-03-cli-viewer-options.html

Codex에서 위 브랜치를 이어서 구현·검증·커밋해 줘.
먼저 AGENTS.md와 docs/agent-harness/HANDOFF.md, 작업지시서·디자인 명세를 읽고
현재 브랜치·작업 트리·후속 변경을 확인해. 기존 작업은 보존하고,
이번 사용자 요구인 체크표 및 선택 장비 1회 관측 삭제를 최신 요구로 반영해.

① SSH 수신 원문은 현재 구현 그대로 보존해.
②는 2-A 라인 에디터형 + 정리 A(확인된 반복 구간 접기),
③은 3-A 데이터 그리드형으로 확정했어.
사용자는 추가 네 가지 모두 A안을 선택했어.
대역은 전체/2.4 GHz/5 GHz 단일 선택, SSID는 검색 가능한 정확값 단일 선택이고,
적용 범위는 실시간 관측표만이야. Radio는 대역만, SSID/BSSID는 두 조건을 적용해.
③에는 필터를 추가하지 말고 ①②③의 전체 응답을 보존해.
선택을 다시 기다리지 말고 Task 0–6의 파서 개선·삭제·닫기·디자인·접기·관측 필터를 구현해.

AMBIGUOUS_TABLE_BLOCKS는 반복 구간 폭 변경에서 Radio만 허용되는 차이가 합성 재현됐어.
다섯 기본 표 명령의 정책을 보강하되 명령 경계·각 구간 ruler·하나의 최종 합계·필드 검증을
유지하고, 손상/혼합/불완전 응답은 계속 검출해. 합성 재현을 현장 원인 확정으로 보고하지 마.
②의 접기는 표시 모델이며 실제 normalized 문자열·파서 입력·pager offset을 삭제/변경하지 마.
관측 필터는 전체 메모리 관측에서 적용한 뒤 total과 페이지를 계산하고 새 SSH를 실행하지 마.

현장 결과 공유용 체크표와 선택 장비 1회 관측의 UI·전용 코드·전용 API 형식을
제거하고, 일반 수집 및 최근 snapshot의 open/view/check/close는 보존해.
API 전체 삭제나 내부 수집 코어 once 일괄 삭제는 하지 마. 파싱 변경 범위는 Task 0을 따라.
바깥 클릭은 기존 closeViewer() cleanup으로 연결하고 지연 응답·재열기까지 검증해.
현재 문서의 사라진 기능 안내를 갱신하고, 실제 사내 원문 제출은 요구하지 마.

작업지시서의 인수 기준에 따라 같은 후보 SHA의 실제 검증 결과를 보고해.
작업 단위로 해당 브랜치에 커밋하고, HANDOFF.md에 완료·잔여 항목과 검증 결과를 갱신해.
도구나 환경 때문에 실행하지 못한 검증은 통과로 표시하지 말고 구체적인 차단 사유를 기록해.
이번 작업에서는 main 병합·릴리스 게시·메일 발송을 실행하지 마.
```

## 15. 확인한 주요 소스

모든 아래 링크는 분석 기준 SHA에 고정되어 있다. 구현 전에는 작업 브랜치의 최신 파일도 확인한다.

- [화면 DOM](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/blob/85cf2f3feed573dcb3faa00686472d38b2c40daa/awqm/static/devices.html)
- [원문 보기·닫기·체크표·정밀 실행](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/blob/85cf2f3feed573dcb3faa00686472d38b2c40daa/awqm/static/local-capture.js)
- [기존 ① 콘솔 스타일](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/blob/85cf2f3feed573dcb3faa00686472d38b2c40daa/awqm/static/devices.css)
- [로컬 API](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/blob/85cf2f3feed573dcb3faa00686472d38b2c40daa/awqm/device_web.py)
- [최근 snapshot과 보관 한도](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/blob/85cf2f3feed573dcb3faa00686472d38b2c40daa/awqm/local_capture.py)
- [브라우저 검증](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/blob/85cf2f3feed573dcb3faa00686472d38b2c40daa/tools/browser_device_validation.py)
- [설치본 검증](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/blob/85cf2f3feed573dcb3faa00686472d38b2c40daa/tools/device_settings_validation.py)
- [기존 저장소 지침](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/blob/85cf2f3feed573dcb3faa00686472d38b2c40daa/AGENTS.md)
- [표 정책·반복 구간 연결](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/blob/85cf2f3feed573dcb3faa00686472d38b2c40daa/awqm/cli_tables.py)
- [정식 관측과 별개인 진단용 미리보기](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/blob/85cf2f3feed573dcb3faa00686472d38b2c40daa/awqm/cli_preview.py)
- [Radio만 다른 폭을 허용한 기존 변경](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/commit/c0ae64a42c70572e0397330d6bc65e1bb23a8cb3)
- [관측 tuple과 SSID/대역 투영](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/blob/85cf2f3feed573dcb3faa00686472d38b2c40daa/awqm/device_monitor.py)
- [기존 폭 변경·preview 회귀](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/blob/85cf2f3feed573dcb3faa00686472d38b2c40daa/tests/test_local_row_preview.py)
- [제조사 AOS 8 BSS 명령·버전별 출력](https://arubanetworking.hpe.com/techdocs/CLI-Bank/Content/aos8/sh-ap-bss-table.htm)
