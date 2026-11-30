"""theme_scan — AI 테마 장면 판별(5분 구간)과 7분 규칙(THEME_PLAN.md 3-1·3-3·5장).

ffmpeg·Gemini는 가짜로 바꾼다. 9/6 경기 고정 자료(tests/data/theme_0906.json)로 7분 규칙 결과를 고정한다.
"""

import json
import random
import threading
import time
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

import soccer_highlights as sh
import theme_scan as ts

PRE, POST = sh.PRE_SEC, sh.POST_SEC          # 러너가 쓰는 값(8초·5초)
FIXTURE = json.loads((Path(__file__).parent / "data" / "theme_0906.json").read_text(encoding="utf-8"))


# ─── parse_time ──────────────────────────────────────────────────────────────
@pytest.mark.parametrize("text, sec", [
    ("01:05", 65.0), ("01:05.500", 65.5), ("1:01:05", 3665.0), ("00:00", 0.0), (" 4:59 ", 299.0), ("42", 42.0),
])
def test_parse_time_formats(text, sec):
    assert ts.parse_time(text) == pytest.approx(sec)


@pytest.mark.parametrize("text", ["", "abc", "1:2:3:4", "01:", ":30", "-0:05", "01:-5", None, "nan", "1:inf"])
def test_parse_time_rejects_bad_values(text):
    with pytest.raises(ValueError):
        ts.parse_time(text)


# ─── 프롬프트·스키마 — 시험(scan_theme.py) 그대로 ─────────────────────────────
def test_schema_is_the_one_used_in_the_trial():
    from google.genai import types
    trial = types.Schema(type=types.Type.ARRAY, items=types.Schema(type=types.Type.OBJECT, properties={
        "start": types.Schema(type=types.Type.STRING), "end": types.Schema(type=types.Type.STRING),
        "type": types.Schema(type=types.Type.STRING, enum=["buildup", "combination", "defense", "save"]),
        "team": types.Schema(type=types.Type.STRING, enum=["유니폼", "조끼", "불명"]),
        "note": types.Schema(type=types.Type.STRING), "confidence": types.Schema(type=types.Type.NUMBER)},
        required=["start", "end", "type", "team", "note", "confidence"]))
    assert ts._schema() == trial


def test_prompt_keeps_the_trial_wording():
    assert ts.PROMPT.startswith("당신은 아마추어(동호회) 축구 경기 하이라이트 영상의 편집자입니다.\n이 영상은 경기 중 약 5분 구간입니다.")
    assert "해당하는 장면이 없으면 빈 배열 []을 내세요. 일정한 간격으로 채워 넣지 마세요." in ts.PROMPT
    assert "골과 슈팅은 다른 방법으로 이미 찾았으니 찾지 마세요." in ts.PROMPT
    assert ts.PROMPT.endswith("- 시간순으로 정렬하세요.")


# ─── make_segments ───────────────────────────────────────────────────────────
@pytest.mark.parametrize("duration, offsets", [
    (2003.23, [0, 290, 580, 870, 1160, 1450, 1740]),   # 9/6 경기 — 시험과 같은 7구간
    (900, [0, 290, 580, 870]),
    (600, [0, 290, 580]),                              # 마지막 구간 남은 길이 20초 — 만든다
    (595, [0, 290]),                                   # 15초 — 만들지 않는다(앞 구간이 590초까지 덮음)
    (300, [0]), (10, [0]), (0, []),
])
def test_segment_offsets(duration, offsets):
    assert ts.segment_offsets(duration) == offsets


def test_make_segments_cuts_accurate_silent_720p_copies(tmp_path, monkeypatch):
    cmds = []

    def fake_run(cmd, cwd=None):
        cmds.append(cmd)
        Path(cmd[cmd.index("-an") + 1]).write_bytes(b"seg")
        return ""

    monkeypatch.setattr(sh, "run", fake_run)
    segs = ts.make_segments("game.mp4", tmp_path / "theme", duration=900)
    assert [off for off, _ in segs] == [0, 290, 580, 870]
    assert [p.name for _, p in segs] == ["seg_00000.mp4", "seg_00290.mp4", "seg_00580.mp4", "seg_00870.mp4"]
    assert all(p.exists() for _, p in segs)
    cmd = next(c for c in cmds if "580.000" in c)
    assert cmd.index("-ss") < cmd.index("-i")                     # 입력 앞 -ss + 재인코딩 → 시작 시각이 정확
    assert cmd[cmd.index("-ss") + 1] == "580.000" and cmd[cmd.index("-t") + 1] == "300.000"
    assert cmd[cmd.index("-vf") + 1] == "scale=-2:720,fps=10"
    assert "-an" in cmd and cmd[cmd.index("-crf") + 1] == "28"   # 소리 없음(T9)


def test_make_segments_runs_at_most_two_ffmpeg_at_once(tmp_path, monkeypatch):
    lock, state = threading.Lock(), {"now": 0, "max": 0}
    two_running = threading.Event()

    def fake_run(cmd, cwd=None):
        with lock:
            state["now"] += 1
            state["max"] = max(state["max"], state["now"])
            if state["now"] == 2:
                two_running.set()
        two_running.wait(2)               # 첫 호출은 둘째가 시작할 때까지 기다린다(시각에 기대지 않게)
        time.sleep(0.005)
        with lock:
            state["now"] -= 1
        return ""

    monkeypatch.setattr(sh, "run", fake_run)
    assert len(ts.make_segments("game.mp4", tmp_path, duration=2003.23)) == 7
    assert state["max"] == 2


def test_make_segments_probes_duration_when_not_given(tmp_path, monkeypatch):
    monkeypatch.setattr(sh, "probe_duration", lambda video: 310.0)
    monkeypatch.setattr(sh, "run", lambda cmd, cwd=None: "")
    assert [off for off, _ in ts.make_segments("game.mp4", tmp_path)] == [0, 290]


# ─── scan_segments (가짜 Gemini) ─────────────────────────────────────────────
def _usage(prompt=1000, out=50, thoughts=5, audio=0):
    details = [NS(modality=NS(name="AUDIO"), token_count=audio)] if audio else []
    return NS(prompt_token_count=prompt, candidates_token_count=out, thoughts_token_count=thoughts,
              prompt_tokens_details=details)


class FakeClient:
    """구간 파일 이름(stem)별 응답. 응답이 Exception이면 던지고, 리스트면 그 다음 값을 차례로 쓴다(재시도 시험)."""

    def __init__(self, responses):
        self.responses = responses
        self.uploaded, self.deleted, self.calls = [], [], []
        self.files = NS(upload=self._upload, get=self._get, delete=self._delete)
        self.models = NS(generate_content=self._generate)

    def _file(self, stem, state):
        return NS(name=f"files/{stem}", uri=f"https://gemini/{stem}", mime_type="video/mp4", state=NS(name=state))

    def _upload(self, file):
        self.uploaded.append(file)
        return self._file(Path(file).stem, "PROCESSING")

    def _get(self, name):
        return self._file(name.split("/", 1)[1], "ACTIVE")

    def _delete(self, name):
        self.deleted.append(name)

    def _generate(self, model, contents, config):
        part = contents[0]
        stem = part.file_data.file_uri.rsplit("/", 1)[1]
        self.calls.append({"model": model, "stem": stem, "fps": part.video_metadata.fps,
                           "temperature": config.temperature, "schema": config.response_schema,
                           "prompt": contents[1].text})
        resp = self.responses[stem]
        if isinstance(resp, tuple):                  # (예외, 그다음 응답) — 한 번 실패 뒤 성공
            first, rest = resp
            self.responses[stem] = rest
            raise first
        if isinstance(resp, Exception):
            raise resp
        text = resp if isinstance(resp, str) else json.dumps(resp, ensure_ascii=False)
        return NS(text=text, usage_metadata=_usage(audio=3 if stem.endswith("290") else 0))


def scene(start, end, kind="buildup", team="유니폼", note="짧은 패스로 전진"):
    return {"start": start, "end": end, "type": kind, "team": team, "note": note, "confidence": 0.9}


SEGS = [(0.0, Path("seg_00000.mp4")), (290.0, Path("seg_00290.mp4"))]


def test_scan_adds_offsets_drops_out_of_range_and_fixes_end():
    client = FakeClient({
        "seg_00000": [scene("00:19", "00:23"), scene("04:58", "05:10", "defense"),   # 끝이 구간 밖 → 300초로
                      scene("05:00", "05:05", "save"),                               # 시작이 구간 밖 → 버림
                      scene("01:00", "01:01", "combination")],                       # 1초 → 시작 + 4초
        "seg_00290": [scene("00:10.500", "00:20", team="조끼"), scene("bad", "00:05"),
                      scene("00:30", "00:40", "shot")],                              # 모르는 종류 → 버림
    })
    scenes, usage = ts.scan_segments(client, SEGS, model="gemini-3.1-flash-lite", fps=4, sleep=lambda s: None)
    assert [(s["start"], s["end"], s["type"]) for s in scenes] == [
        (19.0, 23.0, "buildup"), (60.0, 64.0, "combination"), (298.0, 300.0, "defense"),
        (300.5, 310.0, "buildup")]
    assert scenes[-1] == {"start": 300.5, "end": 310.0, "type": "buildup", "team": "조끼", "note": "짧은 패스로 전진"}
    assert "confidence" not in scenes[0]                                # 확신도는 쓰지 않는다(T8)
    assert usage == {"in": 2000, "audio": 3, "out": 100, "thoughts": 10, "calls": 2, "failed": []}
    assert sorted(client.deleted) == ["files/seg_00000", "files/seg_00290"]
    call = client.calls[0]
    assert (call["model"], call["fps"], call["temperature"]) == ("gemini-3.1-flash-lite", 4, 0.2)
    assert call["schema"] == ts._schema() and call["prompt"] == ts.PROMPT


def test_scan_keeps_only_the_first_15_scenes_of_a_segment():
    many = [scene(f"00:{s:02d}", f"00:{s + 2:02d}") for s in range(40, 0, -2)]   # 20개, 거꾸로
    logs = []
    scenes, _ = ts.scan_segments(FakeClient({"seg_00000": many}), SEGS[:1], log=logs.append,
                                 sleep=lambda s: None)
    assert len(scenes) == 15 and scenes[0]["start"] == 2.0 and scenes[-1]["start"] == 30.0   # 시각순으로 앞 15개
    assert any("앞 15개만" in m for m in logs)


def test_scan_deletes_uploaded_files_even_when_a_segment_fails():
    client = FakeClient({"seg_00000": [scene("00:10", "00:20")], "seg_00290": RuntimeError("400 bad request")})
    with pytest.raises(RuntimeError, match="400 bad request"):
        ts.scan_segments(client, SEGS, sleep=lambda s: None)
    assert sorted(client.deleted) == ["files/seg_00000", "files/seg_00290"]


def test_scan_retries_transient_errors_but_not_billing(monkeypatch):
    monkeypatch.setattr(random, "uniform", lambda a, b: 0.0)
    slept = []
    client = FakeClient({"seg_00000": (RuntimeError("503 UNAVAILABLE"), [scene("00:10", "00:20")])})
    scenes, usage = ts.scan_segments(client, SEGS[:1], sleep=slept.append, log=lambda m: None)
    assert len(scenes) == 1 and usage["calls"] == 1
    assert sh.RETRY_BASE_SEC in slept                                   # 지수 백오프 첫 대기
    billing = FakeClient({"seg_00000": RuntimeError("402 RESOURCE_EXHAUSTED. prepayment credits are depleted")})
    slept.clear()
    with pytest.raises(RuntimeError, match="402"):
        ts.scan_segments(billing, SEGS[:1], sleep=slept.append, log=lambda m: None)
    assert slept == [ts.FILE_POLL_SEC]                                  # 파일 처리 대기뿐, 재시도 대기는 없다
    assert len(billing.calls) == 1 and billing.deleted == ["files/seg_00000"]


def test_scan_empty_answer_and_unreadable_answer():
    scenes, usage = ts.scan_segments(FakeClient({"seg_00000": []}), SEGS[:1], sleep=lambda s: None)
    assert scenes == [] and usage["calls"] == 1
    with pytest.raises(RuntimeError, match="응답을 읽지 못했습니다"):
        ts.scan_segments(FakeClient({"seg_00000": "not json"}), SEGS[:1], sleep=lambda s: None)
    assert ts.scan_segments(FakeClient({}), [], sleep=lambda s: None) == ([], {"in": 0, "audio": 0, "out": 0,
                                                                            "thoughts": 0, "calls": 0,
                                                                            "failed": []})


SEGS3 = SEGS + [(580.0, Path("seg_00580.mp4"))]


def test_scan_keeps_the_other_segments_when_one_fails():
    """이미 비용을 낸 구간 결과를 구간 하나의 오류로 버리지 않는다 — 실패 구간만 기록한다."""
    client = FakeClient({"seg_00000": [scene("00:10", "00:20")], "seg_00290": RuntimeError("400 bad request"),
                         "seg_00580": [scene("01:00", "01:10", "save")]})
    logs = []
    scenes, usage = ts.scan_segments(client, SEGS3, sleep=lambda s: None, log=logs.append)
    assert [(s["start"], s["type"]) for s in scenes] == [(10.0, "buildup"), (640.0, "save")]
    assert usage["calls"] == 2 and usage["failed"] == ["04:50: 400 bad request"]
    assert any("04:50 구간 판별 실패" in m for m in logs)
    assert sorted(client.deleted) == ["files/seg_00000", "files/seg_00290", "files/seg_00580"]


def test_scan_fails_when_half_the_segments_fail_or_on_billing():
    half = FakeClient({"seg_00000": RuntimeError("400 a"), "seg_00290": RuntimeError("400 b"),
                       "seg_00580": [scene("01:00", "01:10")]})
    with pytest.raises(RuntimeError, match="400 a"):
        ts.scan_segments(half, SEGS3, sleep=lambda s: None, log=lambda m: None)
    one_billing = FakeClient({"seg_00000": [scene("00:10", "00:20")], "seg_00290": [scene("00:10", "00:20")],
                              "seg_00580": RuntimeError("402 RESOURCE_EXHAUSTED. prepayment credits are depleted")})
    with pytest.raises(RuntimeError, match="402"):
        ts.scan_segments(one_billing, SEGS3, sleep=lambda s: None, log=lambda m: None)


def test_run_scan_records_cost_and_time_and_removes_copies(tmp_path, monkeypatch):
    seen = {}

    def fake_make(video, workdir, duration):
        workdir.mkdir(parents=True)
        (workdir / "seg_00000.mp4").write_bytes(b"seg")
        seen["make"] = (video, workdir, duration)
        return [(0.0, workdir / "seg_00000.mp4")]

    def fake_scan(client, segments, model, fps, log):
        seen["scan"] = (client, segments, model, fps)
        return [{"start": 10.0, "end": 14.0, "type": "save", "team": "불명", "note": "선방"}], \
            {"in": 600_000, "audio": 0, "out": 5000, "thoughts": 0, "calls": 7}

    monkeypatch.setattr(ts, "make_segments", fake_make)
    monkeypatch.setattr(ts, "scan_segments", fake_scan)
    monkeypatch.setattr(ts, "_client", lambda key: f"client:{key}")
    rec = ts.run_scan("game.mp4", tmp_path, duration=2003.2, api_key="k", model="gemini-3.1-flash-lite", fps=4)
    assert seen["make"] == ("game.mp4", tmp_path / "theme", 2003.2)
    assert seen["scan"][0] == "client:k" and seen["scan"][2:] == ("gemini-3.1-flash-lite", 4)
    assert rec["cost_usd"] == pytest.approx(0.1575)                     # 600k × $0.25 + 5k × $1.50 (/1M)
    assert (rec["model"], rec["fps"], rec["segments"], rec["error"]) == ("gemini-3.1-flash-lite", 4, 1, None)
    assert rec["failed_segments"] == [] and "failed" not in rec["usage"]
    assert rec["scenes"][0]["type"] == "save" and set(rec["seconds"]) == {"segments", "scan"}
    assert not (tmp_path / "theme").exists()                            # 사본은 지운다


def test_run_scan_removes_copies_even_when_scan_fails(tmp_path, monkeypatch):
    def fake_make(video, workdir, duration):
        workdir.mkdir(parents=True)
        return [(0.0, workdir / "seg_00000.mp4")]

    monkeypatch.setattr(ts, "make_segments", fake_make)
    monkeypatch.setattr(ts, "scan_segments", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    monkeypatch.setattr(ts, "_client", lambda key: None)
    with pytest.raises(RuntimeError, match="boom"):
        ts.run_scan("game.mp4", tmp_path, duration=600, api_key="k")
    assert not (tmp_path / "theme").exists()


# ─── plan_windows (7분 규칙) ─────────────────────────────────────────────────
def cand(peak, delta=10.0, kind="goal"):
    return {"peak": float(peak), "delta_db": delta, "type": kind}


def ai(start, end, kind="buildup", team="유니폼", note="전개"):
    return {"start": float(start), "end": float(end), "type": kind, "team": team, "note": note}


def plan(selected, scenes, duration=3000.0, limit=420.0):
    return ts.plan_windows(selected, scenes, duration, pre_sec=PRE, post_sec=POST, limit_sec=limit)


def spans(windows):
    return [(round(w["start"], 2), round(w["end"], 2), w["source"]) for w in windows]


def test_decibel_only_matches_get_merged_timeline():
    selected = [cand(100), cand(105), cand(400)]
    merged, _ = sh.get_merged_timeline(selected, PRE, POST)
    windows = plan(selected, [])
    assert [(w["start"], w["end"]) for w in windows] == [(m["start"], m["end"]) for m in merged] == \
        [(92.0, 110.0), (392.0, 405.0)]
    assert [w["cands"] for w in windows] == [m["cands"] for m in merged]
    assert {w["source"] for w in windows} == {"db"} and all(w["themes"] == [] for w in windows)


def test_overlapping_ai_build_up_pulls_the_decibel_clip_earlier():
    windows = plan([cand(100)], [ai(80, 90)])          # AI 창 [77, 93] ↔ 데시벨 [92, 105]
    assert spans(windows) == [(85.0, 105.0, "db+ai")]   # 최대 20초까지 앞당김
    assert windows[0]["themes"] == [{"type": "buildup", "team": "유니폼", "note": "전개", "start": 80.0, "end": 90.0}]
    assert spans(plan([cand(100)], [ai(88, 94)])) == [(85.0, 105.0, "db+ai")]   # 창 [85, 97] — 그 시작까지


def test_already_long_decibel_window_is_not_shortened():
    """★ 여러 후보가 합쳐져 20초가 넘는 구간은 줄이지 않는다(시제품 cap7은 줄였다)."""
    windows = plan([cand(100), cand(108)], [ai(70, 90)])     # 데시벨 [92, 113] = 21초
    assert spans(windows) == [(92.0, 113.0, "db+ai")]
    assert len(windows[0]["cands"]) == 2


def test_windows_that_meet_after_pulling_earlier_are_merged():
    windows = plan([cand(100), cand(116)], [ai(100, 106)])   # 데시벨 [92,105]·[108,121], AI 창 [97,109]
    assert spans(windows) == [(92.0, 121.0, "db+ai")]
    assert [c["peak"] for c in windows[0]["cands"]] == [100.0, 116.0]
    assert len(windows[0]["themes"]) == 1                    # 두 구간에 걸친 장면은 한 번만


def test_ai_pre_roll_never_pushes_a_decibel_scene_out():
    """앞당긴 만큼 한도를 넘으면 앞당기기를 되돌린다 — 데시벨 장면 13초 × 3 = 39초는 45초 안에 다 들어간다."""
    selected = [cand(100, 12.0), cand(400, 9.0), cand(700, 15.0)]
    pre_roll = [ai(80, 90), ai(380, 390), ai(680, 690)]          # 각 구간을 7초씩 앞당기면 60초
    assert spans(plan(selected, pre_roll, limit=60)) == [(85.0, 105.0, "db+ai"), (385.0, 405.0, "db+ai"),
                                                        (685.0, 705.0, "db+ai")]
    assert spans(plan(selected, pre_roll, limit=45)) == [(92.0, 105.0, "db"), (392.0, 405.0, "db"),
                                                        (692.0, 705.0, "db")]


def test_decibel_over_limit_drops_the_weakest_first_but_keeps_one():
    selected = [cand(100, 12.0), cand(400, 9.0), cand(700, 15.0)]   # 13초 × 3 = 39초
    assert spans(plan(selected, [], limit=30)) == [(92.0, 105.0, "db"), (692.0, 705.0, "db")]
    assert spans(plan(selected, [], limit=5)) == [(692.0, 705.0, "db")]   # 가장 센 하나는 남는다


AI_ONLY = [ai(300, 304, "buildup"), ai(305, 309, "defense"),   # 묶임 → [297, 312], n=2
           ai(500, 504, "combination"),                         # [497, 507]
           ai(600, 610, "save"),                                # [597, 613] 16초 → 가운데 15초
           ai(800, 804, "buildup")]                             # [797, 807]


def test_ai_only_scenes_are_grouped_trimmed_and_ranked():
    windows = plan([cand(100)], AI_ONLY)
    assert spans(windows) == [(92.0, 105.0, "db"), (297.0, 312.0, "ai"), (497.0, 507.0, "ai"),
                              (597.5, 612.5, "ai"), (797.0, 807.0, "ai")]
    group = windows[1]
    assert group["cands"] == [] and [t["type"] for t in group["themes"]] == ["buildup", "defense"]


def test_remaining_time_goes_to_multi_hit_then_type_then_earliest():
    # 13(데시벨) + 15(n=2) + 10(패스 조합) = 38 → 세이브(15)는 넘쳐 건너뛰고 다음 빌드업(10)은 들어간다
    assert spans(plan([cand(100)], AI_ONLY, limit=48)) == [
        (92.0, 105.0, "db"), (297.0, 312.0, "ai"), (497.0, 507.0, "ai"), (797.0, 807.0, "ai")]
    assert spans(plan([cand(100)], AI_ONLY, limit=30)) == [(92.0, 105.0, "db"), (297.0, 312.0, "ai")]
    same_kind = [ai(500, 504, "buildup"), ai(300, 304, "buildup")]             # 같은 종류 → 이른 것부터
    assert spans(plan([cand(100)], same_kind, limit=24)) == [(92.0, 105.0, "db"), (297.0, 307.0, "ai")]


def test_ai_only_window_overlapping_a_pulled_decibel_window_is_skipped():
    # 첫 장면 창 [77, 87]은 원래 데시벨 구간 [92, 105]와 안 겹치지만, 둘째 장면이 구간을 85초로 앞당겨 겹치게 된다
    windows = plan([cand(100)], [ai(80, 84, "combination"), ai(86, 95)])
    assert spans(windows) == [(85.0, 105.0, "db+ai")]


def test_windows_stay_inside_the_game():
    windows = plan([cand(998)], [ai(1, 3, "save"), ai(995, 999)], duration=1000.0)
    assert spans(windows) == [(0.0, 6.0, "ai"), (990.0, 1000.0, "db+ai")]


def test_unknown_duration_keeps_ai_scenes_too():
    """경기 길이를 모르면(0) 데시벨처럼 AI 장면도 자르지 않는다 — 전부 버리지 않는다."""
    assert spans(plan([cand(100)], [ai(500, 504, "save")], duration=0)) == [(92.0, 105.0, "db"),
                                                                          (497.0, 507.0, "ai")]


def test_same_span_scenes_keep_a_stable_theme_order():
    both = [ai(300, 304, team="조끼", note="b"), ai(300, 304, team="유니폼", note="a")]
    first = plan([cand(100)], both)
    again = plan([cand(100)], list(reversed(both)))
    assert [t["team"] for t in first[1]["themes"]] == [t["team"] for t in again[1]["themes"]]


def test_plan_is_deterministic():
    selected = [cand(p, d) for p, d in FIXTURE_SELECTED()]
    scenes = [dict(s) for s in FIXTURE["scenes"]]
    first = plan(selected, scenes, FIXTURE["duration"])
    shuffled = scenes[:]
    random.Random(7).shuffle(shuffled)
    again = plan(list(reversed(selected)), shuffled, FIXTURE["duration"])
    assert spans(first) == spans(again)
    assert [w["themes"] for w in first] == [w["themes"] for w in again]


def FIXTURE_SELECTED():
    return [(c["peak"], c["delta_db"]) for c in FIXTURE["selected"]]


def test_0906_fixture_fills_seven_minutes():
    """9/6 경기(채택 20개 + Lite 테마 57개) — 러너 설정(앞 8초·뒤 5초)의 결과를 고정한다."""
    selected = [dict(c) for c in FIXTURE["selected"]]
    windows = plan(selected, FIXTURE["scenes"], FIXTURE["duration"])
    n = ts.summarize(windows)
    assert (len(windows), n["db"], n["db+ai"], n["ai"]) == (29, 7, 13, 9)
    assert 410 < n["seconds"] <= 420
    peaks = sorted(c["peak"] for w in windows for c in w["cands"])
    assert peaks == sorted(c["peak"] for c in FIXTURE["selected"])       # 데시벨 장면은 모두 들어간다
    assert all(w["start"] < w["end"] for w in windows)
    assert all(a["end"] <= b["start"] for a, b in zip(windows, windows[1:]))   # 겹치지 않고 시작순
    assert all(w["end"] - w["start"] <= ts.AI_CLIP_MAX for w in windows if w["source"] == "ai")


def test_0906_fixture_reproduces_the_approved_prototype():
    """시제품(cap7.py, T7)은 PC 앱 설정(앞뒤 8초)으로 만들었다 — 같은 설정이면 사용자가 확정한 합본과 같다."""
    windows = ts.plan_windows([dict(c) for c in FIXTURE["selected"]], FIXTURE["scenes"], FIXTURE["duration"],
                              pre_sec=8.0, post_sec=8.0)
    n = ts.summarize(windows)
    assert (len(windows), n["db"], n["db+ai"], n["ai"]) == (25, 6, 14, 5)
    assert ts.mmss(n["seconds"]) == "06:58"


def test_summarize_counts_sources():
    windows = [{"start": 0, "end": 10, "source": "db"}, {"start": 20, "end": 35, "source": "ai"},
               {"start": 40, "end": 60, "source": "db+ai"}, {"start": 70, "end": 75}]
    assert ts.summarize(windows) == {"db": 2, "db+ai": 1, "ai": 1, "seconds": 50}
