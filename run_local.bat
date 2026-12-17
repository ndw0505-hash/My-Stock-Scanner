@echo off
chcp 65001 > nul
cd /d "%~dp0"
echo ==============================================
echo   동원님 매매 판독기 - 로컬 원클릭 업데이트
echo ==============================================
python --version > nul 2>&1
if errorlevel 1 (
  echo [오류] Python이 설치되어 있지 않습니다. https://www.python.org/downloads/ 에서 설치해 주세요.
  pause
  exit /b 1
)
echo [1/2] 필수 패키지 확인 중...
pip install -q -r requirements.txt
echo [2/2] 최신 시세·지표 수집 및 채점 중...
python update.py
echo 완료! 브라우저에서 대시보드를 엽니다...
start "" "index.html"
pause
