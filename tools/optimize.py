"""数值优化器（CMA-ES，固定预算，v2.1 迭代协议）。唯一可以写 params/ 的程序。

  python tools/optimize.py --parent params/g005-e02.json --out params/g007-e01.json --milestone M2 --seeds 1,2,3 --budget 300

v2 / v2.1 核心机制：
1. 全面支持 M1 / M2 / M3 / M4 全部四个里程碑。
2. 高性能评估：
   - M1 及 M2–M4 的 6 元音 T1 守护均走进程内精确渲染（与 EngineRunner 相同的 int16 量化 + 16 kHz 重采样），零子进程启停。
   - M2/M3/M4 复用单一常驻 EngineRunner；绝不把独立语境检查（context_vowel_check）塞进优化目标。
3. 消除贴边死锁与单种子赢家诅咒：
   - 解码采用三角波镜像反射（mirror reflection）取代 np.clip 硬吸附；加载父参数时自动按 schema [min, max] 规整越界旧值。
   - M1 守护采用绝对过关余量硬过滤（默认 T1_guard <= t1_keep_max - 0.005 = 0.080）+ 搜索期软罚项，取代 0.0603×1.05 针眼锁死。
   - M2–M4 支持 --top-k-reeval（默认 5）：每种子搜索结束对 top-k 可行候选补测合成种子 1,2 取 3 种子均值定胜负。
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
BOUND_REG = 0.002          # 距非物理边界 2% 以内的温和软正则权重
M1_GUARD_W = 4.0           # M2–M4 超出硬守护线时的搜索期引导权重
DEFAULT_T1_KEEP_MAX = 0.085
T1_GUARD_MARGIN = 0.005    # 优化器硬过滤线 = t1_keep_max - 0.005（默认 0.080）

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


def _clamp_to_schema(vals, schema):
    """按 schema [min, max] 规整所有参数值（清除历史参数中如 wall_loss=0.01 等越界残留）。"""
    out = copy.deepcopy(vals)
    for p in schema["params"]:
        nm = p["name"]
        if nm not in out:
            continue
        lo, hi = float(p["min"]), float(p["max"])
        if p.get("shape"):
            arr = np.asarray(out[nm], dtype=float)
            clipped = np.clip(arr, lo, hi)
            if not np.array_equal(arr, clipped):
                out[nm] = np.round(clipped, 5).tolist()
        else:
            val = float(out[nm])
            clipped = float(np.clip(val, lo, hi))
            if clipped != val:
                out[nm] = clipped
    return out


class FastEvaluator:
    """高性能复用评估器（v2.1）：
    - M1 及 M2–M4 的 6 元音 T1 守护：进程内精确合成（与 EngineRunner 相同的 int16 量化 + 16 kHz 重采样）+ Praat 共振峰测量；
    - M2/M3/M4：常驻单一 EngineRunner，复写同一参数文件避免反复起子进程，并支持 top-k 多种子复评；
    - 严禁把 tools/context_vowel_check.py 塞入优化目标，保持其独立后置验证地位。
    """

    def __init__(self, milestone, schema, search_names, tmpdir, cal_file=None,
                 t1_guard_max=0.080, use_m1_guard=True):
        self.milestone = milestone
        self.schema = schema
        self.search_names = search_names
        self.tmpdir = tmpdir
        self.cand_path = os.path.join(tmpdir, "cand.json")
        self.cal_file = cal_file or os.path.join(REPO, "eval", "data", "calibration.json")
        self.t1_guard_max = float(t1_guard_max)
        self.use_m1_guard = bool(use_m1_guard)
        self.last = {}
        self._runner = None
        self._pool = None
        self._t1_ref = None
        self._SY = None
        self._V = None
        need_t1 = (milestone == "M1") or (self.use_m1_guard and os.path.exists(self.cal_file))
        if milestone == "M1" and not os.path.exists(self.cal_file):
            raise SystemExit(f"找不到校准参考文件: {self.cal_file}（请确认 eval/data 已就绪）")
        if need_t1:
            self._t1_ref = json.load(open(self.cal_file, encoding="utf-8"))["t1_ref"]
            from concurrent.futures import ThreadPoolExecutor
            from engine import synth as SY
            import vowels as V
            self._SY, self._V = SY, V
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

    def _eval_t1_fast(self, vals):
        """进程内精确渲染 6 个孤立元音（seed 0）并测 T1 共振峰相对误差。"""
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
        return float(np.mean(dev)), per_err

    def _eval_m1(self, vals, with_diag=False):
        import plausibility as PL
        t1, per_err = self._eval_t1_fast(vals)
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

    def _m1_guard(self, vals):
        """M2–M4 搜索中的快速进程内 6 元音 T1 守护（不测 context_vowel_check，保持独立性）。
        返回 (T1, 软引导罚项)；最终选择再由 EvalLog 按 T1 <= t1_guard_max 硬过滤。"""
        if not self.use_m1_guard or self._t1_ref is None:
            return None, 0.0
        t1, _ = self._eval_t1_fast(vals)
        g = M1_GUARD_W * max(0.0, t1 - self.t1_guard_max)
        return t1, float(g)

    def _eval_runner(self, vals, seed=0, with_guard=True, fixed_guard=None):
        import run as RUN
        from runner import EngineRunner
        json.dump({"values": vals}, open(self.cand_path, "w", encoding="utf-8"))
        if self._runner is None:
            self._runner = EngineRunner(self.cand_path, tmpdir=self.tmpdir)
        breg = _soft_bound_penalty(vals, self.schema, self.search_names)
        if with_guard:
            t1g, guard = self._m1_guard(vals)
        else:
            t1g, guard = None, (0.0 if fixed_guard is None else float(fixed_guard))

        if self.milestone == "M2":
            r = RUN.tier_T2(self._runner, seed, "engine", "opt", "dev")
            syl = float(r["T2.syllable_acc"])
            tone = float(r["T2.tone_acc"])
            obj = (1.0 - syl) + 0.5 * (1.0 - tone) + 0.25 * max(0.0, 0.918 - tone) + BOUND_REG * breg + guard
            self.last = {"T2.syllable_acc": syl, "T2.tone_acc": tone, "pen": 0.0, "breg": breg,
                         "primary": syl, "guard": guard}
            if t1g is not None:
                self.last["T1_guard"] = t1g
            return obj, {"T2.syllable_acc": syl, "T2.tone_acc": tone}
        if self.milestone == "M3":
            r = RUN.tier_T3T4(self._runner, seed, "engine", "opt", "dev", ["T3"])
            cer = float(r["T3.cer"])
            perr = float(r["T3.pinyin_err"])
            obj = cer + 0.2 * perr + BOUND_REG * breg + guard
            self.last = {"T3.cer": cer, "T3.pinyin_err": perr, "pen": 0.0, "breg": breg,
                         "primary": cer, "guard": guard}
            if t1g is not None:
                self.last["T1_guard"] = t1g
            return obj, {"T3.cer": cer, "T3.pinyin_err": perr}
        if self.milestone == "M4":
            r = RUN.tier_T3T4(self._runner, seed, "engine", "opt", "dev", ["T4"])
            comp, _ = RUN.t4_composite(r, "dev")
            comp = float(comp or 0.0)
            obj = (1.0 - comp) + BOUND_REG * breg + guard
            self.last = {"T4.composite": comp, "pen": 0.0, "breg": breg, "primary": comp, "guard": guard}
            if t1g is not None:
                self.last["T1_guard"] = t1g
            return obj, {"T4.composite": comp}
        raise NotImplementedError(self.milestone)

    def eval_seed(self, vals, seed, fixed_guard=0.0):
        """对指定合成种子复评（用于 M2–M4 的 top-k 多种子复评，跳过重复的 seed=0 T1 守护）。"""
        obj, _ = self._eval_runner(vals, seed=seed, with_guard=False, fixed_guard=fixed_guard)
        return float(obj), float(self.last["primary"])

    def __call__(self, vals, with_diag=False):
        if self.milestone == "M1":
            return self._eval_m1(vals, with_diag=with_diag)
        return self._eval_runner(vals, seed=0, with_guard=True)

    def close(self):
        if self._runner is not None:
            self._runner.close()
            self._runner = None
        if self._pool is not None:
            self._pool.shutdown(wait=False)
            self._pool = None


class EvalLog:
    """记录每次评估，按 v2.1 规则硬过滤并选择最优可行解。"""

    def __init__(self, schema, names, milestone, t1_guard_max=0.080):
        import m1_feasible as MF
        self.MF, self.schema, self.names, self.milestone = MF, schema, names, milestone
        self.t1_guard_max = float(t1_guard_max)
        self.rows = []

    def add(self, v, obj, ev, eligible=True):
        hits = self.MF.bound_hits(v, self.schema, self.names)
        row = {"n": len(self.rows) + 1, "obj": float(obj), "pen": float(ev.last.get("pen", 0.0)),
               "primary": float(ev.last.get("primary", obj)), "at_bound": bool(hits),
               "hits": hits, "eligible": eligible, "values": v,
               "guard": float(ev.last.get("guard", 0.0))}
        if "T1" in ev.last:
            row["T1"] = float(ev.last["T1"])
        if "T1_guard" in ev.last:
            row["T1_guard"] = float(ev.last["T1_guard"])
        self.rows.append(row)

    def _is_feasible_row(self, r):
        if self.milestone == "M1":
            return self.MF.is_feasible(r["pen"], r["at_bound"])
        t1g = r.get("T1_guard")
        return (t1g is None) or (t1g <= self.t1_guard_max)

    def select(self):
        cand = [r for r in self.rows if r["eligible"]]
        unc = min(cand, key=lambda r: (r["obj"], r["n"]))
        feas = [r for r in cand if self._is_feasible_row(r)]
        if feas:
            return min(feas, key=lambda r: (r["obj"], r["n"])), True, unc
        return unc, False, unc

    def top_k_candidates(self, k):
        """返回按 seed=0 目标排序的前 k 个去重可行候选（无可行解时回退至全部 eligible 候选）。"""
        cand = [r for r in self.rows if r["eligible"]]
        feas = [r for r in cand if self._is_feasible_row(r)]
        pool = feas if feas else cand
        pool = sorted(pool, key=lambda r: (r["obj"], r["n"]))
        out, seen = [], set()
        for r in pool:
            fp = json.dumps({nm: r["values"].get(nm) for nm in self.names}, sort_keys=True)
            if fp in seen:
                continue
            seen.add(fp)
            out.append(r)
            if len(out) >= k:
                break
        return out

    def summary(self, chosen=None, reeval_info=None):
        sel_ch, ok, unc = self.select()
        ch = chosen if chosen is not None else sel_ch

        def fmt(r):
            d = {"at_eval": r["n"], "objective": round(r["obj"], 6), "primary": round(r["primary"], 6),
                 "penalty": round(r["pen"], 6), "at_bound": r["at_bound"]}
            if "T1" in r:
                d["T1"] = round(r["T1"], 6)
            if "T1_guard" in r:
                d["T1_guard"] = round(r["T1_guard"], 5)
            return d

        sel = dict(fmt(ch), rule="v2.1-hard-guard" if ok else "fallback: objective", feasible=ok,
                   t1_guard_max=self.t1_guard_max if self.milestone != "M1" else None,
                   n_feasible=sum(1 for r in self.rows if r["eligible"] and self._is_feasible_row(r)),
                   n_candidates=sum(1 for r in self.rows if r["eligible"]),
                   bound_hits={k: [f"{'' if i is None else i}:{b}" for i, b in h] for k, h in ch["hits"].items()})
        if reeval_info is not None:
            sel["seed0_objective"] = sel["objective"]
            sel["seed0_primary"] = sel["primary"]
            sel["objective"] = round(reeval_info["chosen_mean_obj"], 6)
            sel["primary"] = round(reeval_info["chosen_mean_primary"], 6)
            sel["top_k_reeval"] = reeval_info
        return ch, ok, {"feasible": ok, "selected": sel, "unconstrained_best": fmt(unc)}


def run_single_seed(sp, ev, milestone, budget, sigma, seed, mode, schema, search_names, base_vals,
                    t1_guard_max=0.080, top_k_reeval=0):
    import cma
    t0 = time.time()
    log = EvalLog(schema, search_names, milestone, t1_guard_max=t1_guard_max)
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

    chosen = None
    reeval_info = None
    if milestone in ("M2", "M3", "M4") and top_k_reeval > 1:
        cands = log.top_k_candidates(top_k_reeval)
        if len(cands) > 1:
            scored = []
            for r in cands:
                objs = [r["obj"]]
                prims = [r["primary"]]
                for syn_sd in (1, 2):
                    o_sd, p_sd = ev.eval_seed(r["values"], syn_sd, fixed_guard=r.get("guard", 0.0))
                    objs.append(o_sd)
                    prims.append(p_sd)
                m_obj = float(np.mean(objs))
                m_prim = float(np.mean(prims))
                scored.append((m_obj, r["n"], m_prim, objs, prims, r))
            scored.sort(key=lambda x: (x[0], x[1]))
            best_mobj, _, best_mprim, _, _, chosen = scored[0]
            reeval_info = {
                "seeds": [0, 1, 2],
                "n_candidates": len(cands),
                "chosen_at_eval": chosen["n"],
                "chosen_mean_obj": round(best_mobj, 6),
                "chosen_mean_primary": round(best_mprim, 6),
                "candidates": [
                    {
                        "at_eval": x[1],
                        "seed0_obj": round(x[3][0], 5),
                        "mean_obj": round(x[0], 5),
                        "mean_primary": round(x[2], 5),
                    } for x in scored
                ],
            }
            print(f"[opt s={seed}] top-{len(cands)} 3-seed reeval: chose eval #{chosen['n']} "
                  f"(mean_obj={best_mobj:.4f}, mean_primary={best_mprim:.4f})", file=sys.stderr, flush=True)

    ch, ok, summ = log.summary(chosen=chosen, reeval_info=reeval_info)
    best_obj = reeval_info["chosen_mean_obj"] if reeval_info is not None else float(ch["obj"])
    opt = {
        "method": "cma-es",
        "mode": mode if milestone == "M1" else "joint",
        "milestone": milestone,
        "evals": n,
        "seed": seed,
        "budget": budget,
        "dims": sp.dim,
        "start_objective": round(float(f0), 6),
        "best_objective": round(float(best_obj), 6),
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
    ap.add_argument("--top-k-reeval", type=int, default=None,
                    help="M2–M4 每种子结束对 top-k 可行候选补测合成种子 1,2 取 3 种子均值（默认读 config.yaml，0 关闭）")
    ap.add_argument("--no-m1-guard", action="store_true", help="关闭 M2–M4 进程内 6 元音 T1 守护（仅离线单测用）")
    ap.add_argument("--cal-file", default=None, help=argparse.SUPPRESS)
    ap.add_argument("--search", default="", help="逗号分隔的参数名：只搜这些（覆盖里程碑默认搜索空间，用于只调新机制自身参数的分支）")
    ap.add_argument("--freeze", default="", help="逗号分隔的参数名：从搜索空间中去掉、保持父值（如冻结韵律以便公平比较物理分支）")
    a = ap.parse_args()

    import yaml
    cfg = yaml.safe_load(open(os.path.join(REPO, "config.yaml"), encoding="utf-8"))
    budget = a.budget or cfg["optimizer"]["evals_per_variant"]
    top_k_reeval = int(cfg["optimizer"].get("top_k_reeval", 5)) if a.top_k_reeval is None else int(a.top_k_reeval)
    t1_keep_max = float(cfg.get("m1_plausibility", {}).get("t1_keep_max", DEFAULT_T1_KEEP_MAX))
    t1_guard_max = round(max(0.05, t1_keep_max - T1_GUARD_MARGIN), 4)
    schema = load(os.path.join(REPO, "params", "schema.json"))
    par = load(a.parent)

    if a.start_mode == "cold":
        vals = {p["name"]: copy.deepcopy(p["default"]) for p in schema["params"]}
    else:
        vals = {p["name"]: copy.deepcopy(par["values"].get(p["name"], p["default"])) for p in schema["params"]}
    vals = _clamp_to_schema(vals, schema)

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
    ev = FastEvaluator(a.milestone, schema, names, tmp, cal_file=a.cal_file,
                       t1_guard_max=t1_guard_max, use_m1_guard=not a.no_m1_guard)

    seeds = [int(x) for x in a.seeds.split(",")] if a.seeds else [a.seed]
    per_budget = max(16, budget // len(seeds))
    t_all = time.time()
    runs = []
    try:
        for sd in seeds:
            opt_s, best_vals = run_single_seed(
                sp, ev, a.milestone, per_budget, a.sigma, sd, a.mode, schema, names, vals,
                t1_guard_max=t1_guard_max, top_k_reeval=top_k_reeval,
            )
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
            "protocol": "v2.1 multi-seed median",
            "seeds": seeds,
            "chosen_seed": med_opt["seed"],
            "total_evals": sum(r[0]["evals"] for r in runs),
            "per_seed": {r[0]["seed"]: {
                "feasible": r[0]["feasible"],
                "objective": r[0]["best_objective"],
                "primary": r[0]["selected"]["primary"],
                "penalty": r[0]["selected"]["penalty"],
                "at_bound": r[0]["selected"]["at_bound"],
                **({"T1_guard": r[0]["selected"]["T1_guard"]} if "T1_guard" in r[0]["selected"] else {}),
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
