# 로컬 진단과 체크표

`python -m unittest discover -s tests -p test_local_capture.py -v`로 캡처 권한과 세션 폐기를 확인한다. 이어서 `python -m tools.browser_device_validation --output "$evidence/device.json"`으로 합성 장비에서 정밀 진단을 켜고 같은 실행의 원문 창을 여는 브라우저 경로를 재생한다. 원문 열람으로 SSH 조회가 추가되지 않는지, 계정·장비 전환 뒤 이전 캡처를 읽을 수 없는지, 체크표에 셀 값이나 식별자가 없는지 확인한다.

현장에서는 비식별 체크표의 버전·명령·파싱 코드·표별 행 유무를 사용한다. 원문과 실제 운영 수치는 현장 PC 안에 둔다. [로컬 진단 맵](../../../../../docs/agent-harness/FEATURE_MAP.md#local-diagnostics)
