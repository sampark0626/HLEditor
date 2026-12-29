#!/usr/bin/env python3
"""
HLEditor 인박스 러너 — 폰에서 Drive에 올린 경기 영상을 Kaggle에서 자동 처리한다.

흐름 (MOBILE_PLAN.md 3-2):
  01_inbox의 영상을 가져와(claim) 경기 단위로 묶고(30분 분할 파트 병합)
  → 오디오 후보 → [팬 분석 ∥ Gemini 판별] → 채택 → 빌드(워터마크) → YouTube 업로드
  → 원본은 03_done(이름은 `날짜-n경기_원본.mp4`). 알림은 경기마다 보내지 않고 모아 둔다.
  YouTube 제목·BAND 글 줄·파일 이름은 `날짜-경기번호`(naming.py). HL_CLIPS를 켜면 하이라이트를 이룬
  클립을 06_clips에 남기고 _state에 clips_*·games_*.json을 만든다(MONTHLY_PLAN.md Phase 1).
  인박스가 빈 뒤에도 LINGER 동안 새 업로드를 더 기다렸다가, 끝나면 ntfy 알림 한 통
  (그날 BAND 글 전체 + 확인할 일, 탭하면 복사)을 보낸다.
  2D 요청(01_inbox_2d)은 GPU 실행에서만 처리하고 결과는 Drive 05_output에 올린다.
  HL_THEME을 켜면 후보 분석과 동시에 경기 전체를 5분 구간으로 AI에 보여 테마 장면(빌드업·패스 조합·호수비·세이브)을
  찾고, 데시벨 장면은 모두 넣은 뒤 남은 시간을 그 장면으로 WEEKLY_MAX_MIN(기본 7분)까지 채운다(THEME_PLAN.md, theme_scan.py).

실행:
  Kaggle — Apps Script가 kernel_bootstrap.py를 push하면 main([])이 불린다.
           비밀값은 비공개 데이터셋의 /kaggle/input/**/hl_secrets.json 에서 읽는다.
  PC 로컬 시험 — python -m kaggle_runner.inbox_runner --local-inbox DIR --dry-run [--no-vision] [--clips] [--theme]
           DIR 아래 01_inbox 등 폴더가 만들어진다. 영상을 01_inbox에 넣고 실행한다.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

if __package__ in (None, ""):  # python kaggle_runner/inbox_runner.py 로 직접 실행한 경우
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import band_poster  # noqa: E402
import config  # noqa: E402
import soccer_highlights as sh  # noqa: E402
import theme_scan  # noqa: E402
import youtube_uploader as yt_up  # noqa: E402
from kaggle_runner import field_end, goal_check, grouping, naming  # noqa: E402
from kaggle_runner.analysis import analyze_candidates  # noqa: E402
from kaggle_runner.common import (  # noqa: E402
    AUTH_HELP,
    KST,
    REQUESTS_FILE,
    clips_file,
    day_file,
    from_iso,
    games_file,
    is_auth_error,
    iso,
    kst_date,
)
from kaggle_runner.monthly import MonthlyBuilder, build_monthly_report  # noqa: E402
from kaggle_runner.notify import Notifier  # noqa: E402
from kaggle_runner.platform_sync import DOC_NAME as PLATFORM_DOC  # noqa: E402
from kaggle_runner.platform_sync import VIDEO_PAGE, PlatformSync, drive_links, parse_doc  # noqa: E402
from kaggle_runner.judging import Judging  # noqa: E402
from kaggle_runner.publish import Publisher, description_from_clips, scenes_from_clips  # noqa: E402
from kaggle_runner.retention import cleanup_clips  # noqa: E402
from kaggle_runner.stores import FOLDERS, DriveStore, LocalStore, RemoteFile  # noqa: E402

SECRETS_FILENAME = "hl_secrets.json"
PLATFORM_FILE = "platform.json"          # Drive _state — 한울타리 연동 값(비밀값이 없을 때만 읽는다)
REQUIRED_SECRETS = ("GEMINI_API_KEY", "GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET",
                    "GOOGLE_REFRESH_TOKEN", "ROOT_FOLDER_ID", "NTFY_TOPIC")
GOOGLE_SCOPES = [
    "https://www.googleapis.com/auth/drive",
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube",
]
NANUM_FONT_URL = ("https://raw.githubusercontent.com/google/fonts/main/"
                  "ofl/nanumgothic/NanumGothic-Regular.ttf")
RUNTIME_PACKAGES = ["google-genai>=2.6,<3", "google-api-python-client>=2.100", "google-auth>=2.20"]

CLAIMS_FILE = "claims.json"
MAX_ATTEMPTS = 3                  # 처리 도중 커널이 죽어 되돌려진 횟수가 이만큼이면 실패로 보낸다
POLL_SEC = 30                     # 다음 파트·새 업로드를 기다릴 때 확인 간격
LINGER_SEC = 20 * 60              # 인박스가 빈 뒤에도 새 업로드가 더 올지 기다리는 시간(알림은 그 뒤 한 번)
MAX_RUN_SEC = 10 * 3600           # Kaggle 세션 한도(12시간) 전에 안전하게 멈춘다
CLAIM_KEEP_DAYS = 60              # 끝난 claims 기록을 이만큼 지나면 정리
AUTO_PUBLISH_MIN_REVIEW_HOURS = 6  # 자동 게시까지 검토할 시간이 최소 이만큼은 남도록 한다(auto_publish_at)
# 원본 녹화 화질 경고 기준. Drive 업로드는 손실이 없음을 확인했다(2026-12, 폰 263.3MB = Drive 251MB(MiB 표기), 약 2.8Mbps) —
# 낮게 나오면 촬영 단계(녹화 설정)의 문제다.
QUALITY_MIN_HEIGHT = 1000
QUALITY_MIN_VIDEO_BPS = 4_000_000
# classify_all_parallel은 후보 하나의 오류를 highlight=False로 삼켜 배치를 살린다. 그래서 전부 실패해도
# "하이라이트 없음"으로 보인다 — 오류로 끝난 후보의 사유가 이 접두어로 시작한다.
JUDGE_ERROR_PREFIXES = ("api_error:", "clip_error:", "parse_error:", "no_video_clip")
JUDGE_FAIL_RATIO = 0.5            # 판별 오류가 후보의 이 비율 이상이면 "하이라이트 없음"이 아니라 처리 실패로 본다
# 결제·크레딧 오류는 한 후보라도 나면 경기 전체를 실패로 보낸다 — 남은 후보는 판별하지 않았으므로
# 일부만으로 만들면 장면이 빠진다. 충전한 뒤 다시 처리하면 된다.
GEMINI_CREDIT_HELP = ("Gemini API 선불 크레딧이 바닥나 AI 판별을 하지 못했습니다(402). "
                      "Google AI Studio의 결제(Billing) 화면에서 충전해 주세요.")


def log(msg: str) -> None:
    print(f"[{datetime.now(KST):%H:%M:%S}] {msg}", flush=True)


def utcnow() -> datetime:
    return datetime.now(UTC)


# ─── 설정·비밀값 ─────────────────────────────────────────────────────────────
@dataclass
class Settings:
    gemini_key: str | None
    default_title: str
    youtube_privacy: str = "public"
    sensitivity: str = "normal"
    quality: str = sh.DEFAULT_QUALITY   # 비밀값 QUALITY — high(기본, slow+CRF17) / quality / balanced / size
    # 비밀값 YOUTUBE_UPSCALE_HEIGHT — 기본 1440: YouTube에 올리기 직전 1440p로 키운다(YouTube가 VP9로 처리). "0"이면 끔.
    # 2026-12-13 사용자 요청으로 기본 켬.
    # 경기 하이라이트는 업로드 전 한 번 더 인코딩(4코어 실측 약 1.2배속, 7분이면 약 6분 추가), 월간은 처음부터 그 규격으로 만든다.
    # Drive에 보관하는 클립·백업은 원본 해상도 그대로다.
    youtube_upscale_height: int = 1440
    # 비밀값 RETENTION_DAYS — 03_done 원본 보관 일수. 0(기본)이면 지우지 않는다: 원본을 링크로 공유하므로(2026-12-06 사용자 결정)
    # 지우면 BAND 글의 "전체 영상" 링크가 끊긴다. 저장공간이 모자라면 일수를 넣는다.
    retention_days: int = 0
    # 비밀값 SHARE_ORIGINALS — 게시한 경기의 원본을 "링크가 있는 모든 사용자 — 뷰어"로 열고 BAND 글에 "전체 영상" 줄을 넣는다.
    # 기본 켬. "0"으로 끈다(이미 연 링크는 그대로 — Drive에서 직접 닫는다).
    share_originals: bool = True
    wait_next_part_sec: float = grouping.WAIT_NEXT_PART_SEC
    settle_sec: float = grouping.SETTLE_SEC
    linger_sec: float = LINGER_SEC
    min_game_sec: float = 300.0
    dry_run: bool = False
    no_vision: bool = False
    max_segments: int | None = None   # 로컬 시험용 — 신호가 센 순으로 N개만 빌드
    once: bool = False                # 기다리지 않고 한 번만 돌고 끝낸다(로컬 시험용)
    hl_clips: bool = False            # 비밀값 HL_CLIPS — 하이라이트 클립을 06_clips에 보관(MONTHLY_PLAN.md Phase 1)
    # 비밀값 HL_REVIEW — 분석 뒤 YouTube에 바로 올리지 않고 폰에서 태깅·검토한 뒤 게시한다(Phase 2).
    # 클립 보관이 꼭 필요해 HL_CLIPS와 상관없이 클립을 남기고, 클립 보관에 실패하면 예전처럼 바로 게시한다.
    hl_review: bool = False
    review_url: str = ""              # 비밀값 REVIEW_URL — 검토 알림을 누르면 열 검토 페이지 주소(Apps Script 웹 앱)
    # 비밀값 HL_FIELD_END — 클립을 보관할 때 어느 쪽 골대 앞 장면인지 배경 색으로 가려 clips_*.json의 `end`에 적는다
    # (골대 쪽 판별 L1, field_end.py). 기본 켬 — 확신이 없으면 모름(null)이라 켜 두어도 해가 없다. "0"으로 끈다.
    field_end: bool = True
    # 월간 영상(Phase 3). 비밀값으로 바꿀 수 있다: MONTHLY_TARGET_MIN, MONTHLY_CRF.
    # 클립 보관 기간(월간 done + 7일, 경기일 + 75일)은 일부러 비밀값으로 열지 않았다 — Apps Script의 "정리 7일 전 알림"이
    # 같은 날짜를 계산해야 하는데 Apps Script는 Kaggle 비밀값을 못 읽는다. retention.py·Code.gs의 상수와 clip_rules.json이 기준.
    monthly_target_min: float = 6.0   # 월간 영상 길이(분) — 이 길이에 닿을 때까지 장면을 고른다
    monthly_crf: int = sh.ENCODE_CRF  # 월간은 전체를 재인코딩한다(경기 하이라이트와 같은 CRF 17)
    # 비밀값 HL_THEME — 경기 전체를 5분 구간으로 AI(Lite)에 보여 빌드업·패스 조합·호수비·세이브를 찾고, 데시벨 장면은
    # 모두 넣은 뒤 남은 시간을 그 장면으로 weekly_max_min까지 채운다(THEME_PLAN.md). 끄면 예전과 똑같다.
    hl_theme: bool = False
    theme_model: str = theme_scan.THEME_MODEL     # 비밀값 THEME_MODEL
    theme_fps: float = theme_scan.THEME_FPS       # 비밀값 THEME_FPS — 초당 장면 수
    weekly_max_min: float = 7.0       # 비밀값 WEEKLY_MAX_MIN — 주간 하이라이트 최대 길이(분), HL_THEME일 때만 적용
    # 비밀값 GOAL_CHECK_MODEL — 채택한 골·슈팅·세이브를 이 모델로 다시 봐 골인지 가린다(goal_check.py). "0"으로 끈다.
    goal_check_model: str = goal_check.MODEL
    # 비밀값 PLATFORM_URL·PLATFORM_KEY — 한울타리 경기 기록 사이트에 하이라이트 링크를 보낸다(platform_sync.py).
    # 둘 중 하나라도 비면 꺼진다. 보내기 실패로 처리를 멈추지 않는다.
    platform_url: str = ""
    platform_key: str = ""


def find_secrets_file(root=Path("/kaggle/input")) -> Path | None:
    """마운트 깊이가 일정하지 않아 재귀 탐색한다(run_match.discover_match_videos 참고)."""
    root = Path(root)
    if not root.exists():
        return None
    return next(root.rglob(SECRETS_FILENAME), None)


def load_secrets(path) -> dict:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    missing = [k for k in REQUIRED_SECRETS if not data.get(k)]
    if missing:
        raise ValueError(f"{SECRETS_FILENAME}에 빠진 값: {', '.join(missing)}")
    return data


def mask(value: str | None) -> str:
    """로그에 비밀값을 남기지 않는다 — 앞 4글자만."""
    return f"{value[:4]}…" if value else "(없음)"


def truthy(value) -> bool:
    """비밀값 JSON의 켜기/끄기 — `"1"`, `1`, `true`, `"yes"`, `"on"`이 켜짐. 비었거나 모르는 값은 꺼짐."""
    return str(value).strip().lower() in ("1", "true", "yes", "y", "on")


def settings_from(secrets: dict, args) -> Settings:
    def num(key, default, cast=float):
        try:
            return cast(secrets.get(key, default))
        except (TypeError, ValueError):
            return default

    s = Settings(
        gemini_key=secrets.get("GEMINI_API_KEY") or config.load_gemini_api_key(),
        default_title=secrets.get("DEFAULT_TITLE") or config.get_default_title(),
        youtube_privacy=secrets.get("YOUTUBE_PRIVACY") or config.get_youtube_privacy(),
        sensitivity=secrets.get("SENSITIVITY") or "normal",
        quality=secrets.get("QUALITY") or sh.DEFAULT_QUALITY,
        youtube_upscale_height=num("YOUTUBE_UPSCALE_HEIGHT", 1440, int),
        retention_days=num("RETENTION_DAYS", 0, int),
        share_originals=secrets.get("SHARE_ORIGINALS") is None or truthy(secrets.get("SHARE_ORIGINALS")),
        wait_next_part_sec=num("WAIT_NEXT_PART_MIN", grouping.WAIT_NEXT_PART_SEC / 60) * 60,
        settle_sec=num("SETTLE_SEC", grouping.SETTLE_SEC),
        linger_sec=num("LINGER_MIN", LINGER_SEC / 60) * 60,
        min_game_sec=num("MIN_GAME_SEC", 300.0),
        dry_run=args.dry_run,
        no_vision=args.no_vision,
        max_segments=args.max_segments,
        once=args.once,
        hl_clips=truthy(secrets.get("HL_CLIPS")) or args.clips,
        hl_review=truthy(secrets.get("HL_REVIEW")) or args.review,
        review_url=str(secrets.get("REVIEW_URL") or "").strip(),
        field_end=secrets.get("HL_FIELD_END") is None or truthy(secrets.get("HL_FIELD_END")),
        monthly_target_min=num("MONTHLY_TARGET_MIN", 6.0),
        monthly_crf=num("MONTHLY_CRF", sh.ENCODE_CRF, int),
        hl_theme=truthy(secrets.get("HL_THEME")) or args.theme,
        theme_model=str(secrets.get("THEME_MODEL") or "").strip() or theme_scan.THEME_MODEL,
        theme_fps=num("THEME_FPS", theme_scan.THEME_FPS),
        weekly_max_min=num("WEEKLY_MAX_MIN", 7.0),
        goal_check_model={"": goal_check.MODEL, "0": ""}.get(
            v := str(secrets.get("GOAL_CHECK_MODEL") or "").strip(), v),
        platform_url=str(secrets.get("PLATFORM_URL") or "").strip(),
        platform_key=str(secrets.get("PLATFORM_KEY") or "").strip(),
    )
    if not s.theme_fps > 0:
        s.theme_fps = theme_scan.THEME_FPS
    if not s.weekly_max_min > 0:
        s.weekly_max_min = 7.0
    if args.no_field_end:
        s.field_end = False
    if args.settle_sec is not None:
        s.settle_sec = args.settle_sec
    if args.wait_part_min is not None:
        s.wait_next_part_sec = args.wait_part_min * 60
    if args.linger_min is not None:
        s.linger_sec = args.linger_min * 60
    elif args.local_inbox:
        s.linger_sec = 0          # PC 시험에서는 빈 뒤 20분을 기다리지 않는다
    if args.min_game_sec is not None:
        s.min_game_sec = args.min_game_sec
    if s.sensitivity not in sh.SENSITIVITY_PRESETS:
        s.sensitivity = "normal"
    if s.quality not in sh.QUALITY_PRESETS:
        s.quality = sh.DEFAULT_QUALITY
    if s.youtube_upscale_height < 0:
        s.youtube_upscale_height = 0
    return s


# ─── 영상 정보 ───────────────────────────────────────────────────────────────
@dataclass
class MediaInfo:
    duration: float
    width: int | None = None
    height: int | None = None
    video_bps: int | None = None
    start_utc: datetime | None = None


def parse_creation_time(value: str | None) -> datetime | None:
    """ffprobe의 creation_time 계열 태그 → aware UTC. 비어 있거나 기본값(1970/1904)이면 None.

    예: "2026-09-06T04:05:12.000000Z", "2026-09-06T13:05:12+0900"(애플 태그).
    """
    if not value:
        return None
    text = value.strip().replace(" ", "T", 1).replace("Z", "+00:00")
    text = re.sub(r"([+-]\d{2})(\d{2})$", r"\1:\2", text)
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    if dt.year < 2000:
        return None
    return dt.astimezone(UTC)


def parse_probe(data: dict) -> MediaInfo:
    fmt = data.get("format") or {}
    tags = {k.lower(): v for k, v in (fmt.get("tags") or {}).items()}
    video = next((s for s in data.get("streams") or [] if s.get("codec_type") == "video"), {})
    vtags = {k.lower(): v for k, v in (video.get("tags") or {}).items()}

    def as_int(v):
        try:
            return int(v)
        except (TypeError, ValueError):
            return None

    start = (parse_creation_time(tags.get("creation_time"))
             or parse_creation_time(tags.get("com.apple.quicktime.creationdate"))
             or parse_creation_time(vtags.get("creation_time")))
    return MediaInfo(duration=float(fmt.get("duration") or 0.0),
                     width=as_int(video.get("width")), height=as_int(video.get("height")),
                     video_bps=as_int(video.get("bit_rate")), start_utc=start)


def probe_media(path) -> MediaInfo:
    out = sh.run(["ffprobe", "-v", "error", "-print_format", "json",
                  "-show_format", "-show_streams", str(path)])
    return parse_probe(json.loads(out))


def judge_errors(cands: list[dict]) -> list[str]:
    """Gemini 판별이 오류로 끝난 후보들의 사유."""
    reasons = (str(c.get("reason") or "") for c in cands)
    return [r for r in reasons if r.startswith(JUDGE_ERROR_PREFIXES)]


def quality_warning(info: MediaInfo) -> str | None:
    """원본 녹화 화질이 낮으면 알림에 붙일 한 줄. Drive 업로드는 손실이 없으니 촬영(녹화 설정) 쪽을 가리킨다."""
    hint = "하이라이트는 원본보다 선명해질 수 없으니, 촬영 앱의 녹화 화질(해상도·비트레이트) 설정을 확인하세요."
    if info.height and info.height < QUALITY_MIN_HEIGHT:
        return f"원본 녹화 해상도가 {info.height}p로 낮습니다. {hint}"
    if info.video_bps and info.video_bps < QUALITY_MIN_VIDEO_BPS:
        return f"원본 녹화 화질이 {info.video_bps / 1e6:.1f}Mbps로 낮습니다. {hint}"
    return None


# ─── 날짜별 게시 목록(_state/day_YYYY-MM-DD.json) ───────────────────────────
def next_label(day: dict) -> str:
    """그날 처리한 경기 수 + 1 — "하이라이트 없음" 경기도 번호를 차지한다."""
    return f"{len(day.get('games', [])) + 1}경기"


def _jsonable(data):
    """numpy 숫자 등을 JSON으로 쓸 수 있게 바꾼다(_save_results와 같은 방식)."""
    return json.loads(json.dumps(data, default=float))


def _encode_info(quality: dict) -> dict:
    """클립 인코딩 설정 — build_output이 실제로 쓴 값(빈 값은 그 기본값)."""
    if quality.get("copy"):
        return {"copy": True, "preset": None, "crf": None, "height": None}
    crf = quality.get("crf")
    return {"preset": quality.get("preset") or sh.ENCODE_PRESET,
            "crf": sh.ENCODE_CRF if crf is None else crf, "height": sh.MAX_HEIGHT}


def _clip_cand(c: dict) -> dict:
    """클립 안에 든 채택 후보 하나를 clips_*.json에 남길 만큼만 줄인다."""
    def num(value, digits):
        return None if value is None else round(float(value), digits)

    pan = c.get("pan")
    return {"peak": num(c.get("peak"), 2), "type": c.get("type"),
            "confidence": num(c.get("confidence"), 3), "delta_db": num(c.get("delta_db"), 2),
            **({"goal_check": c["goal_check"]} if c.get("goal_check") else {}),
            "pan": {"pos": pan.get("pos"), "state": pan.get("state")} if pan else None}


def _clip_timeline(built) -> list[dict]:
    """하이라이트를 이룬 클립마다 원본 구간·실제 길이·채택 후보 — clips_*.json 클립 항목과 바로 게시 설명이 쓴다.

    길이는 ffprobe로 잰 실제 값이다(하이라이트 속 위치를 누적합으로 구한다). 7분 규칙 구간(HL_THEME)이면
    출처(`source`: db·db+ai·ai)와 AI 장면 종류(`themes`)도 붙는다 — 없는 옛 클립은 "db"로 본다(THEME_PLAN.md 3-5).
    """
    out = []
    for path, merged in zip(built.clips, built.merged, strict=True):
        item = {"src_start": round(float(merged["start"]), 2), "src_end": round(float(merged["end"]), 2),
                "dur": round(float(probe_media(path).duration), 3), "end": None,
                "cands": [_clip_cand(c) for c in merged["cands"]]}
        if "source" in merged:
            item["source"] = merged["source"]
            item["themes"] = list(dict.fromkeys(t["type"] for t in merged.get("themes") or []))
        out.append(item)
    return out


def _window_records(windows: list[dict]) -> list[dict]:
    """7분 규칙 구간을 결과 JSON에 남길 만큼만(후보는 peak만 — 전체는 candidates에 있다)."""
    return [{"start": round(float(w["start"]), 2), "end": round(float(w["end"]), 2), "source": w["source"],
             "peaks": [round(float(c["peak"]), 2) for c in w["cands"]], "themes": w["themes"]}
            for w in windows]


def _game_title(day: dict, game: dict) -> str:
    """BAND 글의 경기 줄: `1경기 (라온FC)`. 날짜는 첫 줄에 있어 되풀이하지 않는다. 상대를 모르면 `1경기`."""
    label = game["label"]
    side = (game.get("name") or "").removeprefix(naming.game_name(day["date"], label)).lstrip("-").strip()
    return f"{label} ({side})" if side else label


def band_text(day: dict, site_url: str = "") -> str:
    """그날 BAND 글 — 그대로 복사해 붙이는 글이라 확인할 일은 섞지 않는다.

    경기 기록 사이트와 연동돼 있으면(site_url) 원본 링크를 늘어놓는 대신 사이트의 하이라이트 화면 주소 하나를 넣는다.
    연동이 꺼져 있으면 원본 링크를 아래에 모은다.
    """
    games = [g for g in day.get("games", []) if g.get("yt_url")]
    lines = [f"{_month_day_text(day['date'])} 경기 하이라이트입니다.", ""]
    for g in games:
        lines += [_game_title(day, g), g["yt_url"], ""]
    originals = [(g, g.get("orig_links") or []) for g in games]
    if any(links for _, links in originals):
        if site_url:
            lines += ["원본 영상은 한울타리 사이트에 로그인하면 볼 수 있습니다.", site_url + VIDEO_PAGE]
        else:
            lines.append("[원본 영상]")
            for g, links in originals:
                for k, link in enumerate(links, start=1):
                    lines += [g["label"] + (f" ({k}/{len(links)})" if len(links) > 1 else ""), link]
    return "\n".join(lines).strip()


def auto_publish_at(match_date: str, now: datetime) -> str:
    """검토가 없을 때 자동 게시하는 시각: 경기 다음 날 09:00 KST(MONTHLY_PLAN.md Q9).

    처리가 늦어 그 시각이 6시간 안이거나 이미 지났으면(밀린 경기를 한꺼번에 올린 경우) 그 뒤의 첫 09:00으로
    미룬다 — 검토할 틈 없이 바로 올라가 버리지 않게.
    """
    at = datetime.strptime(match_date, "%Y-%m-%d").replace(tzinfo=KST) + timedelta(days=1, hours=9)
    earliest = now.astimezone(KST) + timedelta(hours=AUTO_PUBLISH_MIN_REVIEW_HOURS)
    while at < earliest:
        at += timedelta(days=1)
    return at.isoformat(timespec="seconds")


# 한 번의 실행 결과를 알림으로 모으는 이벤트 종류(build_report·build_review_report가 읽는다)
GAME_KINDS = ("game", "none", "yt_fail")        # 경기 하나를 처리한 결과
PROBLEM_KINDS = ("none", "yt_fail", "fail", "2d_fail", "pub_fail", "retitle_fail", "site_fail")
MONTHLY_KINDS = ("monthly", "monthly_fail")     # 월간 영상 결과 — 알림이 따로 간다
# 검토 대기 경기가 있으면 같은 분석 단계의 확인할 일(※ 줄)은 검토 알림에 같이 싣는다
ANALYSIS_NOTE_KINDS = ("none", "fail", "short", "2d_ok", "2d_fail")
# 검토 대기였던 경기가 같은 실행에서 이렇게 끝나면(게시 단계 결과) "검토 준비" 알림을 보내지 않는다
SETTLED_KINDS = ("game", "yt_fail", "skip", "pub_fail")


LOW_BITRATE = re.compile(r"^원본 녹화 화질이 ([\d.]+)Mbps로 낮습니다\.")
SHORT_LISTED = 3                                # 짧은 영상 이름은 이만큼만 적는다


def _duration_text(sec: float) -> str:
    return f"{sec:.0f}초" if sec < 60 else f"{sec / 60:.1f}분"


def _join_labels(labels: list[str]) -> str:
    """["1경기", "2경기"] → "1·2경기"."""
    labels = list(dict.fromkeys(labels))
    if len(labels) > 1 and all(x.endswith("경기") for x in labels):
        return "·".join(x.removesuffix("경기") for x in labels) + "경기"
    return "·".join(labels)


def _warning_notes(events: list[dict]) -> list[str]:
    """경기마다 붙은 경고 → ※ 줄. 같은 경고는 한 줄로 묶는다(비트레이트는 경기마다 조금씩 달라 가장 낮은 값으로)."""
    groups: dict[str, dict] = {}
    for e in events:
        for w in e.get("warnings", []):
            low = LOW_BITRATE.match(w)
            g = groups.setdefault("low_bitrate" if low else w, {"labels": [], "text": w, "mbps": None})
            g["labels"].append(e.get("label", ""))
            if low and (g["mbps"] is None or float(low[1]) < g["mbps"]):
                g["mbps"], g["text"] = float(low[1]), w
    return [f"※ {_join_labels(g['labels'])}: {g['text']}" for g in groups.values()]


def _short_note(events: list[dict]) -> list[str]:
    short = [e for e in events if e["kind"] == "short"]
    if not short:
        return []
    listed = ", ".join(f"{e['names']} {_duration_text(e['duration'])}" for e in short[:SHORT_LISTED])
    more = f" 외 {len(short) - SHORT_LISTED}개" if len(short) > SHORT_LISTED else ""
    note = (f"※ 짧은 영상 {len(short)}개는 건너뛰었습니다 ({listed}{more}). "
            f"{short[0]['min_sec'] / 60:.0f}분보다 짧으면 만들지 않습니다.")
    if any(e["duration"] >= 60 for e in short):     # 몇 초짜리는 잘못 눌린 촬영이지만, 몇 분짜리는 경기 뒷부분일 수 있다
        note += ("\n경기 뒷부분이라면 04_failed의 이 파일과 앞부분 파일을 함께 01_inbox로 옮겨 주세요. "
                 "둘을 합쳐 처리합니다.")
    return [note]


def report_notes(events: list[dict]) -> list[str]:
    """이벤트 → ※ 줄(확인할 일). BAND 글에는 넣지 않고 따로 보낸다."""
    notes = _warning_notes(events) + _short_note(events)
    for e in events:
        kind, label = e["kind"], e.get("label", "")
        if kind == "none":
            notes.append(f"※ {label}: 하이라이트 없음 — 채택된 장면이 없어 YouTube에 올리지 않았습니다 "
                         f"(후보 {e['cands']}개, 확인필요 {e['maybe']}개). 원본은 HLEditor/03_done에 있습니다.")
        elif kind == "yt_fail":
            help_text = f"\n{AUTH_HELP}" if "인증" in (e["error"] or "") else ""
            notes.append(f"※ {label}: YouTube 업로드 실패 — {e['error']}\n"
                         f"하이라이트는 Drive HLEditor/05_output에 올려 두었습니다: {e['link']}{help_text}")
        elif kind == "fail":
            notes.append(f"※ 처리 실패 — {e['names']}: {e['reason']}\n"
                         "원본은 HLEditor/04_failed에 있습니다. 01_inbox로 옮기면 다시 처리합니다.")
        elif kind == "pub_fail":
            notes.append(f"※ {label}: 게시 실패 — {e['reason']}\n검토 페이지에서 다시 게시할 수 있습니다.")
        elif kind == "skip":
            notes.append(f"※ {label}: 모든 장면이 '잘못 잡힘'으로 표시돼 YouTube에 올리지 않았습니다.")
        elif kind == "retitle_fail":
            notes.append(f"※ {label}: YouTube 제목을 바꾸지 못했습니다 — {e['reason']}")
        elif kind == "site_fail":
            notes.append(f"※ {label}: 한울타리 경기 기록에 링크를 붙이지 못했습니다 — {e['reason']}. "
                         "YouTube 게시는 끝났고, 다음 실행 때 다시 보냅니다.")
        elif kind == "2d_ok":
            notes.append(f"※ {label}: 2D 영상을 Drive HLEditor/05_output에 올렸습니다: {e['link']}")
        elif kind == "2d_fail":
            notes.append(f"※ {label}: 2D 변환 실패 — {e['error']} (하이라이트는 정상 처리됨)")
    return notes


def build_report(events: list[dict], days: dict[str, dict],
                 site_url: str = "") -> list[tuple[str, str, list[str]]]:
    """실행 결과 이벤트 → 보낼 알림 [(제목, 본문, 태그), ...].

    BAND에 붙일 글과 확인할 일(※ 줄)은 서로 다른 알림이다 — 탭하면 본문 전체가 복사되므로 섞으면 ※ 줄까지 딸려 간다.
    폰에서는 나중에 온 알림이 위에 보여 BAND 글을 마지막에 보낸다.
    """
    published = sum(1 for e in events if e["kind"] == "game")
    videos = sum(e.get("files", 0) for e in events if e["kind"] in GAME_KINDS + ("fail", "short"))
    problems = any(e["kind"] in PROBLEM_KINDS for e in events)
    dates = list(dict.fromkeys(e["date"] for e in events if e["kind"] in GAME_KINDS))
    posts = [band_text(days[d], site_url) for d in dates
             if d in days and any(g.get("yt_url") for g in days[d].get("games", []))]
    notes = report_notes(events)
    # 게시 단계(검토 뒤 게시)는 영상을 새로 처리하지 않아 처리 개수가 0이다 — 그땐 괄호를 뺀다
    count = f" (영상 {videos}개 처리)" if videos else ""

    out = []
    if notes or not posts:
        head = "하이라이트 확인 필요" if published else "올라간 하이라이트 없음 · 확인 필요"
        out.append((head + (f" {len(notes)}건" if notes else "") + ("" if posts else count),
                    "\n\n".join(notes) or "이번 실행에서 새로 올라간 영상이 없습니다.",
                    ["warning"] if problems else ["memo"]))
    if posts:
        head = f"하이라이트 {published}경기 완료 · 밴드에 붙일 글" if published else "밴드에 붙일 글"
        out.append((head + count, "\n\n".join(posts), ["soccer"]))
    return out


def _month_day_text(date_str: str) -> str:
    _, m, d = date_str.split("-")
    return f"{int(m)}월 {int(d)}일"


def _month_day(date_str: str) -> str:
    _, m, d = date_str.split("-")
    return f"{int(m)}/{int(d)}"


def build_review_report(events: list[dict], review_url: str = "") -> tuple[str, str, list[str], str | None]:
    """검토 대기 경기 → (제목, 본문, 태그, click). BAND 글 대신 보낸다 — 누르면 검토 페이지가 열린다.

    본문은 경기 목록과 자동 게시 안내, 뒤에 ※ 줄(확인할 일). 날짜가 하나면 그날 검토 화면으로 바로 간다.
    """
    pending = [e for e in events if e["kind"] == "pending"]
    dates = list(dict.fromkeys(e["date"] for e in pending))
    title = f"{'·'.join(_month_day(d) for d in dates)} 하이라이트 검토 준비 — {len(pending)}경기"
    lines = [f"· {e['name']} (클립 {e['clips']}개)" for e in pending]
    auto_at = min(e["auto_at"] for e in pending)
    lines += ["", f"{_month_day(auto_at[:10])} 오전 {int(auto_at[11:13])}시까지 검토가 없으면 "
                  "전체 장면으로 자동 게시합니다."]
    notes = report_notes(events)
    message = "\n".join(lines) + ("\n\n" + "\n".join(notes) if notes else "")
    problems = any(e["kind"] in PROBLEM_KINDS for e in events)
    click = None
    if review_url:
        sep = "&" if "?" in review_url else "?"
        click = f"{review_url}{sep}page=review" + (f"&date={dates[0]}" if len(dates) == 1 else "")
    return title, message, ["soccer"] + (["warning"] if problems else []), click


# ─── 런타임 준비 (Kaggle) ────────────────────────────────────────────────────
def ensure_runtime_deps() -> None:
    """Kaggle 기본 이미지에 없거나 오래된 패키지만 설치한다(이미 맞으면 pip가 건너뛴다)."""
    subprocess.run([sys.executable, "-m", "pip", "install", "-q", *RUNTIME_PACKAGES], check=False)


def ensure_title_font(workdir: Path) -> str | None:
    """워터마크용 한글 폰트를 준비한다. 없으면 나눔고딕(OFL)을 받아 쓴다. 실패하면 워터마크만 생략."""
    if os.path.exists(sh.TITLE_FONT):
        return sh.TITLE_FONT
    dest = Path(workdir) / "NanumGothic-Regular.ttf"
    try:
        if not dest.exists():
            import requests
            r = requests.get(NANUM_FONT_URL, timeout=60)
            r.raise_for_status()
            dest.write_bytes(r.content)
        sh.TITLE_FONT = str(dest)
        os.environ["HL_TITLE_FONT"] = str(dest)
        return str(dest)
    except Exception as e:
        log(f"워터마크 폰트 준비 실패 — 워터마크 없이 진행: {e!r}")
        return None


def google_credentials(secrets: dict):
    """refresh token으로 자격 증명을 만들고 바로 갱신해 본다(인증이 죽었으면 여기서 실패)."""
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    creds = Credentials(
        token=None,
        refresh_token=secrets["GOOGLE_REFRESH_TOKEN"],
        token_uri="https://oauth2.googleapis.com/token",
        client_id=secrets["GOOGLE_CLIENT_ID"],
        client_secret=secrets["GOOGLE_CLIENT_SECRET"],
        scopes=GOOGLE_SCOPES,
    )
    creds.refresh(Request())
    return creds


def prepare_youtube_token(creds, workdir: Path) -> Path:
    """youtube_uploader가 읽는 형식(_save_token과 동일)으로 토큰 파일을 임시 경로에 만든다."""
    path = Path(workdir) / "youtube_token.json"
    expiry = getattr(creds, "expiry", None)
    path.write_text(json.dumps({
        "token": creds.token,
        "refresh_token": creds.refresh_token,
        "token_uri": creds.token_uri,
        "client_id": creds.client_id,
        "client_secret": creds.client_secret,
        "scopes": list(creds.scopes or GOOGLE_SCOPES),
        "expiry": expiry.isoformat() if isinstance(expiry, datetime) else None,
    }), encoding="utf-8")
    yt_up.TOKEN_FILE = path
    return path


def gpu_available() -> bool:
    if not shutil.which("nvidia-smi"):
        return False
    try:
        return subprocess.run(["nvidia-smi"], capture_output=True, timeout=30).returncode == 0
    except Exception:
        return False


# ─── 러너 ────────────────────────────────────────────────────────────────────
@dataclass
class LocalPart:
    remote: RemoteFile
    source: str
    path: Path
    info: MediaInfo
    meta: grouping.FileMeta


class InboxRunner:
    def __init__(self, store, notifier: Notifier, settings: Settings, *, workdir,
                 gpu: bool = False, now=utcnow, sleep=time.sleep, log=log):
        self.store = store
        self.notify = notifier
        self.s = settings
        self.workdir = Path(workdir)
        self.gpu = gpu
        self.now = now
        self.sleep = sleep
        self.log = log
        self.claims: dict = store.read_json(CLAIMS_FILE) or {}
        # 한울타리 경기 기록 사이트에 하이라이트 링크 보내기 — platform_sync.py
        # 값은 비밀값(PLATFORM_URL·PLATFORM_KEY)이 먼저, 없으면 Drive _state/platform.json({"url","key"}).
        # Drive 쪽은 폰에서도 넣을 수 있게 둔 길이다(Kaggle 데이터셋은 PC에서 파일을 올려야 한다). 둘 다 없으면 꺼짐.
        # 그다음은 같은 폴더의 구글 문서 `platform` — 폰 Drive 앱에서 만들어 키만 붙여 넣으면 된다(parse_doc).
        p_url, p_key = settings.platform_url, settings.platform_key
        if not (p_url and p_key):
            try:
                doc = store.read_json(PLATFORM_FILE) or {}
                p_url = p_url or str(doc.get("url") or "").strip()
                p_key = p_key or str(doc.get("key") or "").strip()
            except Exception as e:                      # 못 읽어도 처리는 그대로 — 링크만 안 보낸다
                log(f"[경기 기록] {PLATFORM_FILE}를 읽지 못해 넘어갑니다: {type(e).__name__}")
        if not (p_url and p_key) and hasattr(store, "read_doc_text"):
            try:
                d_url, d_key = parse_doc(store.read_doc_text(PLATFORM_DOC))
                if d_key:
                    p_url, p_key = p_url or d_url, p_key or d_key
            except Exception as e:
                log(f"[경기 기록] 구글 문서 {PLATFORM_DOC}를 읽지 못해 연동을 끕니다: {type(e).__name__}")
        self.platform = PlatformSync(p_url, p_key, dry_run=settings.dry_run, log=log, store=store)
        self.publisher = Publisher(self)                # 검토 뒤 게시·제목 변경(requests.json) — publish.py
        self.judging = Judging(self)                    # 회원 골 판독 — 짧은 영상 보내기·YouTube 구간 정보(judging.py)
        self.monthly = MonthlyBuilder(self)             # 월간 영상(requests.json) — monthly.py
        self.local: dict[str, LocalPart] = {}
        self.report: list[dict] = []                    # 아직 알리지 않은 결과 — flush_report가 한 통으로 보낸다
        self.last_activity: datetime | None = None      # 마지막으로 영상을 받거나 경기를 끝낸 시각
        self.summary: dict = {"started_at": iso(now()), "gpu": gpu,
                              "games": [], "failed": [], "released": []}

    # 상태 파일 --------------------------------------------------------------
    def _save_claims(self) -> None:
        self.store.write_json(CLAIMS_FILE, self.claims)

    def _set_claim(self, rf: RemoteFile, **fields) -> None:
        entry = self.claims.setdefault(rf.id, {"name": rf.name})
        entry.update(fields, updated_at=iso(self.now()))
        self._save_claims()

    # 실행 루프 --------------------------------------------------------------
    def process_requests(self, monthly: bool = False) -> None:
        """Apps Script가 requests.json에 넣은 요청을 처리한다 — 게시·제목 변경(publish.py), monthly=True면 월간 영상(monthly.py)도.

        게시·제목 변경은 가볍고 빨리 나가야 해서 실행 시작·기다리는 동안에도 처리하지만, 월간은 클립 내려받기와
        재인코딩에 수 분~수십 분이 걸려 같은 실행의 경기 영상 처리를 늦추므로 인박스를 다 처리한 뒤(run의 마지막)에만 한다.
        요청이 없으면 아무 일도 안 한다. 대기열은 읽기만 한다(처리 여부는 대상 파일의 상태로 판단 — Apps Script가 정리).
        """
        try:
            doc = self.store.read_json(REQUESTS_FILE)
        except Exception as e:
            if is_auth_error(e):
                raise
            self.log(f"요청 대기열을 읽지 못했습니다(다음에 다시 확인): {e!r}")
            return
        items = (doc or {}).get("items") or []
        if items:
            self.publisher.handle(items)
            if monthly:
                self.monthly.handle(items)

    def run(self) -> dict:
        self.recover_processing()
        self.cleanup()
        self.platform.flush()     # 지난 실행에서 경기 기록 사이트로 못 보낸 링크
        self.process_requests()   # 게시 요청은 빨리 나가야 하므로 인박스보다 먼저
        self.judging.sync()       # 회원들이 판독을 마친 경기와 방금 게시한 경기의 짧은 영상
        deadline = self.now() + timedelta(seconds=MAX_RUN_SEC)
        while True:
            claimed = self.claim_new()
            ready, waiting = grouping.group_parts(
                [p.meta for p in self.local.values()], self.now(),
                settle_sec=self.s.settle_sec, wait_next_part_sec=self.s.wait_next_part_sec)
            for group in ready:
                self.process_group(group)
            if ready:
                continue          # 처리하는 동안 새 영상이 왔을 수 있으니 바로 다시 확인한다
            if not waiting and not claimed:
                if not self._lingering(deadline):
                    break         # 인박스가 비었고 기다리는 경기도 없다
                self.process_requests()   # 기다리는 동안 들어온 게시 요청도 바로 처리한다
                self.sleep(POLL_SEC)
                continue
            if self.s.once or self.now() >= deadline:
                self.release_waiting()
                break
            self.process_requests()
            self.sleep(POLL_SEC)
        self.process_requests(monthly=True)   # 인박스를 다 처리한 뒤: 그동안 들어온 게시 요청 + 월간 영상(오래 걸린다)
        for item in self.platform.flush():      # 한 번 더 보내 보고, 이번에 게시한 경기가 아직 안 갔으면 알림에 싣는다
            body = item["body"]
            if (body["date"], body["label"]) in self.platform.fresh:
                self._record("site_fail", date=body["date"], label=f"{body['label']}경기", reason=item["error"])
        self.judging.sync()                    # 링크가 다 간 뒤 — 사이트에 경기가 있어야 짧은 영상을 붙일 수 있다
        self.flush_report()
        self.summary["finished_at"] = iso(self.now())
        return self.summary

    def _lingering(self, deadline: datetime) -> bool:
        """처리를 마친 뒤에도 새 업로드가 더 올지 잠깐 기다릴지.

        영상을 여러 개 올리면 도착 간격이 길어 인박스가 중간에 비기도 한다. 바로 끝내면
        남은 영상이 새 실행·새 알림이 되므로, 마지막 활동 후 linger_sec 동안 더 기다린다.
        """
        if self.last_activity is None or self.s.once or self.s.linger_sec <= 0:
            return False
        now = self.now()
        return now < deadline and (now - self.last_activity).total_seconds() < self.s.linger_sec

    def _touch(self) -> None:
        self.last_activity = self.now()

    # 알림 ------------------------------------------------------------------
    def _record(self, kind: str, **fields) -> None:
        self.report.append({"kind": kind, **fields})

    def _day_for(self, date: str, events: list[dict]) -> dict | None:
        """그날 게시 목록. 저장소를 못 읽으면(인증 만료 등) 이번 실행의 결과만으로 만든다."""
        try:
            day = self.store.read_json(day_file(date))
        except Exception as e:
            self.log(f"날짜 기록({date})을 읽지 못해 이번 실행 결과만 알립니다: {e!r}")
            day = None
        if day:
            return day
        games = [{"label": e["label"], "yt_url": e.get("yt_url")}
                 for e in events if e["kind"] in GAME_KINDS and e["date"] == date]
        return {"date": date, "games": games} if games else None

    def flush_report(self) -> None:
        """모아 둔 결과를 알림으로 보낸다 — 올린 영상을 다 처리한 뒤 한 번만.

        검토 대기(pending) 경기가 있으면 BAND 글 대신 "검토 준비" 알림을 먼저 보낸다(누르면 검토 페이지).
        그 실행에서 게시를 끝낸 경기가 있으면 BAND 글 알림은 따로 한 통 더 간다 — 그 본문은 복사해서 붙이는 글이라
        검토 안내와 섞지 않는다.
        """
        events, self.report = self.report, []
        if not events:
            return
        game_events = [e for e in events if e["kind"] not in MONTHLY_KINDS]
        self._flush_game_events(game_events)
        if game_events:
            self.platform.send_notes(report_notes(game_events))
        # 월간 영상 결과는 경기 하이라이트 알림과 섞지 않고(본문이 BAND에 붙여넣는 글이다) 한 통씩 따로, 경기 알림 뒤에 보낸다
        for e in [e for e in events if e["kind"] in MONTHLY_KINDS]:
            title, message, tags = build_monthly_report(e)
            self.notify.send(title, message, tags=tags)

    def _flush_game_events(self, events: list[dict]) -> None:
        if not events:
            return
        rest = [e for e in events if e["kind"] != "pending"]
        pending = [e for e in events if e["kind"] == "pending"]
        # 같은 실행 안에서 검토·게시까지 끝난 경기는 "검토 준비" 알림에서 뺀다 — 이미 끝났는데 검토 링크가 가면 헷갈린다.
        # 분석 때 붙은 ※ 줄(원본 화질 등)은 게시 결과 쪽으로 옮겨 확인할 일 알림에 남긴다.
        settled = {}
        for e in rest:
            if e["kind"] in SETTLED_KINDS:
                settled.setdefault((e.get("date"), e.get("label")), e)
        still = []
        for e in pending:
            done = settled.get((e.get("date"), e.get("label")))
            if done is None:
                still.append(e)
                continue
            done["warnings"] = list(dict.fromkeys([*e.get("warnings", []), *done.get("warnings", [])]))
            done["files"] = max(done.get("files", 0), e.get("files", 0))
        pending = still
        if pending:
            carry = [e for e in rest if e["kind"] in ANALYSIS_NOTE_KINDS]
            rest = [e for e in rest if e not in carry]
            title, message, tags, click = build_review_report(pending + carry, self.s.review_url)
            self.notify.send(title, message, tags=tags, click=click)
        if not rest:
            return
        days = {}
        for date in dict.fromkeys(e["date"] for e in rest if e["kind"] in GAME_KINDS):
            day = self._day_for(date, rest)
            if day:
                days[date] = day
        for title, message, tags in build_report(rest, days, self.platform.url if self.platform.enabled else ""):
            self.notify.send(title, message, tags=tags)

    def recover_processing(self) -> None:
        """지난 실행이 죽고 02_processing에 남긴 파일을 원래 폴더로 되돌린다."""
        for rf in self.store.list("processing"):
            source = self.claims.get(rf.id, {}).get("source", "inbox")
            if self.store.move(rf, "processing", source):
                self.log(f"지난 실행에서 남은 파일을 되돌림: {rf.name} → {source}")
                self._set_claim(rf, source=source, status="recovered")

    def cleanup(self) -> None:
        """보관 기간이 지난 03_done 원본을 휴지통으로 보내고(영구 삭제 아님) 오래된 기록을 정리한다.

        보관 일수가 0(기본)이면 원본은 지우지 않는다 — 공유한 "전체 영상" 링크가 끊기지 않게.
        """
        now = self.now()
        keep = timedelta(days=self.s.retention_days)
        for rf in (self.store.list("done") if self.s.retention_days > 0 else []):
            done_at = from_iso(self.claims.get(rf.id, {}).get("done_at")) or rf.created_utc
            if now - done_at >= keep:
                self.store.trash(rf, "done")
                self.claims.pop(rf.id, None)
                self.log(f"보관 기간 지남 → 휴지통: {rf.name}")
        stale = [fid for fid, e in self.claims.items()
                 if e.get("status") in ("done", "failed")
                 and (from_iso(e.get("updated_at")) or now) < now - timedelta(days=CLAIM_KEEP_DAYS)]
        for fid in stale:
            self.claims.pop(fid, None)
        self._save_claims()
        # 06_clips의 클립 정리(MONTHLY_PLAN.md 3-8) — 월간이 끝나고 7일, 늦어도 경기일 + 75일. 인증 오류만 위로
        try:
            cleanup_clips(self)
        except Exception as e:
            if is_auth_error(e):
                raise
            self.log(f"클립 정리를 건너뜁니다(다음 실행에서 다시): {e!r}")

    def claim_new(self) -> list[str]:
        keys = ["inbox"] + (["inbox_2d"] if self.gpu else [])
        claimed = []
        for key in keys:
            for rf in self.store.list(key):
                prev = self.claims.get(rf.id, {})
                # 처리 도중 죽어서 되돌려진 파일만 시도 횟수를 누적한다.
                # 사용자가 04_failed에서 다시 넣은 파일은 새로 1회부터 센다.
                crashed = prev.get("status") in ("processing", "recovered")
                attempts = int(prev.get("attempts", 0)) + 1 if crashed else 1
                if not self.store.move(rf, key, "processing"):
                    continue
                self._set_claim(rf, source=key, attempts=attempts, status="processing")
                claimed.append(rf.id)
                self._touch()
                if attempts > MAX_ATTEMPTS:
                    self._fail([rf], f"{MAX_ATTEMPTS}번 처리하다 중간에 멈춰서 더 이상 "
                                     "자동으로 처리하지 않습니다. Kaggle 로그를 확인해 주세요.")
                    continue
                try:
                    path = self.store.download(rf, self.workdir / "in" / _safe_name(rf))
                    info = probe_media(path)
                except Exception as e:
                    if is_auth_error(e):
                        raise
                    self._fail([rf], f"영상을 받거나 읽지 못했습니다: {e}")
                    continue
                meta = grouping.FileMeta(id=rf.id, name=rf.name, duration=info.duration,
                                         start_utc=info.start_utc, arrived_utc=rf.created_utc,
                                         source=key)
                self.local[rf.id] = LocalPart(remote=rf, source=key, path=path, info=info, meta=meta)
                self.log(f"받음: {rf.name} ({info.duration / 60:.1f}분, {key})")
        return claimed

    def release_waiting(self) -> None:
        """기다리던 파트를 원래 폴더로 되돌린다 — 다음 실행이 이어서 처리한다."""
        for part in list(self.local.values()):
            if self.store.move(part.remote, "processing", part.source):
                self._set_claim(part.remote, status="released")
                self.summary["released"].append(part.remote.name)
            self._drop_local(part)

    # 경기 처리 --------------------------------------------------------------
    def process_group(self, group: grouping.Group) -> None:
        parts = [self.local[f.id] for f in group.files]
        names = ", ".join(p.remote.name for p in parts)
        game_dir = self.workdir / f"game_{uuid.uuid4().hex[:8]}"
        game_dir.mkdir(parents=True, exist_ok=True)
        try:
            self._process_game(group, parts, game_dir)
        except Exception as e:
            if is_auth_error(e):
                raise
            self.log(f"처리 실패 ({names}): {e!r}")
            self._fail([p.remote for p in parts], f"처리 중 오류가 났습니다: {e}")
        finally:
            shutil.rmtree(game_dir, ignore_errors=True)
            for p in parts:
                self._drop_local(p)
            self._touch()

    def _process_game(self, group: grouping.Group, parts: list[LocalPart], game_dir: Path) -> None:
        match_date = kst_date(group.start_utc or group.files[0].arrived_utc)
        warnings = list(dict.fromkeys(w for w in (quality_warning(p.info) for p in parts) if w))
        if group.timed_out:
            warnings.append(f"다음 파트가 오지 않아 도착한 부분만 처리했습니다 — 30분에서 끝난 파일이라 뒷부분 파일을 "
                            f"{self.s.wait_next_part_sec / 60:.0f}분 기다렸습니다. 딱 30분 경기였다면 무시하세요.")
        if len(parts) > 1:
            self.log(f"나뉜 파일 {len(parts)}개를 한 경기로 합칩니다")      # 정상 동작이라 알림에는 넣지 않는다

        if group.duration < self.s.min_game_sec:
            self._fail([p.remote for p in parts],
                       f"영상이 {_duration_text(group.duration)}로 너무 짧아 처리하지 않았습니다 "
                       f"(최소 {self.s.min_game_sec / 60:.0f}분).",
                       kind="short", duration=group.duration, min_sec=self.s.min_game_sec)
            return

        if len(parts) == 1:
            video = parts[0].path
        else:
            video = Path(sh.concat_videos([p.path for p in parts], game_dir / "merged.mp4",
                                          workdir=game_dir))
        day = self.store.read_json(day_file(match_date)) or {"date": match_date, "games": []}
        label = next_label(day)
        name = naming.game_name(match_date, label)      # YouTube 제목·설명·BAND 줄(Phase 1은 상대팀 없음)
        file_name = naming.game_name(match_date, label, for_file=True)   # Drive 파일 이름에 쓰는 형태
        self.log(f"[{label}] 처리 시작 — {', '.join(p.remote.name for p in parts)} "
                 f"({group.duration / 60:.1f}분, {match_date})")

        preset = sh.SENSITIVITY_PRESETS[self.s.sensitivity]
        cands = sh.detect_spikes(str(video), game_dir, percentile=preset["percentile"],
                                 min_db=preset["min_db"])
        gemini_key = None if self.s.no_vision else self.s.gemini_key
        # AI 테마 판별(HL_THEME)은 후보 분석과 동시에 돈다 — 분석이 예외로 끝나도 기다렸다가 나간다(작업 폴더를 지우기 전에)
        theme_job = (self._start_theme(video, game_dir, group.duration, gemini_key, cands)
                     if self.s.hl_theme else None)
        try:
            info = analyze_candidates(video, game_dir, cands, gemini_key=gemini_key, log=self.log)
            selected, maybe = sh.select_segments(cands, sh.CONF_AUTO, info["vision_used"])
        finally:
            theme = self._finish_theme(theme_job, label, warnings) if self.s.hl_theme else None
        if self.s.max_segments:
            strongest = sorted(selected, key=lambda c: c.get("delta_db", 0), reverse=True)
            selected = sorted(strongest[: self.s.max_segments], key=lambda c: c["peak"])
        self.log(f"[{label}] 후보 {len(cands)}개 → 채택 {len(selected)}개 (확인필요 {len(maybe)}개), "
                 f"팬 {info['pan']}, 비용 ${(info['usage'] or {}).get('cost_usd', 0)}")
        if self.s.goal_check_model and gemini_key and selected:
            info["goal_check"] = goal_check.recheck(video, game_dir, selected, gemini_key,
                                                    self.s.goal_check_model, log=self.log)
            self.log(f"[{label}] 골 재판독 {info['goal_check']}")
        windows = None
        if theme is not None and selected:
            # 데시벨 구간은 10초(theme_scan.DB_PRE_SEC·DB_POST_SEC) — 13초면 데시벨 장면만으로 7분이 차 AI 장면 자리가 없다
            windows = theme_scan.plan_windows(selected, theme["scenes"], group.duration,
                                              pre_sec=theme_scan.DB_PRE_SEC, post_sec=theme_scan.DB_POST_SEC,
                                              limit_sec=self.s.weekly_max_min * 60 - theme_scan.ENCODE_MARGIN_SEC)
            theme["db_clip_sec"] = [theme_scan.DB_PRE_SEC, theme_scan.DB_POST_SEC]
            theme["windows"] = _window_records(windows)
            n = theme_scan.summarize(windows)
            self.log(f"[{label}] AI 테마 {len(theme['scenes'])}개(구간 {theme.get('segments', 0)}개, "
                     f"${theme.get('cost_usd', 0)}) → {self.s.weekly_max_min:g}분 규칙: 데시벨 {n['db']} · "
                     f"데시벨+AI {n['db+ai']} · AI {n['ai']}, {theme_scan.mmss(n['seconds'])}")
        self._save_results(match_date, label, video, group, cands, info, theme=theme)

        errors = judge_errors(cands) if info["vision_used"] else []
        billing = [e for e in errors if e.startswith(sh.BILLING_ERROR_PREFIX)]
        if billing:
            first = next((e for e in billing if "판별하지 않음" not in e), billing[0])
            self.log(f"[{label}] AI 판별 결제·크레딧 오류 {len(billing)}/{len(cands)}개 — {first}")
            raise RuntimeError(GEMINI_CREDIT_HELP)
        if errors:
            sample = Counter(errors).most_common(1)[0][0]
            self.log(f"[{label}] AI 판별 오류 {len(errors)}/{len(cands)}개 — 가장 많은 사유: {sample}")
            if len(errors) >= len(cands) * JUDGE_FAIL_RATIO:
                raise RuntimeError(f"AI 판별이 후보 {len(cands)}개 중 {len(errors)}개에서 실패했습니다 — {sample}")
            warnings.append(f"AI 판별 오류 {len(errors)}개는 제외하고 처리했습니다 — {sample}")

        record = {"label": label, "yt_url": None, "sources": [p.remote.name for p in parts],
                  "start_kst": group.start_utc.astimezone(KST).isoformat(timespec="minutes")
                  if group.start_utc else None,
                  "processed_at": iso(self.now())}
        game = {"date": match_date, "label": label, "files": len(parts), "warnings": warnings}
        if not selected:
            day["games"].append(record)
            self.store.write_json(day_file(match_date), day)
            self._record("none", **game, cands=len(cands), maybe=len(maybe))
            self._done(parts, file_name, warnings)
            self.summary["games"].append({"label": label, "date": match_date, "yt_url": None})
            return

        out_mp4 = game_dir / f"highlight_{match_date}_{label}.mp4"
        quality = sh.QUALITY_PRESETS[self.s.quality]
        extra = {"windows": windows} if windows is not None else {}      # HL_THEME을 끄면 예전 호출 그대로
        built = sh.build_output(str(video), selected, out_mp4, game_dir, title=self.s.default_title,
                                preset=quality.get("preset"), crf=quality.get("crf"),
                                copy_mode=bool(quality.get("copy")), **extra)
        selected_ids = {id(c) for c in selected}
        approved = [i for i, c in enumerate(cands) if id(c) in selected_ids]   # 썸네일·설명용 — 데시벨 후보 기준
        merged_2d = built.merged if windows is not None else None

        if self.judging.enabled:
            self.judging._quiet(f"{label} 짧은 영상", lambda: self.judging.keep_clips(
                video, match_date, label, _clip_timeline(built), game_dir))
        originals = None
        if self.s.hl_review:
            # 검토 모드(Phase 2): YouTube에 바로 올리지 않고 클립을 06_clips에 남긴 채 pending으로 둔다.
            # 폰에서 태깅하고 "게시"를 누르거나 다음 날 09:00이 되면 게시 단계(publish.py)가 올린다.
            originals = self._done(parts, file_name, warnings)
            auto_at = auto_publish_at(match_date, self.now())
            if self._store_clips(match_date, label, built, originals, quality, warnings,
                                 pending_auto_at=auto_at):
                day["games"].append(record)
                self.store.write_json(day_file(match_date), day)
                self._record("pending", **game, name=name, clips=len(built.clips), auto_at=auto_at)
                self.summary["games"].append({"label": label, "date": match_date, "yt_url": None,
                                              "pending": True})
                if group.wants_2d:
                    self._run_2d(video, selected, out_mp4, label, match_date, game_dir, merged=merged_2d)
                return
            # 클립이 없으면 검토도 게시 단계도 쓸 수 없다 — 영상을 잃지 않도록 예전처럼 바로 올린다
            warnings.append("클립 보관에 실패해 검토 없이 바로 게시했습니다.")

        yt_url, yt_error = self._publish(out_mp4, video, cands, approved, label, name,
                                         built=built if windows is not None else None)

        # 아래에서 경고를 더 붙여도(원본 이름 변경·클립 보관) 알림에 실리도록 warnings를 같은 리스트로 둔다
        # (_record가 game["warnings"]를 그대로 담고, 알림은 마지막에 한 번 만든다).
        if yt_url:
            record["yt_url"] = yt_url
            day["games"].append(record)
            self.store.write_json(day_file(match_date), day)
            self._record("game", **game, yt_url=yt_url)
            if self.s.dry_run:   # 로컬 시험: 결과 영상을 05_output에 남겨 직접 확인할 수 있게
                self.store.upload(out_mp4, "output", naming.highlight_name(file_name))
        else:
            link = self.store.upload(out_mp4, "output", naming.highlight_name(file_name))
            record["backup_link"] = link
            day["games"].append(record)
            self.store.write_json(day_file(match_date), day)
            self._record("yt_fail", **game, error=yt_error, link=link)
        try:
            if originals is None:
                originals = self._done(parts, file_name, warnings)
            if yt_url:                                  # 원본이 03_done으로 옮겨진 뒤에 공유 링크를 기록에 더한다
                shared = self.shared_original_links(originals, label, warnings)
                if shared:
                    record.update(shared)
                    self.store.write_json(day_file(match_date), day)
        finally:        # 한울타리 경기 기록 — 원본 링크까지 담으려고 공유 뒤에 보낸다. 원본 처리가 죽어도 보낸다
            try:
                scenes = scenes_from_clips(_clip_timeline(built), sh.PRE_SEC) if yt_url else None
            except Exception as e:                      # 장면 목록 때문에 링크 보내기를 막지 않는다
                self.log(f"[{label}] 골 장면 목록을 만들지 못했습니다: {e!r}")
                scenes = None
            self.platform.send(match_date, label, yt_url, name, drives=drive_links(record.get("orig_links")),
                               scenes=scenes)
        self.summary["games"].append({"label": label, "date": match_date, "yt_url": yt_url,
                                      "error": yt_error})

        if self.s.hl_clips and not self.s.hl_review:      # 검토 모드는 위에서 이미 시도했다
            self._store_clips(match_date, label, built, originals, quality, warnings,
                              yt_url=yt_url, yt_title=name, yt_error=yt_error)
        if group.wants_2d:
            self._run_2d(video, selected, out_mp4, label, match_date, game_dir, merged=merged_2d)

    # AI 테마 판별 (THEME_PLAN.md 3-4) -----------------------------------------
    def _start_theme(self, video, game_dir: Path, duration: float, gemini_key: str | None, cands: list):
        """테마 판별을 스레드로 시작한다 → (pool, future). 건너뛸 때는 그 사유(str)를 돌려준다.

        Gemini 키가 없거나 --no-vision이면 건너뛴다. 오디오 후보가 하나도 없으면 하이라이트가 안 나오므로
        비용(경기당 약 $0.16)과 시간을 쓰지 않는다.
        """
        if not gemini_key:
            return "Gemini 판별을 쓰지 않는 실행(키 없음·--no-vision)"
        if not cands:
            return "오디오 후보가 없어 하이라이트가 나오지 않는 경기"
        pool = ThreadPoolExecutor(max_workers=1)
        future = pool.submit(theme_scan.run_scan, video, game_dir, duration=duration, api_key=gemini_key,
                             model=self.s.theme_model, fps=self.s.theme_fps, log=self.log)
        return pool, future

    def _finish_theme(self, job, label: str, warnings: list[str]) -> dict:
        """테마 판별 결과를 기다린다 → 결과 JSON의 `theme` 기록. 실패하면 경고를 붙이고 장면 없이(데시벨만) 돌려준다.

        이 단계는 Drive를 건드리지 않으므로 인증 오류로 다시 올릴 일이 없다 — 예외는 모두 경고로 바꾼다.
        """
        empty = {"model": self.s.theme_model, "fps": self.s.theme_fps, "usage": None, "cost_usd": 0.0,
                 "scenes": [], "windows": [], "error": None}
        if isinstance(job, str):
            return {**empty, "skipped": job}
        pool, future = job
        try:
            theme = {**empty, **future.result()}
            failed = theme.get("failed_segments") or []
            if failed:                    # 일부 구간만 실패 — 나머지 구간 장면으로 만든다
                self.log(f"[{label}] AI 테마 판별 일부 실패({len(failed)}구간): {failed}")
                warnings.append(f"AI 테마 판별이 구간 {len(failed)}개에서 실패해 그 부분은 데시벨 장면만 썼습니다 "
                                f"({failed[0][:150]})")
            return theme
        except Exception as e:
            self.log(f"[{label}] AI 테마 판별 실패 — 데시벨 장면만으로 진행: {e!r}")
            warnings.append(f"AI 테마 판별 실패 — 데시벨 장면만으로 만들었습니다 ({str(e)[:150]})")
            return {**empty, "error": str(e)[:300]}
        finally:
            pool.shutdown(wait=True)

    def _publish(self, out_mp4, video, cands, approved, label, title, built=None):
        """YouTube에 올린다. title은 경기 이름(naming.game_name)이고 설명 첫 줄에도 같은 이름을 쓴다.

        built를 주면(7분 규칙으로 구간이 바뀐 경우) 설명의 슈팅 시각을 클립 기록으로 다시 계산한다 —
        검토 뒤 게시(publish.py)와 같은 description_from_clips.
        """
        if self.s.dry_run:
            self.log(f"[{label}] (dry-run) YouTube 제목: {title}")
            return f"https://youtu.be/DRYRUN-{label}", None
        extra = {}
        if built is not None:
            try:
                extra["description"] = description_from_clips(title, _clip_timeline(built), sh.PRE_SEC)
            except Exception as e:        # 설명 때문에 게시를 막지 않는다 — 후보 기준 설명(시각이 조금 틀릴 수 있음)으로
                self.log(f"[{label}] 클립 기록으로 설명을 만들지 못해 후보 기준 설명을 씁니다: {e!r}")
        try:
            upload_mp4 = self.youtube_file(out_mp4, label)
            url = yt_up.publish_highlight(str(upload_mp4), str(video), cands, approved, title, title,
                                          privacy=self.s.youtube_privacy,
                                          pre_sec=sh.PRE_SEC, post_sec=sh.POST_SEC, **extra)
            return url, None
        except Exception as e:
            self.log(f"[{label}] YouTube 업로드 실패: {e!r}")
            return None, str(e)[:300]

    def _save_results(self, match_date, label, video, group, cands, info, theme=None) -> None:
        """판별 결과를 _state에 남긴다 — 나중에 PC에서 검토하거나 2D만 다시 돌릴 때 쓴다."""
        payload = {
            "date": match_date, "label": label, "sources": [f.name for f in group.files],
            "duration": group.duration, "vision_used": info["vision_used"],
            "usage": info["usage"], "pan": info["pan"],
            "params": {"PRE_SEC": sh.PRE_SEC, "POST_SEC": sh.POST_SEC,
                       "SENSITIVITY": self.s.sensitivity, "CONF_AUTO": sh.CONF_AUTO,
                       "VISION_MODEL": sh.VISION_MODEL if info["vision_used"] else None},
            "candidates": cands,
        }
        if info.get("goal_check"):
            payload["goal_check"] = info["goal_check"]
        if theme is not None:             # HL_THEME — AI 테마 장면과 7분 규칙 구간(THEME_PLAN.md 3-5)
            payload["theme"] = theme
        try:
            self.store.write_json(f"results_{match_date}_{label}.json",
                                  json.loads(json.dumps(payload, default=float)))
        except Exception as e:
            if is_auth_error(e):
                raise
            self.log(f"[{label}] 결과 JSON 저장 실패(처리는 계속): {e!r}")

    def _run_2d(self, video, selected, hl_out, label, match_date, game_dir, merged=None) -> None:
        """2D(Dot Play) 변환 — GPU 실행에서만. 실패해도 하이라이트는 이미 전달됐으므로 알림만.

        merged: 하이라이트를 이룬 구간(HL_THEME의 7분 규칙). 없으면 채택 후보로 다시 계산한다.
        """
        if not self.gpu:
            return
        try:
            from kaggle_runner import run_match as rm
            rm.install_packages(rm.CV_PACKAGES)
            # 검출 가중치(수백 MB)를 커널 Output(/kaggle/working) 밖에 받고, 같은 실행의 다음 경기에서 재사용한다
            rm.WORK_DIR = self.workdir
            from dotplay.config import PipelineConfig
            from dotplay.device import resolve_device
            from dotplay.pipeline import run_radar_segments

            device = resolve_device("auto")
            cfg = PipelineConfig(device=device, stride=rm.STRIDE)
            models = rm.resolve_models(device)
            if merged is None:
                merged, _ = sh.get_merged_timeline(selected, sh.PRE_SEC, sh.POST_SEC)
            segments = [(c["start"], c["end"]) for c in merged]
            radar = game_dir / "radar.mp4"
            run_radar_segments(str(video), segments, models, cfg, device, out_video=str(radar))
            final = game_dir / f"highlight_2d_{match_date}_{label}.mp4"
            rm.composite_pip(hl_out, radar, final, sh.run)
            link = self.store.upload(final, "output", naming.twod_name(match_date, label))
            self._record("2d_ok", label=label, link=link)
        except Exception as e:
            if is_auth_error(e):
                raise
            self.log(f"[{label}] 2D 변환 실패: {e!r}")
            self._record("2d_fail", label=label, error=str(e)[:200])

    # 클립 보관 (MONTHLY_PLAN.md Phase 1) ------------------------------------
    def _store_clips(self, match_date: str, label: str, built, originals: list[dict], quality: dict,
                     warnings: list[str], *, yt_url: str | None = None, yt_title: str | None = None,
                     yt_error: str | None = None, pending_auto_at: str | None = None) -> bool:
        """하이라이트를 이룬 클립을 06_clips에 올리고 clips_*.json·games_*.json을 남긴다.

        두 가지 모드:
          · HL_CLIPS(Phase 1): 이미 게시한 경기의 기록 — games는 auto_published(YouTube 실패면 failed).
          · HL_REVIEW(Phase 2, pending_auto_at 지정): 게시 전 경기의 기록 — games는 pending이고 pending_auto_at이
            자동 게시 시각이다. 이 기록이 없으면 검토도 게시도 못 하므로 games 저장 실패도 실패로 본다.

        실패해도 경기 처리를 되돌리지 않는다 — 인증 오류만 위로 올리고, 나머지는
        `※ {label}: 클립 보관 실패 — …` 경고로 알린다. 클립을 일부만 올리면 번호가 하이라이트 속 위치와
        어긋나므로 전부 올리거나, 실패하면 올린 것을 지우고 아무것도 남기지 않는다. 성공이면 True.
        """
        pending = pending_auto_at is not None
        created_at = iso(self.now())
        uploaded: list[RemoteFile] = []
        try:
            clips = self._upload_clips(match_date, label, built, uploaded)
            clips_doc = {"date": match_date, "label": label, "created_at": created_at,
                         "encode": _encode_info(quality), "originals": originals, "clips": clips}
            self.store.write_json(clips_file(match_date, label), _jsonable(clips_doc))
        except Exception as e:
            if is_auth_error(e):
                raise
            self.log(f"[{label}] 클립 보관 실패: {e!r}")
            self._discard_clips(uploaded)
            warnings.append(f"클립 보관 실패 — {str(e)[:200]}")
            return False
        self.log(f"[{label}] 클립 {len(clips)}개를 {FOLDERS['clips']}에 보관 "
                 f"(합계 {sum(c['dur'] for c in clips):.1f}초)")

        # 태깅·게시 상태. 나중에 태깅하면 제목·월간에 반영된다(MONTHLY_PLAN.md 3-4).
        game = {"date": match_date, "label": label, "status": "pending", "auto_at": pending_auto_at,
                "kind": None, "opponent": "", "attack_end": None, "switch_at_idx": None,
                "clip_tags": {}, "tagged_at": None, "tag_source": None,
                "published_clips": [], "yt_url": None, "yt_title": None,
                "published_at": None, "attempts": 0, "error": None}
        if not pending:
            published = yt_url is not None
            game.update(status="auto_published" if published else "failed", tag_source="auto",
                        published_clips=[c["idx"] for c in clips] if published else [],
                        yt_url=yt_url, yt_title=yt_title if published else None,
                        published_at=created_at if published else None,
                        error=None if published else yt_error)
        try:
            self.store.write_json(games_file(match_date, label), _jsonable(game))
        except Exception as e:
            if is_auth_error(e):
                raise
            self.log(f"[{label}] 경기 기록(games) 저장 실패: {e!r}")
            if pending:                       # 기록 없이 클립만 있으면 쓸 수 없다 — 치우고 바로 게시하도록 알린다
                self._discard_clips(uploaded)
                warnings.append(f"경기 기록 저장 실패 — {str(e)[:200]}")
                return False
            warnings.append(f"경기 기록 저장 실패 — {str(e)[:200]} (클립은 보관됨)")
        return True

    def _upload_clips(self, match_date: str, label: str, built, uploaded: list[RemoteFile]) -> list[dict]:
        """클립을 06_clips에 올리고 clips_*.json의 `clips` 항목을 만든다. 올린 파일은 uploaded에 쌓는다."""
        clips = []
        ref = field_end.load_reference() if self.s.field_end else None
        for idx, (path, timeline) in enumerate(zip(built.clips, _clip_timeline(built), strict=True), start=1):
            if ref is not None:             # 골대 쪽(건물/나무) — 확신이 없으면 None으로 둔다(검토 페이지에서 사람이 누름)
                timeline["end"], why = field_end.detect_clip_end(
                    path, [c["peak"] for c in timeline["cands"]], timeline["src_start"], timeline["dur"], ref)
                self.log(f"[{label}] 클립 {idx} 골대 쪽: {timeline['end'] or '모름'} ({why})")
            name = naming.clip_name(match_date, label, idx)
            _, file_id = self.store.upload_with_id(path, "clips", name)
            uploaded.append(RemoteFile(id=file_id, name=name, size=0, created_utc=self.now()))
            clips.append({"idx": idx, "name": name, "file_id": file_id, **timeline})
        if ref is not None and clips:
            known = Counter(c["end"] for c in clips if c["end"])
            self.log(f"[{label}] 골대 쪽 판별: 건물 {known[field_end.END_BUILDING]}, 나무 {known[field_end.END_TREE]}, "
                     f"모름 {len(clips) - sum(known.values())}")
        return clips

    def _discard_clips(self, uploaded: list[RemoteFile]) -> None:
        """실패한 보관에서 이미 올라간 클립을 휴지통으로 보낸다(영구 삭제 아님). 못 보내도 로그만 남긴다."""
        for rf in uploaded:
            try:
                self.store.trash(rf, "clips")
            except Exception as e:
                self.log(f"올라간 클립 정리 실패({rf.name}): {e!r}")

    # 상태 전이 --------------------------------------------------------------
    def _done(self, parts: list[LocalPart], game_file: str | None = None,
              warnings: list[str] | None = None) -> list[dict]:
        """원본을 03_done으로 옮기고, game_file이 있으면 `{game_file}_원본[k].mp4`로 이름을 바꾼다.

        이름 변경이 실패해도(같은 이름이 있거나 Drive 오류) 경고만 하고 넘어간다 — 인증 오류는 제외.
        돌려주는 값: 원본마다 {"file_id", "name"}(바뀐 이름, 실패하면 원래 이름) — clips_*.json의 originals.
        """
        originals = []
        for k, p in enumerate(parts, start=1):
            self.store.move(p.remote, "processing", "done")
            self._set_claim(p.remote, status="done", done_at=iso(self.now()))
            entry = {"file_id": p.remote.id, "name": p.remote.name}
            if game_file:
                new_name = naming.original_name(game_file, k, len(parts), Path(p.remote.name).suffix)
                try:
                    renamed = self.store.rename(p.remote, "done", new_name)
                except Exception as e:
                    if is_auth_error(e):
                        raise
                    self.log(f"원본 이름 변경 실패({p.remote.name} → {new_name}): {e!r}")
                    if warnings is not None:
                        warnings.append(f"원본 이름을 바꾸지 못했습니다({p.remote.name}) — {str(e)[:120]}")
                else:
                    if renamed.id != p.remote.id:        # 로컬 저장소는 id가 파일명이라 바뀐다
                        self.claims[renamed.id] = self.claims.pop(p.remote.id, {})
                    self._set_claim(renamed, name=renamed.name, renamed_from=p.remote.name)
                    entry = {"file_id": renamed.id, "name": renamed.name}
            originals.append(entry)
        return originals

    def youtube_file(self, out_mp4, label: str) -> Path:
        """YouTube에 올릴 파일 — YOUTUBE_UPSCALE_HEIGHT가 있으면 그 높이로 키운 사본(같은 폴더), 없으면 out_mp4 그대로.

        키우다 실패하면 게시를 막지 않고 원래 해상도로 올린다(로그만 남긴다).
        """
        out_mp4 = Path(out_mp4)
        target = self.s.youtube_upscale_height
        if not target:
            return out_mp4
        try:
            dst = out_mp4.with_name(f"{out_mp4.stem}_{target}p{out_mp4.suffix}")
            return Path(sh.upscale_for_youtube(out_mp4, dst, target))
        except Exception as e:
            self.log(f"[{label}] {target}p 업스케일 실패 — 원래 해상도로 올립니다: {e!r}")
            return out_mp4

    def shared_original_links(self, originals: list[dict] | None, label: str, warnings: list[str]) -> dict:
        """게시한 경기의 원본(03_done)을 링크 공유로 열고 날짜 기록에 넣을 `{"orig_links": [...]}`를 돌려준다.

        BAND 글의 "전체 영상" 줄이 된다. 끄거나(SHARE_ORIGINALS=0) 하나도 못 열면 빈 dict. 원본이 이미 없으면
        로그만, 그 밖의 실패는 ※ 경고 줄 — 게시 자체는 막지 않는다(인증 오류만 위로).
        """
        if not self.s.share_originals or not originals:
            return {}
        links = []
        for entry in originals:
            try:
                links.append(self.store.share(entry["file_id"], "done"))
            except FileNotFoundError:
                self.log(f"[{label}] 원본이 03_done에 없어 공유하지 않음: {entry.get('name')}")
            except Exception as e:
                if is_auth_error(e):
                    raise
                self.log(f"[{label}] 원본 공유 실패({entry.get('name')}): {e!r}")
                warnings.append(f"원본 공유 링크를 만들지 못했습니다({entry.get('name')}) — {str(e)[:120]}")
        return {"orig_links": links} if links else {}

    def _fail(self, files: list[RemoteFile], reason: str, *, kind: str = "fail", **fields) -> None:
        for rf in files:
            self.store.move(rf, "processing", "failed")
            self._set_claim(rf, status="failed", reason=reason[:300])
        names = ", ".join(rf.name for rf in files)
        self.summary["failed"].append({"files": names, "reason": reason})
        self._record(kind, names=names, files=len(files), reason=reason, **fields)

    def _drop_local(self, part: LocalPart) -> None:
        self.local.pop(part.remote.id, None)
        try:
            part.path.unlink(missing_ok=True)
        except OSError:
            pass


def _safe_name(rf: RemoteFile) -> str:
    return f"{rf.id[:16]}_{re.sub(r'[^0-9A-Za-z가-힣._-]', '_', rf.name)}"


# ─── 진입점 ──────────────────────────────────────────────────────────────────
def _notify_fatal(notifier: Notifier, exc: BaseException) -> None:
    """실행 전체가 멈추는 오류를 폰으로 알린다. 경기 단위 실패는 _fail이 따로 알린다."""
    if is_auth_error(exc):
        notifier.send("Google 인증 만료",
                      f"Drive·YouTube 인증이 만료되어 처리하지 못했습니다.\n{AUTH_HELP}",
                      tags=["warning"])
    else:
        notifier.send("HLEditor 처리기 오류",
                      f"처리기가 멈췄습니다: {str(exc)[:300]}\n"
                      "Kaggle 노트북 hleditor-inbox의 로그를 확인해 주세요. "
                      "올린 영상은 다음 실행 때 다시 처리합니다.", tags=["warning"])


def parse_args(argv=None):
    ap = argparse.ArgumentParser(description="HLEditor 인박스 러너 (폰 업로드 → 자동 하이라이트)")
    ap.add_argument("--local-inbox", help="Drive 대신 이 로컬 폴더를 인박스 저장소로 쓴다(시험용)")
    ap.add_argument("--secrets", help=f"{SECRETS_FILENAME} 경로(기본: /kaggle/input 아래 자동 탐색)")
    ap.add_argument("--dry-run", action="store_true", help="YouTube 업로드·ntfy 발송 대신 콘솔 출력")
    ap.add_argument("--no-vision", action="store_true", help="Gemini 판별 생략(오디오 후보 전체 채택)")
    ap.add_argument("--max-segments", type=int, help="신호가 센 순으로 N개 구간만 빌드(시험용)")
    ap.add_argument("--settle-sec", type=float, help="도착 후 대기 시간(초) 재정의")
    ap.add_argument("--wait-part-min", type=float, help="다음 파트 대기 시간(분) 재정의")
    ap.add_argument("--linger-min", type=float,
                    help="인박스가 빈 뒤 새 업로드를 더 기다리는 시간(분) 재정의(--local-inbox 기본 0)")
    ap.add_argument("--min-game-sec", type=float, help="처리할 최소 경기 길이(초) 재정의")
    ap.add_argument("--once", action="store_true", help="기다리지 않고 한 번만 확인하고 끝낸다")
    ap.add_argument("--clips", action="store_true",
                    help="HL_CLIPS와 같음 — 하이라이트 클립을 06_clips에 보관하고 clips_*/games_*.json을 남긴다(시험용)")
    ap.add_argument("--review", action="store_true",
                    help="HL_REVIEW와 같음 — YouTube에 바로 올리지 않고 pending으로 두었다가 requests.json의 게시 요청을 처리(시험용)")
    ap.add_argument("--theme", action="store_true",
                    help="HL_THEME과 같음 — AI 테마 장면 판별 + 주간 7분 규칙(시험용, Gemini 비용이 든다)")
    ap.add_argument("--no-field-end", action="store_true",
                    help="HL_FIELD_END=0과 같음 — 클립의 골대 쪽(건물/나무) 자동 판별을 끈다")
    ap.add_argument("--workdir", help="임시 작업 폴더(기본: 시스템 임시 폴더/hl_inbox)")
    return ap.parse_args(argv)


def main(argv=None) -> int:
    args = parse_args(argv)
    workdir = Path(args.workdir or tempfile.gettempdir()) / "hl_inbox"
    workdir.mkdir(parents=True, exist_ok=True)
    free_gb = shutil.disk_usage(workdir).free / 1e9
    log(f"인박스 러너 시작 — 작업 폴더 {workdir} (여유 {free_gb:.0f}GB)")

    if args.local_inbox:
        secrets = load_secrets(args.secrets) if args.secrets else {}
        settings = settings_from(secrets, args)
        notifier = Notifier(secrets.get("NTFY_TOPIC", ""), dry_run=args.dry_run, log=log)
        store = LocalStore(args.local_inbox)
        gpu = False
        summary_dir = Path(args.local_inbox)
    else:
        ensure_runtime_deps()
        secrets_path = Path(args.secrets) if args.secrets else find_secrets_file()
        if not secrets_path:
            log(f"{SECRETS_FILENAME}를 찾지 못했습니다 — Kaggle 데이터셋 hl-secrets가 "
                "커널에 붙어 있는지 확인하세요.")
            return 2
        secrets = load_secrets(secrets_path)
        settings = settings_from(secrets, args)
        notifier = Notifier(secrets["NTFY_TOPIC"], dry_run=args.dry_run, log=log)
        log(f"비밀값 로드: Gemini {mask(secrets['GEMINI_API_KEY'])}, "
            f"루트 폴더 {mask(secrets['ROOT_FOLDER_ID'])}")
        try:
            creds = google_credentials(secrets)
            prepare_youtube_token(creds, workdir)
            store = DriveStore(creds, secrets["ROOT_FOLDER_ID"])
        except Exception as e:
            _notify_fatal(notifier, e)
            raise
        ensure_title_font(workdir)
        gpu = gpu_available()
        summary_dir = Path("/kaggle/working") if Path("/kaggle/working").exists() else workdir

    runner = InboxRunner(store, notifier, settings, workdir=workdir, gpu=gpu)
    try:
        summary = runner.run()
    except Exception as e:
        runner.flush_report()     # 이미 끝낸 경기의 결과는 오류 알림보다 먼저 전한다
        _notify_fatal(notifier, e)
        raise
    summary["notifications"] = len(notifier.sent)
    (summary_dir / "run_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    log(f"끝 — 경기 {len(summary['games'])}개, 실패 {len(summary['failed'])}건, "
        f"되돌림 {len(summary['released'])}개")
    return 0


if __name__ == "__main__":
    sys.exit(main())
