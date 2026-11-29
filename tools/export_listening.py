"""人工试听导出（MISSION 第 9 步，每 config.generation.listening_every 代一次）。

  python3 tools/export_listening.py --params params/x.json --gen 5 [--root <引擎所在仓库>]

导出 20 条引擎合成样本到 listening/gen_NNN/：开发集前 10 句（--text，走前端）+ 词表均匀抽 10 个词（--pinyin）。
只含引擎输出，不含任何真人录音；同时写 index.md 列出文本、拼音与文件名，方便对照着听。
"""
import os, sys, json, argparse, subprocess

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--params", required=True)
    ap.add_argument("--gen", type=int, required=True)
    ap.add_argument("--root", default=REPO, help="用哪个仓库的引擎合成（默认本仓库）")
    ap.add_argument("--seed", type=int, default=0)
    a = ap.parse_args()
    data = os.path.join(REPO, "eval", "data")
    sents = [s for s in json.load(open(os.path.join(data, "sentences.json"), encoding="utf-8")) if s["split"] == "dev"][:10]
    words = json.load(open(os.path.join(data, "wordlist.json"), encoding="utf-8"))
    words = words[::max(1, len(words) // 10)][:10]
    out = os.path.join(REPO, "listening", f"gen_{a.gen:03d}")
    os.makedirs(out, exist_ok=True)
    prm = os.path.abspath(a.params)
    rows = []
    items = [("s", i, "--text", s["text"], s["text"], s["pinyin"]) for i, s in enumerate(sents)] + \
            [("w", i, "--pinyin", w["pinyin"], w["word"], w["pinyin"]) for i, w in enumerate(words)]
    for kind, i, flag, content, han, py in items:
        fn = f"{kind}{i:02d}.wav"
        subprocess.run([sys.executable, "-m", "engine.synth", flag, content, "--seed", str(a.seed),
                        "--params", prm, "--out", os.path.join(out, fn)], cwd=a.root, check=True)
        rows.append(f"| {fn} | {han} | {py} |")
    with open(os.path.join(out, "index.md"), "w", encoding="utf-8") as f:
        f.write(f"# 第 {a.gen} 代试听样本\n\n参数：`{os.path.relpath(prm, REPO) if prm.startswith(REPO) else prm}`，seed {a.seed}。"
                "s = 开发集句子（走文本前端），w = 词表（直接给拼音）。全部为引擎合成，无真人录音。\n\n"
                "| 文件 | 文本 | 拼音 |\n|---|---|---|\n" + "\n".join(rows) + "\n")
    print(out, len(rows))


if __name__ == "__main__":
    main()
