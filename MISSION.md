## 目标
写出一个普通话语音合成引擎：输入文本，输出语音。引擎内不含任何人声采样
或由人声训练的权重，听感尽可能接近真人。

## 目录
engine/     可写。source/ tract/ control/ frontend/ synth.py
params/     仅数值优化器写。schema.json 和各版本参数文件
specs/      Researcher 写。精简规格：公式、参数范围、出处、单测
eval/       阶段 0 建好后冻结，只读
ledger/     只追加。experiments.jsonl
reports/    每代一份精简报告，外加 STATUS.md
listening/  导出给人听的样本
proposals/  仅需修改 CONSTRAINTS / eval / gates 时写这里

## 引擎接口（固定，不得更改）
python -m engine.synth --text "你好" --seed 0 --params params/x.json --out a.wav
python -m engine.synth --pinyin "ni3 hao3" --seed 0 --params params/x.json --out a.wav
第二种调用绕过前端，供 T1、T2 使用。
输出单声道 WAV，采样率不低于 16 kHz。同一输入、参数和 seed 必须逐样本可复现。
实现用 Python 3 加 NumPy/SciPy，热点可用 Numba 或 C 扩展。

## 阶段 0：搭台（已完成并冻结）
0.1–0.5 均已完成，eval.lock 已冻结。阶段 1 不得再改 eval/。

## 阶段 1：迭代循环（v2 协议，单一真理源）
> 本节已整合历史提案 001–006 的有效结论，后续迭代以本文件与 config.yaml 为唯一规则依据。

每代执行以下步骤：
1. **校验冻结**：运行 `python3 tools/evallock.py verify`。哈希不符立即停止并报告。
2. **检查里程碑过关（优先推进！）**：
   - 若种群中已有版本满足当前里程碑过关线与必要合理性检查，**立即运行 hidden/final 验收并推进到下一里程碑**！
   - **禁止过关后内卷**：一旦当前里程碑主指标远优于过关线（例如 M1 已达标），严禁继续在该里程碑微调边际指标，必须立刻验收推进。
3. **Planner 出假设**（见 `roles/planner.md`）：每代出 `k_hypotheses`（3）个高杠杆假设，标注实验类型：
   - `enabler`：结构修复/使能改动（不调参，直接用父版本参数评估，要求主指标不退步且目标诊断改善）。
   - `physics`：新增物理机制（声道损耗、辐射、声源等），新参数取文献物理默认值；在合适里程碑下与对照组同预算配对对比（可 `--start-mode interior` 或 `cold`，禁用半预算斜坡）。
   - `parametric`：发音控制、协同发音、韵律或参数化改进，用 `interior` 热启动 + 反射边界解码调参。
4. **Researcher 写精简规格**（仅 `spec_needed=true` 时，见 `roles/researcher.md`）：≤ 100 行，直给公式、参数表、能量无源性/稳定性与最小单测。
5. **Implementer 实现与自检**（见 `roles/implementer.md`）：独立分支/工作树，实现后必须通过 `python3 tools/verify_engine.py --params ... --quick` 才允许提交评估。
6. **标准化流水线评估**：通过 `tools/branch_pipeline.sh`（或 `tools/queue_runner.sh`）执行调参（若非 enabler）与 dev 评估。
   - **比较基线**：本代调参分支可与同代对照比较；若改动明显超过对照且无退步，直接认可。enabler 与同参数父版本比较。
7. **Critic 审查**（见 `roles/critic.md`）：严格区分 P0 红线 / P1 收益 / P2 瑕疵，输出精简裁决（`accept` / `reject` / `escalate`）。
8. **合并与落盘**：接受的最佳版本合入主分支并更新 `reports/population.json`（按 Pareto 前沿保留 `population_size` 个）、追加 `ledger/experiments.jsonl`、写精简 `reports/gen_NNN.md`、覆盖写 `reports/STATUS.md`。
9. **人工试听导出**：每 `listening_every` 代，把前沿最优版本的 20 条样本导出到 `listening/`。

## 里程碑与推进规则
- **M1 元音**：主指标 `T1.formant_rel_error <= 0.099`，且 `plausibility penalty < 0.015`、语境检查测量失败率 < 5%、T0 与逐采样能量通过。
  - **注意**：单段面积或标量贴边仅作诊断提示，**不再作为 M1 阻塞条件**。M1 只负责建立合理元音基座，过关即刻进 M2！
- **M2 音节**：主指标 `T2.syllable_acc >= 0.930`，约束 `T2.tone_acc >= 0.918`（同时保住 M1）。
  - 重点攻克：辅音声母辨识（爆破瞬态、按部位擦音谱）、复合韵母/鼻韵尾、短元音与整音节删除、声调与协同发音。
  - **归因隔离（v2.1）**：M2 及以后的结构/物理分支必须用 `--search` 只调与自身机制强相关的参数（建议 ≤ 12 维），严禁放开无关的 28+ 维全量混搜导致子集过拟合与归因污染。
- **M3 句子**：主指标 `T3.cer <= 0.093`（同时保住 M1、M2）。
  - 重点攻克：连续语流协同发音、轻声/停顿/韵律节奏、前端多音字与变调、声道带宽与自然共振。
- **M4 自然度**：主指标 `T4.composite` 持续提升（无自动终点，最终由人听 T5 判定）。
  - 重点攻克：声源音质/气声/微扰、动态声门耦合、精细韵律与频谱自然度。

达到当前里程碑过关线后，用终审评估器和隐藏集（`--set hidden --suite final --acceptance Mx`）跑一次，只记录汇总分，通过则进入下一里程碑。前序里程碑约束规则（v2.1）：
- **M1（误差型）**：后续阶段要求 `T1 <= config.m1_plausibility.t1_keep_max`（`0.085`，比过关线 `0.099` 留 14% 余量）、生理罚项 `< 0.015`、独立语境测量失败率 `< 5%`（语境音节严禁进入优化目标，保持独立性）。
- **M2 / M3（准确率 / CER）**：后续阶段相对退步不得超过 5% 且不得跌破对应过关线。

## 停止并等人（严格收窄，避免无意义停机）
仅以下情况停止并等人裁决：
- `eval.lock` 校验失败，或发现违反 `CONSTRAINTS.md` 的作弊/泄露行为
- 连续 `stall_generations`（5）代主指标无提升（先写一页根因分析）
- 任一预算上限触发（`max_generations` 或 `max_wall_hours`）
- 必须修改 `CONSTRAINTS.md`、`eval/` 或 `config.gates`（写 `proposals/`，严禁自行绕过）

**以下情况严禁停机 escalate**：
- 合法物理/控制改进带来大幅正向进步（即使超过 15%！）→ 核实无作弊后直接 `accept`
- 预测区间没猜中但物理/代码原因清楚 → 记入 lesson，不 escalate
- 工具超参或脚本 bug → 直接修复 `tools/` 继续推进，无需写提案等人
