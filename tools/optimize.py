"""数值优化器（CMA-ES，固定预算，v2 迭代协议）。唯一可以写 params/ 的程序。

  python tools/optimize.py --parent params/g002-e06.json --out params/g004-e01.json --milestone M1 --seeds 1,2,3 --budget 300

v2 核心改进：
1. 全面支持 M1 / M2 / M3 / M4 全部四个里程碑（消除此前 M2+ NotImplementedError）。
2. 消除 30 分钟冷启动灾难：
   - M1 走进程内精确渲染（与 EngineRunner 相同的 int16 量化 + 16 kHz 重采样），零子进程重复启停，提速 >50×。
   - M2/M3/M4 复用单一常驻 EngineRunner，避免每步反复启停 worker 与重载模型。
3. 消除热启动贴边死锁：
   - 解码采用三角波镜像反射（mirror reflection）取代 np.clip 硬吸附。
   - 支持 --start-mode {interior,warm,cold}：默认 interior 对贴边起点自动内收 2% 量程；
     physics 类假设可直接用 cold 从文献物理默认值起步。
   - 搜索目标内建温和的生理先验与边界软正则，使搜索方向与验收目标一致。
"""
import os, sys, json, time, copy, argparse, tempfile
import numpy as np
from scipy.signal import resample_poly

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.join(REPO, "eval"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

K_MODES = 6
VOWELS = ["a", "o", "e", "i", "u", "v"]
BOUND_REG = 0.002   # 距非物理边界 2% 以内的温和软正则权重
M1_GUARD_W = 2.0    # M2–M4 目标中的 M1 守护权重（每超出 1% 约等于音节准确率 2 个百分点）
M1_GUARD_TOL = 0.05 # T1 相对父参数允许的退步（MISSION：> 5% 不接受）
M1_GUARD_CTX = 0.05 # 语境测量失败率上限（config.m1_plausibility.context_failure_rate_max）

# 各里程碑默认搜索空间（schema 中标了 "tune": ["Mx"] 的参数会自动追加）
TARGETS = {
    "M1": {
        "arrays": ["area_a", "area_o", "area_e", "area_i", "area_u", "area_v"],
        "scalars": ["tract_length_cm", "r_lip", "r_glottis", "wall_loss"],
        "tiers": ["T1"],
    },
    "M2": {
        "arrays": [],
        "scalars": [
            "velum_open_area", "coda_frac", "velum_anticip_frac",
            "f0_base_hz", "f0_range_st", "declination_st_per_s",
            "syl_dur_ms", "artic_tau_ms",
            "dur_closure_unasp_ms", "dur_closure_asp_ms", "vot_unasp_ms", "vot_asp_ms",
            "dur_affr_fric_unasp_ms", "dur_affr_fric_asp_ms", "dur_fric_ms",
            "dur_nasal_init_ms", "dur_approx_ms",
            "release_area", "fric_area", "fric_area_h", "approx_area_l", "approx_area_r",
            "noise_g_asp_log10", "noise_g_obst_log10", "noise_g_wall_log10",
            "noise_g_labdent_log10", "noise_g_burst_log10", "noise_g_postalv_log10", "noise_g_lab_log10",
            "fric_fc_hz", "asp_fc_hz",
        ],
        "tiers": ["T2"],
    },
    "M3": {
        "arrays": [],
        "scalars": [
            "syl_dur_ms", "final_lengthening", "neutral_dur_ratio", "pause_short_ms", "pause_long_ms",
            "artic_tau_ms", "coda_frac", "velum_open_area", "velum_anticip_frac",
            "f0_base_hz", "f0_range_st", "declination_st_per_s",
            "vot_unasp_ms", "vot_asp_ms", "dur_fric_ms",
            "noise_g_asp_log10", "noise_g_obst_log10", "noise_g_postalv_log10", "noise_g_wall_log10",
            "fric_fc_hz", "asp_fc_hz",
        ],
        "tiers": ["T3"],
    },
    "M4": {
        "arrays": [],
        "scalars": [
            "rd_modal", "jitter", "shimmer", "ug_ac_peak_cm3s", "p_sub_pa",
            "f0_base_hz", "f0_range_st", "declination_st_per_s",
            "syl_dur_ms", "final_lengthening", "neutral_dur_ratio", "artic_tau_ms",
            "bl_loss_kappa", "rad_kappa", "wall_loss", "r_glottis", "r_lip",
            "noise_g_asp_log10", "noise_g_breath_rel_log10", "asp_fc_hz", "fric_fc_hz",
        ],
        "tiers": ["T4"],
    },
}


def load(p):
    return json.load(open(p, encoding="utf-8"))


def search_lists(schema, milestone):
    """搜索空间（数组名、标量名，顺序固定）与兼容 anneal 字典。tools/m1_feasible.py 共用。"""
    tgt = TARGETS[milestone]
    sch_names = {p["name"] for p in schema["params"]}
    extra = [p for p in schema["params"] if milestone in p.get("tune", [])]
    arrays = [x for x in tgt["arrays"] if x in sch_names] + [
        p["name"] for p in extra if p.get("shape") and p["name"] not in tgt["arrays"]
    ]
    scalars = [x for x in tgt["scalars"] if x in sch_names] + [
        p["name"] for p in extra if not p.get("shape") and p["name"] not in tgt["scalars"]
    ]
    inactive = {p["name"] for p in schema["params"] if p.get("inactive")}
    arrays = [x for x in arrays if x not in inactive]
    scalars = [x for x in scalars if x not in inactive]
    anneal = {}
    for p in schema["params"]:
        if "anneal_to" in p:
            anneal[p["name"]] = float(p["anneal_to"])
    return arrays, scalars, anneal


def _reflect01(u):
    """把任意实数 u 通过三角波镜像反射映射到 [0, 1]，消除 np.clip 在边界的概率质量堆积。"""
    u = np.asarray(u, dtype=float)
    return 1.0 - np.abs(np.mod(u, 2.0) - 1.0)


def _interior_project(vals, schema, names, margin=0.02):
    """把热启动点中贴在非物理边界上的参数向内收 margin×量程，打破热启动贴边死锁。"""
    import m1_feasible as MF
    sch = {p["name"]: p for p in schema["params"]}
    out = copy.deepcopy(vals)
    for nm in names:
        if nm not in sch or nm not in out:
            continue
        p = sch[nm]
        lo, hi = float(p["min"]), float(p["max"])
        span = hi - lo
        lo_in = lo if MF._phys_limit(nm, lo) else lo + margin * span
        hi_in = hi if MF._phys_limit(nm, hi) else hi - margin * span
        if p.get("shape"):
            arr = np.clip(np.asarray(out[nm], float), lo_in, hi_in)
            out[nm] = np.round(arr, 5).tolist()
        else:
            out[nm] = float(np.clip(float(out[nm]), lo_in, hi_in))
    return out


def _soft_bound_penalty(vals, schema, names, margin=0.02):
    """距非物理边界不足 margin×量程时的平滑二次正则（0 表示完全在安全内部）。"""
    import m1_feasible as MF
    sch = {p["name"]: p for p in schema["params"]}
    tot = 0.0
    cnt = 0
    for nm in names:
        if nm not in sch or nm not in vals:
            continue
        p = sch[nm]
        lo, hi = float(p["min"]), float(p["max"])
        span = max(hi - lo, 1e-12)
        u = (np.atleast_1d(np.asarray(vals[nm], float)) - lo) / span
        pen = np.zeros_like(u)
        if not MF._phys_limit(nm, lo):
            d = np.maximum(0.0, margin - u) / margin
            pen += d * d
        if not MF._phys_limit(nm, hi):
            d = np.maximum(0.0, u - (1.0 - margin)) / margin
            pen += d * d
        tot += float(np.mean(pen))
        cnt += 1
    return tot / max(cnt, 1)


class Space:
    def __init__(self, schema, base_vals, arrays, scalars):
        self.sch = {p["name"]: p for p in schema["params"]}
        self.base = copy.deepcopy(base_vals)
        self.arrays = [a for a in arrays if a in self.sch]
        self.scalars = [s for s in scalars if s in self.sch]
        self.dim = len(self.arrays) * K_MODES + len(self.scalars)

    def x0(self):
        xs = []
        for s in self.scalars:
            p = self.sch[s]
            xs.append((float(self.base[s]) - p["min"]) / max(p["max"] - p["min"], 1e-12))
        return np.concatenate([np.zeros(len(self.arrays) * K_MODES), np.array(xs, dtype=float)])

    def decode(self, x):
        v = copy.deepcopy(self.base)
        i = 0
        for a in self.arrays:
            p = self.sch[a]
            lo, hi = float(p["min"]), float(p["max"])
            A = np.asarray(self.base[a], float)
            xx = np.linspace(0, 1, len(A))
            d = sum(x[i + m] * np.cos(np.pi * m * xx) for m in range(K_MODES))
            # 在对数域反射到 [log(lo), log(hi)]，消除硬裁剪吸附
            log_lo, log_hi = np.log(lo), np.log(hi)
            u = (np.log(np.maximum(A, lo)) + d - log_lo) / max(log_hi - log_lo, 1e-12)
            u_ref = _reflect01(u)
            v[a] = np.round(np.exp(log_lo + u_ref * (log_hi - log_lo)), 5).tolist()
            i += K_MODES
        for s in self.scalars:
            p = self.sch[s]
            lo, hi = float(p["min"]), float(p["max"])
            u_ref = float(_reflect01(x[i]))
            v[s] = float(lo + u_ref * (hi - lo))
            i += 1
        return v


class FastEvaluator:
    """高性能复用评估器：
    - M1：进程内精确合成（与 EngineRunner 相同的 int16 量化 + 16 kHz 重采样）+ Praat 共振峰测量；
    - M2/M3/M4：常驻单一 EngineRunner，复写同一参数文件避免反复起子进程。
    """

    def __init__(self, milestone, schema, search_names, tmpdir, cal_file=None):
        self.milestone = milestone
        self.schema = schema
        self.search_names = search_names
        self.tmpdir = tmpdir
        self.cand_path = os.path.join(tmpdir, "cand.json")
        self.cal_file = cal_file or os.path.join(REPO, "eval", "data", "calibration.json")
        self.last = {}
        self._runner = None
        self._pool = None
        self._t1_ref = None
        self._t1_base = None
        if milestone == "M1":
            if not os.path.exists(self.cal_file):
                raise SystemExit(f"找不到校准参考文件: {self.cal_file}（请确认 eval/data 已就绪）")
            self._t1_ref = json.load(open(self.cal_file, encoding="utf-8"))["t1_ref"]
            from concurrent.futures import ThreadPoolExecutor
            from engine import synth as SY
            from engine import params_io as PIO
            import vowels as V
            self._SY, self._PIO, self._V = SY, PIO, V
            self._pool = ThreadPoolExecutor(max_workers=min(6, os.cpu_count() or 2))

    def _to_engine_P(self, vals):
        P = {}
        for p in self.schema["params"]:
            v = vals.get(p["name"], p["default"])
            v = np.clip(np.asarray(v, dtype=float), p["min"], p["max"])
            shape = tuple(p.get("shape", []))
            if shape and v.shape != shape:
                v = np.broadcast_to(v, shape).copy() if v.ndim == 0 else np.interp(
                    np.linspace(0, 1, shape[0]), np.linspace(0, 1, len(v)), v)
            P[p["name"]] = v if shape else float(v)
        return P

    def _eval_m1(self, vals, with_diag=False):
        import plausibility as PL
        P = self._to_engine_P(vals)
        SY, V, ref = self._SY, self._V, self._t1_ref

        def _synth_one(v):
            y = SY.render([V.VOWEL_PINYIN[v]], P, 0)
            q = np.clip(np.round(y * 32767.0), -32767, 32767) / 32767.0
            w16 = resample_poly(q.astype(np.float32), 16000, SY.FS_OUT) if SY.FS_OUT != 16000 else q.astype(np.float32)
            return v, w16

        # kl_core 已启用 nogil=True，6 个元音并行渲染；Praat 在主线程依次测量（确保线程安全）
        wavs = list(self._pool.map(_synth_one, V.VOWELS))
        dev, per_err = [], {}
        for v, w16 in wavs:
            f = V.synth_vowel_formants(w16, 16000)
            rel = [1.0, 1.0, 1.0] if f is None else [abs(f[k] - ref[v][k]) / ref[v][k] for k in range(3)]
            per_err[v] = rel
            dev += rel
        t1 = float(np.mean(dev))
        pen, per_pen, _ = PL.penalty(vals)
        breg = _soft_bound_penalty(vals, self.schema, self.search_names)
        obj = t1 + PL.LAMBDA * pen + BOUND_REG * breg
        self.last = {"T1": t1, "pen": pen, "breg": breg, "primary": t1}
        if with_diag:
            per = {v: float(np.mean(e)) + PL.LAMBDA * per_pen.get(v, 0.0)
                   + BOUND_REG * _soft_bound_penalty(vals, self.schema, [f"area_{v}"])
                   for v, e in per_err.items()}
            return obj, per
        return obj, {"T1.formant_rel_error": t1}

    def _m1_guard(self):
        """M2–M4 搜索中保住 M1（MISSION：前一里程碑主指标退步 > 5% 不接受；语境测量失败率 < 5%）。
        用常驻 runner 合成 6 个 T1 孤立元音 + context_vowel_check 的 46 个 CV 语境音节（seed 0），返回
        (T1, 语境失败率, 罚项)。基准取本次搜索第一次评估（即父参数）的 T1。"""
        import run as RUN
        import vowels as V
        import context_vowel_check as CV
        if self._t1_ref is None:
            self._t1_ref = json.load(open(self.cal_file, encoding="utf-8"))["t1_ref"]
        items = [(v, "pinyin", V.VOWEL_PINYIN[v]) for v in V.VOWELS]
        ctx = [(f"{v}|{s}", "pinyin", s) for v, L in CV.CONTEXTS.items() for s in L]
        au = self._runner.synth(items + ctx, 0)
        dev = []
        for v in V.VOWELS:
            a = au.get(v)
            f = V.synth_vowel_formants(a[0], 16000) if a is not None else None
            dev += [1.0] * 3 if f is None else [abs(f[k] - self._t1_ref[v][k]) / self._t1_ref[v][k] for k in range(3)]
        t1 = float(np.mean(dev))
        fails = 0
        for k, _, _ in ctx:
            a = au.get(k)
            if a is None or CV.voiced_vowel_formants(a[0], 16000) is None:
                fails += 1
        fr = fails / len(ctx)
        if self._t1_base is None:
            self._t1_base = t1
        g = M1_GUARD_W * (max(0.0, t1 / max(self._t1_base, 1e-6) - 1.0 - M1_GUARD_TOL) + max(0.0, fr - M1_GUARD_CTX))
        return t1, fr, g

    def _eval_runner(self, vals):
        import run as RUN
        from runner import EngineRunner
        json.dump({"values": vals}, open(self.cand_path, "w", encoding="utf-8"))
        if self._runner is None:
            self._runner = EngineRunner(self.cand_path, tmpdir=self.tmpdir)
        breg = _soft_bound_penalty(vals, self.schema, self.search_names)
        t1g, ctxf, guard = self._m1_guard()
        if self.milestone == "M2":
            r = RUN.tier_T2(self._runner, 0, "engine", "opt", "dev")
            syl = float(r["T2.syllable_acc"])
            tone = float(r["T2.tone_acc"])
            obj = (1.0 - syl) + 0.5 * (1.0 - tone) + 0.25 * max(0.0, 0.918 - tone) + BOUND_REG * breg + guard
            self.last = {"T2.syllable_acc": syl, "T2.tone_acc": tone, "pen": 0.0, "breg": breg, "primary": syl,
                         "T1_guard": t1g, "ctx_fail": ctxf, "guard": guard}
            return obj, {"T2.syllable_acc": syl, "T2.tone_acc": tone}
        if self.milestone == "M3":
            r = RUN.tier_T3T4(self._runner, 0, "engine", "opt", "dev", ["T3"])
            cer = float(r["T3.cer"])
            perr = float(r["T3.pinyin_err"])
            obj = cer + 0.2 * perr + BOUND_REG * breg + guard
            self.last = {"T3.cer": cer, "T3.pinyin_err": perr, "pen": 0.0, "breg": breg, "primary": cer}
            return obj, {"T3.cer": cer, "T3.pinyin_err": perr}
        if self.milestone == "M4":
            r = RUN.tier_T3T4(self._runner, 0, "engine", "opt", "dev", ["T4"])
            comp, _ = RUN.t4_composite(r, "dev")
            comp = float(comp or 0.0)
            obj = (1.0 - comp) + BOUND_REG * breg + guard
            self.last = {"T4.composite": comp, "pen": 0.0, "breg": breg, "primary": comp}
            return obj, {"T4.composite": comp}
        raise NotImplementedError(self.milestone)

    def __call__(self, vals, with_diag=False):
        if self.milestone == "M1":
            return self._eval_m1(vals, with_diag=with_diag)
        return self._eval_runner(vals)

    def close(self):
        if self._runner is not None:
            self._runner.close()
            self._runner = None
        if self._pool is not None:
            self._pool.shutdown(wait=False)
            self._pool = None


class EvalLog:
    """记录每次评估，按 v2 规则选择最优可行解。"""

    def __init__(self, schema, names, milestone):
        import m1_feasible as MF
        self.MF, self.schema, self.names, self.milestone = MF, schema, names, milestone
        self.rows = []

    def add(self, v, obj, ev, eligible=True):
        hits = self.MF.bound_hits(v, self.schema, self.names)
        row = {"n": len(self.rows) + 1, "obj": float(obj), "pen": float(ev.last.get("pen", 0.0)),
               "primary": float(ev.last.get("primary", obj)), "at_bound": bool(hits),
               "hits": hits, "eligible": eligible, "values": v}
        if "T1" in ev.last:
            row["T1"] = float(ev.last["T1"])
        if "T1_guard" in ev.last:
            row["T1_guard"], row["ctx_fail"] = float(ev.last["T1_guard"]), float(ev.last["ctx_fail"])
        self.rows.append(row)

    def select(self):
        cand = [r for r in self.rows if r["eligible"]]
        unc = min(cand, key=lambda r: (r["obj"], r["n"]))
        if self.milestone == "M1":
            feas = [r for r in cand if self.MF.is_feasible(r["pen"], r["at_bound"])]
            if feas:
                return min(feas, key=lambda r: (r["obj"], r["n"])), True, unc
            return unc, False, unc
        return unc, True, unc

    def summary(self):
        ch, ok, unc = self.select()
        def fmt(r):
            d = {"at_eval": r["n"], "objective": round(r["obj"], 6), "primary": round(r["primary"], 6),
                 "penalty": round(r["pen"], 6), "at_bound": r["at_bound"]}
            if "T1" in r:
                d["T1"] = round(r["T1"], 6)
            if "T1_guard" in r:
                d["T1_guard"], d["ctx_fail"] = round(r["T1_guard"], 5), round(r["ctx_fail"], 4)
            return d
        sel = dict(fmt(ch), rule="v2-aligned" if ok else "fallback: objective", feasible=ok,
                   n_feasible=sum(1 for r in self.rows if r["eligible"] and (self.milestone != "M1" or self.MF.is_feasible(r["pen"], r["at_bound"]))),
                   n_candidates=sum(1 for r in self.rows if r["eligible"]),
                   bound_hits={k: [f"{'' if i is None else i}:{b}" for i, b in h] for k, h in ch["hits"].items()})
        return ch, ok, {"feasible": ok, "selected": sel, "unconstrained_best": fmt(unc)}


def run_single_seed(sp, ev, milestone, budget, sigma, seed, mode, schema, search_names, base_vals):
    import cma
    t0 = time.time()
    log = EvalLog(schema, search_names, milestone)
    f0, _ = ev(base_vals, with_diag=(milestone == "M1" and mode == "separable"))
    log.add(base_vals, f0, ev)
    trace = [round(f0, 5)]
    n = 1

    if milestone == "M1" and mode == "separable":
        x0 = sp.x0()
        blocks = {}
        i = 0
        for a in sp.arrays:
            v = a[5:] if a.startswith("area_") and a[5:] in VOWELS else None
            blocks.setdefault(v, []).extend(range(i, i + K_MODES)); i += K_MODES
        for s_ in sp.scalars:
            v = sp.sch[s_].get("vowel")
            blocks.setdefault(v if v in VOWELS else None, []).append(i); i += 1
        keys = [v for v in VOWELS if v in blocks] + ([None] if None in blocks else [])
        pop = 8
        ess = {k: cma.CMAEvolutionStrategy(x0[blocks[k]], sigma, {"seed": seed * 100 + j, "verbose": -9, "popsize": pop})
               for j, k in enumerate(keys)}
        while n + pop <= budget:
            X = {k: ess[k].ask() for k in keys}
            F = {k: [] for k in keys}
            tots = []
            for j in range(pop):
                x = np.array(x0, dtype=float)
                for k in keys:
                    x[blocks[k]] = X[k][j]
                v = sp.decode(x)
                tot, per = ev(v, with_diag=True); n += 1
                log.add(v, tot, ev)
                for k in keys:
                    F[k].append(tot if k is None else float(per[k]))
                tots.append(tot)
            for k in keys:
                ess[k].tell(X[k], F[k])
            trace.append(round(min(tots), 5))
            print(f"[opt-sep s={seed}] evals {n}/{budget} gen-best {min(tots):.4f}", file=sys.stderr, flush=True)
    else:
        es = cma.CMAEvolutionStrategy(sp.x0(), sigma, {"seed": seed, "verbose": -9, "maxfevals": max(1, budget - 1)})
        while not es.stop() and n < budget:
            X = es.ask()
            X = X[: max(1, min(len(X), budget - n))]
            F = []
            for x in X:
                v = sp.decode(np.asarray(x))
                fx, _ = ev(v, with_diag=False); n += 1
                log.add(v, fx, ev)
                F.append(fx)
            if len(X) == es.popsize:
                es.tell(X, F)
            else:
                break
            trace.append(round(min(F), 5))
            print(f"[opt s={seed}] evals {n}/{budget} gen-best {min(F):.4f}", file=sys.stderr, flush=True)

    ch, ok, summ = log.summary()
    opt = {
        "method": "cma-es",
        "mode": mode if milestone == "M1" else "joint",
        "milestone": milestone,
        "evals": n,
        "seed": seed,
        "budget": budget,
        "dims": sp.dim,
        "start_objective": round(float(f0), 6),
        "best_objective": round(float(ch["obj"]), 6),
        "best_at_eval": ch["n"],
        "trace_gen_best": trace,
        "wall_sec": round(time.time() - t0, 2),
        "wall_min": round((time.time() - t0) / 60.0, 2),
    }
    opt.update(summ)
    return opt, ch["values"]


def seed_rank(o):
    return (0 if o.get("feasible", True) else 1, o["best_objective"])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--parent", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--milestone", default="M1", choices=["M1", "M2", "M3", "M4"])
    ap.add_argument("--budget", type=int, default=None)
    ap.add_argument("--sigma", type=float, default=0.15)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--seeds", default=None, help="多种子模式（如 1,2,3），同进程复用评估器，取中位数")
    ap.add_argument("--mode", default="separable", choices=["separable", "joint"])
    ap.add_argument("--start-mode", default="interior", choices=["interior", "warm", "cold"],
                    help="interior: 热启动但贴边参数内收 2%%（默认）；warm: 原样热启动；cold: 从 schema 默认起步")
    ap.add_argument("--interior-margin", type=float, default=0.02)
    ap.add_argument("--cal-file", default=None, help=argparse.SUPPRESS)
    ap.add_argument("--search", default="", help="逗号分隔的参数名：只搜这些（覆盖里程碑默认搜索空间，用于只调新机制自身参数的分支）")
    ap.add_argument("--freeze", default="", help="逗号分隔的参数名：从搜索空间中去掉、保持父值（如冻结韵律以便公平比较物理分支）")
    a = ap.parse_args()

    import yaml
    cfg = yaml.safe_load(open(os.path.join(REPO, "config.yaml"), encoding="utf-8"))
    budget = a.budget or cfg["optimizer"]["evals_per_variant"]
    schema = load(os.path.join(REPO, "params", "schema.json"))
    par = load(a.parent)

    if a.start_mode == "cold":
        vals = {p["name"]: copy.deepcopy(p["default"]) for p in schema["params"]}
    else:
        vals = {p["name"]: copy.deepcopy(par["values"].get(p["name"], p["default"])) for p in schema["params"]}

    arrays, scalars, _ = search_lists(schema, a.milestone)
    only = [x.strip() for x in a.search.split(",") if x.strip()]
    if only:
        shp = {p["name"]: bool(p.get("shape")) for p in schema["params"]}
        miss = [x for x in only if x not in shp]
        if miss:
            raise SystemExit(f"--search 中有 schema 未声明的参数: {miss}")
        arrays = [x for x in only if shp[x]]
        scalars = [x for x in only if not shp[x]]
    frozen = {x.strip() for x in a.freeze.split(",") if x.strip()}
    arrays = [x for x in arrays if x not in frozen]
    scalars = [x for x in scalars if x not in frozen]
    names = arrays + scalars
    if a.start_mode == "interior":
        vals = _interior_project(vals, schema, names, margin=a.interior_margin)

    sp = Space(schema, vals, arrays, scalars)
    tmp = tempfile.mkdtemp(prefix="opt_")
    ev = FastEvaluator(a.milestone, schema, names, tmp, cal_file=a.cal_file)

    seeds = [int(x) for x in a.seeds.split(",")] if a.seeds else [a.seed]
    per_budget = max(16, budget // len(seeds))
    t_all = time.time()
    runs = []
    try:
        for sd in seeds:
            opt_s, best_vals = run_single_seed(sp, ev, a.milestone, per_budget, a.sigma, sd, a.mode, schema, names, vals)
            opt_s["start_mode"] = a.start_mode
            opt_s["official"] = len(seeds) == 1
            if len(seeds) > 1:
                print(json.dumps(opt_s, ensure_ascii=False), flush=True)
            runs.append((opt_s, best_vals))
    finally:
        ev.close()

    runs.sort(key=lambda r: seed_rank(r[0]))
    med_opt, med_vals = runs[len(runs) // 2]
    final_opt = dict(med_opt)
    if len(seeds) > 1:
        final_opt.update({
            "protocol": "v2 multi-seed median",
            "seeds": seeds,
            "chosen_seed": med_opt["seed"],
            "total_evals": sum(r[0]["evals"] for r in runs),
            "per_seed": {r[0]["seed"]: {
                "feasible": r[0]["feasible"],
                "objective": r[0]["best_objective"],
                "primary": r[0]["selected"]["primary"],
                "penalty": r[0]["selected"]["penalty"],
                "at_bound": r[0]["selected"]["at_bound"],
            } for r in runs},
            "wall_sec": round(time.time() - t_all, 2),
            "wall_min": round((time.time() - t_all) / 60.0, 2),
            "official": True,
        })
    final_opt["frozen"] = sorted(frozen)
    final_opt["searched"] = names

    out_doc = {
        "version": os.path.splitext(os.path.basename(a.out))[0],
        "parent": os.path.basename(a.parent),
        "optimizer": final_opt,
        "values": med_vals,
    }
    os.makedirs(os.path.dirname(os.path.abspath(a.out)), exist_ok=True)
    json.dump(out_doc, open(a.out, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print(json.dumps(final_opt, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
