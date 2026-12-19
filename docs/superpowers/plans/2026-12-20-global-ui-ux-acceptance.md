# AWQM D-2 acceptance ledger

Baseline 5afc6de; work order v1.0 D-2. This is a progress record, not release qualification. PASS references the specific synthetic scope only. Non-listed evidence stays NOT_RUN; no trained or first-use operator study, real WLC or Windows display-scale claim. This local integration uses the already merged suspect-AP project from main 0970487. The separate button-based settings project is not imported. U rows marked synthetic are route evidence, not real first-use operator sign-off.

| ID | Required behavior | Status |
|---|---|---|
| U01 | 프로그램 실행 후 전체 무선 상태 확인 | SYNTHETIC: compact start dashboard and three regions visible on Desktop 390px and authenticated Service; no new full service-impact attestation. |
| U02 | 장애 AP 목록 확인 | SYNTHETIC: current incident records reached in one click and Down inventory separately; no unique confirmed AP count. |
| U03 | 이상 의심 AP 목록 확인 | SYNTHETIC: dedicated AP status shortcut opens the existing P03 grouped list. |
| U04 | 이상 의심 사유 확인 | SYNTHETIC: existing P03 distinct physical-AP evidence, reasons and scoped Radio drill-down preserved. |
| U05 | 특정 AP 이름 검색 | SYNTHETIC: live AP name/alias/scope lookup, desktop and authenticated HTTPS. |
| U06 | 특정 AP MAC 검색 | SYNTHETIC: exact Wired MAC lookup on Desktop 390/1280 using test AP fixture only. |
| U07 | 특정 단말 MAC 검색 | SYNTHETIC: Desktop client-MAC lookup validates length, clears the input and shows only masked result. |
| U08 | AP에 연결된 단말 확인 | SYNTHETIC: Desktop association lookup, AP evidence, core lock, session change, zero added SSH. |
| U09 | 특정 클러스터 또는 WLC 선택 | SYNTHETIC: existing scope controls, opaque HTTPS bookmark, selected WLC-2 preserved into current cases. |
| U10 | 5GHz Radio 정보 조회 | SYNTHETIC: keyboard band selection, 5 GHz badge, individual clear plus read-only Radio detail. |
| U11 | 채널 혼잡 AP 확인 | PARTIAL: existing literal high-usage condition unchanged; cross-source incident candidate/history separate. |
| U12 | 연결 단말이 많은 AP 확인 | PARTIAL: explicit AP vs Radio sort keys remain; no visual operator acceptance. |
| U13 | 관심 AP 등록 및 조회 | SYNTHETIC: AP interests, registration, account pins and expiry/security in current routes. |
| U14 | AP 상태 및 장애 이력 확인 | PARTIAL: observed AP evidence and status/history routes checked; full WLC field evidence unverified. |
| U15 | 현재 장애의 상세 정보 확인 | SYNTHETIC: separate current/historical case context, RF evidence, partial source recovery and explicit current index. |
| U16 | 장비 연결 및 수집 상태 확인 | SYNTHETIC: connection diagnostics and daily collection read paths with fixtures. |
| U17 | 필터 적용 및 초기화 | SYNTHETIC: active advanced counts and reset/individual chip behavior. |
| U18 | 화면 표시 설정 변경 | SYNTHETIC compatibility: settings return, light/dark toggle/existing columns preserved; layout work remains separately owned. |
| U19 | 설정 백업 및 복원 기능 찾기 | SYNTHETIC compatibility: existing Desktop and HTTPS admin/operator backup config preview, no project-5 source adoption. |
| U20 | 프로그램 버전 확인 | SYNTHETIC: runtime version visible on Desktop 390px and authenticated HTTPS. |
| T01 | 전체 화면 및 기능 전수 조사 | NOT_RUN |
| T02 | 기존 기능 보존 목록 작성 | NOT_RUN |
| T03 | AP 장애 분석 기본 화면 간소화 | PARTIAL: AP header and disclosure only. Full D-2 fit pending. |
| T04 | 상태 요약 카드 정상 동작 | PASS for synthetic routing and reset: four status actions in AP view; only reliable in-scope inventory is counted there. Suspect and confirmed lists carry source-specific evidence after explicit navigation. |
| T05 | 전체 AP 조회 | PASS: synthetic scope inventory and AP results in Desktop and authenticated Service. |
| T06 | 이상 의심 AP 조회 | PASS: dedicated AP and existing Overview controls open the same P03 grouped list in scope. |
| T07 | 장애 AP 및 Down AP 조건 보존 | PASS for route semantics: distinct confirmed-only active incident and legacy Down/report routes; confirmed AP count is withheld when coverage or identity is incomplete. |
| T08 | 관심 AP 조회 | PASS: existing account-pinned view and scope checked by redesigned navigation suite. |
| T09 | 중복 버튼 통합 | PARTIAL: header and secondary rail consolidated. |
| T10 | 더보기 메뉴 접근성 | PASS: real Chromium 390/1280 keyboard tests. |
| T11 | 상세 필터 접근성 | PASS: real Chromium filter disclosure. |
| T12 | 필터 적용 상태 표시 | PASS: band activation updates badge. |
| T13 | 필터 초기화 | PASS: chip clears displayed filter. |
| T14 | AP 이름 및 MAC 검색 | PASS: existing synthetic Desktop exact MAC and AP-name filter; scoped alias on Desktop/HTTPS. |
| T15 | 단말 MAC 검색 | PASS: synthetic Desktop valid/invalid MAC and masked association lookup. |
| T16 | 기존 다중 검색 및 붙여넣기 | PASS: Desktop 390/1280 synthetic multiline clipboard combining AP name and Wired MAC; exactly two matches. |
| T17 | 정렬 기능 유지 | PARTIAL: AP sort and view controls preserved; see existing filter suite. |
| T18 | 대역 필터 유지 | PASS: real Chromium keyboard band selection and filter badge. |
| T19 | 목록 및 구역별 보기 유지 | PASS: real Chromium list/grouped controls and existing area health checks. |
| T20 | 페이지 이동 및 표시 개수 | PASS: existing 25–200 sizing, scroll/focus and paging synthetic suite with 624 APs. |
| T21 | AP 상세 화면 개선 | PARTIAL: existing detail evidence before optional actions; no business rule changes. |
| T22 | 연결 단말 조회 | NOT_RUN |
| T23 | AP 상태 및 단절 이력 조회 | NOT_RUN |
| T24 | 종합 현황 개선 | NOT_RUN |
| T25 | 관측 요약 개선 | PARTIAL: existing Overview summary with a distinct explicit current incident shortcut. Existing main suspect analytics preserves its own overview card/route; confirmed unique AP count not inferred. |
| T26 | 실시간 관측 화면 일관성 | NOT_RUN |
| T27 | 클러스터 조회 UI 호환성 | PARTIAL: Desktop and authenticated Service existing scope/bookmarks. Parallel project interop not merged. |
| T28 | 자동 영역 지정 UI 호환성 | PARTIAL: unchanged existing areas and checked route; no adoption of unmerged automatic assignment. |
| T29 | 장애 관리 화면 개선 | PARTIAL: standardized refresh, keyboard current/history, advanced filter count, direct current route. Hang/RF and impact evidence preserved. |
| T30 | Hang 자동 탐지 기능 유지 | NOT_RUN |
| T31 | 장비 관리 화면 개선 | NOT_RUN |
| T32 | 수집 진단 기능 유지 | PARTIAL: synthetic daily diagnostics and scoped connection tests; no live device queries. |
| T33 | 환경설정 화면 개선 | NOT_RUN |
| T34 | 화면설정 기능 유지 | NOT_RUN |
| T35 | 기존 사용자 지정 열 유지 | PASS: synthetic existing custom-column choices survive navigation. |
| T36 | 설정 백업 및 복원 | PASS for project-4 preservation: existing backup preview suite on Desktop and HTTPS admin/operator; project 5 changes not included. |
| T37 | 프로그램 전체 명칭 일관성 | NOT_RUN |
| T38 | 다크 모드 가독성 | NOT_RUN |
| T39 | 라이트 모드 가독성 | PARTIAL: real Chromium light appearance and drawer geometry, no Windows display proof. |
| T40 | 키보드 접근성 | PARTIAL: AP instructions tested using Enter and Escape, not every screen. |
| T41 | 상태 표시 접근성 | PARTIAL: screen states and forced colors exercised, not all screen readers/windows. |
| T42 | 다양한 화면 해상도 | PARTIAL: Chromium 390/1280px, not all screens. |
| T43 | Windows 디스플레이 배율 | NOT_RUN |
| T44 | 자동 새로고침 상태 유지 | PASS for exercised AP paths: retained drawers/filters, passive owner guard, and recent-AP row/marker restored through keyed refresh; no added polling. Other pages not all exercised. |
| T45 | 화면 전환 시 조회 범위 유지 | PARTIAL: Desktop and authenticated Service scope/history. |
| T46 | 프로그램 재시작 후 설정 유지 | NOT_RUN |
| T47 | 수집 실패 및 미확인 표시 | PARTIAL: intercepted HTTP 503 yielded unknown inventory, not zero. |
| T48 | 대규모 AP 목록 성능 | PASS at 43ded99: 624 AP desktop/service browser workload, near-real 2,000 AP/4,000 Radio performance fixture. |
| T49 | 대규모 단말 목록 성능 | NOT_RUN |
| T50 | API 중복 호출 및 메모리 누수 | PARTIAL at 43ded99: 25-cycle synthetic request budget and queues passed; no long-run memory claim. |
| T51 | 기존 장비 제어 및 확인 절차 | NOT_RUN |
| T52 | 기존 인증 및 권한 검증 | PARTIAL: synthetic Desktop and authenticated HTTPS permission/scope tests; no privilege changes. |
| T53 | 기존 데이터베이스 및 설정 보호 | NOT_RUN |
| T54 | 다른 프로젝트와의 충돌 검증 | PARTIAL: zero intersecting source ranges across projects 1/2/3/5 as of D-2 40d5570; actual integration and cross-candidate tests still required. |
| T55 | 개선 전후 화면 비교 | PARTIAL: synthetic 390/1280 before/after screenshots, not Windows scaling. |
| T56 | 개선 전후 메뉴 및 버튼 수 비교 | PARTIAL at a38ff79: 28→15 visible default AP controls across measured regions; first AP table 450px earlier (390) / 255px earlier (1280). |
| T57 | 개선 전후 주요 조작 횟수 비교 | PARTIAL: direct current-case shortcut adds a one-action path from AP/Overview. Existing AP search direct; advanced filter opens with one action. |
| T58 | 기존 전체 기능 회귀 테스트 | PARTIAL: exact 4bb5880 Linux 2469 run, 46 skipped, no failures; includes optional Chromium geometry. Later SHA requires its own gates. |
| T59 | Windows EXE 빌드 | NOT_RUN |
| T60 | Windows EXE 실행 및 UI 검증 | NOT_RUN |

The AP status row does not infer a population count from another route. Only the existing complete confirmed-results index may display the number of distinct known AP targets, and only when no target identity is unresolved; record totals remain 건. The P03 list counts distinct candidate APs by its existing RF conditions, not confirmed impact. Down inventory and UI reference filters remain separate. No new collection, commands, polling or source-policy change. Actual human novice acceptance, native Windows display scaling, Windows candidate qualification, and unresolved U/T rows remain open.
