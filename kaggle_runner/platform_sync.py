"""한울타리 경기 기록(HanWoolTaRi 사이트)에 하이라이트 링크를 보낸다.

YouTube에 올린 뒤 날짜 + 경기 번호 + 링크를 사이트의 `POST /api/matches/video`로 보내면, 사이트가 그 날짜·번호의
경기에 영상을 붙인다(없으면 빈 경기를 만든다). 경기 종류·상대 이름이 태깅돼 있으면 같이 보내고, 사이트는
비어 있을 때만 채운다 — 사이트에서 사람이 적은 값이 이긴다.

비밀값 (hl_secrets.json):
  PLATFORM_URL   사이트 주소. 예: https://hanultari-vote.onrender.com  — 비우면 이 기능은 꺼진다
  PLATFORM_KEY   사이트 Render 환경변수 HL_KEY와 같은 값

**보내기 실패로 처리를 멈추지 않는다.** 영상은 이미 올라갔고, 링크는 사이트에서 나중에 손으로 붙일 수도 있다.
실패하면 로그와 경고 한 줄만 남긴다. 사이트(Render 무료 플랜)는 잠들어 있으면 깨는 데 30초쯤 걸려 timeout을 넉넉히 둔다.
"""

from __future__ import annotations

import json
import re

ENDPOINT = "/api/matches/video"
DEFAULT_URL = "https://hanultari-vote.onrender.com"     # 구글 문서에 주소를 안 적으면 이 주소
DOC_NAME = "platform"                                   # Drive _state의 구글 문서 이름
TIMEOUT_SEC = 60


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
    def __init__(self, url: str = "", key: str = "", *, dry_run: bool = False, post=None, log=print):
        self.url = (url or "").strip().rstrip("/")
        self.key = (key or "").strip()
        self.dry_run = dry_run
        self._post = post
        self._log = log
        self.sent: list[dict] = []          # 보낸(또는 dry-run으로 출력한) 내용 — 요약·테스트용

    @property
    def enabled(self) -> bool:
        return bool(self.url and self.key)

    def send(self, date: str, label, yt_url: str | None, title: str | None = None, *,
             kind: str | None = None, opponent: str | None = None) -> bool | None:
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
        self.sent.append(body)
        if self.dry_run:
            self._log(f"[경기 기록 dry-run] {self.url}{ENDPOINT} {json.dumps(body, ensure_ascii=False)}")
            return True
        try:
            post = self._post
            if post is None:
                import requests
                post = requests.post
            resp = post(self.url + ENDPOINT, data=json.dumps(body).encode("utf-8"),
                        headers={"Content-Type": "application/json", "x-hl-key": self.key},
                        timeout=TIMEOUT_SEC)
            if 200 <= resp.status_code < 300:
                self._log(f"[경기 기록] {date} {num}경기에 하이라이트 링크를 붙였습니다.")
                return True
            self._log(f"[경기 기록 실패] HTTP {resp.status_code}: {date} {num}경기")
            return False
        except Exception as e:      # 키는 로그에 남기지 않는다
            self._log(f"[경기 기록 실패] {type(e).__name__}: {date} {num}경기")
            return False
