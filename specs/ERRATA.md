# 文献勘误

- 2026-11-24（第 3 代 Researcher 核实）："Wang, Dang & Kong 2013" 这篇文献不存在，是两篇文章混成了一篇：
  - Wang Y., Dang, Chen, Wei, Wang H., Honda（2013）：8 名被试（6 男 2 女），文中没有逐元音的面积函数。
  - Wang G., Dang, Kong（2008）：只有 1 名女声，没有数值表；Fig.4 有 /ai/ 的 /a/ 端帧和 /i/ 端帧。
  - specs/g0-seed.md 的 S8、reports/critic_gen_002.md 第 24 行、reports/gen_002.md 和 proposals/005 都沿用了这个错误的引用，以本文件为准。
  - 普通话女声逐元音面积数据的现状见 specs/g003-e05.md。

## g003-e03 连续化日程（2026-11-25，第 3 代 Critic）
实际实现按 specs/g003-e06.md §6.2：前 9 代从父值斜坡到目标，后 9 代固定；第 1 次评估即取目标值，并参与选解。与 specs/g003-e03.md §2.2 的写法有出入。参与选解的窗口相同，对结论无实质影响。以 §6.2 为准。

## g003-e02 用例 7 与 kl_core 盲区（2026-11-25 Critic；2026-11-29 v2 已修复）
- 用例 7 的判据在实现后更新为两层判据（工具相对精确傅里叶级数 ≤ 0.1 dB，Fant 式仅对 Rd ≤ 1.1 作通过条件），已确认更严且合理。
- `tools/bandwidth_tilt.py` 已改为直接校验并调用 `kl_core`（含 `kappa_bl`、`rad_kappa`、`w`），修复了只走 `kl_run` 包装导致漏测新物理的盲区。
