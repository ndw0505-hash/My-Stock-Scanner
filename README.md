# 동원님 매매 판독기 자동화 체험 키트

동일한 파일 세트로 **① 내 PC 로컬 원클릭 방식**과 **② GitHub 무료 웹 자동화 방식**을 둘 다 체험할 수 있습니다.

## 체험 ①: 내 PC 로컬 원클릭 (세팅 1분)
1. 압축을 풉니다.
2. 먼저 `index.html`을 더블클릭하면 엑셀(2026-10-11) 초기 데이터로 구성된 대시보드를 바로 볼 수 있습니다.
3. 실시간 오늘 시세를 반영하려면:
   - **Windows:** `run_local.bat` 더블클릭
   - **Mac:** `run_local.command` 더블클릭 (또는 터미널에서 `python3 update.py`)
4. 실행이 끝나면 자동으로 `history.json`에 오늘 점수가 누적되고 브라우저에 대시보드가 열립니다.

## 체험 ②: GitHub 무료 웹 자동화 (PC 꺼도 매일 자동 누적 + 폰 조회)
1. [GitHub](https://github.com)에 로그인 후 새 저장소(Repository)를 만듭니다. (예: `my-stock-scanner`, **Public** 선택 시 GitHub Pages 무료)
2. 압축을 푼 폴더 안의 모든 파일(`.github` 폴더 포함)을 저장소에 업로드합니다.
3. 저장소 상단 **Settings → Pages** → Source를 `Deploy from a branch`, Branch를 `main` / `/ (root)`로 저장합니다. (1–2분 후 `https://내아이디.github.io/my-stock-scanner/` 링크 생성)
4. 저장소 상단 **Actions** 탭 → **Daily Stock Scanner Update** → **Run workflow** 버튼을 눌러 첫 자동 수집을 즉시 테스트합니다.
5. 이후 매주 화–토 오전 7시 30분(한국시간)에 자동으로 데이터가 누적되며, 스마트폰 홈 화면에 링크를 추가해 앱처럼 확인할 수 있습니다.

## 분기 1회 / 종목 변경 방법
- 종목 추가·삭제나 Koyfin 5년 P/E 밴드·목표주가 변경은 `config.json` 파일만 수정하면 됩니다.
- 주간 수동 지표(AAII, Put/Call 등)는 대시보드 우측 상단 `⚙️ 수동 지표 보정` 버튼에서 수정 후 `config.json`을 내려받아 덮어쓸 수 있습니다.
