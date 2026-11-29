#!/usr/bin/env bash
# 单一顺序队列执行器（v2）。
# reports/queue.txt 每行：<worktree> <id> <parent_params> [milestone=M1] [mode=parametric|physics|enabler]
# 处理完的行标记为 "# done ..." 或 "# FAIL ..."；遇到 END 行退出。
set -u
M="$(cd "$(dirname "$0")/.." && pwd)"
Q="$M/reports/queue.txt"
touch "$Q"

while true; do
  line=$(grep -v '^#' "$Q" | grep -v '^[[:space:]]*$' | head -1 || true)
  if [ -z "$line" ]; then
    sleep 10
    continue
  fi
  if [ "$line" = "END" ]; then
    sed -i 's/^END$/# done END/' "$Q"
    exit 0
  fi
  set -- $line
  WT="$1"; ID="$2"; PRM="$3"; MS="${4:-M1}"; MODE="${5:-parametric}"
  git -C "$WT" update-index --assume-unchanged ledger/eval_calls.jsonl 2>/dev/null || true
  echo "$(date +%H:%M:%S) start $ID (milestone=$MS mode=$MODE)"
  if (PARENT="$PRM" "$M/tools/branch_pipeline.sh" "$WT" "$ID" "$MS" "$MODE" 2>&1 | tail -n 5); then
    TAG="done"
  else
    TAG="FAIL"
  fi
  echo "$(date +%H:%M:%S) $TAG $ID"
  esc=$(printf '%s' "$line" | sed 's/[\/&.*[\]^$]/\\&/g')
  sed -i "0,/^${esc}\$/s//# ${TAG} &/" "$Q"
done
