"""회원 골 판독 — 짧은 영상 만들기·보내기와 YouTube 구간 정보(kaggle_runner/judging.py). 이 PC의 가짜 서버와 주고받는다."""

import json
import shutil
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from test_inbox_runner import Harness
from test_publish import YT, analyzed, publish_request

import youtube_uploader as yt_up
from kaggle_runner import judging as jd

D, KEY = "2026-09-27", "test-key-do-not-log"
TEXT = "\n".join(["축구 하이라이트 — x", "", "슈팅 장면", "0:07 슈팅 #1  (원본 1:40)", "0:12 슈팅 #2  (원본 1:45)",
                  "0:35 슈팅 #3  (원본 6:40)", "0:55 슈팅 #4  (원본 75:03)", "", "---", "끝"])


def scene(sid, side=None, goal=True):
    return {"id": sid, "goal": goal, "side": side}


def test_description_marks_goals_and_is_repeatable():
    scenes = [scene(100, "한울타리"), scene(400, goal=False), scene(4503, "상대팀")]
    out = jd.judged_description(TEXT, scenes)
    assert out.split("\n")[2:6] == ["골·슈팅 장면", "0:07 골 #1 — 한울타리  (원본 1:40)", "0:35 슈팅 #1  (원본 6:40)",
                                    "0:55 골 #2 — 상대팀  (원본 75:03)"]      # 1:45는 1:40과 한 장면이라 뺀다
    assert jd.judged_description(out, scenes) == out
    back = jd.judged_description(out, [scene(100, goal=False), scene(400, goal=False), scene(4503, goal=False)])
    assert "골" not in back and "슈팅 #3" in back
    assert jd.judged_description(TEXT, [scene(100, goal=False)]) == TEXT
    assert jd.judged_description("직접 쓴 글\n0:07 멋진 골", scenes) == "직접 쓴 글\n0:07 멋진 골"
    assert "0:07 골 #1  (원본 1:40)" in jd.judged_description(TEXT, [scene(100)])      # 청백전은 팀을 적지 않는다


@pytest.mark.parametrize("url", ["https://youtu.be/abcdefghi-1", "https://www.youtube.com/watch?v=abcdefghi-1&t=3",
                                 "https://youtube.com/shorts/abcdefghi-1"])
def test_video_id(url):
    assert yt_up.video_id_of(url) == "abcdefghi-1"


def test_video_id_rejects_others():
    with pytest.raises(ValueError):
        yt_up.video_id_of("https://youtu.be/x")


def test_snippet_edit_keeps_the_title_and_skips_when_same(monkeypatch):
    sent = []

    class Call:
        def __init__(self, out): self.out = out
        def execute(self): return self.out

    class Videos:
        def list(self, **k): return Call({"items": [{"snippet": {"title": "제목", "description": "a", "categoryId": "17", "tags": ["t"]}}]})

        def update(self, part, body):
            sent.append(body["snippet"])
            return Call({})
    monkeypatch.setattr("googleapiclient.discovery.build", lambda *a, **k: type("Y", (), {"videos": lambda self: Videos()})())
    monkeypatch.setattr(yt_up, "_get_credentials", lambda: object())
    yt_up.update_video_snippet("v", edit=lambda d: d)
    assert sent == []
    yt_up.update_video_snippet("v", edit=lambda d: d + "b")
    assert sent == [{"title": "제목", "description": "ab", "categoryId": "17", "tags": ["t"]}]


class Site:
    """경기 하나를 기억하는 가짜 사이트. scenes를 받으면 골 장면의 영상을 달라고 한다."""

    def __init__(self):
        self.match, self.clips, self.done, self.youtube, self.keys, self.clip_status = None, {}, [], None, set(), 200
        site = self

        class Handler(BaseHTTPRequestHandler):
            def reply(self, code, body):
                raw = json.dumps(body).encode()
                self.send_response(code)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):
                site.keys.add(self.headers.get("x-hl-key"))
                m = site.match
                want = [s["id"] for s in m["scenes"] if s["ai"] == "goal" and s["id"] not in site.clips] if m else []
                self.reply(200, {"matches": [{"id": 7, "date": m["date"], "label": m["label"], "clips": want,
                                              "youtube": site.youtube}] if m and (want or site.youtube) else []})

            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                if self.path == "/api/matches/video":
                    site.match = json.loads(body)
                elif self.path.endswith("/clip"):
                    if site.clip_status == 200:
                        site.clips[int(self.path.split("/")[-2])] = (body, self.headers["Content-Type"])
                    return self.reply(site.clip_status, {})
                elif self.path == "/api/matches/7/judge":
                    site.done.append(json.loads(body)["sig"])
                    site.youtube = None
                self.reply(200, {"ok": True, "id": 7})

            def log_message(self, *a):
                pass
        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()


@pytest.fixture
def site(monkeypatch):
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    s = Site()
    yield s
    s.server.shutdown()
    s.server.server_close()


def fake_cut(monkeypatch):
    monkeypatch.setattr(jd, "cut", lambda video, sid, out: (out.write_bytes(b"clip%d" % sid), out)[1])


def judge_files(h):
    return [n for n in h.files("clips") if "_j" in n]


def test_reviewed_game_keeps_clips_in_drive_until_it_is_published(tmp_path, monkeypatch, site):
    fake_cut(monkeypatch)
    YT(monkeypatch)
    h = analyzed(tmp_path, monkeypatch, platform_url=site.url, platform_key=KEY)
    assert judge_files(h) == [f"{D}-1경기_j100.mp4", f"{D}-1경기_j400.mp4"] and site.clips == {}
    publish_request(h, tag_source="auto")
    h.run()
    assert site.clips == {100: (b"clip100", "video/mp4"), 400: (b"clip400", "video/mp4")}
    assert judge_files(h) == [] and site.keys == {KEY}
    assert len([n for n in h.files("clips") if "_c" in n]) >= 2           # 하이라이트 클립은 건드리지 않는다
    assert KEY not in "\n".join(h.logs)


def test_clip_failure_keeps_the_file_and_the_game_goes_on(tmp_path, monkeypatch, site):
    fake_cut(monkeypatch)
    site.clip_status = 507
    h = Harness(tmp_path, monkeypatch, platform_url=site.url, platform_key=KEY)
    h.add("g.mp4", 1500, start_min=0)
    h.run()
    assert len(h.published) == 1 and len(judge_files(h)) == 2
    site.clip_status = 200
    h.run()
    assert sorted(site.clips) == [100, 400] and judge_files(h) == []


def test_cut_failure_and_old_site_do_not_stop_the_game(tmp_path, monkeypatch):
    monkeypatch.setattr(jd, "cut", lambda *a: (_ for _ in ()).throw(RuntimeError("ffmpeg")))
    h = Harness(tmp_path, monkeypatch, platform_url="http://127.0.0.1:9", platform_key=KEY)
    h.add("g.mp4", 1500, start_min=0)
    h.run()
    assert len(h.published) == 1 and judge_files(h) == []


def test_off_without_a_site(tmp_path, monkeypatch):
    monkeypatch.setattr(jd, "cut", lambda *a: pytest.fail("만들면 안 된다"))
    h = Harness(tmp_path, monkeypatch)
    h.add("g.mp4", 1500, start_min=0)
    h.run()
    assert judge_files(h) == []


def test_youtube_is_updated_once_and_retried_after_a_failure(tmp_path, monkeypatch, site):
    fake_cut(monkeypatch)
    h = Harness(tmp_path, monkeypatch, platform_url=site.url, platform_key=KEY)
    h.add("g.mp4", 1500, start_min=0)
    h.run()
    site.youtube = {"url": "https://youtu.be/abcdefghijk", "sig": "100:0", "scenes": [scene(100, "한울타리"), scene(400, goal=False)]}
    calls = []

    def fail(*a, **k):
        calls.append(a)
        raise RuntimeError("quota")
    monkeypatch.setattr(yt_up, "update_video_snippet", fail)
    h.run()
    assert len(calls) == 2 and site.done == []
    texts = []
    monkeypatch.setattr(yt_up, "update_video_snippet", lambda vid, edit: texts.append((vid, edit(TEXT))))
    h.run()
    assert site.done == ["100:0"] and len(texts) == 1 and texts[0][0] == "abcdefghijk" and "골 #1 — 한울타리" in texts[0][1]


def test_old_leftovers_are_trashed(tmp_path, monkeypatch, site):
    h = Harness(tmp_path, monkeypatch, platform_url=site.url, platform_key=KEY)
    folder = h.root / jd_folder()
    for name in ("2026-08-01-1경기_j9.mp4", "2026-09-20-1경기_j9.mp4", "2026-08-01-1경기_c01.mp4"):
        (folder / name).write_bytes(b"x")
    h.run()
    assert h.files("clips") == ["2026-08-01-1경기_c01.mp4", "2026-09-20-1경기_j9.mp4"]


def jd_folder():
    from kaggle_runner.stores import FOLDERS
    return FOLDERS["clips"]


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg 없음")
def test_real_cut_is_small_silent_and_540p(tmp_path):
    src = tmp_path / "s.mp4"
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=s=1280x720:d=30:r=30", "-f", "lavfi", "-i",
                    "sine=d=30", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(src)], check=True)
    out = jd.cut(src, 10, tmp_path / "o.mp4")
    info = json.loads(subprocess.run(["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(out)],
                                     capture_output=True, check=True, text=True).stdout)
    assert [(s["codec_type"], s["height"]) for s in info["streams"]] == [("video", 540)]
    assert abs(float(info["format"]["duration"]) - 18) < 0.2 and out.stat().st_size < 5_000_000
