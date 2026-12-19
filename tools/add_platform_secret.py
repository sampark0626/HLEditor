#!/usr/bin/env python3
"""hl_secrets.json에 한울타리 경기 기록 연동 값(PLATFORM_URL·PLATFORM_KEY)을 넣는다 — PC에서 한 번 실행.

표준 라이브러리만 쓴다. HLEditor 폴더 안이든 밖이든 돌아간다.

하는 일:
  1) hl_secrets.json을 찾는다 (기본: 이 파일 기준 ../kaggle_secrets/hl_secrets.json, 없으면 --file로 지정)
  2) PLATFORM_KEY를 **화면에 보이지 않게** 입력받는다 — Render 대시보드 → hanultari-vote → Environment → HL_KEY 값을 붙여 넣는다
  3) PLATFORM_URL(기본 https://hanultari-vote.onrender.com)과 함께 저장한다. 다른 값은 건드리지 않는다. 저장 전 사본(.bak)을 남긴다
  4) kaggle CLI가 있고 --kaggle-user를 주면 Kaggle hl-secrets 데이터셋에 새 버전으로 바로 올린다.
     hl_secrets.json **한 파일만** 임시 폴더에 담아 올린다(apps_script_properties.txt 같은 옆 파일이 따라가지 않게).
     CLI가 없으면 웹에서 올리는 방법을 출력한다.

사용법 (Windows):
  py -3 add_platform_secret.py
  py -3 add_platform_secret.py --kaggle-user 내아이디        ← kaggle CLI로 바로 올리기
  py -3 add_platform_secret.py --file D:\\HLEditor\\kaggle_secrets\\hl_secrets.json
"""

from __future__ import annotations

import argparse
import getpass
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

DEFAULT_URL = "https://hanultari-vote.onrender.com"
DATASET_SLUG = "hl-secrets"
FILENAME = "hl_secrets.json"


def find_file(given: str | None) -> Path | None:
    if given:
        p = Path(given)
        return p if p.is_file() else None
    here = Path(__file__).resolve().parent
    for cand in (here.parent / "kaggle_secrets" / FILENAME, here / "kaggle_secrets" / FILENAME,
                 here / FILENAME, Path.cwd() / "kaggle_secrets" / FILENAME, Path.cwd() / FILENAME):
        if cand.is_file():
            return cand
    return None


def add_values(data: dict, url: str, key: str) -> dict:
    out = dict(data)
    out["PLATFORM_URL"] = url.strip().rstrip("/")
    out["PLATFORM_KEY"] = key.strip()
    return out


def upload(path: Path, user: str) -> bool:
    exe = shutil.which("kaggle")
    if not exe:
        print("kaggle CLI를 찾지 못했습니다 — 아래 웹 방법으로 올려 주세요.")
        return False
    with tempfile.TemporaryDirectory() as tmp:
        shutil.copyfile(path, Path(tmp) / FILENAME)
        (Path(tmp) / "dataset-metadata.json").write_text(json.dumps({
            "title": DATASET_SLUG, "id": f"{user}/{DATASET_SLUG}", "licenses": [{"name": "other"}],
        }), encoding="utf-8")
        r = subprocess.run([exe, "datasets", "version", "-p", tmp, "-m", "한울타리 경기 기록 연동 값 추가"],
                           capture_output=True, text=True)
    if r.returncode == 0:
        print(f"Kaggle {user}/{DATASET_SLUG}에 새 버전으로 올렸습니다.")
        return True
    print("kaggle CLI로 올리지 못했습니다 — 아래 웹 방법으로 올려 주세요.")
    print((r.stderr or r.stdout).strip()[:300])
    return False


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="hl_secrets.json에 PLATFORM_URL·PLATFORM_KEY 넣기")
    ap.add_argument("--file", help=f"{FILENAME} 경로 (기본: kaggle_secrets/{FILENAME} 자동 탐색)")
    ap.add_argument("--url", default=DEFAULT_URL, help=f"사이트 주소 (기본 {DEFAULT_URL})")
    ap.add_argument("--kaggle-user", default="", help="주면 kaggle CLI로 hl-secrets 새 버전을 바로 올린다")
    args = ap.parse_args(argv)

    path = find_file(args.file)
    if not path:
        print(f"{FILENAME}을 찾지 못했습니다. HLEditor 폴더의 kaggle_secrets 안에 있습니다 — --file로 경로를 알려 주세요.")
        return 1
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        print(f"{path}를 읽지 못했습니다: {e}")
        return 1

    print(f"파일: {path}")
    print("Render 대시보드 → hanultari-vote → Environment → HL_KEY 값을 복사해 붙여 넣으세요 (화면에는 안 보입니다).")
    key = getpass.getpass("PLATFORM_KEY: ").strip()
    if len(key) < 16:
        print("값이 너무 짧습니다. HL_KEY 값을 그대로 붙여 넣었는지 확인해 주세요. 아무것도 바꾸지 않았습니다.")
        return 1

    backup = path.with_suffix(path.suffix + ".bak")
    shutil.copyfile(path, backup)
    path.write_text(json.dumps(add_values(data, args.url, key), ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"저장했습니다: PLATFORM_URL = {args.url.rstrip('/')}, PLATFORM_KEY = (입력한 값). 이전 파일은 {backup.name}")

    if args.kaggle_user and upload(path, args.kaggle_user):
        return 0
    print(f"""
웹에서 올리기:
  1) kaggle.com/datasets/<내 아이디>/{DATASET_SLUG} 열기
  2) 오른쪽 위 [New Version] → 이 파일({path}) 올리기 → [Create]
     (같은 이름의 예전 파일은 새 파일로 바뀝니다)
""")
    return 0


if __name__ == "__main__":
    sys.exit(main())
