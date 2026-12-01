"""姿态目标与时间线（g0：查表 + 线性插值）。

输入：带调拼音音节和停顿记号序列。输出：按控制帧（约 1 ms）的
  A[nf, N]    口腔面积函数（声门→唇，cm²）
  Avp[nf]     软腭口面积（cm²）
  nidx[nf]    湍流噪声注入段号（-1 表示无）
  ngain[nf]   口腔湍流源无量纲系数 G（按部位，见 noise_G；幅度由气流决定，见 source/turbulence.py）
  voice[nf]   发声幅度（0–1）
  ag[nf]      准静态声门面积（cm²；0 = 无气流，静音段）
  f0[nf]      基频（Hz）
辅音 = 乘在后接元音面积函数上的收紧因子（Story 2005 Tier II；预期性协同发音）。
所有数值来自 params（见 params/schema.json 与 specs/g0-seed.md）。
"""
import numpy as np
from .pinyin import parse

# 韵母 → 元音目标序列；"N" = 舌尖鼻韵尾，"NG" = 舌根鼻韵尾
# 注：普通话 ong 音值为 [ʊŋ]，以 o 作为起音避免 /u/ 极小唇口闷塞口腔
FINALS = {
    "a": ["a"], "o": ["o"], "e": ["e"], "i": ["i"], "u": ["u"], "v": ["v"],
    "ii": ["ii"], "iii": ["iii"], "er": ["er"], "ê": ["E"],
    "ai": ["a", "i"], "ei": ["E", "i"], "ao": ["a", "u"], "ou": ["o", "u"],
    "an": ["a", "N"], "en": ["schwa", "N"], "ang": ["a", "NG"], "eng": ["schwa", "NG"], "ong": ["o", "NG"],
    "ia": ["i", "a"], "ie": ["i", "E"], "iao": ["i", "a", "u"], "iou": ["i", "o", "u"], "io": ["i", "o"],
    "ian": ["i", "E", "N"], "in": ["i", "N"], "iang": ["i", "a", "NG"], "ing": ["i", "NG"], "iong": ["i", "o", "NG"],
    "ua": ["u", "a"], "uo": ["u", "o"], "uai": ["u", "a", "i"], "uei": ["u", "E", "i"],
    "uan": ["u", "a", "N"], "uen": ["u", "schwa", "N"], "uang": ["u", "a", "NG"], "ueng": ["u", "schwa", "NG"],
    "ve": ["v", "E"], "van": ["v", "E", "N"], "vn": ["v", "N"],
}
VOWEL_TARGETS = ["a", "o", "e", "i", "u", "v", "E", "schwa", "ii", "iii", "er"]

# 声母：部位类、方式
INIT = {
    "b": ("lab", "stop_u"), "p": ("lab", "stop_a"), "m": ("lab", "nasal"), "f": ("labdent", "fric"),
    "d": ("alv", "stop_u"), "t": ("alv", "stop_a"), "n": ("alv", "nasal"), "l": ("alv", "lateral"),
    "g": ("vel", "stop_u"), "k": ("vel", "stop_a"), "h": ("vel", "fric_h"),
    "j": ("pal", "affr_u"), "q": ("pal", "affr_a"), "x": ("pal", "fric"),
    "zh": ("ret", "affr_u"), "ch": ("ret", "affr_a"), "sh": ("ret", "fric"), "r": ("ret", "approx"),
    "z": ("dent", "affr_u"), "c": ("dent", "affr_a"), "s": ("dent", "fric"),
}
PLACES = ["lab", "labdent", "dent", "alv", "ret", "pal", "vel"]
FRIC_PLACES = ["labdent", "dent", "ret", "pal", "vel"]
# 普通话连续语流声调目标（Xu 1997）：二声先微抑再上扬，三声低谷平台，四声高起急降
CHAO = {1: [4.8, 4.8], 2: [2.8, 2.5, 4.8], 3: [2.3, 1.0, 1.0, 3.6], 4: [5.0, 4.2, 1.2]}
NEUTRAL_AFTER = {1: 2.0, 2: 3.0, 3: 4.0, 4: 1.5, 5: 2.0}


N_STORY = 44   # Story 2005 / Story 等 2018 模型的段数；r_c 以该段长为单位（按归一化位置换算到引擎段数）


def constrict(base, place_frac, rc, area, sc=1.0, mc=1.0, mode="min"):
    """辅音收紧：Story 2005 Tier II 乘法叠加（JASA 117:3231 Eq.1、5–9；specs/g002-e01.md §1.2、§6）。"""
    base = np.asarray(base, float)
    N = len(base)
    l = int(round((N - 1) * (1.0 - place_frac)))
    l = int(np.clip(l, 0, N - 1))
    s = N / N_STORY
    k = np.arange(N, dtype=float)
    r = np.where(k < l, rc / (1.0 + sc), sc * rc / (1.0 + sc)) * s
    g = np.exp(-np.log(16.0) * ((k - l) / np.maximum(r, 1e-6)) ** 2)
    dc = 1.0 - area / max(base[l], 1e-9)
    C = np.maximum(1.0 - mc * dc * g, 0.0)
    tgt = base * C
    if dc > 0:
        tgt = np.maximum(tgt, area)
    return np.minimum(base, tgt) if mode == "min" else tgt


def _cshape(P, place):
    """部位 place 的 Story 收紧形状参数 (r_c, s_c, m_c)。"""
    return P[f"cons_rc_{place}"], P[f"cons_sc_{place}"], P[f"cons_mc_{place}"]


def noise_G(P, place):
    """口腔湍流源类型系数（Birkholz 2014 表 1 的分类，规格 2.3）。"""
    key = {"lab": "lab", "labdent": "labdent", "vel": "wall", "ret": "postalv", "pal": "postalv"}.get(place, "obst")
    return 10.0 ** P[f"noise_g_{key}_log10"]


def place_index(P, place):
    N = P["area_a"].shape[0]
    c = int(round((N - 1) * (1.0 - P[f"place_{place}"])))
    return int(np.clip(c, 0, N - 2))


def _lp1(x, al):
    """沿时间轴（axis 0）的一阶低通 y[i] = al·y[i-1] + (1−al)·x[i]，初值 y[0] = x[0]（无起始瞬态）。"""
    from scipy.signal import lfilter, lfilter_zi
    x = np.asarray(x, float)
    zi = lfilter_zi([1.0 - al], [1.0, -al])
    zi = zi.reshape((1,) + (1,) * (x.ndim - 1)) * x[:1]
    y, _ = lfilter([1.0 - al], [1.0, -al], x, axis=0, zi=zi)
    return y


PLACE_BAND = {"dent": 1, "alv": 1, "ret": 2, "pal": 3, "lab": 4, "labdent": 4, "vel": 5}


class Timeline:
    def __init__(self, P, frame_s):
        self.P = P
        self.fs = frame_s
        self.keys = []   # (t, A, Avp, nidx, ngain, voice, ag, B, nplace)
        self.f0k = []    # (t, chao_level, phrase_t)

    def key(self, t, A, Avp=0.0, nidx=-1, ngain=0.0, voice=1.0, ag=None, base=None, nplace=0):
        """base：该关键帧的元音基底面积（Story 2005 Tier I）；A = base × 辅音收紧因子。缺省 base = A（无收紧）。"""
        if ag is None:
            ag = self.P["ag_voiced_cm2"] if voice > 0 else 0.0
        A = np.asarray(A, float)
        B = A if base is None else np.asarray(base, float)
        self.keys.append((t, A, float(Avp), int(nidx), float(ngain), float(voice), float(ag), B, int(nplace)))

    def offset_hold(self, t, gap, neutral):
        """停顿/句尾：先停发声、后放松发音器官（g004-e02）。
        最后一个关键帧的口形与软腭开度保持到发声衰减完（15 ms），再在剩余静音内回到中性管；
        避免鼻尾或元音之后在发声未停时张口，多出一段口腔元音尾巴。"""
        last = max(self.keys, key=lambda k: k[0]) if self.keys else None
        if last is None or last[5] <= 0.0:
            self.key(t + 0.015, neutral, voice=0.0)
            return
        self.key(t + 0.015, last[1], Avp=last[2], voice=0.0, ag=0.0, base=last[7])
        rel = t + 0.015 + max(0.005, min(0.045, gap - 0.030))
        self.key(rel, neutral, voice=0.0)

    def render(self, total):
        P = self.P
        nf = max(2, int(np.ceil(total / self.fs)) + 1)
        t = np.arange(nf) * self.fs
        K = sorted(self.keys, key=lambda x: x[0])
        # 静音关键帧与紧随其后、同一时刻的声母关键帧：发音器官在静音中预先就位
        for i in range(len(K) - 1, 0, -1):
            p, q = K[i - 1], K[i]
            if q[0] - p[0] < 1e-9 and p[5] == 0.0 and p[6] == 0.0:
                K[i - 1] = (p[0], q[1], q[2]) + tuple(p[3:7]) + (q[7], p[8])
        kt = np.array([k[0] for k in K])
        N = K[0][1].shape[0]
        # 双速率（g005-e02）：元音基底 B 与辅音收紧因子 Cf = A / B 分别插值、分别平滑，A = B·Cf
        KB = np.stack([k[7] for k in K])
        KC = np.clip(np.stack([k[1] for k in K]) / np.maximum(KB, 1e-9), 0.0, 1.0)
        B = np.empty((nf, N)); Cf = np.empty((nf, N))
        for j in range(N):
            B[:, j] = np.interp(t, kt, KB[:, j])
            Cf[:, j] = np.interp(t, kt, KC[:, j])
        Avp = np.interp(t, kt, [k[2] for k in K])
        voice = np.interp(t, kt, [k[5] for k in K])
        ag = np.interp(t, kt, [k[6] for k in K])
        ngain = np.interp(t, kt, [k[4] for k in K])
        # 噪声位置与部位谱带：取最近的有噪声关键帧（分段常数）
        idx = np.searchsorted(kt, t, side="right") - 1
        idx = np.clip(idx, 0, len(K) - 1)
        nidx = np.array([K[i][3] for i in idx], dtype=np.int64)
        nplace = np.array([K[i][8] for i in idx], dtype=np.int64)
        nxt = np.clip(idx + 1, 0, len(K) - 1)
        take_nxt = nidx < 0
        nidx = np.where(take_nxt, np.array([K[i][3] for i in nxt]), nidx)
        nplace = np.where(take_nxt, np.array([K[i][8] for i in nxt]), nplace)
        ngain = np.where(nidx < 0, 0.0, ngain)
        nplace = np.where(nidx < 0, 0, nplace)
        # F0：按句段内相对时间计算下倾并设上限，避免长句后半段掉出声调区间
        if self.f0k:
            ft = np.array([x[0] for x in self.f0k])
            fl = np.array([x[1] for x in self.f0k])
            pt = np.array([x[2] for x in self.f0k])
            lev = np.interp(t, ft, fl)
            phrase_t = np.interp(t, ft, pt)
        else:
            lev = np.full(nf, 3.0)
            phrase_t = np.zeros(nf)
        decl = np.maximum(P["declination_st_per_s"] * phrase_t, -3.0)
        st = (lev - 3.0) / 4.0 * P["f0_range_st"] + decl
        f0 = P["f0_base_hz"] * 2.0 ** (st / 12.0)
        # 发音器官惯性：元音基底慢平滑(al)、辅音收紧与湍流增益快平滑(alc)，保持除阻爆破时间对齐
        al = float(np.exp(-self.fs / (0.5 * P["artic_tau_ms"] * 1e-3)))
        alc = float(np.exp(-self.fs / (0.5 * P["artic_tau_cons_ms"] * 1e-3)))
        A = _lp1(_lp1(B, al), al) * _lp1(_lp1(Cf, alc), alc)
        Avp = _lp1(_lp1(Avp, al), al); ag = _lp1(_lp1(ag, al), al)
        ngain = _lp1(ngain, alc)
        voice = np.clip(_lp1(voice, al), 0.0, 1.0)
        A = np.maximum(A, P["min_area"])
        return A, Avp, nidx, ngain, voice, ag, f0, nplace


def plan(tokens, P, frame_s):
    """tokens：拼音音节或 '<sp>' / '<sil>'。返回 Timeline 与总时长（秒）。"""
    tl = Timeline(P, frame_s)
    ms = 1e-3
    V = {v: np.asarray(P[f"area_{v}"], float) for v in VOWEL_TARGETS}
    neutral = V["schwa"]
    # 解析并做三声连读变调（同一停顿段内）
    syls = []
    for tok in tokens:
        if tok in ("<sp>", "<sil>"):
            syls.append(tok); continue
        p = parse(tok)
        if p is not None and p[1] in FINALS:
            syls.append(list(p))
    for i in range(len(syls) - 1):
        a, b = syls[i], syls[i + 1]
        if isinstance(a, list) and isinstance(b, list) and a[2] == 3 and b[2] == 3:
            a[2] = 2
    t = P["lead_sil_ms"] * ms
    tl.key(0.0, neutral, voice=0.0)
    tl.key(t, neutral, voice=0.0)
    prev_tone = 5
    phrase_t0 = t
    # 每个停顿段最后一个音节做延长
    seg_last = set()
    for i, s in enumerate(syls):
        if isinstance(s, list) and (i + 1 == len(syls) or not isinstance(syls[i + 1], list)):
            seg_last.add(i)
    for i, s in enumerate(syls):
        if s == "<sp>" or s == "<sil>":
            d = (P["pause_short_ms"] if s == "<sp>" else P["pause_long_ms"]) * ms
            tl.offset_hold(t, d, neutral)
            t += d
            tl.key(t, neutral, voice=0.0)
            prev_tone = 5
            phrase_t0 = t
            continue
        ini, fin, tone = s
        D = P["syl_dur_ms"] * ms * (P["final_lengthening"] if i in seg_last else 1.0)
        if tone == 5:
            D *= P["neutral_dur_ratio"]
        t = _syllable(tl, P, V, t, D, ini, fin, tone, prev_tone, i in seg_last, phrase_t0)
        prev_tone = tone
    tl.offset_hold(t, P["tail_sil_ms"] * ms, neutral)
    t += P["tail_sil_ms"] * ms
    tl.key(t, neutral, voice=0.0)
    return tl, t


def _vowel_centers(vtg):
    """按普通话复合韵母结构分配元音目标达到时刻（占 vdur 的归一化位置）：
    介音（i/u/v 领头）短、主要元音长、韵尾滑音适中，避免均分导致 ie/ian 被听成 i。"""
    n = len(vtg)
    if n == 1:
        return [0.50]
    if n == 2:
        if vtg[0] in ("i", "u", "v") and vtg[1] in ("a", "o", "e", "E"):
            return [0.22, 0.72]
        return [0.35, 0.80]
    # 三合元音（iao, iou, uai, uei）：介音 18%、主元音 52%、韵尾 84%
    return [0.18, 0.52, 0.84]


def _syllable(tl, P, V, t0, D, ini, fin, tone, prev_tone, is_last, phrase_t0):
    ms = 1e-3
    tg = FINALS[fin]
    vtg = [x for x in tg if x not in ("N", "NG")]
    coda = tg[-1] if tg[-1] in ("N", "NG") else None
    first = V[vtg[0]]
    t = t0
    voiced_init = False
    # ---------------- 声母
    if ini:
        place, manner = INIT[ini]
        pf = P[f"place_{place}"]
        rc, sc, mc = _cshape(P, place)
        ci = place_index(P, place)
        pb = PLACE_BAND[place]
        if manner in ("stop_u", "stop_a", "affr_u", "affr_a"):
            clo = constrict(first, pf, rc, P["closure_area"], sc, mc)
            asp_ = manner.endswith("_a")
            ag = P["ag_abduct_cm2" if asp_ else "ag_unasp_cm2"]
            G = noise_G(P, place)
            dc = P["dur_closure_asp_ms" if asp_ else "dur_closure_unasp_ms"] * ms
            tl.key(t, clo, voice=0.0, ag=ag, base=first)
            t += dc
            tl.key(t, clo, voice=0.0, ag=ag, base=first)
            if manner.startswith("stop"):
                # 除阻：在平滑窗口内保持短暂收紧再张开，保证爆破瞬间气流与湍流增益对齐
                vot = P["vot_asp_ms" if asp_ else "vot_unasp_ms"] * ms
                rel = constrict(first, pf, rc, P["release_area"], sc, mc)
                burst_g = G * 10.0 ** P["noise_g_burst_log10"]
                hold_rel = min(0.010, 0.7 * vot)
                tl.key(t + 0.001, rel, nidx=ci, ngain=burst_g, voice=0.0, ag=ag, base=first, nplace=pb)
                if hold_rel > 0.002:
                    tl.key(t + hold_rel, rel, nidx=ci, ngain=burst_g * 0.7, voice=0.0, ag=ag, base=first, nplace=pb)
                t += vot
                tl.key(t, first, voice=0.0, ag=ag)
            else:
                fr = constrict(first, pf, rc, P["fric_area"], sc, mc)
                dfr = P["dur_affr_fric_asp_ms" if asp_ else "dur_affr_fric_unasp_ms"] * ms
                tl.key(t + 0.001, fr, nidx=ci, ngain=G, voice=0.0, ag=ag, base=first, nplace=pb)
                t += dfr
                tl.key(t, fr, nidx=ci, ngain=G, voice=0.0, ag=ag, base=first, nplace=pb)
                t += 0.008
                tl.key(t, first, voice=0.0, ag=ag)
        elif manner in ("fric", "fric_h"):
            fr = constrict(first, pf, rc, P["fric_area"] if manner == "fric" else P["fric_area_h"], sc, mc)
            G = noise_G(P, place)
            ag = P["ag_abduct_cm2"]
            dfr = P["dur_fric_ms"] * ms
            tl.key(t, fr, nidx=ci, ngain=G, voice=0.0, ag=ag, base=first, nplace=pb)
            t += dfr
            tl.key(t, fr, nidx=ci, ngain=G, voice=0.0, ag=ag, base=first, nplace=pb)
            t += 0.008
            tl.key(t, first, voice=0.0, ag=ag)
        elif manner == "nasal":
            voiced_init = True
            clo = constrict(first, pf, rc, P["closure_area"], sc, mc)
            dn = P["dur_nasal_init_ms"] * ms
            tl.key(t, clo, Avp=P["velum_open_area"], voice=1.0, base=first)
            t += dn
            tl.key(t, clo, Avp=P["velum_open_area"], voice=1.0, base=first)
        else:  # lateral / approx
            voiced_init = True
            ap = constrict(first, pf, rc, P["approx_area_l" if manner == "lateral" else "approx_area_r"], sc, mc)
            da = P["dur_approx_ms"] * ms
            tl.key(t, ap, voice=1.0, base=first)
            t += da
            tl.key(t, ap, voice=1.0, base=first)
    # ---------------- 韵母（保证长擦音/塞擦音后仍有充足元音与韵尾时长）
    min_rhyme = 0.090 + 0.022 * (len(vtg) - 1) + (0.040 if coda else 0.0)
    if tone == 5:
        min_rhyme *= P["neutral_dur_ratio"]
    rest = max(t0 + D - t, min_rhyme)
    vdur = rest * (1.0 - (P["coda_frac"] if coda else 0.0))
    centers = _vowel_centers(vtg)
    onset_ramp = min(0.012, vdur * 0.15)
    anticip = float(np.clip(P.get("velum_anticip_frac", 0.35), 0.0, 0.8)) if coda else 0.0
    avp_open = P["velum_open_area"]
    for k, (v, pos) in enumerate(zip(vtg, centers)):
        tk = t + vdur * pos
        if k == 0:
            tl.key(t + onset_ramp, V[v], voice=1.0)
        # 含鼻韵尾时在元音后段预期性微开软腭，避免鼻尾听成纯口元音
        avp_k = avp_open * 0.35 * max(0.0, (pos - (1.0 - anticip)) / max(anticip, 1e-3)) if anticip > 0 else 0.0
        tl.key(tk, V[v], Avp=avp_k, voice=1.0)
    tend = t + vdur
    tl.key(tend, V[vtg[-1]], Avp=(avp_open * 0.45 if coda else 0.0), voice=1.0)
    if coda:
        coda_dur = max(rest - vdur, 0.025)
        place = "alv" if coda == "N" else "vel"
        clo = constrict(V[vtg[-1]], P[f"place_{place}"], P[f"cons_rc_{place}"], P["closure_area"],
                        P[f"cons_sc_{place}"], P[f"cons_mc_{place}"])
        # 严格单调时间戳（修复此前 tend + 0.02 > t + rest 导致的鼻尾乱序截断 bug）
        trans = min(0.018, 0.35 * coda_dur)
        tl.key(tend + trans, clo, Avp=avp_open, voice=1.0, base=V[vtg[-1]])
        tend = tend + coda_dur
        tl.key(tend, clo, Avp=avp_open, voice=1.0, base=V[vtg[-1]])
    # ---------------- 声调（浊声母自音节起声平滑接入当前声调）
    lev = list(CHAO.get(tone, [NEUTRAL_AFTER.get(prev_tone, 2.0)] * 2))
    if tone == 3 and not is_last:
        lev = [2.3, 1.1, 1.0]   # 半上
    if tone == 5:
        base_n = NEUTRAL_AFTER.get(prev_tone, 2.0)
        lev = [base_n, max(1.0, base_n - 0.5)]
    vs = t0 if voiced_init else t
    span = max(tend - vs, 0.02)
    for j, L in enumerate(lev):
        tf = vs + span * (0.05 + 0.90 * (j / max(len(lev) - 1, 1)))
        tl.f0k.append((tf, float(L), max(0.0, tf - phrase_t0)))
    return max(t0 + D, tend)
