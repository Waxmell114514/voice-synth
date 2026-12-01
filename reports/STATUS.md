# STATUS（覆盖写）
更新：2026-11-30（v2.1 纠偏与物理升级完成，准备第 7 代）

**状态：可直接开始第 7 代。** 所有待人决定的事项均已闭环（见下）。

阶段 1，**v2.1 迭代协议**。**当前里程碑：M2**（M1 已在第 4 代通过隐藏集终审验收）。
- 前沿参数：`params/g006-e03.json`（历史基准）与 `params/g005-e02.json`（干净物理起点）；引擎已升级至 v2.1（见下）。
- 第 6 代开发集成绩（旧引擎）：T2 音节 0.363、声调 0.362（线 0.930 / 0.918），T1 0.0630，T3 CER 0.461。
- M1 约束（v2.1 放宽并硬过滤）：**T1 ≤ 0.085**（优化器硬过滤线 0.080，距 M1 过关线 0.099 留 14% 安全余量，解除此前的 0.0633 针眼锁死）；`plausibility.penalty < 0.015`；独立 `context_vowel_check` 失败率 < 5%（已从优化器中彻底移除）；`clicks_mixed` 建议 ≤ 60。
- 试听样本：`listening/gen_005/`（下次试听在第 10 代）。

## v2.1 已落地的引擎物理升级与系统纠偏
- **引擎物理升级**：
  1. **口腔顺应压力脉冲（`engine/source/turbulence.py` `pressure_flow`）**：无条件稳定向后欧拉口腔蓄压-泄流模型（`po_compliance_log10`），配合 `g005-e02` 的快辅音除阻时间常数 `artic_tau_cons_ms` 产生清晰塞音除阻爆发；
  2. **5 部位独立擦音带通滤波（`engine/control/gestures.py` `PLACE_BAND` + `engine/synth.py`）**：齿龈 `s/z/c`、卷舌 `sh/zh/ch`、龈腭 `x/j/q`、唇齿 `f`、软腭 `h` 各自独立高通/低通带通滤波，消除此前共享单一 `fric_fc_hz` 导致的擦音/塞擦音大面积混淆；`ngain` 平滑同步改用快辅音时间常数 `artic_tau_cons_ms`。
- **子迭代系统 v2.1 纠偏**：
  1. 解除 M1 0.0633 针眼锁死（改为绝对安全线 `T1 ≤ 0.085`，优化器硬过滤 `≤ 0.080`）；
  2. `tools/optimize.py` 的 `_m1_guard` 改用进程内 6 元音快速渲染并移除 `context_vowel_check`（恢复独立性且 M2 调参提速约 3×）；
  3. `tools/optimize.py` 新增 `--top-k-reeval 5`（M2–M4 每种子结束对 top-5 可行候选加测合成种子 1,2 取 3 种子均值）与加载父参数自动 schema `[min, max]` 规整；
  4. `roles/planner.md` / `roles/critic.md` / `MISSION.md` 固化 M2+ 物理/结构分支 `--search` ≤ 12 维纪律与物理健康审查（`velum_open_area`、`clicks_mixed`）。

## 已闭环的人类裁决
- **提案 007（`eval.lock` 哈希更新）**：已批准并归档。
- **`reports/eval_env/` 历史记录**：保持不改写 git 历史、不 force push（HEAD 已彻底删除）。

## 换容器后先做
评估环境（`eval/data`、`eval/models`、`eval/tools`）不进 git。新容器里先运行：
`python3 tools/rebuild_eval_env.py`（约 75 分钟，含重跑校准），再运行 `python3 tools/evallock.py verify`。
容器只是重启、磁盘还在时不必重建；只是第一次 verify 冷缓存要几分钟。

## 下一步（第 7 代）
1. **v2.1 引擎基线摸底（enabler，0 调参）**：在开发集评估 v2.1 引擎配 `g005-e02.json`（干净起点）及修复后的 `g006-e03`（`syl_dur_ms` 恢复 230 ms，核查 `velum_open_area` 与 `noise_g_*`），拿到干净的 v2.1 M2 基线与擦音/塞音混淆矩阵。
2. **低维机制调参（`--search` ≤ 10 维，默认开 `--top-k-reeval 5`）**：
   - 分支 A：专调新引入的口腔蓄压脉冲与塞音释放（`po_compliance_log10`, `dur_closure_*`, `vot_*`, `release_area`, `noise_g_burst_log10`）；
   - 分支 B：专调 5 部位擦音带通与增益（`fric_hp_dent_hz`, `fric_fc_dent_hz`, `fric_hp_ret_hz`, `fric_fc_ret_hz`, `fric_hp_pal_hz`, `fric_fc_pal_hz`, `fric_fc_hz`, `noise_g_obst_log10`, `noise_g_postalv_log10`, `noise_g_labdent_log10`），严控 `clicks_mixed ≤ 60`；
   - 分支 C：瞄准剩余最差音素类（如鼻音韵尾与短元音稳态/过渡，或声调基频轮廓），保持 ≤ 12 维低维搜索。
3. **边音侧腔继续搁置**（已被两次独立证伪）。
