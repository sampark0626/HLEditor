"""AI 테마 장면 — 경기 전체를 5분 구간으로 Gemini에 보여 주고 빌드업·패스 조합·호수비·세이브를 찾는다(THEME_PLAN.md).

골·슈팅은 데시벨(함성) 방식이 이미 찾으므로 여기서는 찾지 않는다. 결과는 `plan_windows`(7분 규칙)로
데시벨 채택 구간과 합쳐 하이라이트 구간이 된다.

  make_segments  원본 → 5분 구간 사본(720p·10fps·소리 없음, 10초씩 겹침)
  scan_segments  구간마다 업로드 → Lite 판별(초당 4장) → 파일 삭제, 시각을 경기 전체 기준으로
  run_scan       위 둘 + 비용·시간 기록(러너가 스레드로 부른다)
  plan_windows   데시벨 구간은 모두, 남은 시간을 AI만 잡은 장면으로 limit_sec까지

시험 근거(9/6 경기): 33분을 한 번에 주면 60초 간격으로 장면을 지어냈고(T3), 5분 구간으로 나누면 사라졌다(T4).
Lite가 주는 시각은 몇 초씩 틀리고(T5) 확신도는 거의 다 0.8~0.95라(T8) 순위에 쓰지 않는다.

google-genai는 함수 안에서만 가져온다 — Kaggle 러너는 이 모듈을 가져온 뒤에 패키지를 설치한다.
"""

from __future__ import annotations

import json
import random
import re
import shutil
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import soccer_highlights as sh

THEME_MODEL = "gemini-3.1-flash-lite"
THEME_FPS = 4.0

SEG_SEC = 300.0           # 구간 길이(초)
STEP_SEC = 290.0          # 구간 시작 간격 — 10초씩 겹친다(경계에 걸친 장면을 놓치지 않게)
MIN_TAIL_SEC = 20.0       # 남은 길이가 이보다 짧은 마지막 구간은 만들지 않는다
SEG_HEIGHT = 720
SEG_FPS = 10
SEG_CRF = 28
FFMPEG_WORKERS = 2        # 사본 만들기 동시 수(Kaggle 4코어, Windows는 병렬 ffmpeg에서 WinError 5가 난 적 있음)
SCAN_WORKERS = 7          # 구간 판별 동시 수(33분 경기 = 7구간, 시험과 같다)
MAX_SCENES_PER_SEG = 15   # 구간 하나에서 이보다 많으면 앞의 것만(지어내기 방어)
MIN_SCENE_SEC = 4.0       # 장면 끝은 시작 + 이 초 이상
FILE_POLL_SEC = 3.0       # 업로드 파일이 ACTIVE가 될 때까지 확인 간격
FILE_WAIT_SEC = 600.0     # 이만큼 기다려도 ACTIVE가 안 되면 실패

# 7분 규칙(3-3)
THEME_PAD = 3.0           # AI 장면 앞뒤 여유(시각이 몇 초씩 틀린다)
DB_EXTEND_MAX = 20.0      # 겹치는 AI 전개로 데시벨 구간을 앞당길 때 구간 길이 상한
AI_CLIP_MAX = 15.0        # AI만 잡은 클립 길이 상한(넘으면 가운데만)
WEEKLY_LIMIT_SEC = 420.0  # 주간 하이라이트 최대 길이 기본값(7분)
# HL_THEME일 때 데시벨 구간 길이 = 피크 앞 6초 + 뒤 4초(10초). 판별용 13초 클립(sh.PRE_SEC·POST_SEC)은 그대로다.
# 운영 판별 모델(Lite)은 함성 후보를 많이 채택해(9/6 E2E: 60개 중 34개) 13초로는 데시벨 장면만으로 7분이 차서 AI 장면이
# 0개였다. 함성 기준을 올리면 골도 같이 빠져서(같은 경기 골 12개 중 3개) 클립을 줄이기로 했다(사용자 결정 2026-11-30).
# 10초로 줄이면 같은 경기에서 데시벨 장면 34개를 모두 지키고 AI만 장면 7개가 들어간다.
DB_PRE_SEC = 6.0
DB_POST_SEC = 4.0
# 러너가 한도에서 빼 두는 여유. 클립마다 다시 인코딩하면 길이가 0.02~0.03초씩 늘어(9/6 E2E: 41개, 419.7초 → 420.7초)
# 7분을 넘겨 YouTube에 7:01로 보인다.
ENCODE_MARGIN_SEC = 2.0
TYPE_RANK = {"combination": 0, "defense": 1, "save": 2, "buildup": 3}   # 남은 시간 채우는 순서
THEME_TYPES = tuple(TYPE_RANK)
TEAMS = ("유니폼", "조끼", "불명")

PROMPT = """당신은 아마추어(동호회) 축구 경기 하이라이트 영상의 편집자입니다.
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
- 시간순으로 정렬하세요."""

# 응답 스키마(시험과 같다). google-genai의 types.Schema로는 호출할 때 바꾼다(_schema).
SCHEMA = {
    "type": "ARRAY",
    "items": {
        "type": "OBJECT",
        "properties": {
            "start": {"type": "STRING"},
            "end": {"type": "STRING"},
            "type": {"type": "STRING", "enum": ["buildup", "combination", "defense", "save"]},
            "team": {"type": "STRING", "enum": list(TEAMS)},
            "note": {"type": "STRING"},
            "confidence": {"type": "NUMBER"},
        },
        "required": ["start", "end", "type", "team", "note", "confidence"],
    },
}


# ─── 시각 ────────────────────────────────────────────────────────────────────
_TIME_PART = re.compile(r"\d+(\.\d+)?")


def parse_time(text) -> float:
    """`"MM:SS"`·`"MM:SS.sss"`·`"H:MM:SS"`(그리고 초만 적은 `"SS"`) → 초. 형식이 틀리면 ValueError."""
    parts = str(text if text is not None else "").strip().split(":")
    if not 1 <= len(parts) <= 3 or not all(_TIME_PART.fullmatch(p) for p in parts):
        raise ValueError(f"시각 형식이 아닙니다: {text!r}")
    total = 0.0
    for p in parts:
        total = total * 60 + float(p)
    return total


def mmss(sec: float) -> str:
    s = int(round(float(sec)))
    return f"{s // 60:02d}:{s % 60:02d}"


# ─── 구간 사본 ───────────────────────────────────────────────────────────────
def segment_offsets(duration: float, *, seg_sec: float = SEG_SEC, step_sec: float = STEP_SEC,
                    min_tail_sec: float = MIN_TAIL_SEC) -> list[float]:
    """구간 시작 시각들: 0, step, 2·step, … — 남은 길이가 min_tail_sec 미만인 마지막 구간은 뺀다."""
    offsets, off = [], 0.0
    while off < duration and (duration - off >= min_tail_sec or not offsets):
        offsets.append(off)
        if off + seg_sec >= duration:          # 이 구간이 끝까지 덮는다
            break
        off += step_sec
    return offsets


def make_segments(video, workdir, *, duration: float | None = None, seg_sec: float = SEG_SEC,
                  step_sec: float = STEP_SEC, height: int = SEG_HEIGHT, fps: int = SEG_FPS,
                  workers: int = FFMPEG_WORKERS) -> list[tuple[float, Path]]:
    """원본을 5분 구간 사본으로 나눈다 → [(구간 시작 초, 파일)] (시작순).

    `-ss`를 `-i` 앞에 두고 재인코딩하므로 시작 시각이 정확하다. 소리는 뺀다 — 3.x 모델은 영상 속 소리를
    토큰으로 쓰지 않는다(T9). duration을 모르면 ffprobe로 잰다.
    """
    workdir = Path(workdir)
    workdir.mkdir(parents=True, exist_ok=True)
    if duration is None:
        duration = sh.probe_duration(str(video))
    offsets = segment_offsets(float(duration), seg_sec=seg_sec, step_sec=step_sec)

    def one(off: float) -> tuple[float, Path]:
        out = workdir / f"seg_{int(round(off)):05d}.mp4"
        sh.run(["ffmpeg", "-y", "-ss", f"{off:.3f}", "-i", str(video), "-t", f"{seg_sec:.3f}",
                "-vf", f"scale=-2:{height},fps={fps}", "-c:v", "libx264", "-preset", "veryfast",
                "-crf", str(SEG_CRF), "-an", str(out), "-loglevel", "error"])
        return off, out

    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        return list(pool.map(one, offsets))


# ─── 판별 ────────────────────────────────────────────────────────────────────
def _schema():
    from google.genai import types
    return types.Schema.model_validate(SCHEMA)


def _retry(fn, *, sleep, log, what: str):
    """일시적 오류(503·429 등)만 지수 백오프로 다시 시도한다. 결제·크레딧 오류는 바로 올린다."""
    for attempt in range(sh.VISION_RETRIES):
        try:
            return fn()
        except Exception as e:
            if not sh._is_transient(e) or attempt == sh.VISION_RETRIES - 1:
                raise
            delay = sh.RETRY_BASE_SEC * (2 ** attempt) + random.uniform(0, 1)
            log(f"AI 테마 {what} 일시적 오류, {delay:.1f}초 뒤 다시({attempt + 1}/{sh.VISION_RETRIES - 1}): "
                f"{str(e)[:80]}")
            sleep(delay)
    raise AssertionError("unreachable")       # pragma: no cover


def _wait_active(client, f, *, sleep, wait_sec: float = FILE_WAIT_SEC):
    waited = 0.0
    while f.state and f.state.name == "PROCESSING":
        if waited >= wait_sec:
            raise RuntimeError(f"Gemini 파일 처리가 {wait_sec:.0f}초 안에 끝나지 않았습니다")
        sleep(FILE_POLL_SEC)
        waited += FILE_POLL_SEC
        f = client.files.get(name=f.name)
    if f.state and f.state.name != "ACTIVE":
        raise RuntimeError(f"Gemini 파일 처리 실패: {f.state.name}")
    return f


def _usage_of(resp) -> dict:
    um = getattr(resp, "usage_metadata", None)
    return {"in": int(getattr(um, "prompt_token_count", 0) or 0),
            "audio": sh._audio_tokens(um),
            "out": int(getattr(um, "candidates_token_count", 0) or 0),
            "thoughts": int(getattr(um, "thoughts_token_count", 0) or 0)}


def parse_scenes(items, offset: float, *, seg_sec: float = SEG_SEC, log=print) -> list[dict]:
    """한 구간의 응답(구간 기준 시각) → 경기 기준 장면 목록(시작순, 최대 MAX_SCENES_PER_SEG개).

    시작이 [0, seg_sec) 밖이거나 시각·종류가 틀린 항목은 버린다. 끝은 시작 + MIN_SCENE_SEC 이상, seg_sec 이하.
    """
    scenes = []
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict):
            continue
        try:
            a, b = parse_time(item.get("start")), parse_time(item.get("end"))
        except ValueError:
            continue
        kind = str(item.get("type") or "").strip().lower()
        if not 0 <= a < seg_sec or kind not in TYPE_RANK:
            continue
        b = min(max(b, a + MIN_SCENE_SEC), seg_sec)
        team = item.get("team") if item.get("team") in TEAMS else "불명"
        scenes.append({"start": round(offset + a, 2), "end": round(offset + b, 2), "type": kind,
                       "team": team, "note": str(item.get("note") or "")[:60]})
    scenes.sort(key=lambda s: (s["start"], s["end"]))
    if len(scenes) > MAX_SCENES_PER_SEG:
        log(f"AI 테마: {mmss(offset)} 구간에서 장면 {len(scenes)}개 — 앞 {MAX_SCENES_PER_SEG}개만 씁니다")
        scenes = scenes[:MAX_SCENES_PER_SEG]
    return scenes


def _scan_one(client, offset: float, path, *, model: str, fps: float, seg_sec: float, sleep, log):
    from google.genai import types

    f = _retry(lambda: client.files.upload(file=str(path)), sleep=sleep, log=log, what="업로드")
    try:
        f = _wait_active(client, f, sleep=sleep)
        part = types.Part(file_data=types.FileData(file_uri=f.uri, mime_type=f.mime_type),
                          video_metadata=types.VideoMetadata(fps=fps))
        config = types.GenerateContentConfig(temperature=0.2, response_mime_type="application/json",
                                             response_schema=_schema())
        resp = _retry(lambda: client.models.generate_content(
            model=model, contents=[part, types.Part.from_text(text=PROMPT)], config=config),
            sleep=sleep, log=log, what="판별")
    finally:
        try:
            client.files.delete(name=f.name)
        except Exception as e:
            log(f"AI 테마: 업로드 파일 삭제 실패(48시간 뒤 자동 삭제): {e!r}")
    text = (resp.text or "").strip().replace("```json", "").replace("```", "").strip()
    try:
        items = json.loads(text) if text else []
    except json.JSONDecodeError as e:
        raise RuntimeError(f"AI 테마 응답을 읽지 못했습니다({mmss(offset)} 구간): {text[:80]}") from e
    return parse_scenes(items, offset, seg_sec=seg_sec, log=log), _usage_of(resp)


def scan_segments(client, segments, *, model: str = THEME_MODEL, fps: float = THEME_FPS,
                  seg_sec: float = SEG_SEC, workers: int = SCAN_WORKERS, log=print,
                  sleep=time.sleep) -> tuple[list[dict], dict]:
    """구간마다 판별한다 → (장면 목록(경기 기준, 시작순), 사용량 합계).

    장면: {"start", "end", "type", "team", "note"}(초).
    사용량: {"in", "audio", "out", "thoughts", "calls", "failed": ["MM:SS: 사유", …]}.
    일부 구간만 실패하면 그 구간만 빼고 돌려준다(이미 비용을 낸 다른 구간 결과를 버리지 않는다, "failed"에 기록).
    절반 이상 실패하거나 결제·크레딧 오류가 나면 예외를 올린다 — 러너가 데시벨만으로 계속한다.
    업로드 파일은 어느 경우든 지운다.
    """
    segments = list(segments)
    usage = {"in": 0, "audio": 0, "out": 0, "thoughts": 0, "calls": 0, "failed": []}
    if not segments:
        return [], usage
    with ThreadPoolExecutor(max_workers=max(1, min(workers, len(segments)))) as pool:
        futures = [(float(off), pool.submit(_scan_one, client, float(off), path, model=model, fps=fps,
                                            seg_sec=seg_sec, sleep=sleep, log=log)) for off, path in segments]
    results, errors = [], []
    for off, fut in futures:
        try:
            results.append(fut.result())
        except Exception as e:
            log(f"AI 테마: {mmss(off)} 구간 판별 실패 — {e!r}")
            errors.append((off, e))
    if errors and (len(errors) * 2 >= len(segments) or any(sh.is_billing_error(e) for _, e in errors)):
        raise errors[0][1]
    usage["failed"] = [f"{mmss(off)}: {str(e)[:120]}" for off, e in errors]
    scenes = []
    for sc, u in results:
        scenes += sc
        for k in ("in", "audio", "out", "thoughts"):
            usage[k] += u[k]
        usage["calls"] += 1
    scenes.sort(key=lambda s: (s["start"], s["end"], s["type"]))
    return scenes, usage


def _client(api_key: str):
    from google import genai
    return genai.Client(api_key=api_key)


def run_scan(video, workdir, *, duration: float, api_key: str, model: str = THEME_MODEL,
             fps: float = THEME_FPS, log=print) -> dict:
    """사본 만들기 → 판별 → 사본 지우기. 러너가 결과 JSON의 `theme`에 남기는 기록을 돌려준다.

    {"model", "fps", "usage", "cost_usd", "scenes", "segments", "failed_segments",
     "seconds": {"segments", "scan"}, "error": None} — failed_segments는 빼고 만든 구간("MM:SS: 사유")
    """
    seg_dir = Path(workdir) / "theme"
    t0 = time.monotonic()
    try:
        segments = make_segments(video, seg_dir, duration=duration)
        t1 = time.monotonic()
        scenes, usage = scan_segments(_client(api_key), segments, model=model, fps=fps, log=log)
        t2 = time.monotonic()
    finally:
        shutil.rmtree(seg_dir, ignore_errors=True)
    failed = usage.pop("failed", [])
    return {"model": model, "fps": fps, "usage": usage,
            "cost_usd": round(sh.estimate_cost_usd(usage, model), 4), "scenes": scenes,
            "segments": len(segments), "failed_segments": failed,
            "seconds": {"segments": round(t1 - t0, 1), "scan": round(t2 - t1, 1)}, "error": None}


# ─── 7분 규칙 ────────────────────────────────────────────────────────────────
def _overlaps(a: dict, b: dict) -> bool:
    return a["start"] < b["end"] and b["start"] < a["end"]


def _max_delta(window: dict) -> float:
    return max((float(c.get("delta_db") or 0) for c in window["cands"]), default=0.0)


def _length(windows) -> float:
    return sum(w["end"] - w["start"] for w in windows)


def _merge_db(windows: list[dict]) -> list[dict]:
    """시작순으로 놓고 겹치는 데시벨 구간을 합친다(get_merged_timeline과 같은 기준: start < 앞 end)."""
    out: list[dict] = []
    for w in sorted(windows, key=lambda w: w["start"]):
        if out and w["start"] < out[-1]["end"]:
            prev = out[-1]
            prev["end"] = max(prev["end"], w["end"])
            prev["cands"] += w["cands"]
            prev["themes"] += [t for t in w["themes"] if t not in prev["themes"]]   # 두 구간에 걸친 장면은 한 번만
            if w["source"] == "db+ai":
                prev["source"] = "db+ai"
        else:
            out.append(w)
    return out


def plan_windows(selected: list[dict], scenes: list[dict], duration: float, *, pre_sec: float,
                 post_sec: float, limit_sec: float = WEEKLY_LIMIT_SEC) -> list[dict]:
    """데시벨 채택 후보 + AI 테마 장면 → 하이라이트 구간(시작순). THEME_PLAN.md 3-3.

    구간: {"start", "end", "cands": [채택 후보…], "source": "db"|"db+ai"|"ai",
           "themes": [{"type", "team", "note", "start", "end"}…]}
    1. 데시벨 구간 = get_merged_timeline(겹치는 후보는 한 구간), 끝은 경기 길이까지.
    2~3. AI 장면 창 [start-3, end+3]이 데시벨 구간과 겹치면 그 구간을 앞당긴다 — 이미 20초가 넘는 구간은 줄이지 않는다.
         앞당긴 뒤 겹치는 데시벨 구간은 다시 합친다. 앞당긴 합이 limit_sec를 넘으면 앞당기기를 모두 되돌린다.
    4. 데시벨 합이 limit_sec를 넘으면 구간 안 최대 delta_db가 작은 것부터 뺀다(가장 센 하나는 남긴다).
    5~6. 데시벨과 안 겹친 AI 창은 묶고(15초 넘으면 가운데 15초), 묶인 수 → 종류 → 이른 순으로 남은 시간을 채운다.
    같은 입력이면 같은 결과다.
    """
    dur = float(duration)

    def clamp_end(end: float) -> float:          # 경기 길이를 모르면(0 이하) 자르지 않는다
        return min(end, dur) if dur > 0 else end

    merged, _ = sh.get_merged_timeline(selected, pre_sec, post_sec)

    def plain_db() -> list[dict]:
        return [{"start": float(m["start"]), "end": clamp_end(float(m["end"])), "cands": list(m["cands"]),
                 "source": "db", "themes": []} for m in merged]

    db = plain_db()
    ordered = sorted(scenes, key=lambda s: (float(s["start"]), float(s["end"]), str(s.get("type")),
                                            str(s.get("team")), str(s.get("note"))))
    ai_only = []
    for s in ordered:
        theme = {"type": s.get("type"), "team": s.get("team"), "note": s.get("note"),
                 "start": float(s["start"]), "end": float(s["end"])}
        win = {"start": max(0.0, theme["start"] - THEME_PAD), "end": clamp_end(theme["end"] + THEME_PAD)}
        if win["end"] <= win["start"]:
            continue
        hits = [w for w in db if _overlaps(win, w)]
        for w in hits:                                    # ★ 이미 긴 구간은 줄이지 않는다
            w["start"] = min(w["start"], max(win["start"], w["end"] - DB_EXTEND_MAX))
            w["source"] = "db+ai"
            w["themes"].append(dict(theme))
        if not hits:
            ai_only.append({**win, "n": 1, "rank": TYPE_RANK.get(theme["type"], len(TYPE_RANK)),
                            "themes": [theme]})
    db = _merge_db(db)
    if _length(db) > limit_sec:
        # AI 전개로 앞당긴 만큼 넘치면 앞당기지 않는다 — AI 때문에 데시벨 장면이 통째로 빠지면 안 된다
        db = plain_db()

    total = _length(db)
    if total > limit_sec:
        for w in sorted(db, key=lambda w: (_max_delta(w), w["start"])):
            if total <= limit_sec or len(db) == 1:
                break
            db.remove(w)
            total -= w["end"] - w["start"]

    groups: list[dict] = []
    for a in ai_only:                                     # 이미 시작순
        if groups and a["start"] <= groups[-1]["end"]:
            g = groups[-1]
            g["end"] = max(g["end"], a["end"])
            g["n"] += 1
            g["rank"] = min(g["rank"], a["rank"])
            g["themes"] += a["themes"]
        else:
            groups.append({**a, "themes": list(a["themes"])})
    for g in groups:
        if g["end"] - g["start"] > AI_CLIP_MAX:
            mid = (g["start"] + g["end"]) / 2
            g["start"], g["end"] = mid - AI_CLIP_MAX / 2, mid + AI_CLIP_MAX / 2

    chosen = list(db)
    for g in sorted(groups, key=lambda g: (-g["n"], g["rank"], g["start"])):
        length = g["end"] - g["start"]
        if total + length <= limit_sec + 1e-6 and not any(_overlaps(g, c) for c in chosen):
            chosen.append({"start": g["start"], "end": g["end"], "cands": [], "source": "ai",
                           "themes": g["themes"]})
            total += length
    return sorted(chosen, key=lambda w: w["start"])


def summarize(windows: list[dict]) -> dict:
    """출처별 구간 수와 합계 길이 — 러너 로그·결과 JSON용."""
    count = {k: sum(1 for w in windows if w.get("source", "db") == k) for k in ("db", "db+ai", "ai")}
    return {**count, "seconds": round(_length(windows), 2)}
