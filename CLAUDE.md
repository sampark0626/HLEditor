# CLAUDE.md — HLEditor 작업 규칙

축구 하이라이트 자동 추출 도구. 설계와 주의사항의 원본은 `PROJECT.md`다. 여기에는 매번 지킬 것만 둔다.

## 건드리기 전에 알아둘 것
- **`main`에 push하면 바로 운영에 반영된다.** Kaggle 커널이 매 실행마다 `main`을 clone한다. `main` push는 사용자가 그 작업에 대해 명시했을 때만 한다.
- **Apps Script는 push로 반영되지 않는다.** `kaggle_runner/apps_script/`의 `Code.gs`·`Review.html`을 고쳤으면 사용자가 편집기에 직접 붙여 넣어야 한다. 완료 보고에 반드시 적는다.
- `kernel_bootstrap.py`와 `Code.gs`의 `BOOTSTRAP_FALLBACK`은 같은 내용이다. 하나를 바꾸면 둘 다 바꾼다.
- YouTube 업로드, BAND 게시, 한울타리 사이트 전송, Gemini 호출은 실제 게시나 비용이다. 시험은 `tests/`의 가짜 객체로 한다.
- 비밀값(`.env`, `hl_secrets.json`, 토큰 파일)은 출력하거나 커밋하지 않는다. 이 저장소는 공개다.
- 날짜는 KST로 계산한다. Kaggle 시계는 UTC라 러너에서 `date.today()`를 쓰지 않는다.

## 고치기 전에 읽을 곳 (`PROJECT.md`의 절)
- `kaggle_runner/` → 「아이폰 원스톱 자동화」
- `static/js/pipeline.js`, 업로드·게시 API → 「원스톱 파이프라인 계약」
- `jobs.py`, 후보 선택 → 「코드 구조 메모」
- `dotplay/` → 「Dot Play」

## 일하는 방식
- 시킨 것만 고친다. 바뀐 줄은 모두 요청으로 설명돼야 한다. 다른 문제를 발견하면 고치지 말고 알린다.
- 가장 단순한 방법을 쓴다. 요청하지 않은 옵션·추상화를 넣지 않는다.
- 해석이 갈리면 조용히 고르지 말고 `ask-first` 스킬로 묻는다. 코드나 문서에서 확인할 수 있는 사실은 묻지 않고 찾는다.
- 버그는 원인을 확인한 뒤 고치고, 재현하는 테스트를 남긴다.
- 끝났다고 말하기 전에 `finish-check` 스킬을 쓴다.
- 화면 문구, 알림, 커밋 메시지, 답변은 한국어로 쓴다.

## 검사
```bash
pytest
ruff check .
node kaggle_runner/apps_script/code_test.js   # Apps Script를 고쳤을 때
```
torch 없이도 `tests/`는 돈다. 가벼운 환경에서는 `requirements.txt`의 앞쪽 묶음(numpy~pillow)과 `opencv-python-headless`, `requirements-dev.txt`의 pytest·ruff만 설치한다. 한글 글꼴이 없으면 `tests/test_monthly.py` 4건이 실패하므로 `HL_TITLE_FONT`에 있는 글꼴 파일 경로를 넣는다.
