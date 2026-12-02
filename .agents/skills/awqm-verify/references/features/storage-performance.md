# 저장·보존·성능

복원 시 데이터가 사라진다는 제보는 `python -m unittest discover -s tests -p test_data_rollback.py -v`에서 시작한다. 수명주기까지 영향을 받으면 `python -m tools.scale_validation lifecycle --output "$evidence/lifecycle"`로 임시 데이터의 유지·복구를 검사한다.

장기 보존 데이터 조회 지연은 `python -m tools.scale_validation retained --output "$evidence/retained"`로 확인한다. 일반 retained의 32 Radio 규모, 실행 시간, 측정 대상 쿼리를 결과와 함께 기록한다. 4,000 Radio retained-full과 72시간 운영 인수는 환경·기간이 다르다. [저장·성능 맵](../../../../../docs/agent-harness/FEATURE_MAP.md#storage-performance)
