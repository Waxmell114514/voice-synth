#!/usr/bin/env bash
# 使能型改动评估（不调参）：统一委托给 tools/branch_pipeline.sh 的 enabler 模式。
#   tools/enabler_eval.sh <worktree> <实验 id> <参数文件> [层级=T0,T1,T3] [里程碑=M1]
set -euo pipefail
MAIN="$(cd "$(dirname "$0")/.." && pwd)"
WT="$1"; ID="$2"; PRM="$3"; TIERS="${4:-}"; MS="${5:-M1}"
if [ -n "$TIERS" ]; then
  PARENT="$PRM" TIERS="$TIERS" exec "$MAIN/tools/branch_pipeline.sh" "$WT" "$ID" "$MS" enabler
else
  PARENT="$PRM" exec "$MAIN/tools/branch_pipeline.sh" "$WT" "$ID" "$MS" enabler
fi
