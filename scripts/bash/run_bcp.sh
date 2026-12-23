#!/usr/bin/env bash
# 复用上游 BCP 本地入口：prepare / search / run（默认）/ grade。
# 配置见 scripts/configs/bcp.yaml；各阶段日志直接显示在当前终端。
set -euo pipefail

REPO_ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
cd "$REPO_ROOT"
export PYTHONPATH="$REPO_ROOT/clm${PYTHONPATH:+:$PYTHONPATH}"
export OPENAI_API_KEY="${OPENAI_API_KEY:-EMPTY}"
export LITELLM_LOCAL_MODEL_COST_MAP=True

exec "$REPO_ROOT/.venv/bin/python" - "$@" <<'PY'
import os
import sys
from pathlib import Path
import yaml

tools_dir = Path("clm/clm_harness/deep_research_tools")
entries = {
    "prepare": tools_dir / "browsecomp_plus/prepare_data.py",
    "search": tools_dir / "search_server.py",
    "run": tools_dir / "browsecomp_plus/run_bcp_clm.py",
    "grade": tools_dir / "browsecomp_plus/grade_bcp.py",
}
action = sys.argv[1] if len(sys.argv) > 1 else "run"
if action in ("-h", "--help"):
    print("用法：bash scripts/bash/run_bcp.sh [prepare|search|run|grade] [上游 CLI 参数]")
    print("配置：scripts/configs/bcp.yaml；例如 run --limit 1 或 prepare --help。")
    raise SystemExit(0)
if action not in entries:
    raise SystemExit(f"未知阶段：{action}；可选 prepare、search、run、grade。")

options = yaml.safe_load(Path("scripts/configs/bcp.yaml").read_text())[action]
python = options.pop("python", sys.executable)
if not Path(python).is_file():
    raise SystemExit(f"缺少 Python 环境：{python}；准备步骤见 scripts/README.md。")
command = [python, str(entries[action])]
for name, value in options.items():
    if value is None or value is False:
        continue
    command.append("--" + name)
    if value is not True:
        command.append(str(value))
command.extend(sys.argv[2:])
os.execv(python, command)
PY
