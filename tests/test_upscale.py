"""YouTube 업로드용 업스케일(soccer_highlights.upscaled_size / upscale_for_youtube)."""

import json
import shutil
import subprocess

import pytest

import soccer_highlights as sh


def test_upscaled_size_keeps_aspect_and_even_dimensions():
    assert sh.upscaled_size(1920, 1080, 1440) == (2560, 1440)
    assert sh.upscaled_size(1280, 720, 1440) == (2560, 1440)
    assert sh.upscaled_size(1440, 1080, 1440) == (1920, 1440)
    assert sh.upscaled_size(1920, 1080, 0) == (1920, 1080)          # 끔
    assert sh.upscaled_size(3840, 2160, 1440) == (3840, 2160)       # 이미 더 크면 그대로


def test_default_quality_is_high_quality_slow_crf17():
    q = sh.QUALITY_PRESETS[sh.DEFAULT_QUALITY]
    assert (q["preset"], q["crf"]) == ("slow", 17) == (sh.ENCODE_PRESET, sh.ENCODE_CRF)


def test_upscale_off_returns_source_without_encoding(tmp_path, monkeypatch):
    monkeypatch.setattr(sh, "run", lambda *a, **k: pytest.fail("인코딩하면 안 된다"))
    assert sh.upscale_for_youtube(tmp_path / "a.mp4", tmp_path / "b.mp4", 0) == str(tmp_path / "a.mp4")


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg 없음")
def test_upscale_for_youtube_makes_1440p_and_skips_when_already_tall(tmp_path):
    src = tmp_path / "src.mp4"
    subprocess.run(["ffmpeg", "-y", "-f", "lavfi", "-i", "testsrc2=s=640x360:r=30:d=1", "-f", "lavfi",
                    "-i", "sine=d=1", "-shortest", "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac",
                    str(src), "-loglevel", "error"], check=True)
    out = sh.upscale_for_youtube(src, tmp_path / "up.mp4", 720, preset="ultrafast")
    assert out == str(tmp_path / "up.mp4")
    info = json.loads(subprocess.run(["ffprobe", "-v", "error", "-show_streams", "-of", "json", out],
                                     capture_output=True, text=True, check=True).stdout)
    video = next(s for s in info["streams"] if s["codec_type"] == "video")
    assert (video["width"], video["height"], video["pix_fmt"]) == (1280, 720, "yuv420p")
    assert any(s["codec_type"] == "audio" for s in info["streams"])          # 소리는 복사
    assert sh.upscale_for_youtube(out, tmp_path / "again.mp4", 720) == out   # 이미 720p면 그대로
    assert not (tmp_path / "again.mp4").exists()
