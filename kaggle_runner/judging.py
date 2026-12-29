"""골 판독 — 회원들이 볼 짧은 영상을 사이트로 보내고, 판독 결과를 YouTube 구간 정보에 적는다.

  1. 분석할 때(원본이 있을 때) 골로 보이는 장면마다 소리 없는 18초·540p를 잘라 Drive 06_clips에 둔다: `{날짜}-{n경기}_j{초}.mp4`
     검토 뒤 게시는 다른 실행에서 하는데 그때는 원본이 없고, 하이라이트 클립은 함성 5초 뒤에 끝나 골인지 보기에 짧다.
  2. 실행 처음과 끝에 사이트에 할 일을 물어(GET /api/matches/judge) 필요한 장면만 올리고, 올린 파일은 Drive에서 치운다.
  3. 회원들이 골인지 다 고른 경기는 YouTube 설명의 「슈팅 #n」을 「골 #n」으로 고친다. 회원 이름은 적지 않는다.

**여기서 난 실패로 하이라이트 처리를 멈추지 않는다.** 못 한 일은 사이트에 그대로 남아 다음 실행이 다시 한다.
"""

from __future__ import annotations

import json
import re
import shutil
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path

import soccer_highlights as sh
import youtube_uploader as yt_up
from kaggle_runner.common import KST, is_auth_error
from kaggle_runner.platform_sync import label_number
from kaggle_runner.publish import SAME_SCENE_SEC, scenes_from_clips

ENDPOINT = "/api/matches/judge"
PRE_SEC, CLIP_SEC = 8.0, 18.0
MAX_CLIPS = 30                      # 한 경기에 이보다 많이 만들지 않는다
WORKERS = 2
TIMEOUT_SEC = 60
KEEP_DAYS = 28                      # 사이트가 판독을 묻는 기간. 지나면 Drive에 남은 것도 치운다
NAME_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})-(\d+경기)_j(\d+)\.mp4$")
SHOT_LINE = re.compile(r"^(\d+:\d\d) (?:골|슈팅) #\d+(?: — \S+)?  \(원본 (\d+):(\d\d)\)$")
HEADERS = ("슈팅 장면", "골·슈팅 장면")


def cut(video, scene_id: int, out: Path) -> Path:
    sh.run(["ffmpeg", "-y", "-loglevel", "error", "-ss", f"{max(0.0, scene_id - PRE_SEC):.2f}", "-i", str(video),
            "-t", f"{CLIP_SEC:.0f}", "-an", "-vf", "scale=-2:540", "-c:v", "libx264", "-preset", "medium",
            "-crf", "28", "-maxrate", "1500k", "-bufsize", "3000k", "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(out)])
    return out


def judged_description(text: str, scenes: list[dict]) -> str:
    """설명의 장면 목록에 판독 결과를 적는다. 장면은 「원본 분:초」로 찾는다(사이트의 장면 id가 원본의 초다).

    함성이 두 번 잡혀 한 장면으로 묶인 줄은, 그 장면이 골이면 뺀다 — 골이 두 번 들어간 것처럼 보이지 않게.
    사람이 고친 줄처럼 모양이 다른 줄은 그대로 둔다. 여러 번 해도 결과가 같다.
    """
    by_id = {int(s["id"]): s for s in scenes}
    out, header, n, last, scene = [], None, {"골": 0, "슈팅": 0}, None, None
    for line in text.split("\n"):
        m = SHOT_LINE.match(line)
        if not m:
            if line in HEADERS:
                header = len(out)
            out.append(line)
            continue
        sec = int(m[2]) * 60 + int(m[3])
        same = last is not None and 0 <= sec - last <= SAME_SCENE_SEC
        last = sec
        if sec in by_id:
            scene = by_id[sec]
        elif same and scene and scene.get("goal"):
            continue
        elif not same:
            scene = None
        kind = "골" if scene and scene.get("goal") else "슈팅"
        n[kind] += 1
        side = f" — {scene['side']}" if kind == "골" and scene.get("side") else ""
        out.append(f"{m[1]} {kind} #{n[kind]}{side}  (원본 {m[2]}:{m[3]})")
    if header is not None:
        out[header] = HEADERS[1] if n["골"] else HEADERS[0]
    return "\n".join(out)


class Judging:
    """InboxRunner에 붙는다. 저장소·로그·시계·사이트 주소는 러너 것을 쓴다."""

    def __init__(self, runner, request=None):
        self.r = runner
        self._request = request

    @property
    def enabled(self) -> bool:
        return self.r.platform.enabled and not self.r.s.dry_run

    def _quiet(self, what: str, fn):
        try:
            return fn()
        except Exception as e:
            if is_auth_error(e):
                raise
            self.r.log(f"[골 판독] {what} 실패 — 다음 실행에서 다시 합니다: {type(e).__name__}")    # 주소·키를 남기지 않는다
            return None

    # 분석 단계 ----------------------------------------------------------------
    def keep_clips(self, video, date: str, label: str, clips: list[dict], workdir) -> int:
        """골로 보이는 장면의 짧은 영상을 만들어 Drive에 둔다. 둔 개수를 돌려준다."""
        if not self.enabled:
            return 0
        ids = [s["id"] for s in scenes_from_clips(clips, sh.PRE_SEC) if s["ai"] == "goal"][:MAX_CLIPS]
        work = Path(workdir) / "judge"
        work.mkdir(parents=True, exist_ok=True)

        def make(sid):
            return self._quiet(f"{label} {sid}초 영상 만들기", lambda: cut(video, sid, work / f"{date}-{label}_j{sid}.mp4"))
        try:
            with ThreadPoolExecutor(max_workers=WORKERS) as pool:
                paths = [p for p in pool.map(make, ids) if p]
            kept = sum(self._quiet("Drive에 두기", lambda p=p: self.r.store.upload(p, "clips", p.name)) is not None for p in paths)
        finally:
            shutil.rmtree(work, ignore_errors=True)
        self.r.log(f"[{label}] 골 판독용 짧은 영상 {kept}/{len(ids)}개")
        return kept

    # 사이트와 맞추기 -------------------------------------------------------------
    def _call(self, method: str, path: str, data=None, kind: str = "application/json"):
        request = self._request
        if request is None:
            import requests
            request = requests.request
        resp = request(method, self.r.platform.url + path, data=data, timeout=TIMEOUT_SEC, allow_redirects=False,
                       headers={"x-hl-key": self.r.platform.key, "Content-Type": kind})
        if not 200 <= resp.status_code < 300:
            raise RuntimeError(f"HTTP {resp.status_code}")
        return resp.json()

    def sync(self) -> None:
        if not self.enabled:
            return
        todo = self._quiet("할 일 묻기", lambda: self._call("GET", ENDPOINT)["matches"])
        for m in todo or []:
            if m.get("youtube"):
                self._quiet(f"{m['date']} {m['label']}경기 YouTube 구간 정보", lambda m=m: self._describe(m))
        self._quiet("짧은 영상 보내기", lambda: self._send_clips(todo or []))

    def _describe(self, m: dict) -> None:
        yt = m["youtube"]
        yt_up.update_video_snippet(yt_up.video_id_of(yt["url"]), edit=lambda text: judged_description(text, yt["scenes"]))
        self._call("POST", f"/api/matches/{m['id']}/judge", json.dumps({"sig": yt["sig"]}).encode())
        self.r.log(f"[골 판독] {m['date']} {m['label']}경기 YouTube 구간 정보에 골 표시")

    def _send_clips(self, todo: list[dict]) -> None:
        files: dict[tuple[str, int], dict[int, object]] = {}
        oldest = (self.r.now().astimezone(KST) - timedelta(days=KEEP_DAYS)).date()
        for f in self.r.store.list("clips"):
            name = NAME_RE.match(f.name)
            if not name:
                continue
            if datetime.strptime(name[1], "%Y-%m-%d").date() < oldest:
                self._quiet("지난 짧은 영상 치우기", lambda f=f: self.r.store.trash(f, "clips"))
                continue
            files.setdefault((name[1], label_number(name[2])), {})[int(name[3])] = f
        work = Path(self.r.workdir) / f"judge_{uuid.uuid4().hex[:8]}"
        work.mkdir(parents=True, exist_ok=True)
        try:
            for m in todo:
                have = files.get((m["date"], m["label"]), {})
                for sid in m.get("clips") or []:
                    # 검토에서 클립을 빼면 묶인 장면의 id가 몇 초 달라질 수 있다
                    near = min(have, key=lambda k: abs(k - sid), default=None)
                    if near is not None and abs(near - sid) <= SAME_SCENE_SEC:
                        self._quiet(f"{m['date']} {m['label']}경기 {sid}초 보내기",
                                    lambda m=m, sid=sid, f=have[near]: self._send_one(m["id"], sid, f, work))
        finally:
            shutil.rmtree(work, ignore_errors=True)

    def _send_one(self, match_id: int, sid: int, remote, work: Path) -> None:
        path = Path(self.r.store.download(remote, work / remote.name))
        self._call("POST", f"/api/matches/{match_id}/scenes/{sid}/clip", path.read_bytes(), "video/mp4")
        path.unlink(missing_ok=True)
        self.r.store.trash(remote, "clips")
