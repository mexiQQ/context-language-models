"""从已有快照提取上下文编辑，不改变 Agent 的运行行为。

也可以手动运行：PYTHONPATH=clm .venv/bin/python clm/tests/walkthrough_artifacts.py <agent_dir>
"""

import json
import sys
from difflib import unified_diff
from pathlib import Path

from clm_harness.agent_trajectory_format.harness_export import read_snapshots
from clm_harness.context_utils.context_string import render_editable


def extract_ctx_edits(agent_dir: Path) -> None:
    snapshots = read_snapshots(agent_dir)
    output_dir = agent_dir / "ctx_edits"
    output_dir.mkdir(exist_ok=True)
    index = ["# 上下文编辑记录", "", "call 按模型调用顺序从 1 编号，包含免费编辑轮次。",
             "before/after 是执行该调用前后的历史，不包含本轮调用与工具结果。", ""]
    for call, (before, following) in enumerate(zip(snapshots, snapshots[1:]), start=1):
        # 本轮回复位于下一张快照末尾，后面可能还有预算提醒。
        end = len(following)
        while end and following[end - 1]["role"] in ("user", "system"):
            end -= 1
        start = end
        while start and following[start - 1]["role"] == "tool":
            start -= 1
        if not start:
            continue
        reply = following[start - 1]
        observations = following[start:end]
        if reply["role"] != "assistant" or not reply.get("tool_calls"):
            continue
        old_ids = {tc["id"] for msg in before for tc in msg.get("tool_calls") or []}
        if any(tc["id"] in old_ids for tc in reply["tool_calls"]):
            continue
        receipts = [obs["content"].split("[LIVE_CTX_MAIN.txt:", 1)[1]
                    for obs in observations if "[LIVE_CTX_MAIN.txt:" in obs.get("content", "")]
        if not receipts:
            continue
        accepted = any(text.startswith(" edit applied") for text in receipts)
        # 拒绝/无变化时，历史未改写；预算回滚不能算成模型的上下文编辑。
        after = following[:start - 1] if accepted else before
        step_dir = output_dir / f"call-{call:04d}"
        step_dir.mkdir(exist_ok=True)
        for name, messages in (("before", before), ("after", after)):
            (step_dir / f"{name}.json").write_text(
                json.dumps(messages, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
            (step_dir / f"{name}.txt").write_text(
                render_editable(messages, protect=2), encoding="utf-8")
        diff = "".join(unified_diff(
            (step_dir / "before.txt").read_text().splitlines(keepends=True),
            (step_dir / "after.txt").read_text().splitlines(keepends=True),
            fromfile="before.txt", tofile="after.txt",
        ))
        (step_dir / "context.diff").write_text(diff, encoding="utf-8")
        (step_dir / "step.json").write_text(json.dumps(
            {"call": call, "accepted": accepted, "assistant": reply, "tools": observations},
            indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        status = "已接受" if accepted else "未接受或未改变"
        index.append(f"- [call {call}: {status}](call-{call:04d}/context.diff)；"
                     f"[命令和回执](call-{call:04d}/step.json)")
    if len(index) == 5:
        index.append("现有完整快照中没有找到编辑回执；中断运行可能缺少最后一轮结果。")
    (output_dir / "README.md").write_text("\n".join(index) + "\n", encoding="utf-8")
    print(f"上下文编辑对比：{output_dir}", flush=True)


if __name__ == "__main__":
    extract_ctx_edits(Path(sys.argv[1]))
