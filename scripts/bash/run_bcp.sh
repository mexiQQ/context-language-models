#!/usr/bin/env bash
# 先在 scripts/configs/bcp.yaml 的 datasets.path 填入已准备好的 Harbor 任务目录。
# 运行：bash scripts/bash/run_bcp.sh
set -euo pipefail

REPO_ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
cd "$REPO_ROOT"
export PYTHONPATH="$REPO_ROOT/clm${PYTHONPATH:+:$PYTHONPATH}"
export OPENAI_API_KEY="${OPENAI_API_KEY:-EMPTY}"
export LITELLM_LOCAL_MODEL_COST_MAP=True

"$REPO_ROOT/.venv/bin/python" - <<'PY'
from pathlib import Path
import yaml

config = yaml.safe_load(Path("scripts/configs/bcp.yaml").read_text())
tasks_dir = Path(config["datasets"][0]["path"])
if not tasks_dir.is_dir():
    raise SystemExit(f"缺少 BCP Harbor 任务目录：{tasks_dir}。准备要求见 scripts/README.md。")
count = len(list(tasks_dir.glob("*/task.toml")))
if count != 830:
    raise SystemExit(f"BCP 应包含 830 个任务，当前找到 {count} 个；请检查 datasets.path。")
PY

exec "$REPO_ROOT/.venv/bin/python" -m clm_harness.cli run \
  --config "$REPO_ROOT/scripts/configs/bcp.yaml" "$@"
