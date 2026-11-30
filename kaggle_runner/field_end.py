"""클립이 어느 쪽 골대 앞 장면인지를 배경 색으로 가린다 — 골대 쪽 판별 L1 (MONTHLY_PLAN.md 3-2).

홈 구장의 두 골대는 배경이 다르다: 한쪽은 노란 학교 건물·유리 외벽(`building`), 반대쪽은 소나무·초록 철망(`tree`).
카메라는 자리를 옮기지 않고 방향만 돌리므로 화면 위쪽에 무엇이 보이는지로 어느 쪽을 보고 있는지 안다.
(카메라 방향 값 pan.pos는 누적 오차로 밀려 쓸 수 없다 — MONTHLY_PLAN.md M3.)

방법: 프레임 위쪽 40%를 HSV 색 히스토그램(좌·우 2칸)으로 줄이고, 두 기준 벡터(건물 쪽·나무 쪽)와 코사인
유사도를 비교한다. **하늘(흰 구름·파란 하늘)은 히스토그램에서 뺀다** — 흐린 날 하늘이 크게 잡히면 건물 쪽으로
기운다. 클립에서는 채택 후보(peak) 앞뒤 몇 장을 보고 평균한다. 확신이 없으면 None(모름) — 이때는 검토 페이지에서
사람이 그 클립에 공격/수비를 누른다. 틀린 값이 조용히 들어가는 것보다 모름이 낫다.

기준(`field_ref.json`)은 숫자뿐이다(사진은 저장하지 않는다 — 구장 노출 방지). `tools/make_field_ref.py`가
라벨 붙은 프레임에서 만든다. 홈 구장 전용 — 다른 구장은 기준과 닮지 않아(min_sim) 모름이 된다.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from kaggle_runner.tags import END_BUILDING, END_TREE

REF_PATH = Path(__file__).with_name("field_ref.json")

# 특징 정의. 기준을 만들 때와 같아야 하므로 field_ref.json에도 params로 남기고, 다르면 기준을 쓰지 않는다.
PARAMS = {"top": 0.4, "cols": 2, "hue_bins": 12, "sat_bins": 2, "val_bins": 2, "width": 192}

# 클립에서 채택 후보(peak) 앞뒤로 볼 시각(초). 팬이 움직이는 중이어도 평균이 방향을 잡는다.
FRAME_OFFSETS = (-2.0, 0.0, 2.0)
EDGE_SEC = 0.25             # 클립 처음·끝에서 이만큼은 안 본다(인코딩 경계)


@dataclass(frozen=True)
class Reference:
    building: np.ndarray    # 단위 벡터
    tree: np.ndarray
    margin: float           # |유사도 차이|가 이보다 작으면 모름
    min_sim: float          # 두 기준 모두와 이보다 덜 닮은 프레임은 구장이 다른 것으로 보고 뺀다
    agree: float            # 본 프레임 중 평균과 같은 쪽 비율이 이보다 낮으면 모름
    params: dict


def _hsv_top(bgr: np.ndarray, params: dict):
    import cv2

    h = bgr.shape[0]
    top = bgr[: max(1, int(h * params["top"]))]
    w = params["width"]
    top = cv2.resize(top, (w, max(1, round(w * top.shape[0] / top.shape[1]))), interpolation=cv2.INTER_AREA)
    return cv2.cvtColor(top, cv2.COLOR_BGR2HSV)


def frame_feature(bgr: np.ndarray, params: dict | None = None) -> np.ndarray:
    """프레임 한 장(BGR uint8) → 단위 벡터. 하늘만 있는 등으로 쓸 픽셀이 없으면 영벡터."""
    p = params or PARAMS
    hsv = _hsv_top(bgr, p)
    hue, sat, val = hsv[..., 0].astype(np.int32), hsv[..., 1].astype(np.int32), hsv[..., 2].astype(np.int32)
    # 하늘: 밝고 색이 옅은 흰 구름, 또는 밝은 파랑. OpenCV 색상은 0~179.
    sky = ((sat < 70) & (val > 150)) | ((hue >= 95) & (hue <= 130) & (val > 120) & (sat >= 35))
    hb, sb, vb = p["hue_bins"], p["sat_bins"], p["val_bins"]
    idx = (((hue * hb) // 180) * sb + (sat * sb) // 256) * vb + (val * vb) // 256
    cols, width = p["cols"], idx.shape[1]
    parts = []
    for c in range(cols):
        lo, hi = c * width // cols, (c + 1) * width // cols
        sub, keep = idx[:, lo:hi], ~sky[:, lo:hi]
        counts = np.bincount(sub[keep].ravel(), minlength=hb * sb * vb).astype(np.float64)
        parts.append(counts / max(sub.size, 1))       # 하늘을 뺀 만큼 합이 1보다 작다 — 하늘 비율도 특징이 된다
    vec = np.concatenate(parts)
    norm = float(np.linalg.norm(vec))
    return vec / norm if norm > 0 else vec


def reference_from_features(building: list[np.ndarray], tree: list[np.ndarray], *, margin: float,
                            min_sim: float, agree: float = 2 / 3, params: dict | None = None) -> Reference:
    """라벨 붙은 프레임 특징들의 평균(단위 벡터)을 기준으로 삼는다."""
    def centroid(vectors):
        mean = np.mean(np.asarray(vectors, dtype=np.float64), axis=0)
        return mean / np.linalg.norm(mean)

    return Reference(building=centroid(building), tree=centroid(tree), margin=margin, min_sim=min_sim,
                     agree=agree, params=dict(params or PARAMS))


def reference_to_json(ref: Reference, *, samples: dict | None = None, note: str = "") -> dict:
    out = {"version": 1, "params": ref.params, "margin": ref.margin, "min_sim": ref.min_sim, "agree": ref.agree,
           "building": [round(float(x), 5) for x in ref.building], "tree": [round(float(x), 5) for x in ref.tree]}
    if samples:
        out["samples"] = samples
    if note:
        out["note"] = note
    return out


def reference_from_json(data: dict) -> Reference:
    """field_ref.json 내용 → Reference. 모양이 맞지 않으면 ValueError."""
    params = data.get("params")
    if params != PARAMS:
        raise ValueError("field_ref.json의 특징 정의가 코드(PARAMS)와 다릅니다 — tools/make_field_ref.py로 다시 만드세요")
    size = params["cols"] * params["hue_bins"] * params["sat_bins"] * params["val_bins"]
    vecs = []
    for key in ("building", "tree"):
        vec = np.asarray(data.get(key), dtype=np.float64)
        if vec.shape != (size,) or not np.isfinite(vec).all() or np.linalg.norm(vec) == 0:
            raise ValueError(f"field_ref.json의 {key} 벡터가 올바르지 않습니다")
        vecs.append(vec / np.linalg.norm(vec))
    return Reference(building=vecs[0], tree=vecs[1], margin=float(data["margin"]), min_sim=float(data["min_sim"]),
                     agree=float(data.get("agree", 2 / 3)), params=dict(params))


def load_reference(path: Path | str | None = None) -> Reference | None:
    """묶여 있는 기준을 읽는다. 없거나 깨졌으면 None — 골대 쪽 판별 없이(end=None) 예전처럼 동작한다."""
    p = Path(path) if path else REF_PATH
    try:
        return reference_from_json(json.loads(p.read_text(encoding="utf-8")))
    except (OSError, ValueError, KeyError, TypeError):
        return None


def frame_scores(feature: np.ndarray, ref: Reference) -> tuple[float, float]:
    """(건물 쪽 유사도 − 나무 쪽 유사도, 두 유사도 중 큰 값). 양수면 건물 쪽."""
    sim_b, sim_t = float(feature @ ref.building), float(feature @ ref.tree)
    return sim_b - sim_t, max(sim_b, sim_t)


def decide(features: list[np.ndarray], ref: Reference) -> tuple[str | None, str]:
    """프레임 특징들 → ("building" | "tree" | None, 이유). 확신이 없으면 None."""
    scored = [frame_scores(f, ref) for f in features]
    valid = [s for s, best in scored if best >= ref.min_sim]
    if not valid:
        return None, "기준과 닮지 않음" if scored else "볼 프레임 없음"
    mean = sum(valid) / len(valid)
    if abs(mean) < ref.margin:
        return None, f"차이 작음({mean:+.2f})"
    same = sum(1 for s in valid if (s > 0) == (mean > 0)) / len(valid)
    if same < ref.agree:
        return None, f"프레임끼리 엇갈림({same:.0%})"
    return (END_BUILDING if mean > 0 else END_TREE), f"{mean:+.2f}"


def frame_times(peaks: list[float], src_start: float, dur: float) -> list[float]:
    """클립 파일 안에서 볼 시각(초). peak은 원본 기준이므로 클립 시작(src_start)을 뺀다. peak이 없으면 가운데."""
    lo, hi = EDGE_SEC, max(EDGE_SEC, dur - EDGE_SEC)
    anchors = [p - src_start for p in peaks if p is not None] or [dur * 0.5]
    times = {round(min(max(a + off, lo), hi), 2) for a in anchors for off in FRAME_OFFSETS}
    return sorted(times)


def read_frames(path: Path | str, times: list[float]) -> list[np.ndarray]:
    """영상에서 해당 시각의 프레임들(BGR). 읽지 못한 시각은 건너뛴다."""
    import cv2

    cap = cv2.VideoCapture(str(path))
    try:
        frames = []
        for t in times:
            cap.set(cv2.CAP_PROP_POS_MSEC, t * 1000.0)
            ok, frame = cap.read()
            if ok and frame is not None:
                frames.append(frame)
        return frames
    finally:
        cap.release()


def detect_clip_end(path: Path | str, peaks: list[float], src_start: float, dur: float,
                    ref: Reference) -> tuple[str | None, str]:
    """클립 파일 하나의 골대 쪽. 어떤 오류든 모름(None)으로 돌려준다 — 판별 실패가 클립 보관을 막으면 안 된다."""
    try:
        frames = read_frames(path, frame_times(peaks, src_start, dur))
        return decide([frame_feature(f, ref.params) for f in frames], ref)
    except Exception as e:  # noqa: BLE001 — cv2 없음·파일 깨짐 등 전부 "모름"
        return None, f"판별 실패({type(e).__name__})"
