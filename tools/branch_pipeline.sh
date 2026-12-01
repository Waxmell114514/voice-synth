#!/usr/bin/env bash
# 分支标准化评估流水线（v2 迭代协议）：支持 M1/M2/M3/M4 及 parametric/physics/enabler 三种模式。
#   tools/branch_pipeline.sh <worktree> <实验 id> [里程碑=M1] [模式=parametric|physics|enabler]
# 环境变量可选：PARENT（父参数路径）、TIERS（开发集评估层级）、BUDGET、SEEDS。
set -euo pipefail

MAIN="$(cd "$(dirname "$0")/.." && pwd)"
WT="$(cd "$1" && pwd)"
ID="$2"
MS="${3:-M1}"
MODE="${4:-parametric}"
OUT="$MAIN/reports/evals"
mkdir -p "$OUT"

[ "$WT" = "$MAIN" ] && { echo "[$ID] 拒绝：worktree 不能是主仓库本身"; exit 4; }

for d in data models tools; do
  [ -e "$MAIN/eval/$d" ] && [ ! -e "$WT/eval/$d" ] && ln -s "$MAIN/eval/$d" "$WT/eval/$d"
done
mkdir -p "$WT/ledger"
[ -L "$WT/ledger/eval_calls.jsonl" ] || { rm -f "$WT/ledger/eval_calls.jsonl"; ln -s "$MAIN/ledger/eval_calls.jsonl" "$WT/ledger/eval_calls.jsonl"; }

cd "$WT"
echo "[$ID] 校验 eval 一致性与 eval.lock"
for f in $(cd "$MAIN" && git ls-files eval); do
  cmp -s "$MAIN/$f" "$WT/$f" || { echo "[$ID] eval 文件不一致: $f"; exit 3; }
done
python3 "$MAIN/tools/evallock.py" verify >/dev/null

PARENT_PRM="${PARENT:-$MAIN/params/g002-e06.json}"
case "$MS" in
  M1) DEFAULT_TIERS="T0,T1,T3" ;;
  M2) DEFAULT_TIERS="T0,T1,T2,T3" ;;
  M3) DEFAULT_TIERS="T0,T1,T2,T3" ;;
  M4) DEFAULT_TIERS="T0,T1,T2,T3,T4" ;;
  *)  DEFAULT_TIERS="T0,T1,T3" ;;
esac
TIERS="${TIERS:-$DEFAULT_TIERS}"

echo "[$ID] 统一自检（schema + T0 + 能量 + 咔哒 + 带宽）"
python3 "$MAIN/tools/verify_engine.py" --params "$PARENT_PRM" --root "$WT" --quick --out "$OUT/$ID.verify.json" \
  || { echo "[$ID] verify_engine FAIL"; exit 2; }

if [ "$MODE" = "enabler" ]; then
  PRM_USE="$PARENT_PRM"
  cp "$PRM_USE" "$OUT/$ID.params.json"
else
  START_MODE="interior"
  [ "$MODE" = "physics" ] && START_MODE="${START_MODE_OVERRIDE:-interior}"
  echo "[$ID] 调参（milestone=$MS, mode=$MODE, start=$START_MODE）"
  OPT_EXTRA=()
  [ -n "${TOP_K_REEVAL:-}" ] && OPT_EXTRA+=(--top-k-reeval "$TOP_K_REEVAL")
  # 用工作树自己的 optimize.py：它按自身位置定 REPO，进程内渲染与 EngineRunner 才会用分支引擎（此前误用主仓库引擎）
  python3 "$WT/tools/optimize.py" \
    --parent "$PARENT_PRM" --out "params/$ID.json" --milestone "$MS" \
    --start-mode "$START_MODE" --seeds "${SEEDS:-1,2,3}" --budget "${BUDGET:-300}" \
    --freeze "${FREEZE:-}" --search "${SEARCH:-}" "${OPT_EXTRA[@]}" \
    > "$OUT/$ID.opt.json" 2> "$OUT/$ID.opt.log"
  PRM_USE="$WT/params/$ID.json"
  cp "$PRM_USE" "$OUT/$ID.params.json"
fi

echo "[$ID] 开发集评估（tiers=$TIERS）"
python3 eval/run.py --params "$PRM_USE" --tiers "$TIERS" --set dev --experiment "$ID" \
  > "$OUT/$ID.dev.json" 2>> "$OUT/$ID.opt.log"

echo "[$ID] 后置完整验证（含带宽与语境）"
python3 "$MAIN/tools/verify_engine.py" --params "$PRM_USE" --root "$WT" --out "$OUT/$ID.post_verify.json" \
  >> "$OUT/$ID.opt.log" 2>&1 || true

python3 - "$OUT" "$ID" <<'EOF'
import json, sys, os
o, i = sys.argv[1], sys.argv[2]
d = json.load(open(f"{o}/{i}.dev.json"))
v = json.load(open(f"{o}/{i}.post_verify.json")) if os.path.exists(f"{o}/{i}.post_verify.json") else {}
res = {
    "id": i,
    "T0": d.get("T0", {}).get("pass"),
    "scores": {k: val["mean"] for k, val in d.get("scores", {}).items()},
    "verify_pass": v.get("pass"),
    "penalty": v.get("plausibility", {}).get("penalty"),
    "clicks_mixed": v.get("m1_constraints", {}).get("clicks_mixed"),
    "clicks_mixed_ok": v.get("m1_constraints", {}).get("clicks_mixed_ok"),
    "context": v.get("context", {}).get("context_formant_rel_error", {}).get("mean"),
    "context_failures": v.get("context", {}).get("measure_failures"),
}
print(json.dumps(res, ensure_ascii=False))
EOF
