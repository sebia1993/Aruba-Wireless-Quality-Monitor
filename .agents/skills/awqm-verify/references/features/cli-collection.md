# CLI 수집과 표 파싱

② 정규화 텍스트에 이미 마지막 구간이 빠졌으면 `python -m tools.ssh_validation`로 루프백 SSH부터 확인한다. 합성 키 변경 사례의 기대값은 `changed_key_rejected_before_auth=pass`다. [SSH·터미널 맵](../../../../../docs/agent-harness/FEATURE_MAP.md#ssh-terminal)

②의 행이 ③에서 달라지면 `python -m unittest discover -s tests -p test_cli_table_selection.py -v`로 표 선택과 600행 합계를 점검한다. 다음으로 Chromium이 준비된 환경에서 `python -m tools.aos810_replay_validation`을 실행한다. 합성 라디오 2행/장비 합계 2에서는 두 블록과 두 관측이 확인되고, 2행/합계 3에서는 `TABLE_ROW_COUNT_MISMATCH`와 정식 반영 0건이 나와야 한다. 같은 실행의 단계별 값과 같은 명령을 대조한다. [CLI 표 맵](../../../../../docs/agent-harness/FEATURE_MAP.md#cli-tables)
