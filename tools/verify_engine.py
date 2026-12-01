"""统一引擎自检脚本（v2 迭代协议）：Implementer 提交前与 Critic 审查一键运行。

  python3 tools/verify_engine.py --params params/g002-e06.json [--quick] [--out verify.json]

检查项：
1. schema 合法性：无重复参数名、n_params 准确、总参数数 ≤ config.param_cap、全部默认在 [min, max]。
2. T0 物理单测（eval/t0.py）：均匀管共振峰、零输入衰减、边界角点、逐样本确定性。
3. 逐采样零输入能量与动态瞬态咔哒（tools/dynamic_t0_check.py）。
4. 带宽与频谱倾斜工具自检 + 当前参数 B1–B3（tools/bandwidth_tilt.py，直接检验 kl_core）。
5. 生理合理性与边界诊断（tools/plausibility.py + tools/m1_feasible.py）。
6. 独立语境检查（若 eval/data/calibration.json 存在则运行 tools/context_vowel_check.py）。
"""
import os, sys, json, argparse, subprocess
import numpy as np

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def check_schema(repo):
    import yaml
    cfg = yaml.safe_load(open(os.path.join(repo, "config.yaml"), encoding="utf-8"))
    sch = json.load(open(os.path.join(repo, "params", "schema.json"), encoding="utf-8"))
    names, dups, bad_defaults = set(), [], []
    total = 0
    for p in sch["params"]:
        nm = p["name"]
        if nm in names:
            dups.append(nm)
        names.add(nm)
        shape = p.get("shape", [])
        n = int(np.prod(shape)) if shape else 1
        total += n
        lo, hi = float(p["min"]), float(p["max"])
        arr = np.atleast_1d(np.asarray(p["default"], float))
        if np.any(arr < lo - 1e-9) or np.any(arr > hi + 1e-9):
            bad_defaults.append(nm)
    cap = int(cfg["param_cap"])
    ok = (not dups) and (not bad_defaults) and (total <= cap)
    return {
        "pass": ok,
        "entries": len(sch["params"]),
        "total_params": total,
        "declared_n_params": sch.get("n_params"),
        "param_cap": cap,
        "duplicates": dups,
        "out_of_range_defaults": bad_defaults,
    }


def _run_json(cmd, cwd):
    p = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)
    if p.returncode != 0:
        return {"pass": False, "returncode": p.returncode, "stderr": p.stderr[-1500:], "stdout": p.stdout[-1500:]}
    try:
        return json.loads(p.stdout)
    except Exception:
        return {"pass": False, "error": "invalid json", "stdout": p.stdout[-1500:], "stderr": p.stderr[-1500:]}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--params", required=True)
    ap.add_argument("--root", default=REPO)
    ap.add_argument("--quick", action="store_true", help="跳过较慢的语境检查与全量带宽自检")
    ap.add_argument("--out", default=None)
    a = ap.parse_args()

    root = os.path.abspath(a.root)
    prm = os.path.abspath(a.params)
    report = {"params": os.path.relpath(prm, root) if prm.startswith(root) else prm}

    report["schema"] = check_schema(root)
    report["t0"] = _run_json([sys.executable, os.path.join(root, "eval", "t0.py"), prm], root)
    report["dynamic"] = _run_json([sys.executable, os.path.join(root, "tools", "dynamic_t0_check.py"), prm], root)

    bw_cmd = [sys.executable, os.path.join(root, "tools", "bandwidth_tilt.py"), prm, "--root", root]
    if a.quick:
        bw_cmd.append("--no-selftest")
    bw = _run_json(bw_cmd, root)
    if "result" in bw:
        report["bandwidth"] = {
            "pass": bw.get("selftest_pass", True) is not False,
            "selftest_pass": bw.get("selftest_pass"),
            "floor_hz": bw["result"]["bandwidth_floor_hz"],
            "terminals": bw["result"]["terminals"],
            "B1_B3_hz": {v: [round(x, 1) for x in d["B"]] for v, d in bw["result"]["vowels"].items()},
        }
    else:
        report["bandwidth"] = bw

    report["plausibility"] = _run_json([sys.executable, os.path.join(root, "tools", "plausibility.py"), prm], root)
    report["m1_feasible"] = _run_json([sys.executable, os.path.join(root, "tools", "m1_feasible.py"), prm], root)

    cal = os.path.join(root, "eval", "data", "calibration.json")
    if not a.quick and os.path.exists(cal):
        report["context"] = _run_json([sys.executable, os.path.join(root, "tools", "context_vowel_check.py"), prm], root)

    # M1 约束与物理健康检查（MISSION / config.m1_plausibility）
    import yaml
    cfgm = yaml.safe_load(open(os.path.join(root, "config.yaml"), encoding="utf-8")).get("m1_plausibility", {})
    pen = report["plausibility"].get("penalty")
    m1 = {
        "penalty": pen,
        "penalty_max": cfgm.get("penalty_max"),
        "penalty_pass": pen is not None and pen < float(cfgm.get("penalty_max", 0.015)),
        "t1_keep_max": cfgm.get("t1_keep_max", 0.085),
    }
    if "context" in report and "n_syllables" in report["context"]:
        rate = report["context"]["measure_failures"] / max(report["context"]["n_syllables"], 1)
        m1.update(context_failure_rate=round(rate, 4), context_failure_max=cfgm.get("context_failure_rate_max"),
                  context_pass=rate < float(cfgm.get("context_failure_rate_max", 0.05)))
    mixed_click = report["dynamic"].get("clicks", {}).get("mixed", {}).get("this")
    click_warn_max = float(cfgm.get("clicks_mixed_warn_max", 60.0))
    if mixed_click is not None:
        m1.update(
            clicks_mixed=round(float(mixed_click), 2),
            clicks_mixed_warn_max=click_warn_max,
            clicks_mixed_ok=float(mixed_click) <= click_warn_max,
        )
    m1["pass"] = bool(m1["penalty_pass"] and m1.get("context_pass", True))
    report["m1_constraints"] = m1
    report["pass"] = bool(
        report["schema"]["pass"]
        and report["t0"].get("pass")
        and report["dynamic"].get("energy_pass")
        and report["bandwidth"].get("pass")
        and m1["pass"]
    )
    txt = json.dumps(report, ensure_ascii=False, indent=1) + "\n"
    if a.out:
        open(a.out, "w", encoding="utf-8").write(txt)
    else:
        sys.stdout.write(txt)
    return 0 if report["pass"] else 1


if __name__ == "__main__":
    sys.exit(main())
