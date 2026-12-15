# AWQM ArubaOS 8 CLI 응답 파서 계약 (AWQM-CLI-PARSE-PLAN-001)

이 문서는 AWQM 기본 수집 6개 명령과 AP 대상 상세 조회 2개 명령의 HPE ArubaOS 8 공식 문서 기반 출력 형식 계약, 반복 머리글 허용 조건, 범례·부가 통계 처리 규칙과 합성 시험 자료의 출처 경계를 정의한다.

**근거 범위.** HPE의 8.10 계열 명령 정의·예시와 8.8 등 구형 문서 구조를 토대로 합성 출력을 작성했다. SSH 전송, 전처리, 표 분리, 필드 변환, 저장·표시의 연결은 합성 장비와 테스트 데이터로 검사한다. 실제 ArubaOS 8.10.0.24의 모델·CLI 옵션·권한별 결과는 현장 미검증이며 자동 진단은 `field_validated=false`로 기록한다. [HPE ArubaOS 8.10 계열 CLI Reference Guide](https://arubanetworking.hpe.com/techdocs/ArubaOS-8.x-Books/810/ArubaOS-8.x-CLI-Reference-Guide.pdf)

## 1. 적용 대상과 제외 범위

- **제품 계열:** HPE ArubaOS 8 계열 (AOS 10·Instant·CX 자료는 출력 형식 근거로 혼합하지 않음).
- **기본 수집 허용 명령(6개):**
  1. `show cpuload`
  2. `show ap radio-summary`
  3. `show ap active details`
  4. `show ap database long`
  5. `show ap association`
  6. `show ap bss-table`
- AP 범위의 상세 명령 `show ap debug client-table ap-name <AP>`와 `show ap arm neighbors ap-name <AP>`는 별도 승인·대상 검증이 있는 수집 경로에서 사용한다. 로컬 웹의 일반 점검과 원문 열람은 위 기본 6개 명령을 대상으로 한다.
- **보존 정책:** CLI 허용 목록, 읽기 전용 권한, 수집 주기, CPU 보호(≥70%), 응답 크기 상한(16,000,000바이트), pager 상한(1,000회), 기존 파서 반환 타입(`list`/`float`), `ParseError` import 경로, 기본 `ShellSession.run() -> str` 계약을 유지한다.
- **표현 구분:** 정상 0건, 미측정(`None`), 수집 실패(`parse_error`/`transport_error`), 이전 성공값은 엄격히 구분한다. 수집 실패를 AP Down, 단말 0대, RF 정상으로 변환하지 않는다.

## 2. 명령별 출력 계약 요약

| 명령 | 응답/표 시작 | 주 합계 | 파서 프로파일 | 핵심 규칙 |
|---|---|---|---|---|
| `show cpuload` | `user X%, system Y%, idle Z%` 한 줄 | 없음 | `aos8_cpuload_v1` | 공통 표 파서 미적용. 사용률 = `round(100 - idle, 2)`. 합계 오차 > 1.1% 거절 |
| `show ap radio-summary` | `APs Radios information` | `Total Radios:<N>` | `aos8_radio_summary_v2` | 수신한 라디오 행 수와 비교. `EIRP/MaxEIRP`·`EIRP/Max EIRP` 좁은 별칭. `NF/U/I` 내부 공백 및 `N/A`/`0` 구분 보존. `NF:`·`TD:` 범례 제외 |
| `show ap active details` | `Active AP Table` | `Num APs:<N>` (호환 별칭 `Total APs:<N>`) | `aos8_active_details_v2` | 고정폭 빈 `Radio 0/1/2`·`Cluster Role` 보존. 빈 `Cluster Role`은 소유권 미확인 유지. `Flags:`(연속줄 포함)·`Channel`·`"Spectrum"`·`Channel flags:`·`Cluster Role:` 범례 제외 |
| `show ap database long` | `AP Database` | `Total APs:<N>` | `aos8_database_long_v2` | 필수 신원 열(`Wired MAC Address` 포함) 요구. 선택 추가 열(`Flags`, `Serial #`, `Port`, `FQLN`, `Outer IP`, `User`)은 이름으로 위치 해석. 빈 셀의 위치를 보존하고 Down AP의 미보고 IP는 미측정으로 처리. `Flags:` 범례 제외 |
| `show ap association` | `Association Table` | `Num Clients:<N>` | `aos8_association_v2` | 표 앞 `The phy column...`·`Flags:`·`PHY Details:` 범례 허용. `Flags` 대소문자(`A`/`W`/`w`) 및 공백 포함 `essid` 보존. `Num Clients` 뒤 대역별 통계(`Total num of ...`)는 부가 통계로 분리 |
| `show ap bss-table` | `Aruba AP BSS Table` | `Num APs:<N>` | `aos8_bss_pre_8_9_v2` / `aos8_bss_8_9_plus_v2` | `Num APs`는 BSS 행 수와 대조(물리 AP 수로 해석 금지). `phy`와 `band/ht-mode/bandwidth` 배타 선택. 표 앞 `fm`/`cluster` 범례, 합계 앞 `Channel`/`"Spectrum"` 범례, 합계 뒤 `Num Associations` 부가 합계 및 `Flags:` 범례 허용 |
| `show ap debug client-table` | `Client Table` | 명령별 종료 범례·선택 합계 | `aos8_debug_client_table_v2` | 공백을 포함한 ESSID, 체인 표기, 송수신 수치 및 타임스탬프를 각 열에서 읽음 |
| `show ap arm neighbors` | `ARM Neighbors` | 선택 합계 | `aos8_arm_neighbors_v2` | 구형 및 명시적 `phy-type` 배치를 구분하고 BSSID, 채널, SNR, 업데이트 열의 위치를 검증 |

### 2.1 명령별 세부 주의사항

- **Radio summary ([O1]):** 공식 웹 페이지의 좌·우 가로 분할 배치는 문서 편집용이며 실제 CLI는 한 개의 긴 표다. 런타임은 가로 분할 텍스트를 임의로 이어 붙이지 않고 필수 열 누락(`TABLE_HEADER_UNRECOGNIZED`)으로 거절한다. 문서 예시 마지막 행의 불완전한 `TM`/`TC`를 임의 값으로 채우지 않는다.
- **Active details ([O2], [O8]):** `[O2]` 공식 예시는 `Num APs:0` 빈 표이며, `[O8]` `show ap active 6GHz details`는 관련 필터 명령의 구조 근거로 단일 긴 머리글과 빈 `Cluster Role`/`Radio 0`/`Radio 1` 배치를 확인하는 데 사용한다. 선택 열 `Uptime`이 존재하고 `12d:3h:4m:5s` / `5m:12s` 형식이면 초 단위 `uptime_seconds`로 해석하며, 누락·미지원 형식은 실패시키지 않고 `None`으로 보존한다(V141-10 / FIX-04).
- **Database long ([O3], [O9]):** `[O9]` VSG 그림의 행 수와 `Total APs` 불일치를 맞추기 위해 행 수 검증을 해제하지 않는다. `Wired MAC Address`가 빠진 응답은 `long` 계약으로 채택하지 않는다. 기본 명령 키로 재생한 파일은 별도 기본 표 계약으로 검사할 수 있다. `Status` 열이 `Up <기간>`(`Up 12d:3h:4m:5s`, `Up 5m:12s`) 형태이면 초 단위 `uptime_seconds`를 추출하고 `Down`·기간 미포함 상태는 `None`으로 유지한다(V141-10 / FIX-04).
- **Association ([O4]):** 주 합계 `Num Clients:0`과 정상 머리글이 있는 경우에만 정상 0건이다. 빈 문자열은 `RESPONSE_EMPTY` 실패이다. 주 합계 뒤 대역별 통계는 데이터 행이나 두 번째 주 합계로 세지 않는다.
- **BSS table ([O5]):**
  - 형식 선택은 수신한 머리글과 필수 열 구조(`phy` vs `band/ht-mode/bandwidth`)를 우선한다. 8.9 이전, 8.9/8.10 문서 기반, 8.11/8.12 문서 기반 형식을 구분 관리한다.
  - 모든 BSS 행이 변환되고 각 `cur-cl`이 정수이면 전체 행의 연결 수를 더해 같은 응답의 `Num Associations`와 대조한다. `matched`/`mismatched` 상태를 기록한다. 불일치 경고 `BSS_SECONDARY_TOTAL_MISMATCH`만으로 조회 성공, 마지막 성공 시각, 행별 연결 수를 바꾸지 않는다. 미측정 또는 행 탈락으로 비교할 수 없으면 `not_comparable`로 표시한다.
  - `Num Associations`가 없으면 실패시키지 않고 `secondary_totals_present=false`, `secondary_consistency="not_present"`로 기록한다.
  - `Num Associations`가 중복되거나 정수가 아니면 구획 오류(`TABLE_FOOTER_AMBIGUOUS` 또는 `UNEXPECTED_TRAILING_DATA`)로 실패한다.
  - 로컬 원문 스냅샷의 비공개 필드 `bss_client_totals`에는 `consistency`, `row_sum`, `reported_total`, `difference`를 둔다. 차이는 행별 합계에서 장비 보고 합계를 뺀 값이다. 수치는 최대 64자리의 정규 십진 문자열, 알 수 없는 값은 `null`이며, 0과 구분한다. 같은 owner·명령·실행의 확인된 응답과 일치할 때만 수집 원문 열람 권한으로 읽는다. 원문 보관 한도까지 앞부분만 남아도 전체 파싱을 마치고 같은 수신에 귀속되면 전체 합계를 표시한다. 공통 진단·DB·로그·진단 정보 복사에는 이 필드를 추가하지 않는다.
  - 일반 표의 응답 선택·반복 구간 연결·필드 변환 및 standby BSS의 엄격한 검증 정책은 유지한다. ②에서 반복 구조를 접거나 검색해도 정규화 문자열·파서 입력·페이지 경계는 같다. ③의 표와 합계는 해당 스냅샷 전체에 고정한다.

## 3. 수신 경계와 반복 머리글 허용 조건

### 3.1 수신 증거 (`awqm/cli_response.py`, `awqm/ssh_shell.py`)

- `ShellSession.run_response(...) -> CliReply`는 본문(`text`)과 해당 명령에 귀속된 불변 `ReceiveEvidence`를 함께 반환한다. 기존 `ShellSession.run(...) -> str`은 같은 내부 경로를 한 번 호출해 `reply.text`만 반환한다.
- `no paging`은 기존 enable 모드(`#`)에서만 전송하며, 결과는 `completed_no_error` / `denied` / `unsupported` / `not_attempted` / `unknown`으로 구분한다. `completed_no_error`는 명령이 오류 없이 끝났음을 뜻하며 장비 설정의 별도 검증을 의미하지 않는다.
- `pager_break_offsets`는 ANSI·에코·프롬프트 제거 및 줄바꿈 정규화가 끝난 최종 `reply.text` 기준의 **문자(character) 위치**로 환산한다. `recv()` 청크 분할 횟수는 페이지 전환 횟수가 아니다.
- 새 명령 전 잔여 출력은 길이·시간 제한 안에서 비운다. 종결을 확인한 비동기 콘솔 줄만 있으면 보낸 명령의 정확한 에코를 요구한다. 경계를 판단할 수 없으면 `CAPTURE_INCOMPLETE`, 다른 명령이나 인증 대화가 섞이면 `CLI_RESPONSE_MIXED`로 처리한다.
- PTY는 512열·1,000행을 요청한다. 실제 폭은 출력의 줄바꿈 징후와 함께 확인한다. CRLF, 단독 CR, BS, 탭, 검증한 수평 커서 이동·행 지움은 표시 열 기준으로 처리한다. 검증할 수 없는 화면 변경 제어는 구조 불확실 상태로 남긴다. 문구만 남은 페이지 표시는 숫자·IP·이름의 중간을 임의로 이어 붙이는 근거가 될 수 없다.

### 3.2 표 선택과 반복 머리글

제목과 명령별 필수 열을 사용해 대상 표를 선택한다. 별도 제목·레이아웃과 종결 경계가 명확한 다른 표는 결과에서 제외한다. 첫 대상 머리글이 맞지 않으면 뒤쪽의 그럴듯한 표로 대체하지 않는다.

페이지가 전환된 경우에는 같은 섹션의 주 합계·종료 범례 전에, 실제 전환 지점에서 반복된 머리글을 허용한다. 표준 열 이름과 순서가 같아야 한다. Radio는 각 구간의 구분선에서 열 시작 위치를 읽고 마지막 `Total Radios`와 합계를 검증한다. 다른 명령은 구분선의 열 시작 위치도 일치해야 한다. 중간에 다른 명령·프롬프트·별개 섹션이 나타나면 연속 증거가 끊긴다.

한 번의 수신이 확인된 기본 표 명령 다섯 개는 페이지 전환 없이 출력된 반복 머리글도 검사한다. Radio의 스펙트럼 표시 기호 설명(`AP followed by "^"`와 `"?"`), Active·Database의 `Flags` 정의, Association의 `The phy column` 설명, BSS의 `Channel followed` 설명은 해당 명령의 형식에 맞을 때 장비 행에서 제외한다. 같은 섹션의 각 구간에 데이터가 있고, 머리글의 열 이름과 순서가 같으며, 마지막 주 합계가 전체 데이터 행 수와 일치해야 연속된 표로 인정한다. Radio는 구간마다 열 너비나 들여쓰기가 달라질 수 있다. 나머지 네 명령은 구분선의 열 위치도 확인한다. 페이지 전환과 반복 머리글 횟수는 각각 기록한다. 이미 끝난 대상 표는 합치지 않는다. 수신 근거가 없는 오프라인 파일에는 이 예외를 적용하지 않는다.

③의 로컬 진단 미리보기에서는 같은 대상 표의 열 이름과 순서를 확인한 뒤, 각 구간의 구분선에서 열 위치를 다시 읽는다. 열 너비나 들여쓰기 차이로 정식 관측의 연속성을 확정할 수 없는 경우에도 해당 구간에서 판별한 데이터 행을 표시한다. 정식 관측 채택과 저장에는 위의 검증 규칙을 적용한다.

셀은 대시 시작 열에서 다음 열 시작 직전까지 읽는다. 긴 이름·그룹이 다음 열을 침범할 때 후보 경계가 하나로 결정되는 경우에만 보정한다. 후보가 여러 개인 행은 `AMBIGUOUS_COLUMN_BOUNDARY`로 남긴다. 주 합계는 해당 명령의 변환 전 데이터 행 수와 대조한다. 범례·부가 통계·다른 표의 행을 합계에 포함하지 않는다.

## 4. 허용 사유·경고 코드와 구조 진단 계약

공용 구조 정보는 허용된 명령 키, 버전, 실행 ID, 표준 헤더 ID, `UNKNOWN_HEADER` 표시와 개수, 사유 코드, 실제로 확인된 집계만 내보낸다. 열 오프셋과 개별 셀의 내용·길이, 장비 프롬프트, 로컬 경로, 예외 메시지는 공용 출력에서 제외한다. 1단계는 표 선택과 분리, 2단계는 변환 성공·탈락·선택 필드 미측정을 기록한다. 필수 행 오류가 있으면 배치가 불완전하며 마지막 정상 관측의 값과 시각을 보존한다.

구조 진단의 최종 코드는 `CAPTURE_INCOMPLETE`, `AMBIGUOUS_TABLE_BLOCKS`, `AMBIGUOUS_COLUMN_BOUNDARY`, `NO_DASH_LINE_FOUND`, `HEADER_MISMATCH`, `LINE_WRAP_SUSPECTED`, `PROMPT_TRUNCATION_SUSPECTED`, `ZERO_DATA_ROWS`, `SCHEMA_VALIDATION_FAILED`이다. 세부 수신·파서 사유와 경고를 함께 기록할 수 있다. 현장 대조 순서와 보관 한도는 [현장 진단](DIAGNOSTIC.md)을 따른다.

| 코드 | 분류 | 한국어 표시 |
|---|---|---|
| `RESPONSE_EMPTY` | 파싱 실패 | 장비 응답이 비어 있음 |
| `RESPONSE_INVALID` | 파싱/수신 실패 | 응답 크기 또는 자료형 오류 |
| `CLI_ERROR_RESPONSE` | 파싱 실패 | CLI 오류 응답 |
| `PAGING_INCOMPLETE` | 파싱/수신 실패 | 페이지 표시 또는 제어문자가 남음 |
| `TABLE_TITLE_MISSING` | 파싱 실패 | 예상 표 제목 없음 |
| `TABLE_TITLE_AMBIGUOUS` | 파싱 실패 | 반복 표의 연속성 미확인 |
| `TABLE_HEADER_UNRECOGNIZED` | 파싱 실패 | 필수 열 누락 또는 표 머리글 줄바꿈 |
| `TABLE_HEADER_MISMATCH` | 파싱 실패 | 반복 머리글의 열 구조 불일치 |
| `TABLE_ROW_LAYOUT` | 파싱 실패 | 데이터 행 줄바꿈 또는 예상 밖의 구분선 |
| `TABLE_FOOTER_MISSING` | 파싱 실패 | 표 끝의 합계 없음 |
| `TABLE_FOOTER_AMBIGUOUS` | 파싱 실패 | 표 끝의 합계가 여러 번 나타남 |
| `TABLE_ROW_COUNT_MISMATCH` | 파싱 실패 | 합계와 수신한 행 수가 다름 |
| `MULTIPLE_TABLE_BLOCKS` | 파싱 실패 | 여러 표 구획 감지 |
| `UNEXPECTED_TRAILING_DATA` | 파싱 실패 | 알려진 범례·부가 통계 외의 데이터 감지 |
| `TABLE_LEGEND_UNSUPPORTED` | 파싱 실패 | 미지원 범례 구조 감지 |
| `CLI_RESPONSE_MIXED` | 수신 실패 | 다른 명령 응답 혼입 감지 |
| `CLI_BOUNDARY_UNCONFIRMED` | 수신 실패 | 명령 응답 경계 미확인 |
| `FIELD_INVALID` | 파싱 실패 | 필드 값 또는 단위를 해석할 수 없음 |
| `BSS_SECONDARY_TOTAL_MISMATCH` | 경고 | BSS 연결 수 합계 차이 |

## 5. 공식 출처 목록

- **[O1]** `show ap radio-summary`: https://arubanetworking.hpe.com/techdocs/CLI-Bank/Content/aos8/sh-ap-radio-sum.htm
- **[O2]** `show ap active details`: https://arubanetworking.hpe.com/techdocs/CLI-Bank/Content/aos8/sh-ap-active-details.htm
- **[O3]** `show ap database`: https://arubanetworking.hpe.com/techdocs/CLI-Bank/Content/aos8/sh-ap-database.htm
- **[O4]** `show ap association`: https://arubanetworking.hpe.com/techdocs/ArubaOS/oxygen/AOS-8%20Command%20Line%20Interface%20Guide/s/show-ap-association.html / https://arubanetworking.hpe.com/techdocs/CLI-Bank/Content/aos8/sh-ap-assoc.htm
- **[O5]** `show ap bss-table`: https://arubanetworking.hpe.com/techdocs/ArubaOS/oxygen/AOS-8%20Command%20Line%20Interface%20Guide/s/show-ap-bss-table.html / https://arubanetworking.hpe.com/techdocs/CLI-Bank/Content/aos8/sh-ap-bss-table.htm
- **[O6]** `show cpuload`: https://arubanetworking.hpe.com/techdocs/CLI-Bank/Content/aos8/sh-cpuload.htm
- **[O7]** `paging`: https://arubanetworking.hpe.com/techdocs/CLI-Bank/Content/aos8/paging.htm
- **[O8]** `show ap active 6GHz details` (관련 필터 명령 구조 근거): https://arubanetworking.hpe.com/techdocs/ArubaOS/oxygen/AOS-8%20Command%20Line%20Interface%20Guide/s/show-ap-active-6ghz.html / https://arubanetworking.hpe.com/techdocs/CLI-Bank/Content/aos8/sh-ap-active-6ghz.htm
- **[O9]** AOS-8 Discovery (`show ap database long` 참고): https://arubanetworking.hpe.com/techdocs/VSG/docs/035-campus-migrate/esp-campus-migrate-072-aos8to10-discovery/
- **[O10]** AOS-8 Migration Cutover (transcript 구분 참고): https://arubanetworking.hpe.com/techdocs/VSG/docs/035-campus-migrate/esp-campus-migrate-076-aos8to10-migration-cutover/

- AP별 단말 표의 열과 단위. [HPE show ap debug client-table](https://arubanetworking.hpe.com/techdocs/CLI-Bank/Content/aos8/sh-ap-dbg-clt-tab.htm)
- 구형·6 GHz ARM 이웃 표와 마지막 업데이트의 의미. [HPE show ap arm neighbors](https://arubanetworking.hpe.com/techdocs/CLI-Bank/Content/aos8/sh-ap-arm-neighb.htm)
- 8.10.0.0에서 도입·변경된 명령 목록. [HPE What's New in AOS 8.10.0.0](https://arubanetworking.hpe.com/techdocs/CLI-Bank/Content/aos8/whats-new/8.10.htm)

## AP 가용성 v2.1

Database long의 status와 db_flags, Active details의 roles와 active_flags를 분리합니다. 가동시간은 출처별 초 단위로 보관하며 미측정은 null입니다. Active 누락은 DOWN을 뜻하지 않습니다. [설정과 현장 인수](AP_AVAILABILITY.md)
