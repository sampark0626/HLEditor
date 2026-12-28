"""골 재판독(goal_check.py) — 가짜 클라이언트로 시험한다. 실제 호출·비용은 없다."""

import threading
from types import SimpleNamespace as NS

import pytest

from kaggle_runner import goal_check as gc
from kaggle_runner import inbox_runner as ir
from kaggle_runner import publish as pub
from tests.test_inbox_runner import Harness


class FakeClient:
    """answers: 올린 파일 이름(goal000.mp4) → 응답 글이나 예외 목록(마지막 것을 되풀이한다)."""

    def __init__(self, answers):
        self.answers, self.calls, self.deleted, self.lock = answers, [], [], threading.Lock()
        self.files = NS(upload=lambda file: NS(name=file.replace("\\", "/").rsplit("/", 1)[-1], state=NS(name="ACTIVE")),
                        delete=lambda name: self.deleted.append(name))
        self.models = NS(generate_content=self._generate)

    def _generate(self, model, contents, config):
        name = contents[0].name
        with self.lock:
            self.calls.append((name, model))
            queue = self.answers[name]
            answer = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(answer, Exception):
            raise answer
        return NS(text=answer, usage_metadata=NS(prompt_token_count=1000, candidates_token_count=40, thoughts_token_count=60))


@pytest.fixture(autouse=True)
def _no_ffmpeg(monkeypatch):
    monkeypatch.setattr(gc, "cut_clip", lambda video, peak, out: out.write_bytes(b"x") and out)
    monkeypatch.setattr(gc.time, "sleep", lambda s: None)


def cands(*kinds):
    return [{"peak": 100.0 * (i + 1), "type": k, "confidence": 0.9} for i, k in enumerate(kinds)]


@pytest.mark.parametrize("kind,check,final", [
    ("goal", "goal", "goal"), ("goal", "no_goal", "shot"), ("goal", "unsure", "goal"), ("goal", None, "goal"),
    ("shot", "goal", "goal"), ("save", "goal", "goal"), ("shot", "no_goal", "shot"), ("save", "unsure", "save"),
    ("attack", "goal", "attack"), (None, None, "")])
def test_final_kind(kind, check, final):
    assert gc.final_kind({"type": kind, "goal_check": check}) == final


def test_recheck_asks_only_goal_shot_save_and_keeps_the_first_verdict(tmp_path):
    cs = cands("goal", "attack", "shot", "save")
    client = FakeClient({"goal000.mp4": ['{"verdict":"no_goal"}'], "goal001.mp4": ['[{"verdict":"goal"}]'], "goal002.mp4": ["글"]})
    info = gc.recheck("v.mp4", tmp_path, cs, "k", client=client)
    assert [c.get("goal_check") for c in cs] == ["no_goal", None, "goal", "unsure"]
    assert [c["type"] for c in cs] == ["goal", "attack", "shot", "save"]
    assert (info["scenes"], info["goal"], info["no_goal"], info["unsure"], info["errors"]) == (3, 1, 1, 1, 0)
    assert info["cost_usd"] == pytest.approx(3 * (1000 * 1.5 + 100 * 7.5) / 1e6, abs=1e-4)
    assert sorted(client.deleted) == ["goal000.mp4", "goal001.mp4", "goal002.mp4"]
    assert not list((tmp_path / "goal_check").iterdir())


def test_transient_errors_are_retried_and_a_failed_scene_does_not_stop_the_rest(tmp_path):
    cs = cands("goal", "goal")
    client = FakeClient({"goal000.mp4": [RuntimeError("503 UNAVAILABLE"), '{"verdict":"goal"}'],
                         "goal001.mp4": [RuntimeError("400 INVALID_ARGUMENT")]})
    logs = []
    info = gc.recheck("v.mp4", tmp_path, cs, "k", client=client, log=logs.append)
    assert cs[0]["goal_check"] == "goal" and "goal_check" not in cs[1]
    assert info["errors"] == 1 and len(logs) == 1 and len(client.calls) == 3


def test_billing_error_stops_asking(tmp_path, monkeypatch):
    monkeypatch.setattr(gc, "WORKERS", 1)
    cs = cands(*["goal"] * 5)
    client = FakeClient({f"goal{i:03d}.mp4": [RuntimeError("402 credits are depleted")] for i in range(5)})
    info = gc.recheck("v.mp4", tmp_path, cs, "k", client=client, log=lambda m: None)
    assert len(client.calls) == 1 and info["errors"] == 5


def test_scene_limit_and_client_failure(tmp_path, monkeypatch):
    monkeypatch.setattr(gc, "MAX_SCENES", 2)
    client = FakeClient({f"goal{i:03d}.mp4": ['{"verdict":"goal"}'] for i in range(5)})
    assert gc.recheck("v.mp4", tmp_path, cands(*["goal"] * 5), "k", client=client)["scenes"] == 2
    monkeypatch.setattr(gc, "make_client", lambda key: (_ for _ in ()).throw(ImportError("genai")))
    assert gc.recheck("v.mp4", tmp_path, cands("goal"), "k", log=lambda m: None)["errors"] == 1


def test_scenes_for_the_site_use_the_recheck():
    clips = [{"src_start": 92.0, "dur": 13.0, "cands": [{"peak": 100.0, "type": "goal", "goal_check": "no_goal"}]},
             {"src_start": 392.0, "dur": 13.0, "cands": [{"peak": 400.0, "type": "shot", "goal_check": "goal"}]}]
    assert [s["ai"] for s in pub.scenes_from_clips(clips, 8.0)] == ["shot", "goal"]


def test_runner_sends_rechecked_scenes_and_saves_the_summary(tmp_path, monkeypatch):
    h = Harness(tmp_path, monkeypatch, goal_check_model="m", platform_url="https://s.example", platform_key="pk")
    seen, sent = [], []

    def fake(video, workdir, selected, key, model, log):
        seen.append((len(selected), key, model))
        selected[0]["goal_check"] = "no_goal"
        return {"model": model, "cost_usd": 0.05}
    monkeypatch.setattr(ir.goal_check, "recheck", fake)
    monkeypatch.setattr(ir.PlatformSync, "send", lambda self, *a, scenes=None, **k: sent.append(scenes))
    h.add("a.mp4", 1500, start_min=0)
    h.run()
    assert seen == [(2, "k", "m")]
    assert [s["ai"] for s in sent[0]] == ["shot", "goal"]
    saved = next(p for p in tmp_path.rglob("results_*.json")).read_text(encoding="utf-8")
    assert '"goal_check": "no_goal"' in saved and '"cost_usd": 0.05' in saved


def test_setting_default_off_and_custom():
    args = NS(**{k: None for k in ("settle_sec", "wait_part_min", "linger_min", "min_game_sec", "max_segments", "local_inbox")},
              **{k: False for k in ("dry_run", "no_vision", "once", "clips", "review", "theme", "no_field_end")})
    model = lambda **s: ir.settings_from({"GEMINI_API_KEY": "k", **s}, args).goal_check_model  # noqa: E731
    assert (model(), model(GOAL_CHECK_MODEL="0"), model(GOAL_CHECK_MODEL=" x ")) == (gc.MODEL, "", "x")
