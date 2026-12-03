# AWQM 수집 원문 보기 개선 · 기능 정리 — Antigravity 확정 작업지시서

> **For agentic workers:** 이 작업은 Antigravity에서 수행한다. 설치돼 있다면 `superpowers:subagent-driven-development` 또는 `superpowers:executing-plans`를 사용해 아래 task를 순서대로 실행한다. 미설치 스킬 도입을 작업 선행 조건으로 만들지 않는다. 체크박스는 실제 완료한 경우에만 표시한다.

**Goal:** ① SSH 수신 원문을 보존하면서 ② 정규화 후 텍스트와 ③ 파싱된 표의 가독성을 높이고, 창 바깥 클릭 닫기를 추가하며, 현장 공유용 체크표와 선택 장비 1회 관측 기능을 제거한다.

**Architecture:** Python의 기존 최근 snapshot 수집·보관·grant 계약을 재사용한다. Vanilla JS/CSS에서 ②③의 읽기 전용 렌더링을 분리하고 기존 native dialog의 닫기 경로를 확장한다. 삭제 UI 전용 API 요청은 제거하되 routine snapshot 열람 API와 공용 수집 코어는 유지한다.

**Tech Stack:** 기존 Python, HTML5 `<dialog>/<details>`, Vanilla JavaScript, CSS, unittest, Playwright 기반 저장소 검증 도구. 새 프레임워크·CDN·대형 편집기/그리드 의존성 없음.

**Spec:** [디자인·범위 명세](../specs/2026-12-03-cli-viewer-ux-cleanup-design.md). 이 작업지시서에도 실행에 필요한 요구·후보·경계·완료 조건을 함께 기록한다.

작성일·확정일: **2026-12-03 KST** · 지시서 상태: **계획 확정 / 디자인 2-A + 3-A 사용자 확정 / 제품 구현 전**

**사용자 확정 기록:** 사용자가 “2-A, 3-A로 계획 확정”을 요청했다. ②는 **2-A 라인 에디터형**, ③은 **3-A 데이터 그리드형**으로 구현한다. Antigravity는 디자인 선택을 다시 기다리지 않고 이 지시서의 Task 1–5를 진행한다.

## 0. 저장소·브랜치·실행 범위

| 항목 | 값 |
|---|---|
| 저장소 | https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor |
| 분석 기준 main | `85cf2f3feed573dcb3faa00686472d38b2c40daa` |
| 기준 tree | `8251d39af5ddb7e2ba8c9032fa605134b0ed2ce9` |
| 기준 제품 버전 | `1.0.16` (`VERSION.txt` 확인값) |
| 생성한 작업 브랜치 | `feature/cli-viewer-ux-cleanup-20261203` |
| 구현 담당 | Antigravity |
| 디자인 비교 | [HTML 시안](../../design-previews/2026-12-03-cli-viewer-options.html) |
| 확정 조합 | **② 2-A 라인 에디터형 + ③ 3-A 데이터 그리드형 — 사용자 선택 완료** |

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

## 1. Global Constraints — 확정 요구사항

- **① SSH 수신 원문: 수정 없음.** `renderRawConsole()`·원문 selector·현재 표시 문자열을 보존한다.
- **② 정규화 후 텍스트는 2-A 라인 에디터형, ③ 파싱된 표는 3-A 데이터 그리드형으로 확정한다.** B/C는 이전 비교 기록이며 이번 구현 범위에 포함하지 않는다. 제품에 여러 디자인을 선택하는 테마 기능을 추가하지 않는다.
- 창 바깥 클릭으로 닫기를 추가한다. 기존 닫기 버튼과 Escape도 유지한다.
- **현장 결과 공유용 체크표를 삭제한다.** UI만 숨기지 않고 전용 코드·상태·현재 안내를 정리한다.
- **선택 장비 1회 관측 기능을 삭제한다.** 해당 fieldset의 정밀 진단·추가 명령·AP 선택·1회 실행을 함께 제거한다.
- 일반 점검·자동 수집·원문 재열람·최신 snapshot 전환·현재 결과 표시를 유지한다.
- 기존 loopback/Origin/token 인증, raw 보관 한도, TTL, 계정 변경 폐기, 원문 복사 제한을 유지한다.
- CLI 정규화·파싱 규칙, 데이터베이스 스키마, 60초 기본 주기, 트레이·설치·업데이트 구조를 새로 설계하지 않는다.
- 실장비 원문·계정·운영 IP·캡처를 개발 자료로 제출하도록 요구하지 않는다. 시안과 시험은 합성 fixture를 사용한다.

## 2. 확정 디자인과 이전 비교 기록

### 2.1 ② 정규화 후 텍스트

| 코드 | 디자인 | 구성과 장점 | 선택 시 고려 |
|---|---|---|---|
| **2-A · 사용자 확정** | 라인 에디터형 | 밝은 slate 본문 + 별도 줄번호 + 고정폭 + 검색 강조 + 줄바꿈 토글. 특정 줄·반복 헤더·열 정렬 대조에 적합 | soft wrap 시 줄번호가 논리적 원본 줄에 맞아야 함 |
| **2-B · 미채택 비교 기록** | 다크 로그형 | charcoal 배경과 밝은 문자, 절제된 줄번호, 현재 검색 강조. 어두운 화면을 선호할 때 적합 | 이번 구현 범위에 포함하지 않음 |
| **2-C · 미채택 비교 기록** | 문서 검토형 | 밝은 본문 + 수집 명령·줄 수·상태를 보여주는 좁은 요약 영역. 처리 문맥을 함께 확인 | 이번 구현 범위에 포함하지 않음 |

확정된 2-A는 `result.normalized`를 그대로 표시한다. 검색은 문자열 강조만 수행하고 행 필터·정렬·공백 정리·재파싱을 하지 않는다. 기본 줄바꿈 OFF, ON은 표시만 바꾸는 soft wrap이다. 원문 복사/다운로드를 새로 만들지 않는다.

### 2.2 ③ 파싱된 표

| 코드 | 디자인 | 구성과 장점 | 선택 시 고려 |
|---|---|---|---|
| **3-A · 사용자 확정** | 데이터 그리드형 | 고정 헤더 + 줄무늬 행 + 블록 종류/표시 행 수 + 독립 가로 스크롤. 여러 행·열 비교에 적합 | 정렬·필터·셀 편집 없이 기존 순서·값 유지 |
| **3-B · 미채택 비교 기록** | 요약+표형 | 제공된 블록/행 수와 변환 상태를 위에 요약하고 아래에 compact table | 이번 구현 범위에 포함하지 않음 |
| **3-C · 미채택 비교 기록** | 표+상세형 | 행 선택 시 오른쪽에 같은 행의 필드 전체를 세로로 표시. 열이 많은 응답에 적합 | 이번 구현 범위에 포함하지 않음 |

**확정안의 설계 근거:** 2-A는 기존 ①의 어두운 콘솔과 처리 단계를 분명하게 구분한다. 3-A는 현재 표 구조에서 변경 폭이 작고 AP/Radio 행 비교에 유리하다. 모두 값의 의미를 바꾸지 않는 표시 개선으로 제한하기 쉽다.

HTML 시안은 합성 데이터만 사용한 독립 비교 도구다. 시안의 ②/③ 선택 탭이나 옵션 버튼을 제품 전체 구조로 그대로 복사하지 않는다. 제품의 ①→②→③ 열린 details 구조와 ① 콘솔을 유지한다.

**선택 기록:** ② **2-A 라인 에디터형** / ③ **3-A 데이터 그리드형** — **2026-12-03 KST 사용자 확정**. Antigravity는 Task 1–5를 순서대로 수행한다. 디자인 선택을 다시 요청하거나 Task 3–4를 선택 대기 상태로 보류하지 않는다.

## 3. 현재 구현과 직접 수정할 위치

| 파일 | 현재 역할 | 변경 방향 |
|---|---|---|
| `awqm/static/devices.html` | `#capture-controls`, `#capture-view`, 공유용 체크표 fieldset | 삭제할 두 영역 제거, 원문 dialog와 기본 조회 메뉴 유지 |
| `awqm/static/local-capture.js` | showData, raw console, 최근 열람 grant, 정밀 1회 실행, 체크표 | 삭제 코드 정리, ②③ renderer 분리, backdrop 닫기 |
| `awqm/static/devices.css` | 장비/원문 화면과 ① 전용 CSS | ②③ 전용 scoped CSS 추가, 삭제 fieldset 규칙 제거 |
| `awqm/device_web.py` | `capture_request()`의 열람 및 1회 실행 API | start/targets·legacy detail view/check 제거, recent 형식 보존 |
| `awqm/local_capture.py` | 최근 snapshot·legacy lease 보관 | 기본은 계약 보존. 죽은 전용 구현 정리는 호출 관계를 증명한 범위만 |
| `tools/browser_device_validation.py` | 원문 UI·권한·스냅샷·스타일 시험 | 삭제 기능을 전제로 한 준비 절차를 routine 수집으로 교체, 새 동작 검증 |
| `tools/aos810_replay_validation.py` | AOS fixture 재생 + UI 검증 | 삭제 버튼 의존 제거, 기존 파싱 기대값 유지 |
| `tools/device_settings_validation.py` | 설치본 원문/표 검증 | legacy start/view 대신 routine snapshot 경로로 전환 |
| `tests/test_local_capture.py` | local-capture API와 비공개 보관 검증 | 제거 형식 거절·부작용 0 시험, recent 보존 |
| `tests/test_recent_capture.py` | 최근 보관·grant·폐기 계약 | 기존 회귀 유지 |
| `tests/test_desktop_alerts.py` | 수집 실패/알림 fixture | 삭제 API에 의존하는 시험 준비만 변경 |

`awqm/static/devices.js`는 `window.localCapture.open/clear/update/checkLease`를 사용한다. 이 인터페이스를 유지하면 소비자 변경을 최소화할 수 있다. 같은 파일의 **진단 정보 복사**는 별도 기능이므로 삭제하지 않는다. `cli-structure.js`의 진단 해석도 이번 디자인 변경 때문에 다시 작성하지 않는다.

## 4. Review Focus — 반드시 증명할 다섯 경계

1. **닫기 직후 늦은 응답과 재열기:** 옛 요청이 새 dialog/새 grant를 덮어쓰지 않는다. → Task 2.
2. **삭제된 DOM을 참조하는 잔여 코드:** 페이지 로드·갱신·계정 변경 시 null 접근 오류가 없다. → Task 1.
3. **문자열·행 의미의 변질:** 빈 줄, 긴 줄, trailing newline, `-`, 빈 셀, HTML 모양의 문자열을 그대로 표시한다. → Task 3–4.
4. **미확정 표와 현재 표시 문맥의 혼동:** preview를 저장 성공으로 보이지 않고 오래된 snapshot의 진단을 최신 페이지 수치로 덮어쓰지 않는다. → Task 4.
5. **시험의 준비 절차가 제거 기능에 의존:** browser/설치본/AOS 재생 시험을 삭제 API에 계속 묶어 두지 않는다. → Task 1·5.

## 5. Task 1 — 두 기능과 전용 진입점 제거

**Files:** `devices.html`, `devices.css`, `local-capture.js`, `device_web.py`, `tests/test_local_capture.py`, 관련 browser/AOS/설치본 시험 도구, `tests/test_desktop_alerts.py`.

**Interfaces:** `window.localCapture = {open, clear: reset, update, checkLease}`와 recent snapshot API는 유지한다. 제거된 요청 형식은 기존 로컬 API의 일반 오류(현재 HTTP 400 매핑)로 거절하며 SSH/수집/lease 생성 0회를 보장한다.

- [ ] 삭제 전 API 시험에 `start`, `targets`, snapshot_id 없는 `view/check` 요청이 거절되고 부작용이 없다는 기대를 추가한다. 일반 `open/view/check/close` 성공 시험은 그대로 둔다.
- [ ] `#capture-controls` 전체를 제거한다. 하위 `capture-enable`, `capture-detail-label`, `capture-detail`, `capture-target-label`, `capture-target`, `capture-start`, `capture-hint`를 함께 제거한다.
- [ ] 공유용 체크표 fieldset과 `capture-pattern`, `capture-copy`, `capture-copy-status`를 제거한다.
- [ ] `phases`, `checklist`, `populateChecklist()`, `copyChecklist()` 및 모든 초기화·호출·이벤트를 제거한다. `commands`와 `kinds`는 실제 열람/표 렌더링에도 사용하므로 보존한다.
- [ ] `targets()`, `start()`, `detailLease`, `detailTimer`, `starting`, `targetOrder`와 이들에만 연결된 reset/update/check/load/visibilitychange 분기를 정리한다. 사라진 DOM에 optional chaining만 붙여 죽은 기능을 남겨 두지 않는다.
- [ ] `capture_request()`에서 `start/targets` 및 snapshot_id 없는 legacy detail `check/view` 분기를 제거한다. `close` → handoff/owner 검사 → recent open/check/view의 기존 의미를 보존한다.
- [ ] `reset()/clearDialog()/update()/checkLease()`를 routine 열람에 맞게 정리한다. 계정 변경·장비 삭제·handoff·pagehide와 연동된 정리는 유지한다.
- [ ] 제거된 메뉴를 안내하는 `emptyNotice()`와 HTML 문구를 갱신한다. 일반 점검으로 수집한 원문이 없을 때는 다음 일반 수집을 기다리도록 안내하며, 사라진 정밀 실행을 권하지 않는다.
- [ ] browser/AOS/설치본 시험의 데이터 준비를 **일반 점검 시작 → 해당 명령의 새 run_id와 snapshot_id 완료 대기 → open/view/check/close**로 바꾼다. 합성 컨트롤러 응답을 바꾼 경우 이전 실행과 다른 run_id가 완료된 것을 확인한다.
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

## 6. Task 2 — 창 바깥 클릭 닫기와 수명주기 보존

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
- [ ] 제안 커밋: `fix: dismiss capture viewer from backdrop safely`.

`closedby="any"`만 추가하거나 `dialog.close()`만 직접 호출하는 구현은 위 cleanup·호환성·race 검증을 대신하지 못한다. native modal의 기본 light dismiss 여부는 [MDN dialog 문서](https://developer.mozilla.org/en-US/docs/Web/HTML/Reference/Elements/dialog)를 참고한다.

## 7. Task 3 — ② 2-A 라인 에디터형 적용

**Files:** `local-capture.js`, `devices.css`, `tools/browser_device_validation.py`.

**Interfaces:** `renderNormalizedText(result) -> HTMLElement`를 `local-capture.js`에 추가한다. 입력은 기존 capture 응답이며 본문 데이터는 `result.normalized`만 사용한다. `showData()`의 ② content를 이 반환값으로 교체한다. ① 호출과 구현은 그대로 둔다.

- [ ] 사용자 확정안인 **2-A 라인 에디터형**을 구현하고 인계 기록에도 같은 선택을 명시한다.
- [ ] 원문 fixture에 빈 줄, 마지막 개행, 긴 줄, `<img onerror=...>` 같은 문자, 탭/제어문자의 기존 가시화 표현을 포함한다. 본문 textContent가 서버 입력 문자열과 정확히 같은지 검증한다.
- [ ] 2-A wrapper에 `capture-normalized` 전용 class를 사용한다. 줄번호 gutter는 `aria-hidden` 장식으로 분리하고 본문 문자열을 오염시키지 않는다.
- [ ] 밝은 slate, 시스템 고정폭, 줄 높이 약 1.65, 독립 스크롤을 구성한다. 모바일 텍스트는 읽을 수 있는 크기를 유지한다.
- [ ] 검색은 대소문자를 구분하지 않는 리터럴 substring 강조로 구현하고 이 동작을 입력 안내에 명시한다. 이전/다음은 원래 문자열의 일치 순서대로 이동한다. 정규식 실행·행 필터는 사용하지 않으며 검색 결과가 없어도 모든 텍스트가 남는다.
- [ ] 줄바꿈 OFF/ON에서 원 문자열을 유지한다. 한 논리적 줄이 여러 화면 줄로 바뀌는 경우 gutter 높이를 맞추거나 잘못된 줄번호가 표시되지 않는 설계를 사용한다.
- [ ] 기존 `TEXT_LIMIT=131072`문자 수준의 fixture에서 닫기/검색/스크롤이 정상인지 확인한다. 문자마다 DOM node를 만드는 구현을 피하고 새 외부 편집기 의존성을 넣지 않는다.
- [ ] 원문 복사 제한과 ①의 기존 computed style·DOM이 변하지 않았는지 확인한다.
- [ ] 제안 커밋: `feat: improve normalized CLI text readability`.

## 8. Task 4 — ③ 3-A 데이터 그리드형 적용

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
- [ ] ① 콘솔과 ② 문자열에 회귀가 없고, 여러 표에서 헤더·내용이 누락되지 않는지 확인한다.
- [ ] 제안 커밋: `feat: improve parsed CLI table readability`.

## 9. Task 5 — 운영 지침과 검증 경로 정리

**Files:** `AGENTS.md`, `README.md`, `docs/DIAGNOSTIC.md`, `docs/CLI_PARSER_CONTRACTS.md`, `docs/agent-harness/{DECISIONS,FEATURE_MAP,IMPACT_MATRIX,HANDOFF}.md`, `.agents/skills/awqm-debug/SKILL.md`, `.agents/skills/awqm-verify/SKILL.md`, `.agents/skills/awqm-verify/references/features/local-diagnostics.md`, 필요한 관련 시험.

**Interfaces:** 삭제된 UI로 안내하는 현재 문구를 제거한다. 과거 SHA에서의 검증 사실과 지금의 동작을 구분한다.

- [ ] “수집 원문 보기 → 공유용 체크표 → 체크표 복사” 안내를 현행 지침에서 제거한다. 사용자 요청에 의해 해당 기능이 삭제되었다는 결정 근거를 남긴다.
- [ ] 대체 안내는 사내 자료를 현장 PC에 보관하고 그 PC의 원문 보기에서 확인한다는 원칙으로 작성한다. 체크표 대신 원문·스크린샷·운영 로그 제출을 새로 요구하지 않는다.
- [ ] 선택 장비 1회 관측·정밀 checkbox를 쓰는 현재 절차를 일반 점검의 최근 원문 보기로 갱신한다. 별도 승인 CLI 일회 수집 절차는 유지한다.
- [ ] 과거 `COMPATIBILITY.md`, `HANDOFF_ROUTINE_RAW_VIEWER.md`의 당시 기록은 지우지 말고 이번 변경으로 대체된 부분을 표시한다. 인계는 현재 브랜치의 `HANDOFF.md` 한 건을 갱신한다.
- [ ] 원문 API·렌더링·스크롤/배율·snapshot 경계에 맞는 기능 맵과 검증 결과를 기록한다. 테스트를 새 코드에 맞추기 위해 기대값을 무조건 삭제하지 않는다.
- [ ] 아래 검증을 관련 범위부터 실행하고, 후보 전체 게이트가 필요한 시점에 같은 SHA의 full CI로 확인한다.

```bash
python -m unittest discover -s tests -p 'test_local_capture.py' -v
python -m unittest discover -s tests -p 'test_recent_capture.py' -v
python -m unittest discover -s tests -p 'test_desktop_alerts.py' -v
python -m tools.browser_device_validation --output ../awqm-cli-viewer-evidence/browser-device.json
python -m tools.aos810_replay_validation
```

증거 디렉터리는 저장소 밖의 작업별 새 경로를 쓰고 원문·민감값을 커밋하지 않는다. 위 `../awqm-cli-viewer-evidence`가 이미 있으면 새 이름을 사용한다. 브라우저 의존성과 실행 환경은 기존 `requirements-browser.txt` 및 `docs/VALIDATION.md`를 따른다. 설치본 검증은 해당 후보 EXE에 대해 기존 `tools/device_settings_validation` 경로를 실행한다. 최종 후보 게이트는 `docs/CI_WORKFLOW.md`와 `.github/workflows/windows-build.yml`을 기준으로 한다.

계획 작성 환경에서는 제품 변경이 없으며 전체 제품 시험을 완료하지 않았다. 기존 기준의 recent-capture unit 12개 통과만 제한적으로 확인됐고, 별도 local-capture unit 시도는 기본 Python의 `paramiko` 누락으로 import 단계에서 실행되지 않았다. 이 기록을 새 구현의 통과 증거로 사용하지 않는다. 실제 Windows 설치본·브라우저·현장 WLC 및 72시간 인수는 Antigravity의 해당 후보 검증 및 사용자 인수 기록으로 구분한다.

## 10. 최종 인수 체크표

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
| AC-08 | 정규화 텍스트 | 빈 줄·공백·개행·긴 줄·HTML 모양 문자 그대로; 검색·wrap로 값 변경 0 |
| AC-09 | 파싱된 표 | 모든 block kind/순서/헤더/셀 및 CPU 1열·1행 보존; preview 저장 안 됨과 truncation 표시 |
| AC-10 | snapshot 문맥 | 고정 진단과 현재 페이지 문맥 분리, 최신 전환은 명시 버튼으로만 |
| AC-11 | 동시·폐기 | 다중 탭 격리, 장비/계정/키 변경·handoff·만료의 기존 폐기 정책 유지 |
| AC-12 | 화면/접근성 | 360/768/1280px 및 Windows 확대 배율에서 읽기·조작 가능, 표 안 외 가로 넘침 없음 |
| AC-13 | 주변 기능 | 일반 수집·연결 시험·진단 정보 복사·트레이·결과 표시 유지 |
| AC-14 | 문서 | 현재 지침에 삭제 기능 사용 권유 없음, 과거 기록은 당시 SHA와 구분 |

## 11. Antigravity 최종 보고 형식

1. 작업 브랜치와 최종 commit SHA, 기준 main과의 차이.
2. 사용자 확정 조합 **2-A + 3-A**의 구현 결과와 이 명세에 대한 일치 여부.
3. 변경 파일과 각각의 이유, 삭제한 UI/API 형식, 보존한 일반 수집 경로.
4. 같은 합성 입력의 ① 보존·②·③ desktop/mobile 화면과 바깥 클릭 시연.
5. 위 인수 항목별 결과 및 실제 실행한 테스트 명령·환경·SHA·증거 경로.
6. 미실행/차단/현장 미검증을 분리한 상태와 남은 작업.
7. 후속 배포가 요청되면 기존 단일 `AWQM.exe` 정책과 후보 SHA 검증을 따름. 이번 지시서 자체로 main 병합·태그·신규 릴리스·발송을 실행하지 않음.

## 12. 그대로 전달할 시작 프롬프트

```text
저장소: https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor
작업 브랜치: feature/cli-viewer-ux-cleanup-20261203
작업지시서: docs/superpowers/plans/2026-12-03-cli-viewer-ux-cleanup.md
디자인 명세: docs/superpowers/specs/2026-12-03-cli-viewer-ux-cleanup-design.md
디자인 시안: docs/design-previews/2026-12-03-cli-viewer-options.html

위 브랜치를 이어서 작업해 줘. 기존 AGENTS.md와 인계 문서를 읽되, 이 작업의
사용자 요구인 체크표 및 선택 장비 1회 관측 삭제를 최신 요구로 반영해.

① SSH 수신 원문은 현재 구현 그대로 보존해.
② 정규화 텍스트는 2-A 라인 에디터형,
③ 파싱된 표는 3-A 데이터 그리드형으로 사용자가 확정했어.
이 조합을 적용하고 B/C는 이전 비교 기록으로만 남겨.
디자인 선택을 다시 기다리지 말고 두 기능 삭제, 바깥 클릭 닫기,
②③ 디자인 구현과 관련 검증을 모두 진행해.

현장 결과 공유용 체크표와 선택 장비 1회 관측의 UI·전용 코드·전용 API 형식을
제거하고, 일반 수집 및 최근 snapshot의 open/view/check/close는 보존해.
API 전체 삭제, 내부 수집 코어 once 일괄 삭제, 파싱 규칙 변경은 하지 마.
바깥 클릭은 기존 closeViewer() cleanup으로 연결하고 지연 응답·재열기까지 검증해.
현재 문서의 사라진 기능 안내를 갱신하고, 실제 사내 원문 제출은 요구하지 마.

작업지시서의 인수 기준에 따라 같은 후보 SHA의 실제 검증 결과를 보고해.
이번 작업에서는 main 병합·릴리스 게시·메일 발송을 실행하지 마.
```

## 13. 확인한 주요 소스

모든 아래 링크는 분석 기준 SHA에 고정되어 있다. 구현 전에는 작업 브랜치의 최신 파일도 확인한다.

- [화면 DOM](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/blob/85cf2f3feed573dcb3faa00686472d38b2c40daa/awqm/static/devices.html)
- [원문 보기·닫기·체크표·정밀 실행](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/blob/85cf2f3feed573dcb3faa00686472d38b2c40daa/awqm/static/local-capture.js)
- [기존 ① 콘솔 스타일](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/blob/85cf2f3feed573dcb3faa00686472d38b2c40daa/awqm/static/devices.css)
- [로컬 API](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/blob/85cf2f3feed573dcb3faa00686472d38b2c40daa/awqm/device_web.py)
- [최근 snapshot과 보관 한도](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/blob/85cf2f3feed573dcb3faa00686472d38b2c40daa/awqm/local_capture.py)
- [브라우저 검증](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/blob/85cf2f3feed573dcb3faa00686472d38b2c40daa/tools/browser_device_validation.py)
- [설치본 검증](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/blob/85cf2f3feed573dcb3faa00686472d38b2c40daa/tools/device_settings_validation.py)
- [기존 저장소 지침](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/blob/85cf2f3feed573dcb3faa00686472d38b2c40daa/AGENTS.md)
