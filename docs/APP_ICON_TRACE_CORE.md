# AWQM 실행 아이콘 — Trace Core

- A안 Trace Core, 청록 #13E5CF, 상태 배지 없음.
- awqm/assets/app.ico: 16, 20, 24, 32, 48, 64, 128, 256px 독립 32비트 BGRA/DIB 프레임과 AND mask.
- awqm/assets/app.svg: 선택한 벡터 디자인 원본.
- 기존 F안 트레이 아이콘과 상태 전환은 그대로 유지한다.
- onedir 및 onefile PyInstaller 실행 파일, 공개 배포용 C# 실행 파일, Inno Setup 아이콘 모두 동일한 ICO 사용.
- 1.0.21부터 설치 프로그램은 바탕화면 바로가기의 아이콘을 설치 폴더의 `_internal/awqm/assets/app.ico`로 지정한다. 기존 버전에서 업데이트할 때도 같은 이름의 바로가기에 적용한다. 시작 메뉴 바로가기는 대상 AWQM.exe의 아이콘을 사용한다. 네이티브 창은 app.ico로 WM_SETICON을 적용하며 종료 시 핸들을 해제한다.
- 테스트: python -m unittest tests.test_app_icon tests.test_tray_icon -v
- Windows 빌드 및 실사용 검증: 실제 설치/배포 EXE, 바로가기, 작업표시줄 아이콘, 밝은/어두운 테마 및 DPI별 표시, 트레이 상태 변화를 확인할 것. 새 브랜치의 Windows Actions 실행과 실제 PC 검증이 필요하다.
