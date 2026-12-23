#!/usr/bin/env bash
# 先在 scripts/configs/edgebench.yaml 的 datasets.path 填入已适配的 Harbor 任务目录。
# 运行：bash scripts/bash/run_edgebench.sh
set -euo pipefail

REPO_ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
cd "$REPO_ROOT"
export PYTHONPATH="$REPO_ROOT/clm${PYTHONPATH:+:$PYTHONPATH}"
export OPENAI_API_KEY="${OPENAI_API_KEY:-EMPTY}"
export LITELLM_LOCAL_MODEL_COST_MAP=True

"$REPO_ROOT/.venv/bin/python" - <<'PY'
from pathlib import Path
import yaml
from harbor.models.task.config import TaskConfig

config = yaml.safe_load(Path("scripts/configs/edgebench.yaml").read_text())
dataset = config["datasets"][0]
tasks_dir = Path(dataset["path"])
for name in dataset["task_names"]:
    task_file = tasks_dir / name / "task.toml"
    if not task_file.is_file():
        raise SystemExit(f"缺少 EdgeBench Harbor 任务：{task_file}。准备要求见 scripts/README.md。")
    task = TaskConfig.model_validate_toml(task_file.read_text())
    if task.environment.network_mode.value != "no-network":
        raise SystemExit(f"{name} 尚未配置论文要求的离线环境；请检查 task.toml 的 network_mode。")
PY

exec "$REPO_ROOT/.venv/bin/python" -m clm_harness.cli run \
  --config "$REPO_ROOT/scripts/configs/edgebench.yaml" "$@"
