"""골대 쪽 판별(L1)의 기준 벡터 `kaggle_runner/field_ref.json`을 라벨 붙은 프레임으로 만든다.

사용법:
    py -3 tools/make_field_ref.py labels.json --eval            # 정확도만 본다(파일을 쓰지 않는다)
    py -3 tools/make_field_ref.py labels.json -o kaggle_runner/field_ref.json

labels.json: [["프레임.png", "B", "0906"], ["프레임2.png", "T", "0719"], ["프레임3.png", "?", "0719"], ...]
  · 라벨 "B" = 건물 쪽 골대 앞, "T" = 나무 쪽 골대 앞, 그 밖(예: "?")은 눈으로도 가리기 어려운 장면이라 기준에서 뺀다.
  · 세 번째는 날짜(그룹). --eval은 그룹 하나를 빼고 나머지로 기준을 만들어 뺀 그룹을 맞혀 본다 —
    "처음 보는 날"에서의 정확도다(흐린 날·다른 계절).
  · 상대 경로는 labels.json 위치 기준이다. 사진은 저장소에 넣지 않는다(구장 노출 방지) — 결과 JSON에는 숫자만 남는다.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from kaggle_runner import field_end as fe  # noqa: E402


def load_labels(path: Path) -> list[tuple[np.ndarray, str, str]]:
    import cv2

    rows = []
    for item in json.loads(path.read_text(encoding="utf-8")):
        img_path, label = Path(item[0]), item[1]
        group = item[2] if len(item) > 2 else "all"
        if not img_path.is_absolute():
            img_path = path.parent / img_path
        img = cv2.imread(str(img_path))
        if img is None:
            raise SystemExit(f"프레임을 읽지 못했습니다: {img_path}")
        rows.append((fe.frame_feature(img), label, group))
    return rows


def evaluate(rows, margins=(0.0, 0.03, 0.06, 0.1)) -> None:
    """그룹 하나씩 빼고 학습 → 뺀 그룹 예측. 확신한 라벨(B·T)의 오답 수와 모름 수를 본다."""
    groups = sorted({g for _, _, g in rows})
    scores, bests, labels = [], [], []
    for g in groups:
        train = [(f, label) for f, label, grp in rows if grp != g and label in ("B", "T")]
        b, t = [f for f, label in train if label == "B"], [f for f, label in train if label == "T"]
        if not b or not t:
            continue
        ref = fe.reference_from_features(b, t, margin=0.0, min_sim=0.0)
        for f, label, grp in rows:
            if grp == g:
                s, best = fe.frame_scores(f, ref)
                scores.append(s), bests.append(best), labels.append(label)
    scores, bests, labels = np.array(scores), np.array(bests), np.array(labels)
    clear = np.isin(labels, ["B", "T"])
    print(f"그룹 {len(groups)}개 · 확신한 프레임 {int(clear.sum())}개 · 애매한 프레임 {int((~clear).sum())}개 (그룹을 빼고 학습)")
    print(f"두 기준과의 최대 유사도(확신한 프레임): 최소 {bests[clear].min():.2f}, 하위 5% {np.percentile(bests[clear], 5):.2f}")
    for m in margins:
        pred = np.where(scores > m, "B", np.where(scores < -m, "T", "-"))
        wrong = int(((pred != "-") & clear & (pred != labels)).sum())
        covered = int(((pred != "-") & clear).sum())
        unsure_null = int(((pred == "-") & ~clear).sum())
        print(f"  margin {m:.2f}: 확신한 프레임 중 답함 {covered}/{int(clear.sum())}, 오답 {wrong} · 애매한 프레임 중 모름 {unsure_null}/{int((~clear).sum())}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("labels", type=Path)
    ap.add_argument("-o", "--out", type=Path, help="기준 JSON을 쓸 경로(생략하면 --eval처럼 정확도만)")
    ap.add_argument("--eval", action="store_true", help="그룹 교차 검증 정확도를 출력")
    ap.add_argument("--margin", type=float, default=0.06, help="이보다 차이가 작으면 모름(기본 0.06)")
    ap.add_argument("--min-sim", type=float, help="두 기준과 모두 이보다 덜 닮으면 구장이 다르다고 본다(생략하면 자동)")
    args = ap.parse_args(argv)

    rows = load_labels(args.labels)
    if args.eval or not args.out:
        evaluate(rows)
    if not args.out:
        return 0
    b = [f for f, label, _ in rows if label == "B"]
    t = [f for f, label, _ in rows if label == "T"]
    if not b or not t:
        raise SystemExit("B와 T 라벨이 둘 다 있어야 합니다")
    probe = fe.reference_from_features(b, t, margin=0.0, min_sim=0.0)
    best = np.array([fe.frame_scores(f, probe)[1] for f in b + t])
    # 하위 5%의 85% — 학습에 쓴 프레임은 거의 다 통과하고, 아예 다른 장면(다른 구장·실내)만 걸러낸다.
    min_sim = args.min_sim if args.min_sim is not None else round(float(np.percentile(best, 5)) * 0.85, 2)
    ref = fe.reference_from_features(b, t, margin=args.margin, min_sim=min_sim)
    groups = sorted({g for _, _, g in rows})
    note = "숫자만 — 사진은 저장하지 않는다. 다시 만들려면 tools/make_field_ref.py"
    data = fe.reference_to_json(ref, samples={"building": len(b), "tree": len(t), "groups": len(groups)}, note=note)
    body = ",\n".join(f" {json.dumps(k)}: {json.dumps(v, ensure_ascii=False)}" for k, v in data.items())   # 키마다 한 줄
    args.out.write_text("{\n" + body + "\n}\n", encoding="utf-8")
    print(f"기준을 썼습니다: {args.out} (건물 {len(b)}장, 나무 {len(t)}장, margin {args.margin}, min_sim {min_sim})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
