# STATUS（覆盖写）
更新：2026-11-29（第 4 代结束）

**状态：可直接开始第 5 代。** 有一项待人决定的事，但不阻塞（见下）。

阶段 1，v2 迭代协议。**当前里程碑：M2**（M1 已于第 4 代通过隐藏集终审验收：T1 0.0603 ≤ 0.099）。
- 前沿：g004-e02。引擎为分支 HEAD，参数 params/g002-e06.json。
- 开发集成绩：T2 音节 0.235、声调 0.222（线 0.930 / 0.918），T1 0.0604，T3 CER 0.564。
- M1 约束：T1 ≤ 0.0633，语境测量失败率 < 5%。

## 换容器后先做
评估环境（eval/data、eval/models、eval/tools）不进 git。新容器里先运行：
`python3 tools/rebuild_eval_env.py`（约 75 分钟，含重跑校准），再运行 `python3 tools/evallock.py verify`。
如果重跑后两个校准 JSON 的哈希与 eval.lock 不同：比对 reports/calibration.md 的锚点，写提案，不得自行换哈希（见提案 007）。

## 待人决定（不阻塞）
- reports/eval_env/ 曾把真人参考的逐帧统计提交进 git（提交 02225e1，已推送），现已从分支上删除，但历史里仍有。
  是否改写分支历史（需要 force push），由人决定。

## 下一步（第 5 代）
1. 以 g004-e02 为父版本，开着 M1 守护（tools/optimize.py）重跑同预算的 M2 对照。
2. 修工具：verify_engine 的 pass 并入 M1 约束；context_vowel_check 区分窗口太短与测量失败。
3. 3 个高杠杆假设，物理分支冻结 syl_dur 与 f0：
   - l→∅
   - 不送气塞音删除：爆破谱、VOT、闭塞时长
   - e→i 与 iang→er
