#!/usr/bin/env python3
"""
youtube_uploader.py — 축구 하이라이트 YouTube 업로드 모듈

필요 패키지:
  pip install google-api-python-client google-auth-oauthlib google-auth-httplib2
"""

import json
import logging
import os
import re
import subprocess
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

import config

log = logging.getLogger("hl")

# ─── 경로 및 상수 ─────────────────────────────────────────────────────────────
_BASE = Path(__file__).parent
# HL_YOUTUBE_TOKEN_FILE: Kaggle 인박스 러너처럼 저장소 밖(임시 경로)에 토큰을 두는 실행용
TOKEN_FILE = Path(config.get_env("HL_YOUTUBE_TOKEN_FILE") or (_BASE / "youtube_token.json"))
_DEFAULT_SECRETS = _BASE / "client_secrets.json"

SCOPES = [
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube",          # 썸네일 업로드 포함
]

# 액세스 토큰 만료 이 시간 전이면 미리 갱신한다 (업로드 도중 만료 방지)
_REFRESH_MARGIN_SEC = 300

# 토큰이 실제로 무효화됐음을 뜻하는 OAuth 오류 코드.
# 이 경우에만 토큰을 폐기한다 — 네트워크 순단이나 구글 5xx까지 폐기 대상으로 삼으면
# 일시적 장애 한 번에 refresh token이 지워져 매번 재인증해야 한다.
_HARD_AUTH_HINTS = (
    "invalid_grant",
    "invalid_client",
    "unauthorized_client",
    "invalid_token",
    "token has been expired or revoked",
)


# ─── 내부 헬퍼 ────────────────────────────────────────────────────────────────
def _get_secrets_path() -> str | None:
    env_path = config.get_env("YOUTUBE_CLIENT_SECRETS")
    if env_path and Path(env_path).exists():
        return env_path
    if _DEFAULT_SECRETS.exists():
        return str(_DEFAULT_SECRETS)
    return None


def _get_flow(redirect_uri: str):
    from google_auth_oauthlib.flow import Flow  # type: ignore
    secrets_path = _get_secrets_path()
    if not secrets_path:
        raise FileNotFoundError(
            "client_secrets.json 파일 없음. "
            "Google Cloud Console > API 및 서비스 > OAuth 2.0 클라이언트 ID에서 다운로드하세요."
        )
    flow = Flow.from_client_secrets_file(
        secrets_path, scopes=SCOPES, redirect_uri=redirect_uri
    )
    return flow


def _save_token(creds) -> None:
    expiry = getattr(creds, "expiry", None)
    TOKEN_FILE.write_text(json.dumps({
        "token":         creds.token,
        "refresh_token": creds.refresh_token,
        "token_uri":     creds.token_uri,
        "client_id":     creds.client_id,
        "client_secret": creds.client_secret,
        "scopes":        list(creds.scopes or SCOPES),
        # expiry를 저장해야 다음 로드 때 creds.expired가 제대로 계산된다.
        # 저장하지 않으면 만료 여부를 알 수 없어(expiry=None → expired=False)
        # 이미 죽은 액세스 토큰으로 업로드를 시작하게 된다.
        "expiry":        expiry.isoformat() if isinstance(expiry, datetime) else None,
    }), encoding="utf-8")


def _parse_expiry(raw):
    """저장된 expiry 문자열 → naive UTC datetime (google-auth가 쓰는 형식)."""
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw)
    except (TypeError, ValueError):
        return None
    if dt.tzinfo is not None:
        dt = dt.astimezone(UTC).replace(tzinfo=None)
    return dt


def _is_hard_auth_error(exc) -> bool:
    """토큰 폐기가 필요한 인증 오류인지 판별한다.

    네트워크 순단·DNS 실패·구글 5xx·할당량 초과(403)는 토큰과 무관하므로 False.
    """
    try:
        from googleapiclient.errors import HttpError  # type: ignore
        resp = getattr(exc, "resp", None)
        if isinstance(exc, HttpError) and resp is not None:
            return getattr(resp, "status", None) == 401
    except Exception:
        pass
    try:
        from google.auth.exceptions import RefreshError  # type: ignore
        if isinstance(exc, RefreshError):
            return any(h in str(exc).lower() for h in _HARD_AUTH_HINTS)
    except Exception:
        pass
    return False


def _utcnow_naive() -> datetime:
    """google-auth의 creds.expiry는 naive UTC이므로 비교 대상도 naive로 맞춘다."""
    return datetime.now(UTC).replace(tzinfo=None)


def _needs_refresh(creds) -> bool:
    if getattr(creds, "expired", False):
        return True
    expiry = getattr(creds, "expiry", None)
    if expiry is None:
        # expiry를 모르는 토큰(= 이 필드를 저장하지 않던 예전 버전이 만든 파일).
        # 만료 여부를 판단할 수 없으므로 한 번 갱신해 expiry를 채워 넣는다.
        # 이후로는 저장된 expiry로 정상 판단되므로 매번 갱신하지 않는다.
        return True
    if not isinstance(expiry, datetime):
        return False
    return expiry <= _utcnow_naive() + timedelta(seconds=_REFRESH_MARGIN_SEC)


def _get_credentials():
    from google.auth.transport.requests import Request  # type: ignore
    from google.oauth2.credentials import Credentials  # type: ignore
    if not TOKEN_FILE.exists():
        return None
    data = json.loads(TOKEN_FILE.read_text(encoding="utf-8"))
    creds = Credentials(
        token=data.get("token"),
        refresh_token=data.get("refresh_token"),
        token_uri=data.get("token_uri", "https://oauth2.googleapis.com/token"),
        client_id=data.get("client_id"),
        client_secret=data.get("client_secret"),
        scopes=data.get("scopes", SCOPES),
        expiry=_parse_expiry(data.get("expiry")),
    )
    if creds.refresh_token and _needs_refresh(creds):
        try:
            creds.refresh(Request())
            _save_token(creds)
        except Exception as e:
            if _is_hard_auth_error(e):
                log.warning("YouTube refresh token 무효 — 토큰 폐기: %s", e)
                revoke()
                return None
            # 일시적 장애: 토큰을 유지하고 기존 액세스 토큰으로 그대로 시도한다.
            log.warning("YouTube 토큰 갱신 일시 실패 (토큰 유지): %s", e)
    return creds


# PKCE: state → flow 보존 (get_auth_url ~ exchange_code 사이에 flow 유지)
_PENDING_FLOWS: dict = {}


# ─── 공개 API ─────────────────────────────────────────────────────────────────
def has_client_secrets() -> bool:
    """client_secrets.json 파일이 있는지 확인."""
    return _get_secrets_path() is not None


def get_auth_url(redirect_uri: str) -> str:
    """OAuth 인증 URL 반환 (브라우저에서 열어 인증)."""
    flow = _get_flow(redirect_uri)
    auth_url, state = flow.authorization_url(access_type="offline", prompt="consent")
    # PKCE code_verifier가 flow 안에 있으므로 state 키로 보존
    _PENDING_FLOWS[state] = flow
    return auth_url


def exchange_code(code: str, redirect_uri: str, state: str = "") -> None:
    """인증 코드 → 토큰 교환 후 youtube_token.json 저장."""
    # 같은 flow 객체를 재사용해야 PKCE code_verifier가 유효함
    flow = _PENDING_FLOWS.pop(state, None) or _get_flow(redirect_uri)
    flow.fetch_token(code=code)
    _save_token(flow.credentials)


def auth_status() -> dict:
    """인증 상태를 사유와 함께 반환한다.

    reason: "ok" | "no_token" | "unauthorized" | "no_channel" | "network"

    중요: 네트워크 오류(reason="network")일 때는 ok=True로 두고 토큰도 보존한다.
    여기서 미인증으로 단정하면 (1) 토큰이 지워져 재인증을 강요당하고
    (2) 원스톱 파이프라인이 업로드 단계를 조용히 건너뛴다.
    실제로 인증이 죽었는지는 업로드 시도가 판정하게 둔다.
    """
    if not TOKEN_FILE.exists():
        return {"ok": False, "reason": "no_token", "channel": None, "detail": ""}
    try:
        from googleapiclient.discovery import build  # type: ignore
        creds = _get_credentials()
        if not creds:
            return {"ok": False, "reason": "unauthorized", "channel": None,
                    "detail": "refresh token이 만료되었거나 취소되었습니다."}
        yt = build("youtube", "v3", credentials=creds)
        resp = yt.channels().list(part="snippet", mine=True).execute()
        items = resp.get("items", [])
        if not items:
            return {"ok": False, "reason": "no_channel", "channel": None,
                    "detail": "이 계정에 연결된 YouTube 채널이 없습니다."}
        return {
            "ok": True, "reason": "ok", "detail": "",
            "channel": {"id": items[0]["id"], "title": items[0]["snippet"]["title"]},
        }
    except Exception as e:
        if _is_hard_auth_error(e):
            log.warning("YouTube 인증 무효 — 토큰 폐기: %s", e)
            revoke()
            return {"ok": False, "reason": "unauthorized", "channel": None,
                    "detail": str(e)[:200]}
        log.warning("YouTube 인증 확인 중 일시적 오류 (토큰 유지): %s", e)
        return {"ok": True, "reason": "network", "channel": None, "detail": str(e)[:200]}


def is_authenticated() -> bool:
    """현재 유효한 인증 토큰이 있는지 확인하고, 실제 API 호출을 통해 검증한다."""
    return bool(auth_status()["ok"])


def get_channel_info() -> dict | None:
    """인증된 YouTube 채널 정보 반환 (id, title). 실패 시 None (토큰은 건드리지 않음)."""
    return auth_status()["channel"]


def revoke() -> None:
    """토큰 파일 삭제 (로그아웃)."""
    if TOKEN_FILE.exists():
        TOKEN_FILE.unlink()


# ─── 썸네일 추출 ──────────────────────────────────────────────────────────────
def extract_thumbnail(video_path: str, timestamp: float, out_path: str) -> bool:
    """
    원본 영상에서 timestamp 위치 프레임을 JPEG로 추출.
    YouTube 썸네일 권장 크기: 1280×720 (16:9).
    """
    try:
        cmd = [
            "ffmpeg", "-y",
            "-ss", str(max(0.0, timestamp)),
            "-i", video_path,
            "-vframes", "1",
            "-vf", "scale=1280:720:force_original_aspect_ratio=decrease,"
                   "pad=1280:720:(ow-iw)/2:(oh-ih)/2:black",
            "-q:v", "2",
            out_path,
        ]
        subprocess.run(cmd, capture_output=True, check=True, timeout=30)
        return Path(out_path).exists()
    except Exception:
        return False


# ─── 제목 생성 ────────────────────────────────────────────────────────────────
_HASH_NAME_RE = re.compile(r"^[0-9a-f]{24,}$", re.IGNORECASE)


def make_title(base: str, video_name: str, match_date: str, index: int | None = None) -> str:
    """영상별로 구분되는 YouTube 제목: "베이스 | 영상명 | 날짜[ | 번호]".

    static/js/build.js의 ytTitleFor와 같은 규칙이다(웹 UI는 JS 쪽을 쓴다).
    - 영상명은 확장자를 뗀다. 해시처럼 생긴 이름(16진수 24자 이상)은 넣지 않는다.
    - 베이스에 영상명이 이미 들어 있으면 중복해서 넣지 않는다.
    - index: 같은 날짜 영상이 여러 개일 때 붙이는 번호(None이면 생략).
    - YouTube 제목 한도에 맞춰 100자로 자른다.
    """
    vname = re.sub(r"\.[^.]+$", "", video_name or "")
    base = (base or "").strip()
    parts = [base]
    if vname and not _HASH_NAME_RE.match(vname) and vname not in base:
        parts.append(vname)
    parts.append(match_date)
    if index is not None:
        parts.append(str(index))
    return " | ".join(p for p in parts if p)[:100]


# ─── 설명 생성 ────────────────────────────────────────────────────────────────
# 설명에 '슈팅'으로 올리는 판정 유형. 골은 따로 구분하지 않는다(generate_description 참고).
SHOT_TYPES = ("goal", "shot", "save")


def generate_description(
    candidates: list,
    approved: list,
    video_name: str,
    pre_sec: float = 8.0,
    post_sec: float = 5.0,
) -> str:
    """
    승인된 후보 구간으로 YouTube 설명(장면 타임스탬프 목록) 생성.
    - 표기: 골·슈팅·세이브(goal/shot/save)를 모두 '슈팅'으로 묶어 표시. 판정 모델(3.1 Flash-Lite)이
      골과 빗나간 슈팅을 구분하지 못해 득점 여부는 적지 않는다. 같은 이유로 모델의 한 줄 설명(reason)도
      쓰지 않는다 — 실제 골에 '빗나간 슈팅'이라고 적히곤 했다.
    - 타임스탬프: 하이라이트 영상 내 누적 위치 기준 (목록에 없는 구간도 시간은 누적)
    - 해당 장면이 없으면 목록을 통째로 뺀다.
    """
    from soccer_highlights import get_merged_timeline
    base_name = video_name.rsplit(".", 1)[0]

    approved_cands = [candidates[idx] for idx in approved if idx < len(candidates)]
    _, cand_timestamps = get_merged_timeline(approved_cands, pre_sec, post_sec)

    shot_lines = []
    for idx in sorted(approved):
        if idx >= len(candidates):
            continue
        c = candidates[idx]
        ctype = (c.get("type") or "").strip().lower()
        if ctype not in SHOT_TYPES:
            continue

        ts_hl_sec = cand_timestamps.get(id(c), 0.0)
        ts_hl = f"{int(ts_hl_sec // 60)}:{int(ts_hl_sec % 60):02d}"
        peak = float(c.get("peak", 0))
        ts_orig = f"{int(peak // 60)}:{int(peak % 60):02d}"
        shot_lines.append(f"{ts_hl} 슈팅 #{len(shot_lines) + 1}  (원본 {ts_orig})")

    return format_description(base_name, shot_lines)


def description_first_line(name: str) -> str:
    """설명의 첫 줄 — 영상을 다시 올리지 않고 제목만 고칠 때 이 줄도 같이 바꾼다."""
    return f"축구 하이라이트 — {name}"


# 모든 설명의 맨 끝 — 경기 하이라이트(generate_description·러너)와 월간 영상(monthly.py)이 같이 쓴다
DESCRIPTION_FOOTER = [
    "---",
    "이 영상은 HLEditor(https://github.com/sampark0626/HLEditor)로 자동 생성된 하이라이트입니다.",
]


def format_description(name: str, shot_lines: list[str]) -> str:
    """설명 본문: 첫 줄 + (슈팅 장면 목록) + 푸터. generate_description과 러너(publish.py)가 같이 쓴다."""
    lines = [description_first_line(name)]
    if shot_lines:
        lines += ["", "슈팅 장면", *shot_lines]
    lines += ["", *DESCRIPTION_FOOTER]
    return "\n".join(lines)


# ─── 업로드 ───────────────────────────────────────────────────────────────────
def upload_video(
    video_path: str,
    title: str,
    description: str,
    thumbnail_path: str | None = None,
    privacy: str = "public",
    on_progress=None,          # callable(bytes_done, total_bytes) or None
) -> str:
    """
    YouTube에 영상 업로드.
    완료 시 YouTube URL(https://youtu.be/<id>) 반환.
    """
    from googleapiclient.discovery import build  # type: ignore
    from googleapiclient.http import MediaFileUpload  # type: ignore

    creds = _get_credentials()
    if not creds:
        raise RuntimeError("YouTube 인증이 필요합니다. /auth/youtube 로 인증하세요.")

    yt = build("youtube", "v3", credentials=creds)

    body = {
        "snippet": {
            "title": title[:100],
            "description": description,
            "tags": ["축구", "하이라이트", "soccer", "football", "highlight"],
            "categoryId": "17",   # Sports
        },
        "status": {
            "privacyStatus": privacy,
            "selfDeclaredMadeForKids": False,
        },
    }

    file_size = Path(video_path).stat().st_size
    media = MediaFileUpload(
        video_path,
        mimetype="video/mp4",
        resumable=True,
        chunksize=10 * 1024 * 1024,  # 10 MB
    )

    req = yt.videos().insert(part="snippet,status", body=body, media_body=media)

    from google.auth.exceptions import RefreshError  # type: ignore
    response = None
    try:
        while response is None:
            status, response = req.next_chunk()
            if status and on_progress:
                try:
                    on_progress(int(status.resumable_progress), file_size)
                except Exception:
                    pass
    except RefreshError as e:
        # 진짜 만료/취소일 때만 토큰을 폐기한다. 일시적 갱신 실패는 그대로 전파해
        # 재시도(파이프라인 [이어서 진행])로 복구할 수 있게 남겨둔다.
        if _is_hard_auth_error(e):
            revoke()
            raise RuntimeError(
                "YouTube 인증이 만료되었거나 취소되었습니다. 다시 로그인해주세요.") from e
        raise RuntimeError(f"YouTube 토큰 갱신 실패 (일시적 오류일 수 있음): {e}") from e

    video_id = response["id"]
    yt_url = f"https://youtu.be/{video_id}"

    # 썸네일 업로드 (채널 미인증 시 실패 가능 — 무시)
    if thumbnail_path and Path(thumbnail_path).exists():
        try:
            yt.thumbnails().set(
                videoId=video_id,
                media_body=MediaFileUpload(thumbnail_path, mimetype="image/jpeg"),
            ).execute()
        except Exception:
            pass

    return yt_url


def video_id_of(url: str) -> str:
    """YouTube 주소(youtu.be/ID, youtube.com/watch?v=ID, /shorts/ID)에서 영상 id."""
    m = re.search(r"(?:youtu\.be/|[?&]v=|/shorts/|/embed/|/live/)([\w-]{11})", url or "")
    if not m:
        raise ValueError("YouTube 주소에서 영상 id를 찾지 못했습니다")
    return m[1]


def update_video_snippet(video_id: str, title: str | None = None, first_line: str | None = None, edit=None) -> None:
    """이미 올린 영상의 제목(과 설명 첫 줄)만 바꾼다 — videos.update(50 units). 영상은 다시 올리지 않는다.

    title을 안 주면 제목은 그대로 둔다. edit(설명)→새 설명을 주면 그것도 적용하고, 바뀐 것이 없으면 올리지 않는다.

    설명의 나머지(슈팅 장면 목록·푸터)는 그대로 둔다. 영상이 없거나 인증이 죽었으면 RuntimeError.
    """
    from googleapiclient.discovery import build  # type: ignore

    creds = _get_credentials()
    if not creds:
        raise RuntimeError("YouTube 인증이 필요합니다. /auth/youtube 로 인증하세요.")
    yt = build("youtube", "v3", credentials=creds)

    from google.auth.exceptions import RefreshError  # type: ignore
    try:
        items = yt.videos().list(part="snippet", id=video_id).execute().get("items", [])
        if not items:
            raise RuntimeError(f"YouTube에서 영상을 찾지 못했습니다: {video_id}")
        old = items[0]["snippet"]
        description = old.get("description", "")
        if first_line:
            rest = description.split("\n", 1)[1] if "\n" in description else ""
            description = first_line + ("\n" + rest if rest else "")
        if edit:
            description = edit(description)
        title = title or old["title"]
        if edit and (title, description) == (old.get("title"), old.get("description", "")):
            return
        # videos.update(part=snippet)는 title·categoryId가 필요하다. 읽기 전용 필드는 보내지 않는다.
        snippet = {"title": title[:100], "description": description,
                   "categoryId": old.get("categoryId", "17")}
        if old.get("tags"):
            snippet["tags"] = old["tags"]
        yt.videos().update(part="snippet", body={"id": video_id, "snippet": snippet}).execute()
    except RefreshError as e:
        if _is_hard_auth_error(e):
            revoke()
            raise RuntimeError(
                "YouTube 인증이 만료되었거나 취소되었습니다. 다시 로그인해주세요.") from e
        raise RuntimeError(f"YouTube 토큰 갱신 실패 (일시적 오류일 수 있음): {e}") from e


def publish_highlight(
    output_path: str,
    source_video: str,
    candidates: list,
    approved: list,
    video_name: str,
    title: str,
    privacy: str = "public",
    pre_sec: float = 8.0,
    post_sec: float = 5.0,
    on_progress=None,
    description: str | None = None,
) -> str:
    """하이라이트 한 편을 썸네일·슈팅 장면 설명과 함께 YouTube에 올리고 URL을 반환한다.

    웹 앱(routes_auth.upload_job_to_youtube)과 Kaggle 인박스 러너가 같이 쓴다.
    썸네일은 승인 구간 중 신뢰도가 가장 높은 후보의 peak 프레임을 원본(source_video)에서 뽑는다.
    썸네일 추출에 실패해도 업로드는 계속한다.
    description: 주면 그 설명을 그대로 쓴다. 하이라이트 구간이 후보 목록과 다르게 잘린 경우
        (러너의 7분 규칙 — THEME_PLAN.md 3-4) 후보로 계산한 시각이 틀어지므로 러너가 클립 기록으로 만들어 넘긴다.
    """
    thumb_path = None
    try:
        best = max(
            (candidates[i] for i in approved if i < len(candidates)),
            key=lambda c: float(c.get("confidence") or 0),
            default=None,
        )
        if best:
            tf = tempfile.NamedTemporaryFile(suffix=".jpg", delete=False)
            tf.close()
            if extract_thumbnail(source_video, float(best.get("peak", 0)), tf.name):
                thumb_path = tf.name
            else:
                _unlink_quiet(tf.name)

        desc = description if description is not None else generate_description(
            candidates, approved, video_name, pre_sec=pre_sec, post_sec=post_sec)
        return upload_video(output_path, title, desc, thumbnail_path=thumb_path,
                            privacy=privacy, on_progress=on_progress)
    finally:
        if thumb_path:
            _unlink_quiet(thumb_path)


def _unlink_quiet(path: str) -> None:
    try:
        os.unlink(path)
    except OSError:
        pass
