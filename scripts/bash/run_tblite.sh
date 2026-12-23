#!/usr/bin/env bash
# 先启动本地模型：bash local_ops/qwen36/start.sh
# 运行完整评测：bash scripts/bash/run_tblite.sh
# 参数见 scripts/configs/tblite.yaml；日志直接输出到终端，结果由 Harbor 保存。
set -euo pipefail

REPO_ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
cd "$REPO_ROOT"
export PYTHONPATH="$REPO_ROOT/clm${PYTHONPATH:+:$PYTHONPATH}"
export OPENAI_API_KEY="${OPENAI_API_KEY:-EMPTY}"
export LITELLM_LOCAL_MODEL_COST_MAP=True

exec "$REPO_ROOT/.venv/bin/python" -m clm_harness.cli run \
  --config "$REPO_ROOT/scripts/configs/tblite.yaml" "$@"
