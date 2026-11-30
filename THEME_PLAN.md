# AI 테마 장면 계획 — 데시벨 장면 + AI가 찾은 빌드업·패스 조합·호수비, 주간 최대 7분 (2026-11-30, Opus 5.5 설계)

경기 하이라이트에 지금의 **데시벨 장면(골·슈팅, 빠짐 방지)** 은 모두 넣고, 남은 시간을 **AI가 경기 전체를 보고 찾은 테마 장면**
(빌드업, 삼각·2:1 패스, 호수비, 세이브)으로 채운다. 주간 하이라이트는 **최대 7분**, 월간은 **데시벨 장면만**으로 만든다.
**단계 A(러너)는 구현·E2E까지 마쳤다(실행 로그). 다음은 단계 B(사용자: Apps Script 다시 붙여넣기, `HL_THEME=1`).**
**단계 B 시점(2026-11-30 사용자 결정): 골대 쪽 판별(field_end) 작업이 커밋·푸시된 뒤 한 번에 한다** — 그 작업도 `Review.html`·`inbox_runner.py`를 고쳐 붙여넣기를 두 번 하지 않으려고.
**[사용자]** 표시는 사용자 계정·Apps Script·결정이 필요한 단계다. 열린 질문은 7장.

> 관련 문서: [MONTHLY_PLAN.md](MONTHLY_PLAN.md)(주간 검토·월간 자동 — 이 계획은 그 위에 얹는다), [MOBILE_PLAN.md](MOBILE_PLAN.md)(러너 전체 흐름).
> 시험에 쓴 스크립트와 결과: `output/ai_review_0906/`(git 제외, 이 PC에만 있음) — `scripts/scan_theme.py`·`scripts/cap7.py`가 이 계획의 원형이다.

## 실행 로그

- **2026-11-30 단계 A-1~A-6 구현(Opus 5.5, 미커밋·미푸시)** — `theme_scan.py`(새), `soccer_highlights.build_output(windows=)`, `youtube_uploader.publish_highlight(description=)`, `inbox_runner`(설정 4개 + `--theme` 시험 스위치, 3-4의 1~7, 3-5 기록), `tags.monthly_eligible`·`Code.gs`(`isAiOnly_`, `viewClip_.source`)·`Review.html`(AI/AI+ 배지), 테스트 `tests/test_theme_scan.py`·`tests/data/theme_0906.json` 외. pytest 380→446, Node 113→117 모두 통과, `HL_THEME` 끔이면 `build_output`·`publish_highlight` 호출과 clips/results JSON이 예전 그대로(테스트로 고정). 9/6 고정 자료: 러너 설정(앞 8·뒤 5초)이면 **클립 29개 6:59(데시벨 7 · 데시벨+AI 13 · AI 9)**, 시제품 설정(앞뒤 8초)이면 T7과 똑같이 25개 6:58(6·14·5). A-7(실제 Gemini 약 230원)은 사용자 확인 전이라 안 돌렸다.
  구현하며 정한 것: ① AI 창이 데시벨 구간 둘에 걸치면 둘 다 앞당긴다(cap7은 첫 구간만) ② 데시벨이 한도를 넘어도 가장 센 구간 하나는 남긴다 ③ 데시벨 구간 끝은 경기 길이에서 자른다 ④ 구간당 15개 상한은 범위 밖을 버린 뒤 시각순 앞 15개 ⑤ `HL_THEME`인데 테마가 실패·건너뜀이면 장면 없이 7분 규칙(데시벨만, 한도 적용, `source="db"`) ⑥ 클립 `source`·`themes`는 `HL_THEME`일 때만 기록 ⑦ 업로드·판별의 일시적 오류(503·429)는 기존 판별과 같은 백오프로 재시도, 결제 오류는 바로 실패 ⑧ `SCHEMA`는 dict로 두고 호출 때 `types.Schema`로(러너가 패키지를 import 뒤에 설치하므로).
- **2026-11-30 `/code-review`(xhigh) 10건 중 8건 고침(미커밋)** — ★ AI 전개로 앞당긴 합이 한도를 넘으면 데시벨 장면을 빼지 않고 앞당기기를 되돌린다(3-3의 4를 보강: 데시벨 장면은 AI 때문에 빠지지 않는다) · 바로 게시 설명을 못 만들면 후보 기준 설명으로 그대로 올린다 · 구간 일부만 실패하면 나머지 구간 장면을 쓰고 경고(절반 이상 실패나 결제 오류면 전체 실패) · 오디오 후보가 없으면 테마 판별을 건너뛴다(비용 0) · AI+ 배지 설명 문구 · 길이 0일 때 AI 장면 유지 · 정렬 키 · 동시 실행 시험. 안 고친 것: 구간이 10초 겹치는 곳의 장면이 두 번 세어져 `n` 순위가 올라가는 점(시제품과 같은 동작이라 사용자 확정 결과를 바꾸지 않으려고 남김 — 단계 C에서 판단), PC 앱 `jobs.py:501`의 정의 안 된 `cost`(범위 밖). pytest 487(다른 세션의 골대 쪽 판별 시험 포함)·Node 117 통과, 9/6 고정 자료 결과는 그대로.
  **A-7은 못 돌렸다** — 사용자 승인이 부모 세션을 거쳐 전달됐지만, 이 세션의 자동 권한 검사가 실제 Gemini 호출(사내 SSL 우회 래퍼 포함) 명령을 막았다. 사용자가 직접 돌리거나 이 세션에서 직접 허락하면 된다(방법: 공유 노트 `theme-stage-a-handover.md`, 예상 약 280원 = 테마 약 230원 + 기존 클립 판별 약 50원).

- **2026-11-30 A-7 로컬 E2E(부모 세션, 실제 Gemini) + 데시벨 클립 10초(사용자 결정)** — 9/6 원본, `--dry-run --theme --clips`, 테마만 담은 스냅샷(골대 쪽 판별 작업 제외)으로 실행.
  결과: 후보 60개 → **채택 34개**(운영 판별 모델 Lite, 클립 판별 $0.038) + AI 테마 51개(빌드업 27·패스 조합 16·호수비 8, 7구간, **$0.144**), 분석 약 5분.
  그런데 데시벨 13초 구간만으로 32개 6:53이 차서 **AI 장면 0개**였다(시제품은 예전 2.5 Flash 채택 20개 기준이었다).
  편집 단계에서 프로세스가 오류 없이 끊겨(사용량 한도로 세션이 멈춘 시각과 같음) 저장된 판별 결과로 편집·설명 단계만 실제 ffmpeg로 다시 확인했다(정상).
  비교(같은 판별 결과, 골은 예전 판정 12개 기준): 함성 기준을 상위 23개로 올리면 AI 5개지만 **골 3개가 빠짐**, 데시벨 구간을 **10초(앞 6 + 뒤 4)** 로 줄이면 **데시벨 34개 전부 + AI만 7개, 골 11개(나머지 1개는 판별에서 이미 빠짐)** → 사용자가 **"클립 10초로"** 선택.
  구현: `theme_scan.DB_PRE_SEC=6`·`DB_POST_SEC=4`를 `HL_THEME`일 때만 `plan_windows`에 넘긴다(판별용 13초 클립과 `HL_THEME` 끈 경기는 그대로), `results`의 `theme.db_clip_sec` 기록. 설명 시각은 `sh.PRE_SEC` 그대로(검토 게시 경로와 같은 계산, 클립 시작으로 맞춰짐). 실제 ffmpeg 빌드(41개 클립)는 원본 기준 419.7초가 인코딩 뒤 **420.7초**로 7분을 넘어서, 러너가 한도에서 `theme_scan.ENCODE_MARGIN_SEC=2`초를 빼도록 했다 → 같은 경기 최종 **데시벨 34 · AI 6, 6:50**. pytest 454·Node 117 통과(테마만 담은 스냅샷). 확인용 영상: `output/ai_review_0906/E2E_7분_10초클립.mp4`(여유 반영 전 41개 버전).

## 0. 한 줄 요약

러너가 경기 영상을 **5분 구간 7개**로 줄인 사본(720p·10fps)을 만들어 **`gemini-3.1-flash-lite`에 초당 4장**으로 보여 주고 테마 장면 시각을 받는다.
데시벨로 고른 구간과 합칠 때 **데시벨 구간은 모두 넣고**(겹치는 AI 전개가 있으면 시작을 앞당겨 최대 20초),
**남은 시간을 AI만 잡은 장면으로 7분까지** 채운다. 클립 기록에 출처(`source`)를 남겨 **월간은 AI만 잡은 클립을 뺀다**.
비밀값 `HL_THEME`(기본 꺼짐)으로 켠다. 경기당 AI 비용 약 $0.16(약 230원)이 늘어난다.

## 1. 목표와 범위

### 1-1. 사용자가 정한 것 (2026-11-29~30)

- 하이라이트는 골만이 아니라 **빌드업, 삼각 패스, 2:1 패스, 호수비, 세이브**도 담고 싶다. AI가 "상황 묘사"를 바탕으로 화면에서 찾는다.
- **데시벨 방식도 같이 쓴다** — 빠지는 장면이 없게. 두 결과를 합친다.
- 영상 화면에 **설명 글자는 넣지 않는다**(시험 때 넣은 라벨·AI 표시는 확인용이었다).
- 테마 판별 모델은 **3.8 Flash가 아니라 Lite**(`gemini-3.1-flash-lite`, 지금 운영 모델)로.
- AI만 고른 장면은 "**대체로 쓸 만하다**"(9/6 경기 합본을 보고).
- 주간 하이라이트는 **최대 7분**. 9/6 시제품의 비율(데시벨 클립 전부 + 겹치는 전개 앞당김 + 남은 시간에 AI 장면)을 **그대로 확정**.
- **월간은 데시벨 중심.**
- (E2E 뒤) 운영 판별이 함성 장면을 많이 채택해 AI 자리가 없으면 → 함성 기준을 올리지 말고 **`HL_THEME`일 때 데시벨 클립을 10초(앞 6 + 뒤 4)로**(골을 지키기 위해).

### 1-2. 완성 후 흐름 (HL_THEME 켬)

```
인박스 영상 → [기존] 오디오 급증 후보 → 팬 궤적 → Gemini 13초 클립 판별 → 데시벨 채택 구간
          └→ [새로] 5분 구간 사본 7개 → Lite 테마 판별(초당 4장) → 테마 장면 목록
                                     ↓
              7분 규칙으로 합치기(3-3) → 클립 잘라 이어 붙이기(설명 글자 없음)
                                     ↓
              [HL_REVIEW 켬] 06_clips 보관 + 검토 페이지(AI 표시는 페이지에만) → 게시
              [HL_REVIEW 끔] 바로 YouTube
              월간: AI만 잡은 클립은 후보에서 제외
```

### 1-3. 비목표

- PC 웹 앱(`app.py`·`jobs.py`) 반영 — 러너(Kaggle)만 바꾼다.
- 골/빗나감 구분, 선수 식별 — 지금 모델로 안 된다(2장).
- 검토에서 클립을 빼서 남은 시간을 뺐던 AI 장면으로 다시 채우기 — v2(7장 Q2).
- AI 장면을 YouTube 설명(챕터)에 적기 — 사용자가 설명을 원하지 않았다(7장 Q3).

## 2. 설계 근거 (확인된 사실)

모두 9/6 경기(`output/_merged/3cf8b9a3.mp4`, 33분 23초, 1080p30 8.0Mbps)로 2026-11-29~30에 잰 값이다.

| # | 사실 | 근거 |
|---|---|---|
| T1 | 데시벨(함성)은 **골과 다른 장면을 가르지 못한다**: 후보 54개에서 골 대 다른 채택 장면 AUC 0.46~0.47, 채택 대 제외 0.61~0.62 | `results/state_3cf8b9a3.json`의 `audio_signal`·`delta_db` |
| T2 | 빌드업·패스 장면은 조용해서 **데시벨 후보에 아예 안 잡힌다** → 전체 시청이 필요 | 위 + 사용자 확인 |
| T3 | 33분을 **한 번에** Lite에 주면 19:54 이후 **매 60초(xx:34)마다** 슈팅/수비를 번갈아 지어냈다(채택 20개 중 4개만 겹침) | `scans/scan_gemini-3.1-flash-lite.json` |
| T4 | **5분 구간으로 나눠 주면 그 패턴이 사라졌다.** 테마 57개(대부분 빌드업, 패스 조합 14, 호수비 8, 세이브 0), $0.157, 2분 40초 | `scans/theme_lite.json` |
| T5 | Lite가 준 구간은 거의 다 **4~5초**(빌드업치곤 짧다), 같은 순간 양 팀 빌드업을 동시에 적는 모순이 있다(9:40·14:35 부근) → 시각은 "그 근처에 뭔가 있다" 정도로만 믿는다 | 위 |
| T6 | 프레임 확인: 9:36~10:00은 실제 끝에서 끝까지 공격 전개(10:04 득점), 24:10~24:31(AI만)은 평범한 중원 플레이 | 프레임 격자 |
| T7 | 7분 규칙 시제품: **클립 25개 6분 58초**(데시벨만 6 · 데시벨+AI 전개 14 · AI만 5, AI만 후보 33개 중 5개) — 사용자가 이대로 확정 | `합본_7분_AI표시_장면표.txt` |
| T8 | 확신도(confidence)는 Lite가 거의 모두 0.8~0.95로 줘서 **순위에 쓸 수 없다** | 위 JSON들 |
| T9 | 3.x 모델은 영상 속 **소리 토큰이 0**으로 잡힌다(소리를 안 쓰는 듯) → 소리는 사본에서 빼도 된다 | 모든 시험의 `usage` |
| T10 | Gemini 3 영상 토큰: 기본 프레임당 70, 초당 오디오 25. File API 파일당 2GB·48시간 보관. Lite 단가 입력 $0.25/1M. **3.1 Flash-Lite는 2027-05-07 종료 예정** | Gemini 문서, 메모 |

## 3. 설계

### 3-1. 새 모듈 `theme_scan.py` (저장소 루트, `pan_signal.py`와 같은 자리)

순수 함수 위주로 두어 테스트하기 쉽게 한다. 러너 밖(PC 앱)에서도 나중에 쓸 수 있다.

- `make_segments(video, workdir, *, seg_sec=300, step_sec=290, height=720, fps=10) -> list[tuple[float, Path]]`
  - `ffmpeg -ss {off} -i video -t 300 -vf scale=-2:720,fps=10 -c:v libx264 -preset veryfast -crf 28 -an seg_{off}.mp4`
    (`-ss`를 `-i` 앞에 두고 재인코딩하므로 시작 시각이 정확하다. 소리는 T9 때문에 뺀다 — 시험은 소리를 넣고 했지만 토큰 0이라 결과에 영향 없음.)
  - 구간: `off = 0, 290, 580, …` (10초 겹침). 남은 길이가 20초 미만인 마지막 구간은 만들지 않는다.
  - ffmpeg는 **동시에 2개까지**(Kaggle 4코어, 이 PC는 병렬 ffmpeg에서 WinError 5가 난 적 있음).
- `scan_segments(client, segments, *, model, fps=4, log=print) -> (scenes, usage)`
  - 구간마다: `client.files.upload` → ACTIVE 대기 → `generate_content(model, [Part(file_data, video_metadata=VideoMetadata(fps=fps)), 프롬프트], temperature=0.2, response_mime_type="application/json", response_schema=SCHEMA)` → **파일 삭제**(finally).
  - 구간은 스레드 풀로 동시에(최대 7) — 시험과 같다.
  - 시각 `"MM:SS"`·`"MM:SS.sss"`·`"H:MM:SS"`를 초로 바꾸고 `abs = off + rel`. **`rel`이 [0, 300) 밖이면 버린다**, `end`는 `max(end, start+4)`·`min(end, 300)`로 자른다.
  - 구간 하나에서 **15개를 넘으면 앞 15개만** 쓰고 로그를 남긴다(지어내기 방어).
  - `usage`: 입력·오디오·출력·생각 토큰 합계. 비용은 `soccer_highlights.estimate_cost_usd(usage, model)`로(단가표 `GEMINI_PRICES`에 이미 3.1 Flash-Lite가 있다).
  - 장면 dict: `{"start": abs초, "end": abs초, "type", "team", "note"}` (`confidence`는 받되 쓰지 않는다 — T8).
- 프롬프트·스키마: **시험 그대로**(아래). `PROMPT`·`SCHEMA` 상수로 둔다.

```text
당신은 아마추어(동호회) 축구 경기 하이라이트 영상의 편집자입니다.
이 영상은 경기 중 약 5분 구간입니다.

[촬영 조건]
- AI 추적 카메라 한 대가 경기장 옆에서 공을 따라 좌우로 패닝합니다. 광각이라 선수와 공이 작습니다.
- 클럽 자체 청백전입니다. 한 팀은 클럽 유니폼(흰 바탕 무늬), 다른 팀은 그 위에 형광 조끼를 입었습니다.
- 경기 전, 휴식, 경기 후 장면은 제외하세요.

[찾을 장면] 골과 슈팅은 다른 방법으로 이미 찾았으니 찾지 마세요. 아래 네 가지만 찾으세요.
- buildup(빌드업): 같은 색 옷을 입은 선수들 사이로 짧은 패스가 3번 이상 이어지며, 공이 자기 진영에서 상대 진영으로 전진하는 장면. 화면에서는 같은 팀 선수들이 넓게 벌려 서서 공을 주고받고, 카메라가 한쪽 골대 쪽에서 반대쪽으로 천천히 따라갑니다.
- combination(패스 조합): 2~3명이 1~2초 간격으로 빠르게 주고받아 수비수를 지나치는 장면. 2:1(원투) 패스는 A가 B에게 주고 앞으로 뛰어 들어가 B에게서 다시 받는 것, 삼각 패스는 세 명이 삼각형 모양으로 연달아 잇는 것입니다.
- defense(호수비): 상대가 공을 몰고 골문 쪽으로 가는데 수비수가 태클, 가로채기, 몸으로 막기로 공을 빼앗거나 걷어내는 장면.
- save(세이브): 골키퍼가 슈팅을 손이나 몸으로 막아 내는 장면.

[규칙]
- 화면에서 실제로 본 장면만 적으세요. 해당하는 장면이 없으면 빈 배열 []을 내세요. 일정한 간격으로 채워 넣지 마세요.
- start/end는 이 영상(5분 구간) 시작부터의 시각(MM:SS)입니다. 장면이 시작되는 순간부터 끝나는 순간까지 잡으세요(보통 6~25초).
- team: 그 장면을 주도한 팀 — "유니폼", "조끼", "불명" 중 하나.
- note: 무엇을 봤는지 15자 안팎의 한국어.
- 시간순으로 정렬하세요.
```

스키마: 배열 / 항목 `start`·`end`(string), `type`(enum buildup·combination·defense·save), `team`(enum 유니폼·조끼·불명), `note`(string), `confidence`(number) — 모두 required.

> 프롬프트의 "청백전·유니폼/조끼"는 다른 팀 경기에서 틀린 설명이 된다. v1은 그대로 두고(시험 조건과 같게), 다른 팀 경기 결과는 3단계 측정에서 따로 본다(7장 Q6).

### 3-2. `soccer_highlights.build_output`에 `windows` 인자

- `build_output(..., windows=None)`: `windows`(시작순 `[{"start","end","cands":[...], "source", "themes"}]`)를 주면
  `get_merged_timeline` 대신 그 구간을 그대로 자른다. `BuildResult.merged`는 `windows`를 돌려준다. 안 주면 지금과 똑같다(PC 앱·CLI 영향 없음).
- 워터마크(`title`)·화질 설정은 그대로. 설명 글자는 넣지 않는다.

### 3-3. 7분 규칙 `plan_windows(selected, scenes, duration, *, pre_sec, post_sec, limit_sec=420) -> list[dict]` (`theme_scan.py`)

9/6 시제품(`cap7.py`)과 같고, 운영용으로 두 군데를 고쳤다(★).

1. **데시벨 구간**: ★`get_merged_timeline(selected, pre_sec, post_sec)`로 먼저 합친다(겹치는 채택 후보는 한 구간). `source="db"`.
   러너는 `pre_sec=theme_scan.DB_PRE_SEC(6)`, `post_sec=DB_POST_SEC(4)` — **10초**(E2E 뒤 사용자 결정, 실행 로그).
2. **AI 장면 창**: `[start - 3, end + 3]`(0~duration으로 자름), `themes=[{"type","team","note","start","end"}]`.
3. AI 창이 데시벨 구간과 겹치면 그 구간을 앞당긴다: ★`w.start = min(w.start, max(ai.start, w.end - 20))`
   — 이미 20초가 넘는 구간(여러 후보가 합쳐진 것)을 **줄이지 않는다**. `source="db+ai"`, `themes`에 추가.
   앞당긴 뒤 서로 겹치는 데시벨 구간은 다시 합친다.
4. 데시벨 구간 합이 `limit_sec`를 넘으면 **구간 안 최대 `delta_db`가 작은 것부터** 뺀다(이번 경기엔 해당 없음).
5. 데시벨과 안 겹친 AI 창들: 서로 겹치면 묶고(`n` = 묶인 장면 수), 15초가 넘으면 **가운데 15초**만. `source="ai"`, `cands=[]`.
6. 남은 시간 채우기 순서: `n` 큰 것 → 종류(combination 0, defense 1, save 2, buildup 3) → 이른 것.
   합이 `limit_sec`를 넘거나 이미 고른 구간과 겹치면 건너뛴다(다음 것은 계속 본다).
7. 시작순으로 돌려준다. 결정적이어야 한다(같은 입력 → 같은 결과).

상수: `THEME_PAD = 3.0`, `DB_EXTEND_MAX = 20.0`, `AI_CLIP_MAX = 15.0`, `TYPE_RANK`. 한도는 설정 `weekly_max_min`(기본 7).

### 3-4. 러너(`kaggle_runner/inbox_runner.py`) 변경

`_process_game`에서:

1. `cands = sh.detect_spikes(...)` 직후 `HL_THEME`이면 **테마 판별을 스레드로 시작**(`make_segments` → `scan_segments`),
   `analyze_candidates`와 동시에 돈다. `select_segments` 뒤에 결과를 기다린다(`future.result()`).
   - 동시 실행이 CPU 경쟁으로 전체를 더 늦추면(4단계 측정) 차례로 돌리도록 바꾼다.
   - `gemini_key`가 없거나 `no_vision`이면 테마 판별도 건너뛴다.
2. **실패하면 데시벨만으로 계속**: 예외는 로그 + `warnings.append("AI 테마 판별 실패 — 데시벨 장면만으로 만들었습니다 ({사유})")`.
   테마 단계(사본 만들기·Gemini 호출)의 예외는 **모두** 잡아 경고로 바꾼다 — 이 단계는 Drive를 건드리지 않으므로
   `is_auth_error`(Drive 자격 증명 만료)로 다시 올릴 일이 없다.
3. `windows = theme_scan.plan_windows(selected, scenes, group.duration, pre_sec=sh.PRE_SEC, post_sec=sh.POST_SEC, limit_sec=s.weekly_max_min*60)`
   → `sh.build_output(..., windows=windows)`. `HL_THEME` 끔이면 지금과 똑같이(`windows=None`).
4. `approved` 계산(썸네일·설명용)은 그대로 — 데시벨 후보 기준.
5. 바로 게시 경로(`_publish`): 구간이 바뀌어 `generate_description`의 시각이 틀어지므로 **`HL_THEME`이면
   `publish.description_from_clips(name, clip_records, sh.PRE_SEC)`로 만든 설명을 넘긴다**.
   `yt_up.publish_highlight(..., description=None)` 인자를 추가하고 주면 그대로 쓴다.
   `clip_records`는 `built.merged`와 실제 클립 길이(`probe_media(path).duration`)로 만든다(`_upload_clips`와 같은 계산).
   검토 모드 게시(`publish.py`)는 이미 `description_from_clips`를 써서 바꿀 것 없다.
6. 로그 한 줄: `[{label}] AI 테마 {n}개(구간 {k}개, ${cost}) → 7분 규칙: 데시벨 {a} · 데시벨+AI {b} · AI {c}, {mm:ss}`.
7. 2D(`_run_2d`)는 `HL_THEME`이면 `built.merged`의 구간을 쓴다(지금은 `get_merged_timeline`을 다시 부른다).

### 3-5. 데이터 파일

- `results_{date}_{label}.json`에 `"theme": {"model", "fps", "usage", "cost_usd", "scenes": [...], "windows": [...], "error": null}` 추가.
- `clips_{date}_{label}.json`의 각 클립에 `"source": "db"|"db+ai"|"ai"`, `"themes": ["buildup", ...]`(종류만) 추가.
  **`source`가 없는 옛 클립은 `"db"`로 본다.**

### 3-6. 월간 — 데시벨 중심

- `tags.monthly_eligible`과 Apps Script `monthlyEligible_`에서 **`source == "ai"` 클립을 뺀다**(`db+ai`는 데시벨 클립이라 남긴다).
- `tests/data/tag_rules.json`에 사례 추가(청백전의 ai 클립 제외, 다른 팀 공격 ai 클립 제외, source 없는 클립 포함).
- 월간 점수(`monthly.collect_pool`)는 그대로 — 이미 `delta_db` 정규화 + confidence + 팬 가산이다.

### 3-7. 검토 페이지 (Apps Script)

- `Code.gs` 클립 보기(`viewClip_`, `monthly:` 줄 옆)에 `source: clip.source || 'db'` 추가.
- `Review.html`: `source`가 `ai`면 작은 "AI" 배지, `db+ai`면 "AI+" 배지. **영상에는 넣지 않는다.**
- 월간 포함 표시는 `monthlyEligible_`이 바뀌면서 저절로 맞는다.

### 3-8. 설정 (`Settings`·비밀값)

| 비밀값 | 기본 | 뜻 |
|---|---|---|
| `HL_THEME` | 꺼짐 | AI 테마 판별 + 7분 규칙 |
| `THEME_MODEL` | `gemini-3.1-flash-lite` | 테마 판별 모델 |
| `THEME_FPS` | 4 | 초당 장면 수 |
| `WEEKLY_MAX_MIN` | 7 | 주간 하이라이트 최대 길이(분) — `HL_THEME`일 때만 적용(7장 Q1) |

`tools/make_kaggle_secrets.py`를 다시 돌리면 수동 키(`HL_CLIPS`·`HL_REVIEW`·`REVIEW_URL`)가 사라지는 함정이 있다 — 위 키도 마찬가지라
**설치 안내(4단계 B)에 "다시 돌리지 말고 JSON에 직접 추가"** 를 적는다.

### 3-9. 비용·시간

- AI 비용: 테마 판별 33분 경기 약 **$0.16** + 기존 클립 판별 약 $0.03~0.04 → 경기당 약 **$0.2(약 290원)**. 주 3~4경기면 주 약 1,000원.
- 시간(추정, 4단계에서 실측): 사본 만들기는 원본 디코딩이 대부분이라 이 PC 기준 33분 경기 약 10분(한 번에) — Kaggle에서 2개 동시면 5~8분,
  판별 약 3분. 기존 분석(팬 5~7분 + 클립 판별 4~8분)과 동시에 돌리므로 경기당 **+0~5분**을 기대한다.
- 3.1 Flash-Lite는 2027-05-07 종료 예정 — 그 전에 같은 9/6 자료로 다음 모델을 재시험한다(위험 6장).

## 4. 단계별 작업

### 단계 A — 러너 구현 (Sonnet 5.5 구현 + `/code-review`, 푸시는 사용자 승인 뒤)

- A-1 `theme_scan.py`: `make_segments`·`scan_segments`·`parse_time`·`plan_windows`·`PROMPT`·`SCHEMA`.
- A-2 `soccer_highlights.build_output(windows=...)`, `youtube_uploader.publish_highlight(description=...)`.
- A-3 `inbox_runner`: 설정 4개, 3-4의 1~7, 3-5 기록.
- A-4 `tags.monthly_eligible` + `tag_rules.json`.
- A-5 `Code.gs`·`Review.html`(3-7) + `code_test.js`.
- A-6 테스트(5장) — pytest·Node 모두 통과.
- A-7 로컬 E2E: 9/6 원본으로 dry-run 한 번(실제 ffmpeg·**실제 Gemini 약 230원 — 돌리기 전에 사용자에게 묻는다**).
  결과가 시제품(T7)과 대체로 같아야 한다(7분 이내, AI만 클립 몇 개). 사본 만들기·판별 시간을 실행 로그에 적는다.
- `HL_THEME` 기본 꺼짐이라 푸시해도 운영 동작은 그대로다. `MONTHLY_PLAN.md`의 Phase 2·3 E2E 방식(실행 로그)을 따른다.

### 단계 B — 켜기 [사용자]

- B-1 Apps Script 편집기에 새 `Code.gs`·`Review.html`을 붙여넣고 저장(월간 규칙·AI 배지).
- B-2 `hl_secrets.json`에 `"HL_THEME": "1"` 추가 후 Kaggle 데이터셋 새 버전 업로드(`make_kaggle_secrets.py`를 다시 돌리지 않는다).
- B-3 다음 경기 업로드 → 알림·검토 페이지에서 AI 배지 클립 확인.

### 단계 C — 측정 (3~4주, Fable 5.2 또는 Opus로 판단)

- 검토 페이지의 "잘못 잡힘"을 정답으로: **AI만 클립 중 잘못 잡힘 비율**, 데시벨+AI 클립과 데시벨만 클립의 비율을 경기별로 잰다.
- 기준(제안): AI만 클립의 잘못 잡힘이 **50%를 넘는 주가 2주 이어지면** 종류를 줄이거나(빌드업 제외 등) 모델·fps를 다시 시험한다.
- 다른 팀 경기(청백전이 아님)의 결과를 따로 본다(프롬프트가 청백전 기준 — 7장 Q6).
- 처리 시간이 늘어 Kaggle 한도(경기 여러 개)에 걸리는지 본다.

## 5. 테스트

pytest(새로 또는 보강):
- `parse_time`: `"01:05"`, `"01:05.500"`, `"1:01:05"`, 잘못된 값.
- `scan_segments`(가짜 client): 오프셋 더하기, 범위 밖 버리기, `end` 보정, 구간당 15개 상한, 업로드 파일 삭제(예외가 나도), 사용량 합계.
- `make_segments`: 구간 시작 목록(0, 290, 580, …), 20초 미만 마지막 구간 생략 — ffmpeg는 가짜 `run`으로.
- `plan_windows`:
  - 데시벨만(AI 없음) → `get_merged_timeline`과 같은 구간, `source="db"`.
  - AI가 겹치면 앞당김, **이미 20초 넘는 구간은 안 줄어듦**(★), 앞당긴 뒤 겹치면 합침.
  - 데시벨 합이 한도 초과 → 최대 `delta_db` 작은 것부터 제외.
  - AI만 묶기·15초 자르기·순위(`n` → 종류 → 시각)·한도·겹침 건너뛰기, 결정성.
  - **9/6 고정 자료**: `tests/data/theme_0906.json`(채택 후보 20개의 `peak`·`delta_db`·`type` + `theme_lite.json`의 장면) →
    합계 7분 이하, 출처별 개수를 구현 뒤 값으로 고정(시제품 T7은 데시벨 구간을 먼저 합치지 않아 숫자가 조금 다를 수 있다).
- `build_output(windows=...)`: 구간 그대로 자르고 `merged`가 `windows`.
- 러너: `HL_THEME` 끔이면 지금과 같은 호출 / 켬이면 `windows` 전달·`source`·`themes` 저장 / 테마 실패 → 경고 + 데시벨만 /
  바로 게시 경로의 설명이 `description_from_clips`와 같음 / `results` JSON의 `theme` 기록 / 설정 파싱.
- `monthly_eligible`: `tag_rules.json` 새 사례(pytest·Node가 같은 표를 읽는다).
- `description_from_clips`: AI만 클립(cands 없음)이 사이에 있어도 슈팅 시각이 맞음.

Node(`code_test.js`): 같은 `tag_rules.json` 사례, 클립 보기의 `source` 기본값 `db`.

## 6. 위험과 대안

| 위험 | 정도 | 대안 |
|---|---|---|
| Lite가 평범한 플레이를 빌드업으로 적음(T5·T6) | 중 | 7분 한도로 AI만 클립 수가 적다(9/6: 5개). 검토에서 "잘못 잡힘"으로 빼고, 단계 C에서 비율을 잰다 |
| 긴 입력에서 일정 간격으로 지어냄(T3) | 중 | 5분 구간으로 나눔(T4), 구간당 15개 상한, `[]` 허용 문구 |
| 시각이 몇 초 틀림 | 중 | 앞뒤 3초 여유, 데시벨 구간 앞당김은 최대 20초 |
| 다른 팀 경기에서 프롬프트의 "청백전" 설명이 틀림 | 중 | v1은 그대로, 단계 C에서 따로 측정 → 필요하면 경기 종류 없이 "두 팀" 문구로 바꿈(7장 Q6) |
| 처리 시간 증가로 Kaggle 실행이 길어짐 | 중 | 분석과 동시 실행, 실측 후 fps 3이나 사본 480p로 낮추기 |
| 3.1 Flash-Lite 종료(2027-05-07) | 확정 | 종료 2개월 전에 9/6 고정 자료로 후속 모델 재시험(3.5 Flash-Lite 등) |
| 테마 판별 비용 증가 | 낮 | 경기당 약 230원. `HL_THEME`으로 언제든 끌 수 있다 |
| 월간에 AI 장면이 섞임 | 낮 | `source == "ai"` 제외 규칙을 양쪽(pytest·Node) 같은 표로 고정 |

## 7. 열린 질문 (구현 전 기본값으로 진행 가능)

- **Q1** `HL_THEME`을 끈 경기에도 7분 상한을 둘까? — 기본: **아니오**(지금 동작 그대로).
- **Q2** 검토에서 "잘못 잡힘"으로 뺀 만큼 뺐던 AI 장면으로 다시 채울까? — 기본: **아니오**(v2).
- **Q3** YouTube 설명에 AI 장면을 챕터로 적을까(예: "빌드업 #1")? — 기본: **아니오**(사용자: 설명 불필요).
- **Q4** 검토 페이지에 AI 배지를 보일까? — 기본: **예**(페이지에만, 영상엔 없음).
- **Q5** `db+ai`(전개를 앞당긴 데시벨 클립)를 월간에 넣을까? — 기본: **예**(데시벨 클립이다. 월간 클립이 최대 20초로 조금 길어진다).
- **Q6** 다른 팀 경기에서 프롬프트를 바꿀까? — 기본: **v1은 그대로**, 단계 C 결과로 결정.

## 8. 참고 — 시제품 파일 (git 제외, 이 PC)

- `output/ai_review_0906/scripts/scan_theme.py` — 5분 구간 테마 판별(프롬프트·스키마 원본). `gclient.py`는 이 PC의 사내 SSL 우회용이라 **옮기지 않는다**.
- `output/ai_review_0906/scripts/cap7.py` — 7분 규칙 원형(3-3의 ★ 두 군데가 다르다).
- `output/ai_review_0906/scans/theme_lite.json` — 9/6 테마 장면 57개(고정 자료 원본).
- `output/ai_review_0906/합본_7분_AI표시.mp4`·`_장면표.txt` — 사용자가 확정한 시제품.
