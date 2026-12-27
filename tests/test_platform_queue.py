"""경기 기록 사이트로 원본(Drive) 링크 보내기와 못 보낸 것 다시 보내기 — 이 PC에 띄운 가짜 서버와 실제 HTTP로 주고받는다."""

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from test_inbox_runner import Harness
from test_publish import YT, analyzed, games, late_tag, publish_request

from kaggle_runner.platform_sync import ENDPOINT, FLOW_ENDPOINT, QUEUE_FILE, PlatformSync, drive_links

D = "2026-09-27"
KEY = "test-key-do-not-log"
DRIVE = "https://drive.google.com/file/d/abc_1-2/view?usp=sharing"


class FakeSite:
    """받은 요청을 기록하고, statuses에 정해 둔 답을 앞에서부터 준다(비면 200)."""

    def __init__(self):
        self.bodies, self.keys, self.paths, self.statuses = [], [], [], []
        self.notes, self.notes_status = [], 200        # 「확인할 일」은 링크와 따로 모은다
        site = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if self.path == FLOW_ENDPOINT:
                    site.notes.append((body, self.headers.get("x-hl-key")))
                    self.send_response(site.notes_status)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                site.bodies.append(body)
                site.keys.append(self.headers.get("x-hl-key"))
                site.paths.append(self.path)
                self.send_response(site.statuses.pop(0) if site.statuses else 200)
                self.send_header("Location", "/elsewhere")
                self.send_header("Content-Length", "11")
                self.end_headers()
                self.wfile.write(b'{"ok":true}')

            def log_message(self, *args):
                pass

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        self.thread.start()

    def close(self):
        if self.thread.is_alive():
            self.server.shutdown()
            self.thread.join()
            self.server.server_close()


@pytest.fixture
def site(monkeypatch):
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    s = FakeSite()
    yield s
    s.close()


def direct(tmp_path, monkeypatch, site, **settings):
    h = Harness(tmp_path, monkeypatch, platform_url=site.url, platform_key=KEY, **settings)
    h.store.share = lambda file_id, key: DRIVE
    h.add("g.mp4", 1500, start_min=0)
    return h


def queue(h):
    return (h.store.read_json(QUEUE_FILE) or {}).get("items")


def day_game(h):
    return h.store.read_json(f"day_{D}.json")["games"][0]


def assert_no_secrets(h):
    text = "\n".join(h.logs) + json.dumps(h.notes, ensure_ascii=False) + json.dumps(queue(h) or [])
    assert KEY not in text
    # 사이트 주소는 BAND 글의 하이라이트 화면 안내에만 나온다(공개 주소)
    assert "127.0.0.1" not in text.replace(f"{h.settings.platform_url}/#video", "")


# ─── 성공 / 드라이브 링크 없음 ───────────────────────────────────────────────
def test_direct_publish_sends_the_shared_original(tmp_path, monkeypatch, site):
    h = direct(tmp_path, monkeypatch, site)
    h.run()
    assert site.bodies == [{"date": D, "label": 1, "url": "https://youtu.be/1경기", "title": f"{D}-1경기", "drive": DRIVE,
                            "scenes": [{"id": 100, "t": 0, "ai": "goal"}, {"id": 400, "t": 13, "ai": "goal"}]}]
    assert (site.paths, site.keys) == ([ENDPOINT], [KEY])
    h.run()
    assert len(site.bodies) == 1 and queue(h) is None              # 다시 보내지 않고 대기열도 안 만든다
    assert_no_secrets(h)


def test_reviewed_publish_and_late_tag_send_the_shared_original(tmp_path, monkeypatch, site):
    YT(monkeypatch)
    h = analyzed(tmp_path, monkeypatch, platform_url=site.url, platform_key=KEY)
    h.store.share = lambda file_id, key: DRIVE
    publish_request(h, tag_source="auto")
    h.run()
    late_tag(h, kind="opponent", opponent="OO FC")
    h.run()
    assert [b["drive"] for b in site.bodies] == [DRIVE, DRIVE]
    assert site.bodies[1]["opponent"] == "OO FC"


def test_no_drive_field_when_originals_are_not_shared(tmp_path, monkeypatch, site):
    h = direct(tmp_path, monkeypatch, site, share_originals=False)
    h.run()
    [body] = site.bodies
    assert "drive" not in body and body["url"] == "https://youtu.be/1경기"


def test_drive_links():
    assert drive_links(["C:/local.mp4", DRIVE, DRIVE + "2"]) == [DRIVE, DRIVE + "2"]
    assert drive_links(["C:/local.mp4"]) == [] and drive_links(None) == []


def test_split_game_sends_every_original_and_the_band_post_links_the_site(tmp_path, monkeypatch, site):
    h = Harness(tmp_path, monkeypatch, platform_url=site.url, platform_key=KEY)
    h.store.share = lambda file_id, key: DRIVE + ("&p=1" if "원본1" in file_id else "&p=2")
    h.add("p1.mp4", 1800, start_min=0)
    h.add("p2.mp4", 600, start_min=30)
    h.run()
    [body] = site.bodies
    assert body["drive"] == DRIVE + "&p=1" and body["drives"] == [DRIVE + "&p=1", DRIVE + "&p=2"]
    assert "drive.google.com" not in h.notes[0]["message"] and h.notes[0]["message"].endswith(f"{site.url}/#video")


# ─── 처리 상태 화면의 「확인할 일」 ───────────────────────────────────────────
def test_notes_go_to_the_site_and_an_empty_list_clears_old_ones(tmp_path, monkeypatch, site):
    h = direct(tmp_path, monkeypatch, site)
    h.run()
    assert site.notes == [({"notes": []}, KEY)]
    h.run()
    assert len(site.notes) == 1                                    # 한 일이 없으면 보내지 않는다


def test_notes_failure_does_not_touch_the_publish(tmp_path, monkeypatch, site):
    h = direct(tmp_path, monkeypatch, site)
    site.statuses, site.notes_status = [500, 500], 503
    h.run()
    [(body, _)] = site.notes
    assert "한울타리 경기 기록에 링크를 붙이지 못했습니다" in body["notes"][0]
    assert day_game(h)["yt_url"] == "https://youtu.be/1경기" and len(h.notes) == 2
    assert_no_secrets(h)


# ─── 서버 오류 → 다시 보내기 ─────────────────────────────────────────────────
def test_server_error_keeps_the_publish_and_the_next_run_resends(tmp_path, monkeypatch, site):
    h = direct(tmp_path, monkeypatch, site)
    site.statuses = [500, 500]                                     # 게시 직후 + 실행 끝
    h.run()
    assert day_game(h)["yt_url"] == "https://youtu.be/1경기" and h.files("done") and not h.files("failed")
    [item] = queue(h)
    assert item["body"] == site.bodies[0] and "HTTP 500" in item["error"]
    check, post = h.notes
    assert "https://youtu.be/1경기" in post["message"] and "※ 1경기: 한울타리 경기 기록에" in check["message"]
    assert (check["tags"], post["tags"]) == (["warning"], ["soccer"])
    assert_no_secrets(h)

    h.run()                                                        # 새 영상이 없어도 남은 것을 보낸다
    assert len(site.bodies) == 3 and site.bodies[2] == site.bodies[0]
    assert queue(h) == [] and len(h.published) == 1 and len(h.notes) == 2


def test_retry_at_the_end_of_the_run_leaves_no_warning(tmp_path, monkeypatch, site):
    h = direct(tmp_path, monkeypatch, site)
    site.statuses = [503]
    h.run()
    assert len(site.bodies) == 2 and queue(h) == [] and "경기 기록" not in h.notes[0]["message"]


def test_reviewed_publish_stays_published_on_server_error(tmp_path, monkeypatch, site):
    yt = YT(monkeypatch)
    h = analyzed(tmp_path, monkeypatch, platform_url=site.url, platform_key=KEY)
    site.statuses = [500, 500]
    publish_request(h)
    h.run()
    assert (games(h)["status"], games(h)["yt_url"]) == ("published", "https://youtu.be/VID1")
    assert len(yt.uploads) == 1 and len(queue(h)) == 1


def test_unreachable_site_is_queued_without_leaking_the_address(tmp_path, monkeypatch, site):
    h = direct(tmp_path, monkeypatch, site)
    site.close()
    h.run()
    assert day_game(h)["yt_url"] and len(queue(h)) == 1
    assert "연결하지 못했습니다" in h.notes[0]["message"]
    assert_no_secrets(h)


def test_link_is_still_sent_when_handling_the_original_fails(tmp_path, monkeypatch, site):
    h = direct(tmp_path, monkeypatch, site)

    def boom(*a):
        raise RuntimeError("원본 처리 실패(시험)")

    monkeypatch.setattr("kaggle_runner.inbox_runner.InboxRunner.shared_original_links", boom)
    h.run()
    [body] = site.bodies
    assert body["url"] == "https://youtu.be/1경기" and "drive" not in body


def test_queue_problems_never_stop_the_run(tmp_path, monkeypatch, site):
    h = direct(tmp_path, monkeypatch, site)
    (h.root / "_state" / QUEUE_FILE).write_text("{ 깨진 JSON", encoding="utf-8")
    site.statuses = [500]
    h.run()
    assert day_game(h)["yt_url"] and h.files("done") and not h.files("failed")


def test_newer_content_replaces_the_queued_one(tmp_path, site):
    from kaggle_runner.stores import LocalStore
    store = LocalStore(tmp_path)
    ps = PlatformSync(site.url, KEY, log=lambda m: None, store=store)
    site.statuses = [500, 500, 302]
    ps.send(D, "1경기", "https://youtu.be/a", "옛 제목")
    ps.send(D, "2경기", "https://youtu.be/b")
    ps.send(D, "1경기", "https://youtu.be/a", "새 제목")            # 302도 실패 — 따라가지 않는다
    assert [i["body"].get("title") for i in store.read_json(QUEUE_FILE)["items"]] == [None, "새 제목"]
    ps.send(D, "1경기", "https://youtu.be/a", "더 새 제목")          # 이건 성공
    assert ps.flush() == []
    assert site.bodies[-1]["label"] == 2 and set(site.paths) == {ENDPOINT}   # 1경기의 옛 내용은 다시 안 보낸다


def test_flush_stops_waiting_when_the_site_is_down(tmp_path):
    from kaggle_runner.stores import LocalStore
    store, calls = LocalStore(tmp_path), []

    def down(*a, **kw):
        calls.append(1)
        raise ConnectionError("down")

    ps = PlatformSync("https://x.example.com", KEY, post=down, log=lambda m: None, store=store)
    for n in (1, 2, 3):
        ps.send(D, n, f"https://youtu.be/{n}")
    calls.clear()
    assert len(ps.flush()) == 3 and len(calls) == 1
