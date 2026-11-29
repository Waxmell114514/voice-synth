"""在新容器里重建 eval/ 下不进 git 的部分（data/、models/、tools/espeak-ng），见提案 007。

  python3 tools/rebuild_eval_env.py      # 约 75 分钟：依赖、语料、模型、eSpeak、重跑阶段 0 校准

来源（全部在阶段 0 选定，记录于 reports/preflight.md、reports/calibration.md）：
- 语料：Hugging Face AISHELL/AISHELL-3（Apache-2.0）。元数据与录音逐字节可复现。
- 模型：eval/models/<owner>__<repo> = Hugging Face 仓库 owner/repo；clovaai_AASIST.* 来自 raw.githubusercontent.com/clovaai/aasist。
- eSpeak NG 1.52：Debian 源码包 espeak-ng_1.52.0+dfsg.orig.tar.gz（github.com 不可达），autotools 构建，prefix=eval/tools/espeak-ng。
- 校准产物：按冻结脚本重跑（ref_*.npz 可逐字节复现；calibration*.json 不可，含耗时字段，哈希以 eval.lock 为准，见提案 007）。
  重跑后 calibration*.json 的哈希会与 eval.lock 不同：此时比对 reports/calibration.md 的锚点，写提案，不得自行换哈希。
结束时运行 tools/evallock.py verify。不修改 eval/ 下任何 git 跟踪文件。
"""
import os, sys, shutil, subprocess, collections, tempfile, urllib.request, argparse

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EV = os.path.join(REPO, "eval")
PIP = ["numpy==2.5.3", "scipy==1.18.1", "numba==0.68.1", "pyyaml", "pypinyin==0.55.0", "jieba==0.42.1",
       "soundfile==0.14.0", "praat-parselmouth==0.4.7", "sherpa-onnx==2.0.3", "faster-whisper==1.2.1",
       "transformers==5.24.1", "huggingface_hub", "safetensors", "cma==4.6.0"]
DEB = "https://deb.debian.org/debian/pool/main/e/espeak-ng/espeak-ng_1.52.0+dfsg.orig.tar.gz"
DEB_SHA = "d2a886bae3547a15c52801cb37e415230834a7ee7f9a57352b98d60454d97cea"


def sh(cmd, **kw):
    print("+", cmd if isinstance(cmd, str) else " ".join(cmd), flush=True)
    subprocess.run(cmd, check=True, shell=isinstance(cmd, str), **kw)


def deps():
    sh([sys.executable, "-m", "pip", "install", "-q"] + PIP)
    sh([sys.executable, "-m", "pip", "install", "-q", "torch==2.15.0", "--index-url", "https://download.pytorch.org/whl/cpu"])
    # UTMOS 建模文件只用 torchaudio.functional.resample（纯 torch 实现）；torchaudio 最高 2.11，装 CPU 版、不动 torch
    sh([sys.executable, "-m", "pip", "install", "-q", "--no-deps", "torchaudio==2.11.1+cpu",
        "--index-url", "https://download.pytorch.org/whl/cpu"])


def corpus():
    from huggingface_hub import hf_hub_download, list_repo_files
    d = os.path.join(EV, "data", "aishell3")
    for f in ["ChangeLog", "README.md", "spk-info.txt", "test/content.txt", "train/content.txt"]:
        p = hf_hub_download("AISHELL/AISHELL-3", f, repo_type="dataset")
        os.makedirs(os.path.dirname(os.path.join(d, f)), exist_ok=True)
        shutil.copy(p, os.path.join(d, f))
    fs = sorted(list_repo_files("AISHELL/AISHELL-3", repo_type="dataset"))
    open(os.path.join(d, "hf_files.txt"), "w").write("\n".join(fs))
    sh([sys.executable, os.path.join(EV, "build_data.py")], cwd=REPO)


def models():
    from huggingface_hub import hf_hub_download
    want = collections.defaultdict(list)
    for l in open(os.path.join(REPO, "eval.lock")):
        if l.startswith("#") or not l.strip():
            continue
        p = l.rstrip("\n").split("  ", 1)[1]
        if p.startswith("eval/models/") and p.count("/") >= 3:
            d, f = p[len("eval/models/"):].split("/", 1)
            want[d].append(f)
    for d, files in want.items():
        owner, name = d.split("__", 1)
        for f in files:
            if not os.path.exists(os.path.join(EV, "models", d, f)):
                hf_hub_download(f"{owner}/{name}", f, local_dir=os.path.join(EV, "models", d))
    base = "https://raw.githubusercontent.com/clovaai/aasist/main/"
    for src, dst in [("models/AASIST.py", "clovaai_AASIST.py"), ("config/AASIST.conf", "clovaai_AASIST.conf"),
                     ("models/weights/AASIST.pth", "clovaai_AASIST.pth")]:
        urllib.request.urlretrieve(base + src, os.path.join(EV, "models", dst))


def espeak():
    pre = os.path.join(EV, "tools", "espeak-ng")
    if os.path.exists(os.path.join(pre, "bin", "espeak-ng")):
        return
    tmp = tempfile.mkdtemp()
    tgz = os.path.join(tmp, "es.tgz")
    urllib.request.urlretrieve(DEB, tgz)
    import hashlib
    assert hashlib.sha256(open(tgz, "rb").read()).hexdigest() == DEB_SHA, "eSpeak 源码包哈希不符"
    sh(["tar", "xzf", tgz, "-C", tmp])
    src = os.path.join(tmp, "espeak-ng-1.52.0+dfsg")
    sh(f"./autogen.sh && ./configure --prefix={pre} && make -j4 && make install", cwd=src)


def calibration():
    """按冻结脚本重跑阶段 0 校准（约 60 分钟）。补充脚本须用阶段 0 的 g0 引擎：在提交 61f4341 的临时工作树里运行。
    校准产物含真人参考的逐帧 F0、时长与 SSL 统计，只能留在 eval/data（不进 git，CONSTRAINTS 第 5 条）。"""
    sh([sys.executable, os.path.join(EV, "calibrate.py")], cwd=REPO)
    wt = tempfile.mkdtemp(prefix="wt_g0_")
    sh(["git", "-C", REPO, "worktree", "add", "--detach", wt, "61f4341"])
    try:
        for d in ("data", "models", "tools"):
            os.symlink(os.path.join(EV, d), os.path.join(wt, "eval", d))
        sh([sys.executable, os.path.join(wt, "eval", "calibrate_addendum.py")], cwd=wt)
    finally:
        sh(["git", "-C", REPO, "worktree", "remove", "--force", wt])
    sh([sys.executable, os.path.join(EV, "finalize_calibration.py")], cwd=REPO)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--skip-deps", action="store_true")
    a = ap.parse_args()
    if not a.skip_deps:
        deps()
    corpus(); models(); espeak(); calibration()
    sys.exit(subprocess.run([sys.executable, os.path.join(REPO, "tools", "evallock.py"), "verify"]).returncode)
