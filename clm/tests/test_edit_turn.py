"""从一次 Bash 操作到 Agent 计步。无需模型服务或 Docker。

在仓库根目录执行：
    PYTHONPATH=clm python -m unittest discover -s clm/tests -p test_edit_turn.py -v
"""

import json
import shlex
import shutil
import subprocess
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from clm_harness.context_env.env import ContextEnv
from clm_harness.context_env.paths import Paths
from clm_harness.utils.budget import BudgetController


class LocalWorkspace:
    """用临时目录代替 Harbor 容器。只执行下面写死的测试命令，不接收模型输入。"""

    def __init__(self, root):
        self.root = root

    async def upload_file(self, source, destination):
        shutil.copyfile(source, destination)

    download_file = upload_file

    async def exec(self, command, timeout_sec):
        result = subprocess.run(
            ["bash", "-c", command], cwd=self.root, capture_output=True, text=True,
            timeout=timeout_sec, env={"PATH": "/usr/bin:/bin", "HOME": str(self.root)},
        )
        return SimpleNamespace(
            return_code=result.returncode, stdout=result.stdout, stderr=result.stderr,
        )


class ContextStepTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.workspace = LocalWorkspace(root)
        paths = Paths(SimpleNamespace(_CTX_DIR=str(root), _CTX_FILE=str(root / "LIVE_CTX_MAIN.txt")))
        self.ctx = ContextEnv(
            paths=paths, budget=BudgetController(8192), context_budget_tokens=8192,
            persistent_bash=False,
        )
        self.addCleanup(self.ctx.host_mirror.unlink, missing_ok=True)
        self.messages = [
            {"role": "system", "content": "system rules"},
            {"role": "user", "content": "task description"},
            {"role": "tool", "content": "old verbose log", "tool_call_id": "call_1"},
        ]
        self.before = deepcopy(self.messages)

    async def test_plain_bash_leaves_history_alone(self):
        obs = await self.ctx.step("echo hello", self.messages, environment=self.workspace)

        self.assertEqual(obs.result.stdout, "hello\n")
        self.assertFalse(obs.touched_ctx)
        self.assertFalse(obs.ctx_changed)
        self.assertEqual(self.messages, self.before)

    async def test_edit_replaces_only_old_history(self):
        # 当前 assistant 命令由 run 在 step 返回后追加，不能提前出现在镜像里。
        pending = {"role": "assistant", "content": "pending command"}
        obs = await self.ctx.step(
            "cp LIVE_CTX_MAIN.txt before.txt && sed -i 's/old verbose log/summary/' LIVE_CTX_MAIN.txt",
            self.messages, environment=self.workspace, pending=pending,
        )

        mirror = (self.workspace.root / "before.txt").read_text()
        self.assertEqual(mirror, "[[CTX_TURN 1 role=tool]]\nold verbose log")
        self.assertTrue(obs.ctx_changed)
        # 上游现在保留局部编辑的消息结构；压缩 tool 正文不会丢掉 role 和 tool_call_id。
        expected = deepcopy(self.before)
        expected[2]["content"] = "summary"
        self.assertEqual(self.messages, expected)
        self.assertEqual(obs.result.stdout, "")
        self.assertIn("edit applied", obs.render())  # 回执不是 Bash 自己打印的内容。

    async def test_no_match_is_not_an_edit(self):
        obs = await self.ctx.step(
            "sed -i 's/missing/summary/' LIVE_CTX_MAIN.txt", self.messages, environment=self.workspace,
        )

        self.assertEqual(obs.result.return_code, 0)  # sed 没匹配到也能成功退出。
        self.assertTrue(obs.touched_ctx)
        self.assertFalse(obs.ctx_changed)
        self.assertIn("matched nothing", obs.notes)
        self.assertEqual(self.messages, self.before)

    async def test_shrink_gate_rejects_growth(self):
        self.ctx.allow_edit_growth = False
        obs = await self.ctx.step(
            "printf ' extra%.0s' {1..100} >> LIVE_CTX_MAIN.txt",
            self.messages, environment=self.workspace,
        )

        # 文件确实变了，但候选历史没有通过 gate，内存中的 messages 不变。
        self.assertIn("extra", (self.workspace.root / "LIVE_CTX_MAIN.txt").read_text())
        self.assertFalse(obs.ctx_changed)
        self.assertEqual(self.ctx.n_ctx_rejected, 1)
        self.assertEqual(self.messages, self.before)


class FreeTurnTests(unittest.TestCase):
    def test_free_turn_requires_all_three_conditions(self):
        with patch.dict("os.environ", LITELLM_LOCAL_MODEL_COST_MAP="True"):
            from clm_harness.clm_agent.harness import ctx_turn_is_free

        # 从免费情况出发，每次只打破一个条件，定位究竟是哪条规则生效。
        for changed, code, empty, expected in [
            (True, 0, True, True),
            (False, 0, True, False),
            (True, 1, True, False),
            (True, 0, False, False),
        ]:
            with self.subTest(changed=changed, code=code, empty=empty):
                self.assertEqual(
                    ctx_turn_is_free(ctx_changed=changed, return_code=code, task_output_empty=empty),
                    expected,
                )


class AgentStepBudgetTests(unittest.IsolatedAsyncioTestCase):
    async def test_only_silent_successful_edits_buy_another_iteration(self):
        with patch.dict("os.environ", LITELLM_LOCAL_MODEL_COST_MAP="True"):
            from clm_harness.clm_agent.harness import ClmAgent
            from harbor.models.agent.context import AgentContext

        edit = "printf 'summary' > LIVE_CTX_MAIN.txt"
        for command, changed, free in [
            (edit, True, True),
            (edit + "; echo", True, True),  # run 会先 strip，只有换行也算空。
            (edit + "; echo debug", True, False),
            (edit + "; echo warning >&2", True, False),
            (edit + "; exit 1", True, False),
            ("sed -i 's/missing/summary/' LIVE_CTX_MAIN.txt", False, False),
        ]:
            with self.subTest(command=command), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                # 只有两步：第一步产生旧日志，第二步尝试编辑。仅免费时能执行第三条命令。
                commands = ["echo old_log", command, "echo third_turn"]
                agent = ClmAgent(
                    logs_dir=root / "logs", model_name="openai/scripted", max_steps=2,
                    persistent_bash=False, emit_ctx_trajectory=False, finalize_nudge_turns=0,
                    context_budget_tokens=32768, allow_edit_growth=True,
                )
                agent._ctx.paths = Paths(SimpleNamespace(
                    _CTX_DIR=shlex.quote(str(root)), _CTX_FILE=str(root / "LIVE_CTX_MAIN.txt"),
                ))
                workspace = LocalWorkspace(root)
                await agent.setup(workspace)
                replies = [bash_reply(cmd, i) for i, cmd in enumerate(commands)]
                with patch.object(agent, "_query_with_retry", side_effect=replies):
                    await agent.run("Inspect the log", workspace, AgentContext())

                usage = json.loads((agent.logs_dir / "usage.json").read_text())
                self.assertEqual(usage["n_ctx_syncs"], int(changed))
                self.assertEqual(usage["free_ctx_turns"], int(free))
                self.assertEqual(usage["n_lm_calls"], 3 if free else 2)
                self.assertEqual(usage["n_bash"], 3 if free else 2)


def bash_reply(command, index):
    """只替代模型回复，命令解析、镜像同步和计步仍走真实代码。"""
    message = {
        "role": "assistant", "content": "",
        "tool_calls": [{
            "id": f"call_{index}", "type": "function",
            "function": {"name": "bash", "arguments": json.dumps({"command": command})},
        }],
    }
    choice = SimpleNamespace(message=SimpleNamespace(model_dump=lambda: message))
    return SimpleNamespace(choices=[choice], usage=None)
