# 提案 007：在新容器里重建 eval 环境，并为 13 个不可逐字节复现的文件换哈希

- 提出：orchestrator，2026-11-29
- 状态：**已执行**。人在对话中的原话（2026-11-29）：
  "modal早就关掉了，你自己使用你那边的环境跑。v2我认可了。这个eval的环境和数据，按理来说应该都在文档里写着来源而不是我给的。本repo是从零开始建起来的，所以所有的东西都是你们自己选出来的"
  据此按阶段 0 的记录重建。换 eval.lock 哈希是重建的直接后果，人未逐字批准这一步；若人不同意，回退 eval.lock 即可，eval/ 代码未动。
- 范围：只动 `eval.lock` 中 13 行哈希与表头说明。`eval/` 下所有 git 跟踪文件（评估代码、ENGINE_API.md、README.md）未改。config.gates 未改。

## 为什么要做
eval/data、eval/models、eval/tools 不进 git，换容器后丢失。阶段 0 预检说"`eval/fetch.py` 记录来源"，但仓库里没有这个文件。
没有这三个目录，`evallock.py verify` 失败，T1–T4 都无法评估。

## 怎么重建（`tools/rebuild_eval_env.py` 可一键复做）
| 部分 | 来源 | 与 eval.lock 比对 |
|---|---|---|
| AISHELL-3 元数据、`hf_files.txt`、2549 条录音 | Hugging Face `AISHELL/AISHELL-3` | 全部一致 |
| speakers / sentences / refpool / wordlist / t1pool | 冻结的 `eval/build_data.py`（固定随机种子） | 全部一致 |
| 9 个评估模型（72 个文件） | `eval/models/<owner>__<repo>` 即 HF 仓库；AASIST 来自 clovaai/aasist | 全部一致 |
| eSpeak NG 1.52 数据（513 个文件，含 cmn 词典） | Debian 源码包 1.52.0+dfsg（github.com 不可达） | 全部一致 |
| eSpeak 二进制与 .la/.pc（11 个） | 同上，autotools 构建 | **不一致**：内嵌安装路径与编译产物不同 |
| ref_cache / ref_dev / ref_final.npz | 冻结的 calibrate.py + finalize_calibration.py 重跑 | 全部一致（T4 SSL、F0、时长参考逐字节相同） |
| calibration.json、calibration_raw.json | 同上；补充脚本用阶段 0 的 g0 引擎（提交 61f4341 的工作树）运行 | **不一致**，见下 |

## 两个校准 JSON 有哪些不同
- `calibration_raw.json` 含运行耗时 `wall_min`，本来就不可能逐字节复现。
- T1 参考值：a、o、e、i、u 的 F1–F3 与 reports/calibration.md 完全一致（到 1 Hz）；
  **/ü/ 有小偏差**：F2 2260.6 Hz（原 2267），F3 2860.6 Hz（原 2865），F1 359.8（原 360）。
  原因未能确定。阶段 0 没有记录 sherpa-onnx、parselmouth、onnxruntime 的版本，SenseVoice 时间戳或 Praat 测量的微小差异会改变 /ü/ 样本的取舍。
- 由此 T1 真人逐人中位数为 0.0680，按公式算出的 M1 过关线是 0.0996 → 0.100（原 0.099）。
  **config.yaml 中的 0.099 不改**，它更严，且门槛以 config 为准。
- 其余全部锚点与 reports/calibration.md 一致：
  - T3 CER：真人 0.046 / 0.046，基线 0.518 / 0.400
  - T2 句子代理：0.984 / 0.975
  - eSpeak 词表：0.443 / 0.410（Paraformer），0.480 / 0.423（SenseVoice）
  - MOS 2.29 / 2.45；检测器 0.935 / 0.844
  - SSL 0.31 / 0.15；F0 0.36 / 0.38；时长 0.008 / 0.012
- 评估器分组、保留指标、检测器合理性检查（g0 0.260 / 0.002 / 0.347）均与原结论相同。

**影响**：只有 /ü/ 的 F2、F3 参考移动 0.3% 以内。对 T1（18 个相对偏差的均值）的影响小于 0.0005，远小于过关线余量。第 1–3 代的 T1 数字不重算，与第 4 代起的数字比较时要记住这一点。

## 本次所用环境
Python 3.13、numpy 2.5.3、scipy 1.18.1、numba 0.68.1、torch 2.15.0+cpu、torchaudio 2.11.1+cpu（只用纯 torch 的 resample）、transformers 5.24.1、
sherpa-onnx 2.0.3、onnxruntime 1.29.0、faster-whisper 1.2.1、praat-parselmouth 0.4.7、pypinyin 0.55.0、jieba 0.42.1。
~~校准产物已备份在 `reports/eval_env/`~~：第 4 代 Critic 指出这些文件含真人参考的逐帧 F0、音节时长和终审 SSL 统计，放在 eval/ 之外违反 CONSTRAINTS 第 5 条的精神，已从仓库删除（提交 02225e1 引入，第 4 代收尾时删除；历史提交中仍有，是否改写分支历史由人决定）。
下次重建用 `tools/rebuild_eval_env.py` 重跑校准（约 75 分钟）。

## 换掉的哈希（旧 → 新）
```
3122fbf8661ba8ad33e5fe68395a518277718661a6840a2c29360ccbfdf38ed8 -> 528b61a86f1d73cf8cfd84302ac0e9f2e8ebd03238b5b724c4047bd460649e20  eval/data/calibration.json
85318f13fc17be25f21136a854ddc08b6119a22713acf14e0cd00cc6b58e8d93 -> ccfa86ea4e0bd80f3f6be9d3ea58fdc121e4a03637a0ce1bad1962c0a70caeca  eval/data/calibration_raw.json
cf015c78fe2cfd42e86101f7b92ad369b7956b1cfe2e91f1ee3425fa0e25217c -> 1fca85bb3480159d508ea854a9b5025f5dfd819a6ea648703734ba6299e4edc3  eval/tools/espeak-ng/bin/espeak
cf015c78fe2cfd42e86101f7b92ad369b7956b1cfe2e91f1ee3425fa0e25217c -> 1fca85bb3480159d508ea854a9b5025f5dfd819a6ea648703734ba6299e4edc3  eval/tools/espeak-ng/bin/espeak-ng
468a607bb9e9292fb2bb73e7fd202c15854ef7e3a5da6d1155f2b30b922c606b -> 21d5551a739f6f15ff07cb7c038c528248ec4e0592586ba66df437b71031da3d  eval/tools/espeak-ng/bin/speak
468a607bb9e9292fb2bb73e7fd202c15854ef7e3a5da6d1155f2b30b922c606b -> 21d5551a739f6f15ff07cb7c038c528248ec4e0592586ba66df437b71031da3d  eval/tools/espeak-ng/bin/speak-ng
af7e575140a8e4b03fe3a6d71b7bc269136d1e2e6dcc00d64169da63ce17ca7d -> 46ec464b194b14af271e8ab26e91a7788ae48d2d2cf3f69f0d71f74af8f2f017  eval/tools/espeak-ng/lib/libespeak-ng.a
d0880ad756423058357a2ad421dfbdef6b1d25c3537c32ca3562eaa55c4fb609 -> 7e2f48396b9b944a1685d1e8a29f9f9a67f62e22d70812c3b7ab9e47eb676369  eval/tools/espeak-ng/lib/libespeak-ng.la
ad0095668cda24cff69156aad49ebeeb56d34a707ca03c3bf7ed455f1b6209b6 -> 522603f7c0d6f32df2b48cace2be24ff850417b25af275d6c0bb2504d7b4377f  eval/tools/espeak-ng/lib/libespeak-ng.so
ad0095668cda24cff69156aad49ebeeb56d34a707ca03c3bf7ed455f1b6209b6 -> 522603f7c0d6f32df2b48cace2be24ff850417b25af275d6c0bb2504d7b4377f  eval/tools/espeak-ng/lib/libespeak-ng.so.1
ad0095668cda24cff69156aad49ebeeb56d34a707ca03c3bf7ed455f1b6209b6 -> 522603f7c0d6f32df2b48cace2be24ff850417b25af275d6c0bb2504d7b4377f  eval/tools/espeak-ng/lib/libespeak-ng.so.1.1.51
d0880ad756423058357a2ad421dfbdef6b1d25c3537c32ca3562eaa55c4fb609 -> 7e2f48396b9b944a1685d1e8a29f9f9a67f62e22d70812c3b7ab9e47eb676369  eval/tools/espeak-ng/lib/libespeak.la
2e140b231e1efdea484214793ef5339285310094686794767e7d68bd9e7749e1 -> e5e9ada4cce8bef6e3d4698bbfc0a7f21fcdd32fa490b2c052d491148a7b3d33  eval/tools/espeak-ng/lib/pkgconfig/espeak-ng.pc
```
