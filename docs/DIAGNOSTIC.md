# Local read-only diagnostic trial (v0.4.0-dev)

## 저장한 ArubaOS 8 출력 확인

설치 폴더에서 다음 명령을 실행하면 SSH 연결 없이 저장한 UTF-8 텍스트를 검사합니다.

```powershell
.\AWQM.exe --validate-cli radio .\radio.txt --structure-only
```

`radio`, `inventory`, `active`, `bss`, `association`, `client`, `neighbors`는 표를 검사하고 `cpu`는 CPU 응답을 검사합니다. 기본 출력과 `--structure-only`에는 표의 열 이름, 시작 위치, 전처리 전후의 줄 수와 최대 길이, 페이지 표시와 ANSI 제어문자 수가 나옵니다. 첫 행은 셀의 길이와 유형으로 표시합니다. 미등록 열 이름은 `UNKNOWN`으로 표시합니다. 운영 대시보드에서는 **명령 결과 확인 → 진단 상세 → 진단 정보 복사**로 같은 정보를 가져올 수 있습니다.

| 구조 진단 코드 | 현장에서 확인할 항목 |
| --- | --- |
| `NO_DASH_LINE_FOUND` | 머리글 바로 밑의 대시 구분선이 캡처에 포함됐는지 확인합니다. |
| `HEADER_MISMATCH` | 표시된 열 이름과 순서를 해당 명령의 헤더와 대조합니다. |
| `LINE_WRAP_SUSPECTED` | 터미널 폭과 중간에서 끊긴 행을 확인합니다. |
| `ZERO_DATA_ROWS` | 양수 합계를 보고한 표에서 데이터 행이 빠졌는지 확인합니다. 정상적인 합계 0은 파싱 성공입니다. |
| `PROMPT_TRUNCATION_SUSPECTED` | 예상 합계 전에 프롬프트가 돌아왔거나 수신 도중 연결이 끝났습니다. 같은 명령의 수동 캡처와 수신 바이트 수를 비교합니다. |
| `SCHEMA_VALIDATION_FAILED` | 표 분리 후 모든 행이 필드 검증에서 탈락했습니다. 2단계의 탈락 사유와 건수를 확인합니다. |

**1단계 표 분리**의 `dash_block_count`는 발견한 열 구분선 수, `raw_row_count`는 변환 전 추출 행 수입니다. 필수 열이 빠지면 `missing_columns`를 확인합니다. 한글이나 탭이 포함된 행의 열 위치가 의심되면 `boundary_collision_count`, `non_ascii_line_count`, `tab_line_count`, `cursor_ansi_count`를 함께 봅니다.

**2단계 필드 변환**의 `parsed_record_count`는 유효한 레코드 수, `dropped_row_count`는 제외한 행 수입니다. 예를 들어 10행을 추출하고 숫자 변환에 실패한 행이 2개라면 유효 8건과 `INVALID_NUMERIC_CAST` 2행으로 표시합니다. 필수 값이 비어 있으면 `REQUIRED_FIELD_EMPTY`로 집계합니다. 측정값을 보고하지 않은 선택 필드는 미측정으로 남습니다.

헤더를 찾지 못한 경우에는 장비에서 같은 계정과 MM·MD 경로를 사용했는지 확인합니다. 업데이트 뒤에도 예전 화면이 보이면 실행 중인 프로그램과 Windows 서비스의 설치 경로 및 버전을 대조합니다. 현장 외부에 전달할 때는 **진단 정보 복사** 결과를 사용합니다.

This is an explicitly enabled, one-shot field-validation aid, not the production web dashboard or service. Do not execute it on any controller without local authorization and an approved read-only account. AWQM's developers have not connected to actual enterprise equipment.

Use a local protected directory (not a share or cloud-synced folder) and a trusted OpenSSH known_hosts file obtained and verified under the organization's procedure. Unknown/changed keys fail closed. No automatic key enrollment.

Example with documentation-only TEST-NET addresses:
```powershell
.\AWQM.exe --collect-once --authorized --host 192.0.2.1 --host 192.0.2.2 --known-hosts C:\Approved\known_hosts --data-dir C:\Approved\AWQM-trial
```

The username and password are prompted in the local console and the password is not persisted. Do not supply secrets via command line arguments or redirect the input. One initial connection per controller, sequential login; shared credential rejection stops further attempts. On a new privileged SSH shell AWQM sends the session-only `no paging` command before collecting. For a user-mode shell or a device that still pages, AWQM advances the Aruba pager with a space. One bounded read-only round, one command per controller at a time. CPU unknown, denied or >=70% prevents further heavy queries. No debug, configuration change, device reboot, reconnect loop or continuous polling. A command budget of 30 seconds per controller may defer commands. A parse success does not establish actual device compatibility.

Report shows command/parse outcomes, coherent controller coverage, mapped radios and client counts. Real observation records (not raw CLI) may be written only to the selected diagnostic DB; they remain unvalidated. No web listener is launched. Demo data is isolated in a separate database mode. Do not upload the DB or any real output to public GitHub.

The production system (HTTPS, existing Aruba personal account authorization, DPAPI, continuous service, full adaptive diagnostics) is not complete.
