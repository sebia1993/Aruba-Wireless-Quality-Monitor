# Windows 설치·서비스와 빌드 증거

설치 변수와 런타임 수정은 `python -m unittest discover -s tests -p test_windows_runtime.py -v`에서 시작한다. 실행 파일 내용 검증에는 동일 CI 실행의 `candidate.json`, 설치물 해시, 네이티브 런타임 보고서를 사용한다. 개발용 디렉터리와 증거가 패키지에 들어갔는지 실제 파일 목록도 검사한다. [빌드 증거 맵](../../../../../docs/agent-harness/FEATURE_MAP.md#dependency-audit)

기본 설치·업데이트와 SCM·롤백은 해당 후보의 일회용 Windows job에서 수행한다. 설치 이후의 앱 시작은 CI가 제공하는 시작 메뉴 바로가기와 내부 EXE를 사용하며, 기존 사용자가 내려받은 설치 파일 재실행은 별도 시험이다. 이전 버전에서 설정·SSH 신뢰 정보가 보존되는지 확인한다. 실사용 PC의 설치나 서비스를 시험 입력으로 선택하지 않는다. [Windows 검증 맵](../../../../../docs/agent-harness/FEATURE_MAP.md#windows-install-service)
