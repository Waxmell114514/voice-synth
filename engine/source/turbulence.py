"""以气流为依据的湍流噪声源（specs/g001-e07.md）。

1. 准静态气动（每个控制帧）：声门 A_g 与最窄口腔收紧 A_c 两个孔口串联（伯努利）
     U_DC = √(2 P_sub / ρ) / √(1/A_g² + 1/A_c²)
   A_c 取口腔最小面积减去闭塞残余面积（防闭塞漏流嘶声，规格 3.1），软腭开时并上 A_vp。
   A_g = 0（静音段）→ U_DC = 0。
2. 源强度（Stevens 律 + 雷诺数门限，规格 2.2）：
     p_s = G · ρ · v³ · √A / c · g_Re,   v = U / A,   Re = 2U / (ν √(π A)),
     g_Re = max(0, 1 − (Re_c / Re)²)
   以 s = p_s / (ρc) 注入 KL 网格（kl.py 的行波量已除以 ρc，规格 2.5）。
3. 两个源：
   - 口腔收紧源：在控制给出的 nidx 处，A = nidx 附近（±3 段）的最小面积，U = U_DC。
   - 声门源：声门下游约 1.5 cm，A = A_g，U = U_DC + U_AC（LF 交流气流，经 500 Hz 低通，规格 3.3）。
   G 由控制给出（按部位 / 方式，见 gestures.py）；单位方差白噪声来自种子 rng。
   本版不做源谱着色（规格 2.4 的 f_c 低通留待后续），只改电平。
CGS 单位：cm、g、s；压力 dyn/cm²（1 Pa = 10 dyn/cm²）。
"""
from functools import lru_cache
import math
import numpy as np
from numba import njit
from scipy.signal import butter, lfilter, sosfilt

RHO = 1.14e-3      # g/cm³，37 °C 空气（规格第 1 节，S6）
NU = 0.167         # cm²/s，运动黏度（规格第 1 节，S6）
C_CGS = 35000.0    # cm/s，与 kl.C_SOUND 一致
GLOTTAL_SRC_CM = 1.5   # 声门源位于声门出口下游 1.5 cm（规格 2.3，S1）
LOCAL_HALF = 3         # 口腔收紧源取 nidx ± 3 段内最小面积
V_LP_HZ = 500.0        # 质点速度低通截止（S1）


def dc_flow(A, Avp, ag, p_sub_pa, closure_area):
    """每帧的准静态直流流量 U_DC（cm³/s）与经口腔一路的份额（口、鼻并联，同压降下流量按面积分配）。
    A[nf, N] cm²。"""
    ao = np.maximum(A.min(axis=1) - closure_area, 0.0)
    ac = ao + np.maximum(Avp, 0.0)
    frac_oral = np.where(ac > 1e-9, ao / np.maximum(ac, 1e-9), 0.0)
    ag = np.maximum(ag, 0.0)
    p = p_sub_pa * 10.0
    u = np.zeros(len(ac))
    ok = (ac > 1e-9) & (ag > 1e-9)
    u[ok] = np.sqrt(2.0 * p / RHO) / np.sqrt(1.0 / ag[ok] ** 2 + 1.0 / ac[ok] ** 2)
    return u, frac_oral


@njit(cache=True, fastmath=False, nogil=True)
def _solve_pressure_flow(ac, ag, p_sub_dyn, dt_s, compliance):
    """口腔内压集总顺应模型（specs/g004-e03.md）：后向欧拉 + 严格单调二分求解。
    C dP_o/dt = U_g(P_o) - U_c(P_o)，无条件稳定，P_o 恒在 [0, P_s]。"""
    nf = ac.shape[0]
    u_c = np.zeros(nf)
    u_g = np.zeros(nf)
    po = 0.0
    inv_rho2 = 2.0 / RHO
    cdt = compliance / max(dt_s, 1e-6)
    for i in range(nf):
        aci = ac[i] if ac[i] > 0.0 else 0.0
        agi = ag[i] if ag[i] > 0.0 else 0.0
        if cdt <= 0.0:
            # 准静态极限
            if aci > 1e-9 and agi > 1e-9:
                u = math.sqrt(inv_rho2 * p_sub_dyn) / math.sqrt(1.0 / (agi * agi) + 1.0 / (aci * aci))
                u_c[i] = u
                u_g[i] = u
                po = p_sub_dyn * (agi * agi) / (agi * agi + aci * aci)
            else:
                po = p_sub_dyn if (agi > 1e-9 and aci <= 1e-9) else 0.0
            continue
        if agi <= 1e-9 and aci <= 1e-9:
            continue
        # F(x) = cdt*(x - po) - agi*sqrt(2*(ps - x)/rho) + aci*sqrt(2*x/rho) 在 [0, ps] 严格单增
        lo = 0.0
        hi = p_sub_dyn
        for _ in range(36):
            mid = 0.5 * (lo + hi)
            ug_m = agi * math.sqrt(inv_rho2 * max(p_sub_dyn - mid, 0.0))
            uc_m = aci * math.sqrt(inv_rho2 * max(mid, 0.0))
            if cdt * (mid - po) - ug_m + uc_m < 0.0:
                lo = mid
            else:
                hi = mid
        po = 0.5 * (lo + hi)
        u_g[i] = agi * math.sqrt(inv_rho2 * max(p_sub_dyn - po, 0.0))
        u_c[i] = aci * math.sqrt(inv_rho2 * max(po, 0.0))
    return u_c, u_g


def pressure_flow(A, Avp, ag, p_sub_pa, closure_area, dt_s, compliance):
    """含口腔内压储能的出口流量 U_c（驱口腔收紧/爆破源）、声门流入 U_g（驱声门源）与口腔份额 frac_oral。
    闭塞期间 P_o 蓄压至 P_sub，配合双速率快速除阻（artic_tau_cons_ms）产生真实塞音释压爆破瞬态。"""
    ao = np.maximum(A.min(axis=1) - closure_area, 0.0)
    ac = ao + np.maximum(Avp, 0.0)
    frac_oral = np.where(ac > 1e-9, ao / np.maximum(ac, 1e-9), 0.0)
    ag_c = np.ascontiguousarray(np.maximum(ag, 0.0), dtype=np.float64)
    ac_c = np.ascontiguousarray(ac, dtype=np.float64)
    u_c, u_g = _solve_pressure_flow(ac_c, ag_c, float(p_sub_pa) * 10.0, float(dt_s), float(max(compliance, 0.0)))
    return u_c, u_g, frac_oral


def stevens_amp(u, a, re_crit, p_sub_pa):
    """源压力 / (ρc)：G = 1 时的幅度（单位同 KL 行波量，cm/s）。u、a 同形数组。
    质点速度不超过伯努利上限 √(2 P_sub / ρ)：流量超过 a·v_max 时取有效面积 u / v_max。"""
    out = np.zeros(np.shape(u))
    ok = (a > 0) & (u > 0)
    if not np.any(ok):
        return out
    vmax = np.sqrt(2.0 * p_sub_pa * 10.0 / RHO)
    uu = u[ok]
    aa = np.maximum(a[ok], uu / vmax)
    v = uu / aa
    re = 2.0 * uu / (NU * np.sqrt(np.pi * aa))
    above = re > re_crit
    g = np.zeros_like(re)
    if np.any(above):
        r = re_crit / re[above]
        g[above] = 1.0 - r * r
    ps = RHO * v ** 3 * np.sqrt(aa) / C_CGS * g
    out[ok] = ps / (RHO * C_CGS)
    return out


def constriction_amp(A, closure_area, nidx, u_dc, re_crit, p_sub_pa):
    """口腔收紧源每帧幅度（G = 1）。"""
    nf, N = A.shape
    a = np.zeros(nf)
    for i in range(nf):
        k = nidx[i]
        if k < 0:
            continue
        lo, hi = max(0, k - LOCAL_HALF), min(N, k + LOCAL_HALF + 2)
        a[i] = max(A[i, lo:hi].min() - closure_area, 0.0)
    return stevens_amp(u_dc, a, re_crit, p_sub_pa)


def lowpass_flow(u, fs):
    """质点速度只取低频部分：流量经一阶 500 Hz 低通（S1）。"""
    al = np.exp(-2.0 * np.pi * V_LP_HZ / fs)
    return lfilter([1.0 - al], [1.0, -al], u)


@lru_cache(maxsize=256)
def _color_sos(fs_key, fc_key, hp_key):
    nyq = 0.5 * fs_key
    if hp_key > 20.0:
        return butter(2, [hp_key / nyq, fc_key / nyq], btype="bandpass", output="sos")
    return butter(2, fc_key / nyq, btype="lowpass", output="sos")


def color_noise(x, fs, fc_hz, hp_hz=300.0):
    """湍流噪声源谱着色（Stevens 1998 / Shadle 1990，specs/g001-e07.md §2.4）。
    把全频段白噪声整形为物理喷流湍流谱（二阶带通/低通），并按理论带通增益归一化（严格线性时不变）。"""
    nyq = 0.5 * fs
    fc = float(np.clip(fc_hz, 400.0, 0.45 * fs))
    hp = float(np.clip(hp_hz, 0.0, max(0.0, fc - 300.0)))
    sos = _color_sos(round(float(fs), 1), round(fc, 1), round(hp, 1))
    y = sosfilt(sos, x)
    bw_frac = max((fc - hp) / nyq, 1e-4)
    return y / np.sqrt(bw_frac)
