"""M1 可行性判定与边界诊断（v2 迭代协议）。优化器、Critic 和验证脚本共用。

  python tools/m1_feasible.py params/x.json [--milestone M1]   # 打印罚项、贴边诊断与是否可行

v2 规则（解决提案 006 的热启动贴边死锁）：
  - 可行 = 生理罚项 < plausibility.ACCEPT_MAX（0.015）。
  - bound_hits 保留作为诊断信号（帮助 Planner 判断某参数范围是否过窄），不再作为 M1 一票否决门槛。
"""
import os, sys, json
import numpy as np

BOUND_TOL = 1e-3
R_PHYS_TOL = 0.01


def search_names(schema, milestone="M1"):
    """本次搜索中的参数名（与 tools/optimize.py 的搜索空间同一规则）。"""
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from optimize import search_lists
    arrays, scalars, _ = search_lists(schema, milestone)
    return arrays + scalars


def _phys_limit(name, bound):
    return name.startswith("r_") and abs(float(bound)) >= 1.0 - R_PHYS_TOL


def bound_hits(vals, schema, names):
    """返回贴边明细 {name: [(元素序号或 None, "min"/"max"), ...]}；仅用于诊断和软正则。"""
    sch = {p["name"]: p for p in schema["params"]}
    hits = {}
    for nm in names:
        if nm not in sch or nm not in vals:
            continue
        p = sch[nm]
        lo, hi = float(p["min"]), float(p["max"])
        tol = BOUND_TOL * (hi - lo)
        x = np.atleast_1d(np.asarray(vals[nm], float))
        arr = bool(p.get("shape"))
        h = []
        if not _phys_limit(nm, lo):
            h += [(int(i) if arr else None, "min") for i in np.nonzero(x - lo <= tol)[0]]
        if not _phys_limit(nm, hi):
            h += [(int(i) if arr else None, "max") for i in np.nonzero(hi - x <= tol)[0]]
        if h:
            hits[nm] = h
    return hits


def at_bound(vals, schema, names):
    return bool(bound_hits(vals, schema, names))


def is_feasible(penalty, at_bound_flag=False):
    import plausibility as PL
    return bool(penalty < PL.ACCEPT_MAX)


def main():
    import argparse
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import plausibility as PL
    ap = argparse.ArgumentParser()
    ap.add_argument("params")
    ap.add_argument("--milestone", default="M1")
    a = ap.parse_args()
    repo = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    schema = json.load(open(os.path.join(repo, "params", "schema.json"), encoding="utf-8"))
    pv = json.load(open(a.params, encoding="utf-8"))["values"]
    vals = {p["name"]: pv.get(p["name"], p["default"]) for p in schema["params"]}
    names = search_names(schema, a.milestone)
    pen = PL.penalty(vals, a.params)[0]
    hits = bound_hits(vals, schema, names)
    print(json.dumps({"penalty": round(pen, 5), "accept_max": PL.ACCEPT_MAX, "at_bound": bool(hits),
                      "bound_hits": {k: [f"{'' if i is None else i}:{s}" for i, s in v] for k, v in hits.items()},
                      "feasible": is_feasible(pen, bool(hits)), "checked_params": names},
                     ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
