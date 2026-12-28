"""골 재판독 — 하이라이트에 넣기로 한 골·슈팅·세이브 장면만 더 정확한 모델로 다시 본다.

1차 판별(Flash-Lite)은 넣을 장면은 잘 고르지만 골과 빗나간 슈팅을 거의 구분하지 못한다. 여기서는 슛 뒤 20초까지
보여 주고(골키퍼가 공을 꺼내는지, 중앙선에서 다시 시작하는지) 골이 들어갔는지만 묻는다.
결과는 한울타리 사이트의 골 장면 목록에만 쓴다 — 하이라이트에 넣을 장면은 바뀌지 않는다.
2026-12-29 실측(9/6 경기 한 편, 골 4개): 골 4개를 모두 찾았고, 골이 아닌데 골로 본 장면이 8개에서 3개로 줄었다.
"""

from __future__ import annotations

import json
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event

import soccer_highlights as sh

MODEL = "gemini-3.8-flash"
PRICE = (1.50, 7.50)          # USD per 1M 토큰(입력, 출력) — 2027-01-01부터의 값. 그 전에는 절반이다
PRE_SEC, CLIP_SEC = 8.0, 28.0
WORKERS = 4
MAX_SCENES = 60               # 한 경기에 이보다 많이 부르지 않는다(비용 상한)
TIMEOUT_MS = 180_000
KINDS = ("goal", "shot", "save")
VERDICTS = ("goal", "no_goal", "unsure")

PROMPT = """동호회 축구 경기를 AI 추적 카메라로 멀리서 찍은 28초 영상입니다. 공과 선수가 작게 보입니다. 슛은 대략 앞 10초 안에 나옵니다.
이 영상에서 실제로 골(득점)이 들어갔는지만 판정하세요. 슛 순간만 보지 말고 그 뒤를 끝까지 보고 판단하세요.
골의 증거: 공이 골대 안에서 멈춤, 골키퍼가 골대 안에서 공을 꺼냄, 넣은 팀이 모이거나 손을 듦, 양 팀이 자기 진영으로 걸어 돌아가 중앙선에서 다시 시작함.
골이 아닌 증거: 공이 골대 뒤나 옆 그물·울타리로 감, 골킥이나 코너킥 준비, 골키퍼가 잡아 바로 이어 감, 경기가 멈추지 않고 계속됨.
증거가 보이지 않으면 지어내지 말고 unsure 로 답하세요.
JSON만: {"verdict":"goal|no_goal|unsure","confidence":0.0~1.0,"sec":슛 시각(초) 또는 null,"evidence":"본 것 한 문장"}"""


def final_kind(cand: dict) -> str:
    """재판독까지 반영한 장면 종류. 재판독이 없거나 모르겠다고 하면 1차 판별을 따른다."""
    kind = (cand.get("type") or "").strip().lower()
    check = cand.get("goal_check")
    if kind in KINDS and check == "goal":
        return "goal"
    if kind == "goal" and check == "no_goal":
        return "shot"
    return kind


def make_client(api_key: str):
    from google import genai
    from google.genai import types
    return genai.Client(api_key=api_key, http_options=types.HttpOptions(timeout=TIMEOUT_MS))


def cut_clip(video, peak: float, out: Path) -> Path:
    sh.run(["ffmpeg", "-y", "-loglevel", "error", "-ss", f"{max(0.0, peak - PRE_SEC):.2f}", "-i", str(video),
            "-t", f"{CLIP_SEC:.0f}", "-vf", "scale=-2:720,fps=10", "-c:v", "libx264", "-preset", "veryfast",
            "-crf", "27", "-c:a", "aac", "-b:a", "64k", str(out)])
    return out


def ask(client, path: Path, model: str) -> tuple[str, int, int]:
    """장면 하나를 묻고 (판정, 입력 토큰, 출력 토큰)을 돌려준다. 올린 영상은 바로 지운다."""
    from google.genai import types
    f = client.files.upload(file=str(path))
    try:
        waited = 0
        while f.state.name == "PROCESSING":
            if waited >= TIMEOUT_MS / 1000:
                raise TimeoutError("올린 영상이 준비되지 않았습니다")
            time.sleep(1)
            waited += 1
            f = client.files.get(name=f.name)
        resp = client.models.generate_content(
            model=model, contents=[f, types.Part.from_text(text=PROMPT)],
            config=types.GenerateContentConfig(response_mime_type="application/json"))
    finally:
        try:
            client.files.delete(name=f.name)
        except Exception:
            pass
    um = resp.usage_metadata
    tokens = (um.prompt_token_count or 0, (um.candidates_token_count or 0) + (um.thoughts_token_count or 0))
    try:
        verdict = sh._coerce_classification(json.loads(resp.text)).get("verdict")
    except (TypeError, ValueError):
        verdict = None
    return verdict if verdict in VERDICTS else "unsure", *tokens


def recheck(video, workdir, cands: list[dict], api_key: str, model: str = MODEL, *, log=print, client=None) -> dict:
    """cands의 골·슈팅·세이브에 `goal_check`를 채우고 요약을 돌려준다.

    한 장면이 실패하면 그 장면은 1차 판별을 그대로 쓴다. 여기서는 예외를 내지 않는다 — 골 표시 때문에 하이라이트를 막지 않는다.
    """
    todo = [c for c in cands if (c.get("type") or "").strip().lower() in KINDS][:MAX_SCENES]
    out = {"model": model, "scenes": len(todo), "goal": 0, "no_goal": 0, "unsure": 0, "errors": 0, "cost_usd": 0.0}
    if not todo:
        return out
    stop = Event()

    def one(i_cand):
        i, cand = i_cand
        if stop.is_set():
            return None
        clip = workdir / f"goal{i:03d}.mp4"
        try:
            cut_clip(video, float(cand["peak"]), clip)
            for attempt in range(sh.VISION_RETRIES):
                try:
                    return ask(client, clip, model)
                except Exception as e:
                    if sh.is_billing_error(e):
                        stop.set()
                    if stop.is_set() or not sh._is_transient(e) or attempt == sh.VISION_RETRIES - 1:
                        raise
                    time.sleep(sh.RETRY_BASE_SEC * 2 ** attempt)
        except Exception as e:
            log(f"골 재판독 실패({cand['peak']:.0f}초) — 1차 판별을 그대로 씁니다: {type(e).__name__} {str(e)[:120]}")
            return None
        finally:
            clip.unlink(missing_ok=True)

    try:
        workdir = Path(workdir) / "goal_check"
        workdir.mkdir(parents=True, exist_ok=True)
        client = client or make_client(api_key)
        with ThreadPoolExecutor(max_workers=WORKERS) as pool:
            results = list(pool.map(one, enumerate(todo)))
    except Exception as e:
        log(f"골 재판독을 하지 못해 1차 판별을 그대로 씁니다: {e!r}")
        out["errors"] = len(todo)
        return out
    for cand, res in zip(todo, results, strict=True):
        if res is None:
            out["errors"] += 1
            continue
        verdict, t_in, t_out = res
        cand["goal_check"] = verdict
        out[verdict] += 1
        out["cost_usd"] += (t_in * PRICE[0] + t_out * PRICE[1]) / 1e6
    out["cost_usd"] = round(out["cost_usd"], 4)
    return out
