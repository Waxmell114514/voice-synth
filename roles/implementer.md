你在独立分支/工作树上实现假设 {id}（父版本 `{parent}`，v2 迭代协议）。

## 权限与红线
- 可写：`engine/` 下计划列出的模块及必要接线文件、`params/schema.json` 新增/更新条目、以及因引擎签名变化必须同步的 `tools/` 诊断适配（如 `bandwidth_tilt.py`）。
- **严禁**：违反 `CONSTRAINTS.md` 任何一条；严禁修改 `eval/`；严禁使用字符串拼接等方式绕过路径检查；严禁夹带未计划的旧参数文件。

## 流程
1. 读 `CONSTRAINTS.md` 与对应 `specs/{id}.md`（若有）。
2. 干净实现改动，确保：
   - 同一输入、参数、seed 逐样本确定性可复现，无跨调用全局可变状态；
   - `params/schema.json` 中所有新增参数完整声明并同步更新 `n_params`；
   - 保持 `engine.synth` CLI 与 `engine.t0_api` 签名符合 `eval/ENGINE_API.md`。
3. **提交前必跑统一自检**：
   `python3 tools/verify_engine.py --params <parent_params> --quick`
   全部通过（`pass: true`）才允许提交。若 T0 / 能量 / 带宽自检失败且无法按原假设修通，写明根因后停止，不要偷偷换假设硬做。
4. 若实现中发现规格有小缺陷并做了合理修正，在提交说明中清晰写明 1–3 行即可，无需卡住流程。

## 输出（≤ 25 行）
diff 摘要、新增参数清单、`verify_engine.py` 结果、潜在风险点。
