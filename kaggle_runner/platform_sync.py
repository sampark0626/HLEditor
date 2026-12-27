"""한울타리 경기 기록(HanWoolTaRi 사이트)에 하이라이트 링크를 보낸다.

YouTube에 올린 뒤 날짜 + 경기 번호 + 링크를 사이트의 `POST /api/matches/video`로 보내면, 사이트가 그 날짜·번호의
경기에 영상을 붙인다(없으면 빈 경기를 만든다). 경기 종류·상대 이름이 태깅돼 있으면 같이 보내고, 사이트는
비어 있을 때만 채운다 — 사이트에서 사람이 적은 값이 이긴다. 공유한 원본(Drive) 링크가 있으면 `drive`로 같이 보낸다
(나뉜 파일이면 `drives`에 전부).

비밀값 (hl_secrets.json):
  PLATFORM_URL   사이트 주소. 예: https://hanultari-vote.onrender.com  — 비우면 이 기능은 꺼진다
  PLATFORM_KEY   사이트 Render 환경변수 HL_KEY와 같은 값

**보내기 실패로 처리를 멈추지 않는다.** 영상은 이미 올라갔고, 링크는 사이트에서 나중에 손으로 붙일 수도 있다.
실패하면 `_state/platform_queue.json`에 남겨 두고 그 실행의 끝과 다음 실행 때 다시 보낸다(flush). 사이트(Render 무료 플랜)는 잠들어 있으면 깨는 데 30초쯤 걸려 timeout을 넉넉히 둔다.
"""

from __future__ import annotations

import json
import re

ENDPOINT = "/api/matches/video"
FLOW_ENDPOINT = "/api/matches/flow"                     # 하이라이트 처리 상태 화면의 「확인할 일」
DEFAULT_URL = "https://hanultari-vote.onrender.com"     # 구글 문서에 주소를 안 적으면 이 주소
DOC_NAME = "platform"                                   # Drive _state의 구글 문서 이름
TIMEOUT_SEC = 60
QUEUE_FILE = "platform_queue.json"                      # Drive _state — 못 보낸 링크
VIDEO_PAGE = "/#video"                                   # 사이트의 하이라이트 화면 — BAND 글에 원본 대신 넣는 주소
DRIVE_PREFIXES = ("https://drive.google.com/", "https://docs.google.com/")      # 사이트가 받는 원본 주소


def drive_links(links: list[str] | None) -> list[str]:
    """날짜 기록의 `orig_links`에서 사이트로 보낼 원본 주소. 나뉜 파일이면 여러 개다."""
    return [u for u in links or [] if u.startswith(DRIVE_PREFIXES)]


def _key(body: dict) -> tuple[str, int]:
    return body["date"], body["label"]


def parse_doc(text: str | None) -> tuple[str, str]:
    """구글 문서의 글에서 (주소, 키)를 꺼낸다. 폰에서 대충 붙여 넣어도 읽히게 너그럽게 본다.

    - `https://`로 시작하는 단어가 있으면 그게 주소, 없으면 DEFAULT_URL
    - 그 밖에 16자 이상인 단어 하나가 키 (`key:`·`PLATFORM_KEY=` 같은 앞말, 따옴표·쉼표는 떼어 낸다)
    키를 못 찾으면 ("", "").
    """
    if not text:
        return "", ""
    url, key = "", ""
    for raw in re.split(r"[\s,]+", text.replace("\ufeff", "")):
        word = raw.strip().strip("\"'{}")
        for prefix in ("PLATFORM_KEY", "PLATFORM_URL", "HL_KEY", "key", "url", "KEY", "URL"):
            for sep in (":", "="):
                if word.startswith(prefix + sep):
                    word = word[len(prefix) + 1:].strip().strip("\"'")
        if not word:
            continue
        if word.startswith("https://"):
            url = url or word.rstrip("/")
        elif len(word) >= 16 and re.fullmatch(r"[A-Za-z0-9_\-]+", word):
            key = key or word
    if not key:
        return "", ""
    return url or DEFAULT_URL, key


def label_number(label: str | int | None) -> int | None:
    """러너의 경기 이름표('1경기')에서 번호만. 숫자가 없으면 None."""
    if isinstance(label, int):
        return label
    m = re.search(r"\d+", str(label or ""))
    return int(m.group()) if m else None


class PlatformSync:
    def __init__(self, url: str = "", key: str = "", *, dry_run: bool = False, post=None, log=print, store=None):
        self.url = (url or "").strip().rstrip("/")
        self.key = (key or "").strip()
        self.dry_run = dry_run
        self._post = post
        self._log = log
        self._store = store                 # 못 보낸 링크를 둘 곳. 없으면 남기지 않는다
        self._delivered: set[tuple[str, int]] = set()
        self.fresh: set[tuple[str, int]] = set()    # 이번 실행에서 보내다 실패한 경기 — 끝까지 못 보내면 알림에 싣는다
        self.sent: list[dict] = []          # 보낸(또는 dry-run으로 출력한) 내용 — 요약·테스트용

    @property
    def enabled(self) -> bool:
        return bool(self.url and self.key)

    def send(self, date: str, label, yt_url: str | None, title: str | None = None, *,
             kind: str | None = None, opponent: str | None = None, drives: list[str] | None = None,
             scenes: list[dict] | None = None) -> bool | None:
        """보냈으면 True, 실패면 False, 꺼져 있거나 보낼 것이 없으면 None."""
        if not self.enabled or not yt_url or yt_url.startswith("https://youtu.be/DRYRUN-"):
            return None
        num = label_number(label)
        if num is None:
            self._log(f"[경기 기록] 경기 번호를 알 수 없어 보내지 않습니다: {label!r}")
            return False
        body = {"date": date, "label": num, "url": yt_url}
        if title:
            body["title"] = title
        if kind in ("scrimmage", "opponent"):
            body["kind"] = kind
        if kind == "opponent" and opponent:
            body["opponent"] = opponent
        if drives:
            body["drive"] = drives[0]           # `drives`를 모르는 예전 사이트도 첫 파일은 받는다
        if drives and len(drives) > 1:
            body["drives"] = list(drives)
        if scenes:                              # 회원들이 득점자·도움을 채울 장면. 없으면 사이트가 전에 받은 것을 지킨다
            body["scenes"] = scenes[:120]
        self.sent.append(body)
        if self.dry_run:
            self._log(f"[경기 기록 dry-run] {self.url}{ENDPOINT} {json.dumps(body, ensure_ascii=False)}")
            return True
        reason, _ = self._deliver(body)
        if reason:
            self.fresh.add(_key(body))
            self._delivered.discard(_key(body))
            self._keep(body, reason)
        else:
            self._delivered.add(_key(body))
        return reason is None

    def _deliver(self, body: dict) -> tuple[str | None, bool]:
        """한 건을 보낸다 → (실패 이유 또는 None, 사이트에 닿았는지). 이유에는 주소·키를 담지 않는다."""
        what = f"{body['date']} {body['label']}경기"
        try:
            post = self._post
            if post is None:
                import requests
                post = requests.post
            # 넘겨주기(redirect)를 따라가면 키가 다른 주소로 갈 수 있다
            resp = post(self.url + ENDPOINT, data=json.dumps(body).encode("utf-8"),
                        headers={"Content-Type": "application/json", "x-hl-key": self.key},
                        timeout=TIMEOUT_SEC, allow_redirects=False)
        except Exception as e:      # 키는 로그에 남기지 않는다
            self._log(f"[경기 기록 실패] {type(e).__name__}: {what}")
            return f"사이트에 연결하지 못했습니다({type(e).__name__})", False
        if 200 <= resp.status_code < 300:
            self._log(f"[경기 기록] {what}에 하이라이트 링크를 붙였습니다.")
            return None, True
        self._log(f"[경기 기록 실패] HTTP {resp.status_code}: {what}")
        return f"사이트가 HTTP {resp.status_code}로 답했습니다", True

    def send_notes(self, notes: list[str]) -> bool | None:
        """이번 실행의 「확인할 일」을 사이트에 보낸다(없으면 빈 목록 — 지난 것이 지워진다). 알림이 이미 갔으므로 실패해도 남기지 않는다."""
        if not self.enabled:
            return None
        body = {"notes": [n.strip()[:500] for n in notes][:30]}
        if self.dry_run:
            self._log(f"[경기 기록 dry-run] {self.url}{FLOW_ENDPOINT} 확인할 일 {len(body['notes'])}건")
            return True
        try:
            post = self._post
            if post is None:
                import requests
                post = requests.post
            resp = post(self.url + FLOW_ENDPOINT, data=json.dumps(body).encode("utf-8"),
                        headers={"Content-Type": "application/json", "x-hl-key": self.key},
                        timeout=TIMEOUT_SEC, allow_redirects=False)
        except Exception as e:      # 키는 로그에 남기지 않는다
            self._log(f"[처리 상태] 확인할 일을 보내지 못했습니다: {type(e).__name__}")
            return False
        if 200 <= resp.status_code < 300:
            return True
        self._log(f"[처리 상태] 확인할 일을 보내지 못했습니다: HTTP {resp.status_code}")
        return False

    # 못 보낸 것 --------------------------------------------------------------
    def _keep(self, body: dict, reason: str) -> None:
        """못 보낸 내용을 _state에 남긴다(같은 경기는 새것으로 바꾼다). 저장이 안 돼도 처리는 계속한다."""
        if self._store is None:
            return
        try:
            items = [i for i in self._read_queue() if _key(i["body"]) != _key(body)]
            self._store.write_json(QUEUE_FILE, {"items": [*items, {"body": body, "error": reason}]})
        except Exception as e:
            self._log(f"[경기 기록] 못 보낸 링크를 적어 두지 못했습니다: {type(e).__name__}")

    def _read_queue(self) -> list[dict]:
        return list((self._store.read_json(QUEUE_FILE) or {}).get("items") or [])

    def flush(self) -> list[dict]:
        """남겨 둔 것을 다시 보내고, 그래도 못 보낸 것을 돌려준다. 실행 시작과 끝에 부른다."""
        if not self.enabled or self.dry_run or self._store is None:
            return []
        try:
            items = self._read_queue()
            if not items:
                return []
            left, reached = [], True
            for item in items:
                if _key(item["body"]) in self._delivered:      # 그 뒤에 새 내용이 이미 갔다
                    continue
                if reached:                                    # 사이트가 꺼져 있으면 나머지는 기다리지 않는다
                    reason, reached = self._deliver(item["body"])
                    if reason is None:
                        self._delivered.add(_key(item["body"]))
                        continue
                    item = {**item, "error": reason}
                left.append(item)
            self._store.write_json(QUEUE_FILE, {"items": left})
            return left
        except Exception as e:
            self._log(f"[경기 기록] 못 보낸 링크를 다시 보내지 못했습니다: {type(e).__name__}")
            return []
