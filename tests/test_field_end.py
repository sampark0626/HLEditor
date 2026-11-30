"""kaggle_runner/field_end.py(골대 쪽 판별 L1)와 tools/make_field_ref.py.

진짜 구장 사진은 저장소에 넣지 않는다. 판별 규칙은 합성 프레임(색 덩어리)으로, 묶여 있는 기준 파일은
tests/data/field_end_samples.json(라벨 붙은 프레임의 특징 벡터 — 숫자뿐)으로 시험한다.
"""

import importlib.util
import json
from pathlib import Path

import cv2
import numpy as np
import pytest

from kaggle_runner import field_end as fe
from kaggle_runner.tags import END_BUILDING, END_TREE

_spec = importlib.util.spec_from_file_location(
    "make_field_ref", Path(__file__).resolve().parent.parent / "tools" / "make_field_ref.py")
mfr = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mfr)

H, W = 1080, 1920
YELLOW = (25, 200, 200)       # 노란 건물 외벽
DARK_GREEN = (60, 160, 90)    # 소나무
SKY_BLUE = (110, 80, 220)
CLOUD = (0, 10, 240)
GRASS = (45, 120, 150)
MAGENTA = (150, 200, 200)     # 구장과 전혀 다른 색


def bgr(hsv):
    return cv2.cvtColor(np.uint8([[list(hsv)]]), cv2.COLOR_HSV2BGR)[0, 0]


def frame(left, right=None, *, sky_rows=0):
    """위쪽 40%의 왼쪽 절반·오른쪽 절반을 칠한 프레임(아래는 잔디). sky_rows: 맨 위 몇 줄을 하늘로 덮는다."""
    img = np.zeros((H, W, 3), np.uint8)
    img[:] = bgr(GRASS)
    top = int(H * 0.4)
    img[:top, : W // 2] = bgr(left)
    img[:top, W // 2:] = bgr(right or left)
    if sky_rows:
        img[:sky_rows] = bgr(SKY_BLUE)
    return img


def reference(**kw):
    kw = {"margin": 0.06, "min_sim": 0.4, **kw}
    return fe.reference_from_features([fe.frame_feature(frame(YELLOW))], [fe.frame_feature(frame(DARK_GREEN))], **kw)


# ── 특징 ──
def test_feature_pins_the_binning():
    """색상 12칸×채도 2칸×명도 2칸, 좌·우 2칸 — 기준 파일을 만들 때와 같은 계산이어야 한다."""
    vec = fe.frame_feature(frame(YELLOW, DARK_GREEN))
    assert vec.shape == (96,) and np.linalg.norm(vec) == pytest.approx(1.0)
    # 노랑(H25,S200,V200) → 색상칸 1, 채도칸 1, 명도칸 1 → 7번 / 초록(H60,S160,V90) → 4, 1, 0 → 18번(+48)
    assert {int(i) for i in np.flatnonzero(vec)} == {7, 48 + 18}
    assert vec[7] == pytest.approx(1 / np.sqrt(2)) and vec[48 + 18] == pytest.approx(1 / np.sqrt(2))


def test_only_the_top_part_of_the_frame_counts():
    top_only = frame(YELLOW)
    other_bottom = top_only.copy()
    other_bottom[int(H * 0.45):] = bgr(MAGENTA)
    assert np.allclose(fe.frame_feature(top_only), fe.frame_feature(other_bottom))


def test_sky_is_left_out_so_it_does_not_change_the_direction():
    """흐린 날 하늘이 크게 잡혀도(흰 구름·파란 하늘) 건물 쪽으로 기울지 않아야 한다."""
    plain = fe.frame_feature(frame(YELLOW))
    with_sky = fe.frame_feature(frame(YELLOW, sky_rows=120))
    assert plain @ with_sky > 0.99                      # 하늘/건물 경계 한 줄이 섞여 완전히 같지는 않다
    cloudy = frame(YELLOW)
    cloudy[:150] = bgr(CLOUD)
    assert plain @ fe.frame_feature(cloudy) > 0.99
    assert fe.frame_feature(frame(SKY_BLUE)).tolist() == [0.0] * 96             # 하늘뿐이면 영벡터


# ── 판별 ──
def test_decide_picks_the_closer_side():
    ref = reference()
    assert fe.decide([fe.frame_feature(frame(YELLOW))], ref)[0] == END_BUILDING
    assert fe.decide([fe.frame_feature(frame(DARK_GREEN))], ref)[0] == END_TREE


def test_decide_says_unknown_when_both_sides_are_equally_close():
    end, why = fe.decide([fe.frame_feature(frame(YELLOW, DARK_GREEN))], reference())
    assert end is None and "차이 작음" in why


def test_decide_says_unknown_for_a_venue_that_looks_like_neither():
    ref = reference()
    for img in (frame(MAGENTA), frame(SKY_BLUE)):
        end, why = fe.decide([fe.frame_feature(img)], ref)
        assert end is None and "닮지 않음" in why


def test_alien_frames_are_ignored_not_counted_against():
    ref = reference()
    feats = [fe.frame_feature(frame(YELLOW)), fe.frame_feature(frame(MAGENTA)), fe.frame_feature(frame(MAGENTA))]
    assert fe.decide(feats, ref)[0] == END_BUILDING


def test_frames_that_disagree_give_unknown():
    ref = reference()
    b, t = fe.frame_feature(frame(YELLOW)), fe.frame_feature(frame(DARK_GREEN))
    end, why = fe.decide([b, b, t, t, t], ref)        # 평균은 나무 쪽(-0.2)이지만 같은 쪽이 3/5뿐
    assert end is None and "엇갈림" in why
    assert fe.decide([b, t, t], ref)[0] == END_TREE   # 2/3은 통과


def test_decide_with_no_frames_is_unknown():
    assert fe.decide([], reference()) == (None, "볼 프레임 없음")


# ── 기준 파일 ──
def test_reference_json_roundtrip():
    ref = reference(margin=0.07, min_sim=0.55)
    back = fe.reference_from_json(json.loads(json.dumps(fe.reference_to_json(ref, samples={"building": 1}, note="x"))))
    assert (back.margin, back.min_sim) == (0.07, 0.55)
    assert np.allclose(back.building, ref.building, atol=1e-4) and np.allclose(back.tree, ref.tree, atol=1e-4)
    assert fe.decide([fe.frame_feature(frame(YELLOW))], back)[0] == END_BUILDING


@pytest.mark.parametrize("mutate", [
    lambda d: d["params"].update(top=0.5),                     # 특징 정의가 코드와 다름
    lambda d: d.update(building=d["building"][:-1]),           # 길이가 다름
    lambda d: d.update(tree=[0.0] * 96),                       # 영벡터
    lambda d: d["building"].__setitem__(0, float("nan")),
    lambda d: d.pop("margin"),
])
def test_reference_from_json_rejects_a_broken_file(mutate):
    data = fe.reference_to_json(reference())
    mutate(data)
    with pytest.raises((ValueError, KeyError)):
        fe.reference_from_json(data)


def test_load_reference_is_none_when_missing_or_broken(tmp_path):
    assert fe.load_reference(tmp_path / "없음.json") is None
    bad = tmp_path / "bad.json"
    bad.write_text("{깨진", encoding="utf-8")
    assert fe.load_reference(bad) is None
    wrong = tmp_path / "wrong.json"
    wrong.write_text(json.dumps({**fe.reference_to_json(reference()), "params": {"top": 0.1}}), encoding="utf-8")
    assert fe.load_reference(wrong) is None          # 특징 정의가 다른 옛 기준은 쓰지 않는다


def test_bundled_reference_loads_and_has_the_current_feature_definition():
    ref = fe.load_reference()
    assert ref is not None and ref.params == fe.PARAMS
    assert ref.building.shape == (96,) and 0 < ref.margin < 0.5 and 0 < ref.min_sim < 1


def test_bundled_reference_matches_the_labeled_sample_vectors():
    """묶여 있는 기준이 라벨 붙은 프레임(홈 구장, 6~9월 여러 날) 특징을 틀림 없이 맞힌다 — 기준 파일이 깨지거나 바뀌면 잡힌다."""
    ref = fe.load_reference()
    samples = json.loads((Path(__file__).parent / "data" / "field_end_samples.json").read_text(encoding="utf-8"))["samples"]
    assert len(samples) > 80 and {s["label"] for s in samples} == {"B", "T"}
    wrong = answered = 0
    for s in samples:
        vec = np.asarray(s["v"], dtype=np.float64)
        end, _ = fe.decide([vec / np.linalg.norm(vec)], ref)
        if end:
            answered += 1
            wrong += end != (END_BUILDING if s["label"] == "B" else END_TREE)
    assert wrong == 0
    assert answered >= 0.95 * len(samples)


# ── 클립에서 프레임 고르기 ──
def test_frame_times_follow_the_peak_inside_the_clip():
    assert fe.frame_times([100.0], 92.0, 13.0) == [6.0, 8.0, 10.0]          # peak은 원본 기준 — 클립 시작을 뺀다
    assert fe.frame_times([100.0, 103.0], 92.0, 13.0) == [6.0, 8.0, 9.0, 10.0, 11.0, 12.75]   # 후보가 둘이면 둘 다


def test_frame_times_are_clamped_and_deduplicated():
    assert fe.frame_times([93.0], 92.0, 13.0) == [0.25, 1.0, 3.0]            # 시작 앞은 0.25초로
    assert fe.frame_times([104.0], 92.0, 13.0) == [10.0, 12.0, 12.75]        # 끝 뒤는 끝에서 0.25초 전으로
    assert fe.frame_times([92.0], 92.0, 0.6) == [0.25, 0.35]                 # 아주 짧은 클립은 겹친 시각을 합친다


def test_frame_times_fall_back_to_the_middle_without_peaks():
    assert fe.frame_times([], 92.0, 13.0) == [4.5, 6.5, 8.5]
    assert fe.frame_times([None], 92.0, 13.0) == [4.5, 6.5, 8.5]


# ── 영상 파일 ──
def write_video(path, images, fps=10):
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"MJPG"), fps, (W // 4, H // 4))
    if not writer.isOpened():
        pytest.skip("이 환경의 OpenCV가 MJPG를 못 씁니다")
    for img in images:
        writer.write(cv2.resize(img, (W // 4, H // 4)))
    writer.release()
    return path


def test_detect_clip_end_reads_frames_from_the_clip_file(tmp_path):
    ref = reference()
    path = write_video(tmp_path / "building.avi", [frame(YELLOW)] * 30)       # 3초
    end, why = fe.detect_clip_end(path, [100.0], 98.0, 3.0, ref)               # peak 100 - 시작 98 = 클립 2초 지점
    assert end == END_BUILDING and why.startswith("+")
    path = write_video(tmp_path / "tree.avi", [frame(DARK_GREEN)] * 30)
    assert fe.detect_clip_end(path, [100.0], 98.0, 3.0, ref)[0] == END_TREE


def test_detect_clip_end_never_raises(tmp_path):
    ref = reference()
    assert fe.detect_clip_end(tmp_path / "없는파일.mp4", [1.0], 0.0, 5.0, ref) == (None, "볼 프레임 없음")
    broken = tmp_path / "broken.mp4"
    broken.write_bytes(b"not a video")
    assert fe.detect_clip_end(broken, [1.0], 0.0, 5.0, ref)[0] is None


def test_detect_clip_end_reports_failures_as_unknown(tmp_path, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("디코더 오류")
    monkeypatch.setattr(fe, "read_frames", boom)
    end, why = fe.detect_clip_end(tmp_path / "x.mp4", [1.0], 0.0, 5.0, reference())
    assert end is None and "RuntimeError" in why


# ── tools/make_field_ref.py ──
def make_labels(tmp_path):
    """두 그룹(날짜)에 건물·나무·애매한 프레임을 합성해 labels.json을 만든다."""
    rows = []
    for group in ("0601", "0602"):
        for label, color in (("B", YELLOW), ("T", DARK_GREEN)):
            for n, shade in enumerate((0, 8)):
                color2 = (color[0], color[1], color[2] - shade)
                path = tmp_path / f"{group}_{label}{n}.png"
                cv2.imwrite(str(path), frame(color2))
                rows.append([path.name, label, group])
        mixed = tmp_path / f"{group}_mixed.png"
        cv2.imwrite(str(mixed), frame(YELLOW, DARK_GREEN))
        rows.append([mixed.name, "?", group])
    labels = tmp_path / "labels.json"
    labels.write_text(json.dumps(rows), encoding="utf-8")
    return labels


def test_make_field_ref_builds_a_reference_that_classifies(tmp_path, capsys):
    labels, out = make_labels(tmp_path), tmp_path / "field_ref.json"
    assert mfr.main([str(labels), "-o", str(out), "--eval"]) == 0
    text = capsys.readouterr().out
    assert "오답 0" in text and "기준을 썼습니다" in text
    ref = fe.load_reference(out)
    assert ref is not None and ref.margin == 0.06 and 0 < ref.min_sim < 1
    data = json.loads(out.read_text(encoding="utf-8"))
    assert data["samples"] == {"building": 4, "tree": 4, "groups": 2} and "note" in data
    assert fe.decide([fe.frame_feature(frame(YELLOW))], ref)[0] == END_BUILDING
    assert fe.decide([fe.frame_feature(frame(DARK_GREEN))], ref)[0] == END_TREE


def test_make_field_ref_without_out_only_evaluates(tmp_path, capsys):
    assert mfr.main([str(make_labels(tmp_path))]) == 0
    assert "margin 0.06" in capsys.readouterr().out
    assert not (tmp_path / "field_ref.json").exists()


def test_make_field_ref_needs_both_labels(tmp_path):
    rows = [["a.png", "B", "g"]]
    cv2.imwrite(str(tmp_path / "a.png"), frame(YELLOW))
    labels = tmp_path / "labels.json"
    labels.write_text(json.dumps(rows), encoding="utf-8")
    with pytest.raises(SystemExit):
        mfr.main([str(labels), "-o", str(tmp_path / "out.json")])


def test_make_field_ref_reports_a_missing_frame(tmp_path):
    labels = tmp_path / "labels.json"
    labels.write_text(json.dumps([["없음.png", "B", "g"]]), encoding="utf-8")
    with pytest.raises(SystemExit):
        mfr.main([str(labels)])
