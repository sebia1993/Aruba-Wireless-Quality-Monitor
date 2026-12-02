# 관측 정합성

`python -m unittest discover -s tests -p test_collect_once_integrity.py -v`로 부분 Radio와 독립 단말/BSS, 정상 0건, 누락 및 충돌 peer를 구분한다. 충돌한 AP의 이전 최신값과 이력, 같은 주기의 다른 명령 결과를 각각 확인한다.

SQLite 쓰기 제보라면 일회용 Windows runner에서 같은 SHA로 설치된 앱을 대상으로 `python -m tools.collect_once_validation "$app"`을 실행한다. 합성 라디오 두 행을 저장한 뒤 합계만 틀린 응답을 수집한다. 신규 샘플 0건 및 기존 이력·시각 보존까지 확인해야 이 제보를 판정할 수 있다. 데스크톱 목록의 메모리 관측은 별도의 증거다. [수집·정합성 맵](../../../../../docs/agent-harness/FEATURE_MAP.md#observation-integrity)
