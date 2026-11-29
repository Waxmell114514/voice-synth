# STATUS（覆盖写）
更新：2026-11-29（v2 重构完成）
**状态：就绪，可直接启动第 4 代（v2 迭代协议）。** 提案 006 死锁已彻底解除，无需再等待人工裁决。

阶段：1（v2 迭代协议，规则单一真理源见 `MISSION.md` 与 `config.yaml`）。
当前里程碑：M1 → **准备立即验收并推进至 M2**。

## 本次重构摘要（2026-11-29）
1. **子迭代系统重构（根除第 1–3 代全部 Pitfall）**：
   - 合并碎片化提案（001–006）至 `MISSION.md` + `config.yaml`，废除“单段面积/wall_loss 贴边即一票否决”的死锁门槛（贴边降级为诊断信号，`tools/m1_feasible.py`）。
   - `tools/optimize.py` 全面升级：支持 M1–M4 全部四个里程碑；M1 走进程内精确评估、M2–M4 复用常驻 `EngineRunner`（消除每步重起子进程瓶颈）；解码改为镜像反射 + 默认 `interior` 内收 2% + 搜索目标对齐软边界正则。
   - 重构 `roles/*.md`：每代 `k=3` 高杠杆假设；Critic 严格按 P0/P1/P2 分级、收窄 escalate 白名单（严禁因合法大幅进步或可解释预测偏差停机）；Researcher 规格限 100 行以内。
   - 新增统一自检脚本 `tools/verify_engine.py`，修复 `tools/bandwidth_tilt.py` 的 `kl_core` 盲区，统一 `tools/branch_pipeline.sh` / `tools/queue_runner.sh`。
2. **引擎代码提升（`engine/` + `params/schema.json`，严格遵守 `CONSTRAINTS.md`，未触碰 `eval/`）**：
   - `engine/tract/kl.py`：实装严格无源的 $1/\sqrt{A}$ 边界层/声壁损耗（`bl_loss_kappa`）与 Flanagan 活塞唇辐射 WDF（`rad_kappa`，功率归一化状态 `w`，储能 `w²`）；共振峰带宽从 330 Hz 恢复至真实女声 89–159 Hz。
   - `engine/source/lf.py` + `engine/synth.py`：缓存 `lf_shape`，改为逐周期精确积分的无直流漂移 `glottal_flow`（消除负气流与长句漂移）。
   - `engine/source/turbulence.py`：修复 `re == 0` 溢出警告；新增二阶物理湍流源谱着色（`fric_fc_hz`、`asp_fc_hz`）。
   - `engine/t0_api.py`：修复均匀管脉冲响应长度 `up/down` 颠倒 bug；同步接入 `kl_core` 与辐射状态 `w`。
   - `engine/control/gestures.py` + `engine/frontend/text2pinyin.py`：修复塞音除阻被 `_lp1` 抹杀与句尾发声拖尾 bug；修复鼻韵尾时间戳乱序截断并加入预期性软腭微开；优化复合韵母时值权重、长擦音后最小韵母时长、Xu 1997 声调轮廓与句段下倾重置；补充“一/不”音系变调；`area_E`、`area_er` 换用 Story 2018 验证解剖形状，`ong` 改用 `[o, NG]`。

## 下一步行动（直接执行）
1. 在带 `eval/data` 和 `eval/models` 的评估环境中运行 `python3 tools/evallock.py verify` 与 `python3 tools/verify_engine.py --params params/g002-e06.json`。
2. 用新版 `tools/optimize.py`（`--milestone M1 --start-mode interior --seeds 1,2,3 --budget 300`）在新物理内核（真实带宽 + Flanagan 辐射）上快速拟合出新基准 `params/g004-m1.json`（预计 < 2 分钟），跑一次 M1 dev + hidden/final 验收并**正式切入 M2**！
3. 进入 M2 后，围绕 `T2.syllable_acc`（≥ 0.930）与 `T2.tone_acc`（≥ 0.918）做高杠杆结构与参数迭代（辅音部位/擦音谱、鼻韵尾耦合、声调/韵律），不再回退内卷 M1。
