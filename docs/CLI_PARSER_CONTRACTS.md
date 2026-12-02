# AWQM ArubaOS 8 CLI 응답 파서 계약 (AWQM-CLI-PARSE-PLAN-001)

이 문서는 AWQM 기본 수집 6개 명령의 HPE ArubaOS 8 공식 문서 기반 출력 형식 계약, 반복 머리글 허용 조건, 범례·부가 통계 처리 규칙과 합성 시험 자료의 출처 경계를 정의한다.

> **검증 범위 고지:** 이 계약과 `tests/fixtures/aruba_cli/` 아래의 모든 시험 자료는 HPE ArubaOS 8 공식 문서에 근거한 **합성 자료**이다. 현장 WLC 원문이나 사내 식별정보를 포함하지 않으며, 문서 기반 시험 통과가 특정 WLC 모델·패치 버전의 실장비 호환을 보증하지 않는다(`field_validated=false`).

## 1. 적용 대상과 제외 범위

- **제품 계열:** HPE ArubaOS 8 계열 (AOS 10·Instant·CX 자료는 출력 형식 근거로 혼합하지 않음).
- **기본 수집 허용 명령(6개):**
  1. `show cpuload`
  2. `show ap radio-summary`
  3. `show ap active details`
  4. `show ap database long`
  5. `show ap association`
  6. `show ap bss-table`
- **보존 정책:** CLI 허용 목록, 읽기 전용 권한, 수집 주기, CPU 보호(≥70%), 응답 크기 상한(16,000,000바이트), pager 상한(1,000회), 기존 파서 반환 타입(`list`/`float`), `ParseError` import 경로, 기본 `ShellSession.run() -> str` 계약을 유지한다.
- **표현 구분:** 정상 0건, 미측정(`None`), 수집 실패(`parse_error`/`transport_error`), 이전 성공값은 엄격히 구분한다. 수집 실패를 AP Down, 단말 0대, RF 정상으로 변환하지 않는다.

## 2. 명령별 출력 계약 요약

| 명령 | 응답/표 시작 | 주 합계 | 파서 프로파일 | 핵심 규칙 |
|---|---|---|---|---|
| `show cpuload` | `user X%, system Y%, idle Z%` 한 줄 | 없음 | `aos8_cpuload_v1` | 공통 표 파서 미적용. 사용률 = `round(100 - idle, 2)`. 합계 오차 > 1.1% 거절 |
| `show ap radio-summary` | `APs Radios information` | `Total Radios:<N>` | `aos8_radio_summary_v2` | 수신한 라디오 행 수와 비교. `EIRP/MaxEIRP`·`EIRP/Max EIRP` 좁은 별칭. `NF/U/I` 내부 공백 및 `N/A`/`0` 구분 보존. `NF:`·`TD:` 범례 제외 |
| `show ap active details` | `Active AP Table` | `Num APs:<N>` (호환 별칭 `Total APs:<N>`) | `aos8_active_details_v2` | 고정폭 빈 `Radio 0/1/2`·`Cluster Role` 보존. 빈 `Cluster Role`은 소유권 미확인 유지. `Flags:`(연속줄 포함)·`Channel`·`"Spectrum"`·`Channel flags:`·`Cluster Role:` 범례 제외 |
| `show ap database long` | `AP Database` | `Total APs:<N>` | `aos8_database_long_v2` | 필수 신원 열(`Wired MAC Address` 포함) 요구. 선택 추가 열(`Flags`, `Serial #`, `Port`, `FQLN`, `Outer IP`, `User`)은 이름으로 위치 해석. 빈 `Flags`/`Port`/`User`와 Down AP의 `-` IP 보존. `Flags:` 범례 제외 |
| `show ap association` | `Association Table` | `Num Clients:<N>` | `aos8_association_v2` | 표 앞 `The phy column...`·`Flags:`·`PHY Details:` 범례 허용. `Flags` 대소문자(`A`/`W`/`w`) 및 공백 포함 `essid` 보존. `Num Clients` 뒤 대역별 통계(`Total num of ...`)는 부가 통계로 분리 |
| `show ap bss-table` | `Aruba AP BSS Table` | `Num APs:<N>` | `aos8_bss_pre_8_9_v2` / `aos8_bss_8_9_plus_v2` | `Num APs`는 BSS 행 수와 대조(물리 AP 수로 해석 금지). `phy`와 `band/ht-mode/bandwidth` 배타 선택. 표 앞 `fm`/`cluster` 범례, 합계 전후 `Channel`/`"Spectrum"` 범례, 합계 뒤 `Num Associations` 부가 합계 및 `Flags:` 범례 허용 |

### 2.1 명령별 세부 주의사항

- **Radio summary ([O1]):** 공식 웹 페이지의 좌·우 가로 분할 배치는 문서 편집용이며 실제 CLI는 한 개의 긴 표다. 런타임은 가로 분할 텍스트를 임의로 이어 붙이지 않고 필수 열 누락(`TABLE_HEADER_UNRECOGNIZED`)으로 거절한다. 문서 예시 마지막 행의 불완전한 `TM`/`TC`를 임의 값으로 채우지 않는다.
- **Active details ([O2], [O8]):** `[O2]` 공식 예시는 `Num APs:0` 빈 표이며, `[O8]` `show ap active 6GHz details`는 관련 필터 명령의 구조 근거로 단일 긴 머리글과 빈 `Cluster Role`/`Radio 0`/`Radio 1` 배치를 확인하는 데 사용한다.
- **Database long ([O3], [O9]):** `[O9]` VSG 그림의 행 수와 `Total APs` 불일치를 맞추기 위해 행 수 검증을 해제하지 않는다. `Wired MAC Address`가 빠진 기본 `show ap database` 출력은 거절한다.
- **Association ([O4]):** 주 합계 `Num Clients:0`과 정상 머리글이 있는 경우에만 정상 0건이다. 빈 문자열은 `RESPONSE_EMPTY` 실패이다. 주 합계 뒤 대역별 통계는 데이터 행이나 두 번째 주 합계로 세지 않는다.
- **BSS table ([O5]):**
  - 형식 선택은 수신한 머리글과 필수 열 구조(`phy` vs `band/ht-mode/bandwidth`)를 우선한다. 8.9 이전, 8.9/8.10 문서 기반, 8.11/8.12 문서 기반 형식을 구분 관리한다.
  - `Num Associations`는 BSS 행 수가 아니다. 모든 행의 `cur-cl`이 정수이면 합계와 대조해 `secondary_consistency`를 `matched` 또는 `mismatched`로 기록한다. 불일치 시 주 표를 유지하고 `BSS_SECONDARY_TOTAL_MISMATCH` 경고를 남기며 원시 `cur-cl` 값을 수정하지 않는다.
  - `Num Associations`가 없으면 실패시키지 않고 `secondary_totals_present=false`, `secondary_consistency="not_present"`로 기록한다.
  - `Num Associations`가 중복되거나 정수가 아니면 구획 오류(`TABLE_FOOTER_AMBIGUOUS` 또는 `UNEXPECTED_TRAILING_DATA`)로 실패한다.

### 2.2 이번 후보에서 확인한 표 구획

HPE AOS 8 CLI Bank의 다섯 명령을 다시 대조했다. 문서가 기재한 실행 위치는 Mobility Conductor이며 Radio·Database·Association은 Enable 모드, Active details는 Config 또는 Enable 모드, BSS는 Configuration 모드다. 이 위치는 문서 예시의 출처다. 실제 WLC의 모드와 출력은 현장 검증 대상이다.

| 관측 | 기존에 허용하는 구획 | 이번 수정 또는 재검증 | 계속 거절하는 입력 |
|---|---|---|---|
| Radio [O1] | 긴 표 하나, NF·TD/TM/TC 범례, 마지막 구분선 | RC의 합계 뒤 범례 시험에서 원본 3행의 모든 필드가 일치한다. 들여쓴 표에서도 첫 열 앞에 문자가 섞이면 실패한다. | 표를 가로로 나눈 편집 예시, 일부만 수신한 행 |
| 활성 AP [O2] | 빈 Radio·Cluster Role 셀, Flags·Channel·Cluster Role 범례, AP 합계 | Flags의 기호와 설명을 확인한다. 페이지 경계에서 범례와 합계까지 갖춘 빈 표가 다시 시작하면 별도 표로 판정한다. | 범례 뒤 데이터, 잘린 머리글 |
| AP 목록 [O3] | Wired MAC을 포함한 긴 표, 선택 열, Flags 범례 | Flags 기호와 설명을 확인하고 Down AP의 주소 누락과 행 수를 기존 시험으로 검증했다. | Wired MAC 누락, 수신 행 수와 다른 합계 |
| 접속 단말 [O4] | 표 앞 PHY·Flags 설명과 주 합계 뒤 대역 통계 | 콜론 형식 Flags를 확인한다. PHY 안내부터 완성된 표가 반복되면 해당 구획의 시작 줄을 기록한다. | 형식 오류·중복 부가 통계, 미확인 후행 데이터 |
| BSS [O5] | 버전별 머리글, 앞쪽 fm·cluster 설명, 한 행에서 이어지는 fm 열, 별도 단말 합계 | fm·cluster 안내부터 완성된 표가 반복되면 별도 표로 판정한다. 8.9 이전 및 이후의 열과 단말 합계 경고를 재검증했다. | 행 대응을 증명할 수 없는 가로 분할, 잘린 fm 행 |

다섯 명령에서 독립된 보조 표를 합칠 근거는 확인되지 않았다. Live Tracker의 `show switches`는 식별 표와 상태 표 각각에 열과 행 수 계약이 있다. AWQM에서는 열 시작 위치, 빈 셀, 주 합계 검증을 적용하고 기존 명령별 범례와 보조 통계만 해석한다. [Live Tracker의 표 판독 코드](https://github.com/sebia1993/aruba-client-live-tracker-/blob/ddaa1fcca791e74a0676a2ef2e7b7fa61f696068/src/aruba_client_live_tracker/discovery_parsers.py)

## 3. 수신 경계와 반복 머리글 허용 조건

### 3.1 수신 증거 (`awqm/cli_response.py`, `awqm/ssh_shell.py`)

- `ShellSession.run_response(...) -> CliReply`는 본문(`text`)과 해당 명령에 귀속된 불변 `ReceiveEvidence`를 함께 반환한다. 기존 `ShellSession.run(...) -> str`은 같은 내부 경로를 한 번 호출해 `reply.text`만 반환한다.
- `no paging`은 기존 enable 모드(`#`)에서만 전송하며, 결과는 `completed_no_error` / `denied` / `unsupported` / `not_attempted` / `unknown`으로 구분한다. `completed_no_error`는 명령이 오류 없이 끝났음을 뜻하며 장비 설정의 별도 검증을 의미하지 않는다.
- `pager_break_offsets`는 ANSI·에코·프롬프트 제거 및 줄바꿈 정규화가 끝난 최종 `reply.text` 기준의 **문자(character) 위치**로 환산한다. `recv()` 청크 분할 횟수는 페이지 전환 횟수가 아니다.
- 수신기는 독립된 짧은 페이지 표시와 HPE의 전체 메뉴를 인식한다. 페이지마다 Space를 한 번 보내고 늦게 도착한 메뉴 뒷부분과 바로 뒤의 화면 지우기 문자만 제거한다. 다음 줄의 고정폭 들여쓰기를 보존한다. [HPE paging](https://arubanetworking.hpe.com/techdocs/CLI-Bank/Content/aos8/paging.htm) · [HPE 전체 메뉴 예시](https://arubanetworking.hpe.com/techdocs/CLI-Bank/Content/aos8/sh-ap-arm-status.htm) · [Live Tracker 수신 구현](https://github.com/sebia1993/aruba-client-live-tracker-/blob/ddaa1fcca791e74a0676a2ef2e7b7fa61f696068/src/aruba_client_live_tracker/ssh.py)
- 명령 전송 전 예상치 못한 잔여 바이트가 확인되면(실제 SSH 채널 또는 활성 검증 채널) 명령을 보내기 전에 `CLI_BOUNDARY_UNCONFIRMED`로 종료한다.
- 응답 중간에 독립된 줄로 다른 허용 명령 에코나 장비 프롬프트가 나타나면 `CLI_RESPONSE_MIXED`로 종료한다. 데이터 셀 내부의 SSID/AP명에 같은 문자열이 포함된 경우는 혼입으로 오판하지 않는다.

### 3.2 연속 페이지 반복 머리글 허용 조건 (`awqm/cli_tables.py`)

다음 7개 조건을 **모두** 만족할 때만 연속 페이지의 반복 제목·머리글·구분선(또는 제목 없는 반복 머리글·구분선)을 건너뛰고 직전 단계를 이어 읽는다.

1. 대상 명령 정책의 `allow_paged_headers=True`.
2. 수신 계층이 기록한 미소비 `pager_break_offsets` 직후이며, 경계와 머리글 사이에 공백·빈 줄 외 다른 문자가 없음.
3. 반복 머리글의 정규화 열 이름, 순서, 구분선 열 시작 위치(`spans`)가 첫 머리글과 완전히 일치(첫 머리글 자체의 정상 폭 차이는 수용하되 같은 응답 안 반복 머리글의 폭/순서 변경은 `TABLE_HEADER_MISMATCH`로 거절).
4. 데이터 구간에서만 새 데이터 행을 받는다. 범례를 읽던 중이면 범례·합계만 이어 읽는다. 주 합계를 이미 읽었으면 행 수가 그 값과 일치하고, 반복 머리글 뒤에 명령별로 확인 가능한 후행 범례나 부가 합계가 이어져야 한다.
5. 다른 명령 에코·프롬프트·다른 표 제목이 끼어들지 않음.
6. 최종 주 합계가 정확히 1회 나타나고 데이터 행 수와 일치하며 명령별 필드 검증을 통과함.
7. `source == "ssh"`인 경우 `prompt_status == "matched"`.

- **증거 없는 제목 반복:** 데이터 구간에서는 `TABLE_TITLE_AMBIGUOUS`로 거절한다. 범례나 합계 뒤에서 다시 표 구획이 감지되면 `MULTIPLE_TABLE_BLOCKS`로 거절한다. 오프라인 파일에는 SSH 수신기가 확인한 페이지 경계가 없다.
- **완성된 표 뒤 별도 표:** `MULTIPLE_TABLE_BLOCKS`로 거절한다. 첫 표만 선택하거나 행을 중복 제거하지 않는다.
- **범례 뒤 데이터 재등장:** `TABLE_ROW_LAYOUT`으로 거절한다.
- **미지원 범례 / 주 합계 뒤 미확인 데이터:** `TABLE_LEGEND_UNSUPPORTED` / `UNEXPECTED_TRAILING_DATA`로 거절한다.

### 3.3 합계 뒤 범례와 BSS 줄바꿈

- 명령별로 인식하는 범례는 주 합계 앞뒤에 올 수 있다. 마지막 범례나 부가 합계 뒤에는 장식용 대시선 한 줄을 허용한다. 별도 표의 머리글과 구분선이 이어지거나 미확인 데이터가 남으면 해당 응답을 거부한다.
- BSS 표에서는 검증한 첫 머리글 바로 아래의 추가 구분선 한 줄을 허용한다. `Channel`과 `Spectrum` 범례가 여러 줄로 나뉘면 단어를 이어 공식 설명 문장과 일치하는지 확인한다.
- BSS 데이터 행은 BSSID와 필수 항목이 이미 있고 바로 다음 줄의 전달 모드(`fm`) 값이 정확히 해당 열에서 시작할 때만 이어 읽는다. 페이지 경계, 열 겹침 또는 불명확한 들여쓰기가 있으면 복원하지 않는다. 복원한 행에도 같은 필드 및 합계 검증을 적용한다.

## 4. 허용 사유·경고 코드와 구조 진단 계약

진단 직렬화(`ParseDiagnostics.to_dict()`)는 허용한 28개 키만 16KiB 이내로 출력한다. 제목 위치는 앞 20개로 제한한다. `failure_line`은 정규화된 응답의 첫 줄을 1로 센 실패 위치이고, `failure_stage`와 `failure_shape`는 처리 단계와 줄 유형이다. 위치를 특정할 수 없는 경우도 있다. 원문·예외 메시지·IP·AP명·SSID·MAC·계정·인증 자료·동적 열 이름은 출력하지 않는다. `field_validated`는 항상 `false`이다.

`table_block_evidence`는 `MULTIPLE_TABLE_BLOCKS`를 판정한 구획에 대한 관측이다. `before_target`은 주 표 제목 앞이라는 뜻이다. 그 뒤에는 후보 머리글과 첫 머리글의 정규화된 열 이름·순서·열 시작 위치가 일치하는지(`same_header` / `different_header`), 해당 구획 시작에 수신기가 확인한 페이지 경계가 있는지(`at_page` / `without_page`)를 표시한다. 예를 들어 `same_header_without_page`는 같은 머리글이 있으나 그 위치에 확인된 경계가 없다는 뜻이다. 다른 실패, 성공, 이전 버전 진단에서는 이 항목이 비어 있을 수 있다.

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
| `BSS_SECONDARY_TOTAL_MISMATCH` | 경고 | 부가 단말 합계 불일치 |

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
