#!/usr/bin/env bash
# 先启动本地模型：bash local_ops/qwen36/start.sh
# 运行 85 题子集：bash scripts/bash/run_tb21.sh
# 排除任务及 Agent 参数见 scripts/configs/tb21.yaml；日志直接输出到终端。
set -euo pipefail

REPO_ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
cd "$REPO_ROOT"
export PYTHONPATH="$REPO_ROOT/clm${PYTHONPATH:+:$PYTHONPATH}"
export OPENAI_API_KEY="${OPENAI_API_KEY:-EMPTY}"
export LITELLM_LOCAL_MODEL_COST_MAP=True

exec "$REPO_ROOT/.venv/bin/python" -m clm_harness.cli run \
  --config "$REPO_ROOT/scripts/configs/tb21.yaml" "$@"
