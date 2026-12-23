"""用本地 Qwen3.6-27B 和 Harbor Docker 环境走读真实 Agent。

显式运行（会调用 GPU 模型并创建一个测试容器）：
    PYTHONPATH=clm .venv/bin/python clm/tests/test_agent_walkthrough.py -v
VS Code：选择 “CLM: Qwen 27B walkthrough”，在 [断点 1] 打断点，按 F5。
普通 unittest discover 默认跳过；CLM_RUN_QWEN_TEST=1 可显式启用。

前提：本地推理服务已启动，Docker 可用，ubuntu:24.04 镜像可用。
    bash local_ops/qwen36/start.sh
    docker pull ubuntu:24.04
可覆盖：CLM_API_BASE、CLM_MODEL、CLM_TEST_IMAGE（镜像需含 Bash）。

默认开启阶段日志，同时输出到控制台和本次目录的 walkthrough.log。
CLM_WALKTHROUGH_TRACE=0 可关闭。日志含源码行号，内容预览截断长度标在字段名中。
每轮顺序：01预算 → 02请求 → 03动作 → 04镜像 → 05执行 → 06编辑（若有）
          → 07追加消息 → 08提交检查 → 09计步；退出后 10保存。
iter 从 1 开始；step 是已消耗步数，从 0 开始；calls 包含免费编辑的模型调用。
原有 “Step 1/12” 日志指当前行动机会，等于这里的 step + 1。
01 的 token 数经过服务端用量校准；06 是文本往返归一化后的本地 token 数，
两者口径不同，观察编辑大小变化时比较 06 内的前后值。

推荐先打这 7 个断点（搜索阶段标签可定位；F10 跳过，F11 进入，F5 到下一个）：
1. harness.run 的 [01 budget] logging 调用：dec、messages、step、total_iters。
2. harness.run 的 [03 action] logging 调用：response、msg、action。
3. ContextEnv.step 的 [05 bash] logging 调用：rendered、read_back、pending、result。
4. ContextEnv._apply_edit 的 messages[:] = candidate：F10 前后比较 messages/candidate。
5. harness.run 的 [07 append] logging 调用：messages[-2:]、obs、tool_content。
6. harness.run 的 if submitted：submitted；为 True 时直接跳到 finally，不再计步。
7. harness.run 的 if free_turn：free_turn、step、task_output_empty；F10 跟踪计步。
断点停在行执行前；以上位置的观察变量已赋值。复杂表达式只在对应栈帧查看。
只关注编辑轮：断点 3 可加条件 "LIVE_CTX_MAIN" in command；断点 5 可用 ctx_changed。
Watch（run 栈帧）：total_iters、step、self.n_lm_calls、len(messages)、
[m.get("role") for m in messages]。不要在 Watch 里执行命令或再次调用模型。
最后在下方 [断点 8] 比较 answer、snapshots、trajectory、usage、context。

任务要求模型做一次上下文整理，但没有预设回复、工具命令或摘要。
模型行为可能随运行变化；断言检查结果和关键行为，不限定轮数或命令文本。
测试直接调用 Agent 生命周期；不包含 Harbor Job 调度和 benchmark verifier。
每次结果保留在 runtime/reports/qwen-walkthrough-*/，只清理本次容器。
"""

import json
import logging
import os
import random
import sys
import tempfile
import unittest
from pathlib import Path
from urllib.request import urlopen


class AgentWalkthroughTests(unittest.IsolatedAsyncioTestCase):
    async def test_read_compact_write_and_submit(self):
        if os.environ.get("CLM_RUN_QWEN_TEST") != "1":
            self.skipTest("真实模型测试：直接运行本文件，或设置 CLM_RUN_QWEN_TEST=1")

        os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")
        os.environ.setdefault("OPENAI_API_KEY", "EMPTY")
        from clm_harness.clm_agent.harness import ClmAgent
        from clm_harness.utils.finish_policy import SUBMIT_MARKER
        from harbor.environments.docker.docker import DockerEnvironment
        from harbor.models.agent.context import AgentContext
        from harbor.models.task.config import EnvironmentConfig
        from harbor.models.trial.paths import TrialPaths

        api_base = os.environ.get("CLM_API_BASE", "http://127.0.0.1:8000/v1").rstrip("/")
        model = os.environ.get("CLM_MODEL", "openai/qwen36-27b")
        # 服务不可用时直接失败并显示地址，不在长重试里等待。
        with urlopen(f"{api_base}/models", timeout=5) as response:
            served_models = [item["id"] for item in json.load(response)["data"]]
        self.assertIn(model.removeprefix("openai/"), served_models)

        repo = Path(__file__).resolve().parents[2]
        reports = repo / "runtime/reports"
        reports.mkdir(parents=True, exist_ok=True)
        root = Path(tempfile.mkdtemp(prefix="qwen-walkthrough-", dir=reports))
        paths = TrialPaths(trial_dir=root)
        paths.mkdir()
        environment_dir = root / "environment"
        environment_dir.mkdir()
        print(f"\n真实模型：{model} @ {api_base}\n运行记录：{root}", flush=True)
        if os.environ.get("CLM_WALKTHROUGH_TRACE", "1") != "0":
            trace = logging.getLogger("clm_harness.walkthrough")
            self.addCleanup(trace.setLevel, trace.level)
            self.addCleanup(setattr, trace, "propagate", trace.propagate)
            trace.setLevel(logging.DEBUG)
            trace.propagate = False
            formatter = logging.Formatter("%(message)s (%(filename)s:%(lineno)d)")
            for handler in (
                logging.StreamHandler(sys.stdout),
                logging.FileHandler(root / "walkthrough.log", encoding="utf-8"),
            ):
                handler.setFormatter(formatter)
                trace.addHandler(handler)
                self.addCleanup(handler.close)
                self.addCleanup(trace.removeHandler, handler)

        # 数据和预期结果由测试产生；题目不透露答案，也不提供工具调用。
        values = random.Random(7).sample(range(10, 100), 8)
        lines = []
        for index, value in enumerate(values):
            lines.extend(f"TRACE batch={index} event={event} status=ok" for event in range(12))
            lines.append(f"VALUE {value}")
        input_file = root / "input.txt"
        input_file.write_text("\n".join(lines) + "\n")
        instruction = """Work in /app. Read /app/input.txt, which contains TRACE noise
and VALUE integer records. Calculate the sum of all VALUE integers and write only
that integer followed by a newline to /app/answer.txt.

For this context-management walkthrough, follow these stages:
1. Read the entire input file through Bash so its contents appear in tool output.
2. Before writing the answer, use a separate successful Bash turn to replace
/tmp/.live_ctx/LIVE_CTX_MAIN.txt with a concise summary of what you learned.
Preserve all VALUE integers and the remaining task in your own summary, and remove
the repetitive TRACE details. This editing turn must produce no stdout or stderr.
Choose the editing command and summary yourself.
3. Use the retained information to calculate, write and check /app/answer.txt.
4. Submit using the standalone submission command from the system instructions.
"""
        (root / "instruction.md").write_text(instruction)

        # 模型的命令在真实容器中执行；主机上的 Agent 连接 localhost 模型服务。
        environment = DockerEnvironment(
            environment_dir=environment_dir, environment_name="clm-qwen-walkthrough",
            session_id=root.name, trial_paths=paths,
            task_env_config=EnvironmentConfig(
                docker_image=os.environ.get("CLM_TEST_IMAGE", "ubuntu:24.04"),
                cpus=1, memory_mb=1024,
            ),
        )
        self.addAsyncCleanup(environment.stop, delete=False)
        await environment.start(force_build=False)
        prepared = await environment.exec("mkdir -p /app", timeout_sec=10)
        self.assertEqual(prepared.return_code, 0)
        await environment.upload_file(input_file, "/app/input.txt")

        context = AgentContext()  # 指标容器，不是模型的 messages。
        agent = ClmAgent(
            logs_dir=paths.agent_dir, model_name=model, api_base=api_base,
            max_steps=12, lm_call_cap=20, context_budget_tokens=16000,
            max_tokens=2048, temperature=0, enable_thinking=False,
            persistent_bash=True, allow_edit_growth=False,
            observation_max_chars=12000, finalize_nudge_turns=2,
            cost_metric="usd",
        )
        self.addCleanup(agent._host_mirror.unlink, missing_ok=True)
        await agent.setup(environment)  # [断点 1] 进入真实环境初始化。
        await agent.run(instruction, environment, context)  # [断点 2] 无 mock 的主循环。

        # 清理容器前取回产物；主机日志及输入/输出会保留，便于反复查看。
        await environment.download_file("/app/answer.txt", root / "answer.txt")
        await environment.download_file("/tmp/.live_ctx/LIVE_CTX_MAIN.txt", root / "LIVE_CTX_MAIN.txt")
        answer = (root / "answer.txt").read_text()
        trajectory = json.loads((paths.agent_dir / "trajectory.json").read_text())
        usage = json.loads((paths.agent_dir / "usage.json").read_text())
        snapshots = [
            json.loads(path.read_text())
            for path in sorted((paths.agent_dir / "context_snapshots").glob("turn-*.json"))
        ]
        (root / "context.json").write_text(context.model_dump_json(indent=2))
        print(
            f"模型调用 {usage['n_lm_calls']} 次，Bash {usage['n_bash']} 次，"
            f"上下文编辑 {usage['n_ctx_syncs']} 次，免费编辑 {usage['free_ctx_turns']} 次。",
            flush=True,
        )

        # [断点 8] 容器此时还在；root 下的记录在测试结束后也会保留。
        self.assertEqual(answer, f"{sum(values)}\n")
        self.assertGreaterEqual(usage["n_ctx_syncs"], 1, "模型未完成要求的上下文编辑")
        self.assertGreaterEqual(usage["free_ctx_turns"], 1, "模型未执行独立的静默编辑")
        self.assertGreaterEqual(usage["n_lm_calls"], 3)
        self.assertEqual(trajectory[-1]["role"], "tool")
        self.assertIn(SUBMIT_MARKER, trajectory[-1]["content"])
        self.assertFalse(usage["hit_lm_call_cap"])
        self.assertGreater(context.n_input_tokens, 0)
        self.assertGreater(context.n_output_tokens, 0)
        self.assertEqual(context.n_input_tokens, usage["prompt_tokens"])
        self.assertTrue((paths.agent_dir / "trajectory.ctx.json").is_file())


if __name__ == "__main__":
    os.environ["CLM_RUN_QWEN_TEST"] = "1"
    logging.basicConfig(level=logging.WARNING, format="%(name)s: %(message)s")
    logging.getLogger("clm_harness").setLevel(logging.INFO)
    # 调试器暂停会触发 asyncio 的慢任务警告；控制台主要显示 Agent 的执行步骤。
    logging.getLogger("asyncio").setLevel(logging.ERROR)
    unittest.main()
