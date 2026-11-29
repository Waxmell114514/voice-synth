"""元音面积函数的生理合理性软先验（v2 迭代协议）。优化器和诊断共用。

  python tools/plausibility.py params/x.json      # 打印总罚项、各元音罚项和超界明细

边界依据（Story 1998 女声 MRI + g003-e05 普通话女声 MRI 核对）：
  任一段面积软上限 7.5 cm²（硬上限 9.0 写在 schema）；咽腔（声门端 1/2 以内，不含最初 2 段喉部）最小面积 ≥ 0.15 cm²；
  唇口（最后一段）面积：u 0.08–0.6；ü 0.06–0.6；o 0.3–1.5；a 2.0–5.5；e、i 1.0–3.5。
罚项 = 各项“对数超界量”的平方之均值：在区间内为 0，超出 x 倍时为 (ln x)²。
"""
import sys, json
import numpy as np

LAMBDA = 0.1
ACCEPT_MAX = 0.015
SOFT_MAX = 7.5
PHARYNX_MIN = 0.15
LIP = {"u": (0.08, 0.6), "v": (0.06, 0.6), "o": (0.3, 1.5), "a": (2.0, 5.5), "e": (1.0, 3.5), "i": (1.0, 3.5)}
VOWELS = ["a", "o", "e", "i", "u", "v"]


def _hinge(x, lo=None, hi=None):
    x = np.maximum(np.asarray(x, float), 1e-6)
    out = np.zeros_like(x)
    if lo is not None:
        out = np.where(x < lo, np.log(lo / x), out)
    if hi is not None:
        out = np.where(x > hi, np.log(x / hi), out)
    return out


def vowel_penalty(A, v):
    A = np.asarray(A, float)
    n = len(A)
    terms = {
        "max_area": float(np.mean(_hinge(A, hi=SOFT_MAX) ** 2)),
        "pharynx_min": float(np.mean(_hinge(A[2:n // 2], lo=PHARYNX_MIN) ** 2)),
        "lip": float(_hinge([A[-1]], *LIP[v])[0] ** 2),
    }
    return float(np.mean(list(terms.values()))), terms


def penalty(vals, params_path=None):
    per, detail = {}, {}
    for v in VOWELS:
        k = f"area_{v}"
        if k in vals:
            per[v], detail[v] = vowel_penalty(vals[k], v)
    return (float(np.mean(list(per.values()))) if per else 0.0), per, detail


if __name__ == "__main__":
    vals = json.load(open(sys.argv[1], encoding="utf-8"))["values"]
    tot, per, det = penalty(vals, sys.argv[1])
    print(json.dumps({"penalty": round(tot, 5), "accept_max": ACCEPT_MAX, "pass": tot < ACCEPT_MAX,
                      "per_vowel": {k: round(x, 5) for k, x in per.items()},
                      "detail": {v: {k: round(x, 5) for k, x in d.items() if x > 0} for v, d in det.items()},
                      "lip_area": {v: round(float(vals[f"area_{v}"][-1]), 3) for v in VOWELS if f"area_{v}" in vals},
                      "max_area": {v: round(float(max(vals[f"area_{v}"])), 2) for v in VOWELS if f"area_{v}" in vals}},
                     ensure_ascii=False, indent=1))
