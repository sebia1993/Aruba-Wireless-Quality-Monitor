# AWQM D-2 UI route preservation and implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans with checkbox steps.

**Goal:** Make the principal operator flows understandable without deleting features.
**Architecture:** Move existing DOM controls, preserving IDs and API contracts; keep area, cluster and RF intelligence in their existing subsystems. Native details provide keyboard-accessible progressive disclosure, disclosing existing authenticated actions.
**Stack:** AWQM JavaScript/CSS, Python fixture servers, Chromium/Playwright, Windows CI.

| Feature | Baseline route | D-2 destination / protection |
|---|---|---|
| Physical AP list and detail | 품질·장애 → AP 장애 분석 → AP 목록, AP name | Remain direct; keep identity and existing detail, pin, reboot confirmation |
| Radio and SSID/BSSID | 비교·검색 | Keep same route first slice, then 보기 방식 if semantic fit |
| Down inventory | header Down AP | AP 상태 카드 → Down AP; never substitute RF attention or a long-down quick filter |
| Connected clients | header 연결 단말 | 더보기 → 연결 단말; client screen still has direct return |
| Pins and saved filters | interest/presets menus | 더보기 → existing menus; keep per-user storage |
| WLC range and AP search | AP filter form | Keep direct, no change to API/scope or paste behavior |
| Re-sort current list | header action | 더보기 initially; retain distinct server ordering control |
| Pages / page size | table footer / header | table footer / table footer; preserve chosen size |
| Incident / Hang history | 품질·장애 → 장애 관리 | Keep separate from RF reference rows; preserve occurrence, evidence, actions |
| Device diagnostics | 설정 → 수집 → 수집 진단 | Keep full connection and collection semantics |
| Settings, display, backup, updates | 설정 | Keep existing authentication and destructive confirmation paths |
| Raw command diagnostics | current limited button | Keep same authorization; no additional collection |

- [x] Capture before screenshot in synthetic Desktop at 1280×900; verify existing keyboard/display contracts.
- [x] First slice: group secondary routes, move page size below results, preserve browser test coverage.
- [ ] Add true scoped status cards (do not mislabel radio counts or fabricate zero) and consistent filters/labels.
- [ ] Complete UI inventory and U01–U20 plus T-matrix, default-control counts, before/after desktop/narrow comparison.
- [ ] Validate cross-screen feature preservation, theme/accessibility, regression/performance and exact Windows build.
- [ ] Coordinate with root, merge/release only after exact source validation and applicable gates.

**Project 5 boundary:** D-2 owns global chrome/conventions and AP/monitoring navigation outside settings. Settings is a read-only feature-preservation and compatibility audit here. Button-based settings routes, layouts, widgets and save flows belong to the independently requested project 5; do not copy from an unfinished branch.

**AP status compatibility:** Use existing observation inventory (count missing on failed/paused response), existing configurable RF attention query under its own “주의·위험 참고” label, existing Down dialog with no unproved count, and existing account pins. Do not label these as confirmed incident totals or project 3 suspected-AP counts. The final suspected/confirmed cards require authoritative adapters or the already-merged project 3 result.


**Authoritative incident source:** `/api/incidents/cases?section=current` already combines the permitted RF policy, Hang, and availability ledgers in the selected scope. It returns `confirmed` as service-impact **incident records**, `targets` as the distinct identified APs across **all** stages, and completeness metadata. Neither field means unique confirmed-impact APs. The AP card explicitly says “현재 장애 기록” and opens the current scoped incident index; the index labels its confirmed records “영향 확인 …건”. This adds no periodic request, does not present incomplete/negative evidence as a population count, and leaves the independent AP suspicion metric untouched. A unique confirmed-AP count would need a separate validated identity/completeness contract rather than a relabel.

**Terminology and lookup map:**

| Prior presentation | D-2 display/routes | Boundary |
|---|---|---|
| 관측 갱신 / 사건 갱신 / 수집 진단 갱신 | 새로고침 | Existing handlers, same reads |
| 단말 MAC 찾기 | 단말 검색 | Existing MAC validation and permissions unchanged |
| 나만의 빠른 보기 | 저장한 필터 | Existing per-account preset values and storage unchanged |
| 목록 보기 / 구역별 묶기 buttons | 보기 방식 select with same two choices | No grouping policy change |
| 혼잡 현황 정렬 / 심각도 우선 | 정렬 / 이상 상태 우선 | Existing sort keys unchanged |
| Down AP | Down AP | Inventory evidence is not equivalent to service loss |
| 관심 대상 관리 | 관심 대상 관리 | Menu includes non-AP interest routes; no false narrowing to AP-only |
| RF 확인 후보 | RF 확인 후보 (unchanged until same-scope project 3 is integrated) | No substitution from old Radio counts |
| 현재 장애 기록 | Same one-click, same-scope index from Overview and AP | No duplicate polling or hidden numeric inference |
| 사건 이력 시각/기간, 메모·집중 조건 | 상세 필터, active count | Direct primary search and tabs remain; existing scope/auth retained |
