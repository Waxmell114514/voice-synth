"""Kelly-Lochbaum 声道（压力行波），带鼻腔旁支、1/√A 边界层损耗与 Flanagan WDF 唇端辐射。

几何：口腔 N 段等长（声门→唇），段长 Δ = L/N；仿真采样率 fs_sim = N·c/L，
即每段每方向一个采样延迟。鼻腔 Nn 段，段长同为 Δ，在口腔第 kv 段与第 kv+1 段之间
经软腭口（面积 A_vp）以三端口并联结点耦合；A_vp = 0 时退化为普通两端口结点。

物理损耗与辐射（严格无源，逐采样储能单调不增）：
1. 边界层 + 声壁损耗（specs/g002-e03.md，无状态）：
   μ_k = mu + kappa_bl · K0_BL · Δ · 2√(π / A_k)，g_k = 1 − min(μ_k, 1) ∈ [0, 1]。
2. Flanagan 活塞唇端辐射（specs/g002-e04.md，一阶并联 WDF）：
   R_r = 128/(9π²)·Z_c，L_r = κ_rad·a/c·Z_c（a = √(A_lip/π)），功率归一化状态 w 满足储能 = w²。
   rad_kappa = 0 时走旁路，精确退化为常数反射 −r_lip。

总存储能量 E = Σ A_k (f_k² + b_k²) + 鼻腔能量 + w²。r_g ≤ 1、r_lip ≤ 1、r_nose ≤ 1、
mu ≥ 0、kappa_bl ≥ 0、rad_kappa ≥ 0 且面积不变时，E 逐采样单调不增。
输出：唇和鼻孔的体积速度 u，再一阶差分近似远场辐射（在 synth 中做）。
"""
import math
import numpy as np
from numba import njit

C_SOUND = 350.0                                     # m/s，见 specs/g0-seed.md
K0_BL = 0.6e-5 * math.sqrt(2.0 * math.pi * 500.0)   # 500 Hz 刚性光滑圆管 Kirchhoff 衰减常数（specs/g002-e03.md）
RHO_RAD = 128.0 / (9.0 * math.pi * math.pi)         # Flanagan 活塞辐射归一化电阻 128/(9π²)（specs/g002-e04.md）
G_R_RAD = 1.0 / RHO_RAD


@njit(cache=True, fastmath=False, nogil=True)
def kl_run(n, block, A, An, Avp, kv, ug, noise, nidx, ngain,
           r_g, r_lip, r_nose, mu, f, b, fn, bn, want_energy,
           kappa_bl=0.0, rad_kappa=0.0, length_cm=15.0):
    """兼容包装（无声门湍流源、初始 w=0）；与 synth 走同一个 kl_core 内核。"""
    w = np.zeros(1)
    return kl_core(n, block, A, An, Avp, kv, ug, noise, nidx, ngain,
                   r_g, r_lip, r_nose, mu, f, b, fn, bn, want_energy,
                   np.zeros(1), -1, kappa_bl, rad_kappa, length_cm, w)


@njit(cache=True, fastmath=False, nogil=True)
def kl_core(n, block, A, An, Avp, kv, ug, noise, nidx, ngain,
            r_g, r_lip, r_nose, mu, f, b, fn, bn, want_energy,
            gsrc, gidx, kappa_bl, rad_kappa, length_cm, w):
    """
    n          仿真采样数
    block      控制块长度（采样）；A[nb, N]、Avp[nb]、nidx[nb]、ngain[nb] 每块一组
    An[Nn]     鼻腔面积（固定；An[0] 不用，第 0 段面积 = Avp）
    ug[n]      声门处注入（体积速度）
    noise[n]   口腔湍流噪声源，在 nidx 段下游注入，增益 ngain
    f,b,fn,bn  声道行波状态（就地更新）
    gsrc[n]    声门湍流源（已含幅度），在 gidx 与 gidx+1 段之间注入；gidx < 0 表示无
    kappa_bl   1/√A 边界层/声壁损耗系数（0 表示仅用均匀 mu）
    rad_kappa  唇端辐射惯量系数（0 表示常数 −r_lip 反射）
    length_cm  口腔声道长度（cm）
    w[1]       唇端 WDF 辐射电感功率归一化状态（储能 = w[0]²，就地更新）
    返回 (u_lip[n], u_nose[n], energy[n])
    """
    N = f.shape[0]
    Nn = fn.shape[0]
    ul = np.zeros(n)
    un = np.zeros(n)
    en = np.zeros(n if want_energy else 1)
    nf = np.zeros(N)
    nb_ = np.zeros(N)
    nfn = np.zeros(Nn)
    nbn = np.zeros(Nn)
    Ab = np.zeros(N)
    nblk = A.shape[0]
    dx_cm = length_cm / N
    bl_coeff = kappa_bl * K0_BL * dx_cm * 2.0 * math.sqrt(math.pi)
    g_const = 1.0 - mu
    if g_const < 0.0:
        g_const = 0.0
    for t in range(n):
        blk = t // block
        if blk >= nblk:
            blk = nblk - 1
        # 面积在控制块之间逐采样线性插值，避免块率阶跃爆音
        if blk + 1 < nblk:
            fr = (t - blk * block) / block
            for k in range(N):
                Ab[k] = A[blk, k] + fr * (A[blk + 1, k] - A[blk, k])
            avp = Avp[blk] + fr * (Avp[blk + 1] - Avp[blk])
        else:
            for k in range(N):
                Ab[k] = A[blk, k]
            avp = Avp[blk]
        if avp < 0.0:
            avp = 0.0
        # 声门端
        nf[0] = r_g * b[0] + ug[t] / Ab[0]
        # 口腔结点
        for k in range(N - 1):
            a1 = Ab[k]
            a2 = Ab[k + 1]
            if k == kv:
                a3 = avp
                pj = 2.0 * (a1 * f[k] + a2 * b[k + 1] + a3 * bn[0]) / (a1 + a2 + a3)
                nf[k + 1] = pj - b[k + 1]
                nb_[k] = pj - f[k]
                nfn[0] = pj - bn[0]
            else:
                pj = 2.0 * (a1 * f[k] + a2 * b[k + 1]) / (a1 + a2)
                nf[k + 1] = pj - b[k + 1]
                nb_[k] = pj - f[k]
        # 鼻腔结点（第 0 段面积 = 腭咽口 Avp）
        for k in range(Nn - 1):
            a1 = avp if k == 0 else An[k]
            a2 = An[k + 1]
            pj = 2.0 * (a1 * fn[k] + a2 * bn[k + 1]) / (a1 + a2)
            nfn[k + 1] = pj - bn[k + 1]
            nbn[k] = pj - fn[k]
        # 唇端反射（Flanagan WDF 并联三端口；rad_kappa = 0 或 K < 1e-3 走旁路）
        a_lip = Ab[N - 1]
        if rad_kappa > 0.0:
            rad = math.sqrt(a_lip / math.pi)
            K = 2.0 * N * rad_kappa * rad / length_cm
        else:
            K = 0.0
        if K >= 1e-3:
            scale = math.sqrt(a_lip / K)
            g_L = 1.0 / K
            a_t = f[N - 1]
            a_L = w[0] / scale
            pj_r = 2.0 * (a_t + g_L * a_L) / (1.0 + g_L + G_R_RAD)
            b_t = pj_r - a_t
            b_L = pj_r - a_L
            w[0] = -b_L * scale
            nb_[N - 1] = r_lip * b_t
            ul[t] = a_lip * (a_t - nb_[N - 1])
        else:
            w[0] = 0.0
            nb_[N - 1] = -r_lip * f[N - 1]
            ul[t] = a_lip * (1.0 + r_lip) * f[N - 1]
        # 鼻孔端
        nbn[Nn - 1] = -r_nose * fn[Nn - 1]
        un[t] = An[Nn - 1] * (1.0 + r_nose) * fn[Nn - 1]
        # 湍流噪声：串联压力源，在 nidx 与 nidx+1 段之间（向下游 +½，上游 −½）
        ki = nidx[blk]
        if ki >= 0 and ki < N - 1 and ngain[blk] != 0.0:
            s = 0.5 * ngain[blk] * noise[t]
            nf[ki + 1] += s
            nb_[ki] -= s
        if gidx >= 0 and gidx < N - 1:
            s = 0.5 * gsrc[t]
            nf[gidx + 1] += s
            nb_[gidx] -= s
        # 损耗并推进一个采样
        e = 0.0
        if bl_coeff > 0.0:
            for k in range(N):
                ak = Ab[k] if Ab[k] > 1e-6 else 1e-6
                mk = mu + bl_coeff / math.sqrt(ak)
                gk = 1.0 - mk if mk < 1.0 else 0.0
                f[k] = gk * nf[k]
                b[k] = gk * nb_[k]
                if want_energy:
                    e += Ab[k] * (f[k] * f[k] + b[k] * b[k])
        else:
            for k in range(N):
                f[k] = g_const * nf[k]
                b[k] = g_const * nb_[k]
                if want_energy:
                    e += Ab[k] * (f[k] * f[k] + b[k] * b[k])
        if avp <= 0.0:
            nfn[0] = 0.0
            nbn[0] = 0.0
        if bl_coeff > 0.0:
            for k in range(Nn):
                ak_raw = avp if k == 0 else An[k]
                if ak_raw <= 0.0:
                    fn[k] = 0.0
                    bn[k] = 0.0
                else:
                    ak = ak_raw if ak_raw > 1e-6 else 1e-6
                    mk = mu + bl_coeff / math.sqrt(ak)
                    gk = 1.0 - mk if mk < 1.0 else 0.0
                    fn[k] = gk * nfn[k]
                    bn[k] = gk * nbn[k]
                    if want_energy:
                        e += ak_raw * (fn[k] * fn[k] + bn[k] * bn[k])
        else:
            for k in range(Nn):
                fn[k] = g_const * nfn[k]
                bn[k] = g_const * nbn[k]
                if want_energy:
                    e += (avp if k == 0 else An[k]) * (fn[k] * fn[k] + bn[k] * bn[k])
        if want_energy:
            en[t] = e + w[0] * w[0]
    return ul, un, en


def sim_rate(length_cm, n_sections, fs_out):
    """理想仿真采样率 N·c/L，取与输出采样率成有理比（分母 ≤ 256）的近值，返回 (fs_sim, up, down)。"""
    from fractions import Fraction
    ideal = n_sections * C_SOUND / (length_cm / 100.0)
    fr = Fraction(ideal / fs_out).limit_denominator(256)
    return fs_out * fr.numerator / fr.denominator, fr.denominator, fr.numerator
