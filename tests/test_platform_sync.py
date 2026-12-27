"""한울타리 경기 기록 사이트에 하이라이트 링크 보내기 — kaggle_runner.platform_sync + 러너·게시 단계 연결."""

import json

import requests
from test_inbox_runner import Harness
from test_publish import analyzed, games, late_tag, publish_request

from kaggle_runner.platform_sync import ENDPOINT, PlatformSync, label_number

URL = "https://hanultari.example.com"


class _Resp:
    def __init__(self, code):
        self.status_code = code


class Site:
    """requests.post를 가짜로 — 받은 요청을 모은다."""

    def __init__(self, monkeypatch, code=200, error=None):
        self.calls, self.code, self.error = [], code, error
        monkeypatch.setattr(requests, "post", self.post)

    def post(self, url, data=None, headers=None, timeout=None, **kw):
        if not url.endswith(ENDPOINT):          # ntfy 등 다른 요청은 흘려보낸다
            return _Resp(200)
        if self.error:
            raise self.error
        self.calls.append({"url": url, "body": json.loads(data.decode("utf-8")), "headers": headers})
        return _Resp(self.code)


def test_label_number():
    assert label_number("1경기") == 1
    assert label_number("12경기") == 12
    assert label_number(3) == 3
    assert label_number("경기") is None


def test_off_without_url_or_key(monkeypatch):
    site = Site(monkeypatch)
    assert PlatformSync("", "k").send("2026-12-14", "1경기", "https://youtu.be/a") is None
    assert PlatformSync(URL, "").send("2026-12-14", "1경기", "https://youtu.be/a") is None
    assert site.calls == []


def test_sends_date_number_url_and_key(monkeypatch):
    site = Site(monkeypatch)
    logs = []
    ps = PlatformSync(URL + "/", "secret-key", log=logs.append)
    assert ps.send("2026-12-14", "2경기", "https://youtu.be/abc", "2026-12-14-2경기-성수FC",
                   kind="opponent", opponent="성수FC") is True
    (call,) = site.calls
    assert call["url"] == URL + ENDPOINT
    assert call["headers"]["x-hl-key"] == "secret-key"
    assert call["body"] == {"date": "2026-12-14", "label": 2, "url": "https://youtu.be/abc",
                            "title": "2026-12-14-2경기-성수FC", "kind": "opponent", "opponent": "성수FC"}
    assert not any("secret-key" in m for m in logs)


def test_scrimmage_sends_no_opponent_and_untagged_sends_no_kind(monkeypatch):
    site = Site(monkeypatch)
    ps = PlatformSync(URL, "k", log=lambda m: None)
    ps.send("2026-12-14", "1경기", "https://youtu.be/a", kind="scrimmage", opponent="무시")
    ps.send("2026-12-14", "2경기", "https://youtu.be/b")
    assert "opponent" not in site.calls[0]["body"] and site.calls[0]["body"]["kind"] == "scrimmage"
    assert "kind" not in site.calls[1]["body"]


def test_failure_is_logged_not_raised(monkeypatch):
    logs = []
    Site(monkeypatch, code=503)
    assert PlatformSync(URL, "k", log=logs.append).send("2026-12-14", "1경기", "https://youtu.be/a") is False
    Site(monkeypatch, error=requests.ConnectionError("down"))
    assert PlatformSync(URL, "k", log=logs.append).send("2026-12-14", "1경기", "https://youtu.be/a") is False
    assert any("HTTP 503" in m for m in logs) and any("ConnectionError" in m for m in logs)


def test_dry_run_and_dryrun_urls_send_nothing(monkeypatch):
    site = Site(monkeypatch)
    ps = PlatformSync(URL, "k", dry_run=True, log=lambda m: None)
    assert ps.send("2026-12-14", "1경기", "https://youtu.be/a") is True
    assert PlatformSync(URL, "k").send("2026-12-14", "1경기", "https://youtu.be/DRYRUN-x") is None
    assert site.calls == [] and ps.sent[0]["label"] == 1


def test_runner_sends_link_after_youtube_upload(tmp_path, monkeypatch):
    site = Site(monkeypatch)
    h = Harness(tmp_path, monkeypatch, platform_url=URL, platform_key="k")
    h.add("g.mp4", 1500, start_min=0)
    h.run()
    assert [c["body"] for c in site.calls] == [
        {"date": "2026-09-27", "label": 1, "url": "https://youtu.be/1경기", "title": "2026-09-27-1경기",
         "scenes": [{"id": 100, "t": 0, "ai": "goal"}, {"id": 400, "t": 13, "ai": "goal"}]}]


def test_runner_keeps_going_when_site_is_down(tmp_path, monkeypatch):
    Site(monkeypatch, error=requests.ConnectionError("down"))
    h = Harness(tmp_path, monkeypatch, platform_url=URL, platform_key="k")
    h.add("g.mp4", 1500, start_min=0)
    h.run()
    assert h.store.read_json("day_2026-09-27.json")["games"][0]["yt_url"] == "https://youtu.be/1경기"
    assert h.files("done")                                  # 원본도 평소처럼 03_done으로


def test_runner_without_settings_sends_nothing(tmp_path, monkeypatch):
    site = Site(monkeypatch)
    h = Harness(tmp_path, monkeypatch)
    h.add("g.mp4", 1500, start_min=0)
    h.run()
    assert site.calls == []


def test_review_publish_and_late_tag_send_kind_and_opponent(tmp_path, monkeypatch):
    from test_publish import YT
    YT(monkeypatch)
    site = Site(monkeypatch)
    h = analyzed(tmp_path, monkeypatch, platform_url=URL, platform_key="k")
    assert site.calls == []                                  # 검토 모드: 분석 단계에선 올리지 않으니 안 보낸다
    publish_request(h, tag_source="auto")
    h.run()
    assert games(h)["status"] == "auto_published"
    assert site.calls[-1]["body"] == {"date": "2026-09-27", "label": 1, "url": "https://youtu.be/VID1",
                                      "title": "2026-09-27-1경기",
                                      "scenes": [{"id": 100, "t": 0, "ai": "goal"}, {"id": 400, "t": 13, "ai": "goal"}]}
    late_tag(h, kind="opponent", opponent="OO FC")
    h.run()
    assert site.calls[-1]["body"]["kind"] == "opponent" and site.calls[-1]["body"]["opponent"] == "OO FC"
    assert "scenes" not in site.calls[-1]["body"]            # 제목만 바뀐 것 — 사이트가 전에 받은 장면을 지킨다


def test_runner_reads_drive_state_file_when_secrets_are_empty(tmp_path, monkeypatch):
    site = Site(monkeypatch)
    h = Harness(tmp_path, monkeypatch)
    h.store.write_json("platform.json", {"url": URL, "key": "drive-key"})
    h.add("g.mp4", 1500, start_min=0)
    h.run()
    (call,) = site.calls
    assert call["headers"]["x-hl-key"] == "drive-key" and call["body"]["label"] == 1


def test_secrets_win_over_drive_state_file(tmp_path, monkeypatch):
    site = Site(monkeypatch)
    h = Harness(tmp_path, monkeypatch, platform_url=URL, platform_key="secret-key")
    h.store.write_json("platform.json", {"url": "https://other.example.com", "key": "drive-key"})
    h.add("g.mp4", 1500, start_min=0)
    h.run()
    assert site.calls[0]["headers"]["x-hl-key"] == "secret-key" and site.calls[0]["url"].startswith(URL)


def test_unreadable_drive_state_file_turns_sync_off_but_keeps_running(tmp_path, monkeypatch):
    site = Site(monkeypatch)
    h = Harness(tmp_path, monkeypatch)
    (h.root / "_state").mkdir(parents=True, exist_ok=True)
    (h.root / "_state" / "platform.json").write_text("{ 깨진 JSON", encoding="utf-8")
    h.add("g.mp4", 1500, start_min=0)
    h.run()
    assert site.calls == []
    assert any("platform.json를 읽지 못해" in m for m in h.logs)
    assert h.store.read_json("day_2026-09-27.json")["games"][0]["yt_url"] == "https://youtu.be/1경기"


# ─── 구글 문서 `platform` (폰 Drive 앱에서 만든다) ─────────────────────────────
from kaggle_runner.platform_sync import DEFAULT_URL, parse_doc  # noqa: E402

KEY = "abcDEF123_-xyzXYZ7890abcdef"


def test_parse_doc_key_only_uses_default_url():
    assert parse_doc(KEY) == (DEFAULT_URL, KEY)
    assert parse_doc(f"\ufeff  {KEY}\n\n") == (DEFAULT_URL, KEY)


def test_parse_doc_accepts_labels_quotes_and_an_address():
    assert parse_doc(f"PLATFORM_URL=https://x.example.com/\nPLATFORM_KEY={KEY}") == ("https://x.example.com", KEY)
    assert parse_doc(f'{{"url": "https://x.example.com", "key": "{KEY}"}}') == ("https://x.example.com", KEY)
    assert parse_doc(f"key: {KEY}") == (DEFAULT_URL, KEY)


def test_parse_doc_without_a_key_is_empty():
    assert parse_doc("") == ("", "")
    assert parse_doc(None) == ("", "")
    assert parse_doc("https://x.example.com 짧은값") == ("", "")


def test_runner_reads_google_doc_when_nothing_else_is_set(tmp_path, monkeypatch):
    site = Site(monkeypatch)
    h = Harness(tmp_path, monkeypatch)
    (h.root / "_state").mkdir(parents=True, exist_ok=True)
    (h.root / "_state" / "platform.txt").write_text(KEY + "\n", encoding="utf-8")
    h.add("g.mp4", 1500, start_min=0)
    h.run()
    (call,) = site.calls
    assert call["url"] == DEFAULT_URL + ENDPOINT and call["headers"]["x-hl-key"] == KEY


def test_json_file_wins_over_google_doc(tmp_path, monkeypatch):
    site = Site(monkeypatch)
    h = Harness(tmp_path, monkeypatch)
    h.store.write_json("platform.json", {"url": URL, "key": "drive-key"})
    (h.root / "_state" / "platform.txt").write_text(KEY, encoding="utf-8")
    h.add("g.mp4", 1500, start_min=0)
    h.run()
    assert site.calls[0]["headers"]["x-hl-key"] == "drive-key"


def test_drive_store_reads_google_doc_as_plain_text():
    from kaggle_runner.stores import DriveStore

    class Req:
        def __init__(self, out):
            self.out = out

        def execute(self, num_retries=0):
            return self.out

    class Files:
        def __init__(self):
            self.q = None

        def list(self, q, fields, pageSize):
            self.q = q
            return Req({"files": [{"id": "DOC1"}]} if "platform" in q else {"files": []})

    class Svc:
        def __init__(self):
            self.f = Files()

        def files(self):
            return self.f

    class Resp:
        status_code, encoding = 200, None
        text = KEY

        def raise_for_status(self):
            pass

    class Session:
        def __init__(self):
            self.calls = []

        def get(self, url, params=None, timeout=None):
            self.calls.append((url, params))
            return Resp()

    store = DriveStore.__new__(DriveStore)
    store._svc, store._session, store._ids = Svc(), Session(), {"state": "STATE"}
    assert store.read_doc_text("platform") == KEY
    assert "application/vnd.google-apps.document" in store._svc.f.q and "'STATE' in parents" in store._svc.f.q
    assert store._session.calls == [("https://www.googleapis.com/drive/v3/files/DOC1/export", {"mimeType": "text/plain"})]
    assert store.read_doc_text("other") is None
