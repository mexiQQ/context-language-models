"""用本地 Qwen3.6-27B 走读 TBLite 的 simple-database-query-tool。

运行：
    PYTHONPATH=clm .venv/bin/python clm/tests/test_agent_walkthrough.py -v
VS Code：选择 “CLM: Qwen 27B walkthrough”，在 agent.run 处打断点，按 F5。
普通测试发现默认跳过此测试；CLM_RUN_QWEN_TEST=1 可启用。

准备：
    bash local_ops/qwen36/start.sh
需要 Docker 和网络：下载固定版本的官方任务，首次运行构建其镜像。

关键断点：harness.run 的 _extract_tool_call、messages.append、ctx_turn_is_free；
ContextEnv._apply_edit 的 messages[:] = candidate（按 F10 看历史替换）。
观察 messages、step（已消耗任务步数）、total_iters、self.n_lm_calls。
普通终端任务不一定触发上下文编辑；verifier.verify 处可进入官方评分流程。
阶段信息输出到命令行；本次运行保留在 runtime/walkthrough/ 下的独立目录。
trial/agent/ 保存 trajectory 和逐轮快照，ctx_edits/ 单独保存上下文编辑前后的差异。
"""

import json
import logging
import os
import tempfile
import unittest
from pathlib import Path
from urllib.request import urlopen


class AgentWalkthroughTests(unittest.IsolatedAsyncioTestCase):
    async def test_tblite_database_query_tool(self):
        if os.environ.get("CLM_RUN_QWEN_TEST") != "1":
            self.skipTest("真实模型测试：直接运行本文件，或设置 CLM_RUN_QWEN_TEST=1")

        os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")
        os.environ.setdefault("OPENAI_API_KEY", "EMPTY")
        from clm_harness.clm_agent.harness import ClmAgent
        from clm_harness.utils.finish_policy import SUBMIT_MARKER
        from harbor.environments.docker.docker import DockerEnvironment
        from harbor.models.agent.context import AgentContext
        from harbor.models.task.id import GitTaskId
        from harbor.models.task.task import Task
        from harbor.models.trial.config import ServiceVolumeConfig
        from harbor.models.trial.paths import TrialPaths
        from harbor.tasks.client import TaskClient
        from harbor.verifier.verifier import Verifier
        from walkthrough_artifacts import extract_ctx_edits

        api_base = os.environ.get("CLM_API_BASE", "http://127.0.0.1:8000/v1").rstrip("/")
        model = os.environ.get("CLM_MODEL", "openai/qwen36-27b")
        # 服务不可用时直接失败并显示地址，不在长重试里等待。
        with urlopen(f"{api_base}/models", timeout=5) as response:
            served_models = [item["id"] for item in json.load(response)["data"]]
        self.assertIn(model.removeprefix("openai/"), served_models)

        # 用户要求保留走读结果；每次创建独立目录，避免覆盖上一轮 trajectory。
        runs_dir = Path(__file__).resolve().parents[2] / "runtime" / "walkthrough"
        runs_dir.mkdir(parents=True, exist_ok=True)
        root = Path(tempfile.mkdtemp(prefix="qwen-walkthrough-", dir=runs_dir))
        paths = TrialPaths(trial_dir=root / "trial")
        paths.mkdir()
        print(f"\n真实模型：{model} @ {api_base}", flush=True)
        print(f"运行结果：{root}", flush=True)

        # 固定官方任务版本；只把题目和环境交给 Agent，评分脚本在结束后才上传。
        downloaded = await TaskClient().download_tasks(
            task_ids=[GitTaskId(
                git_url="https://github.com/open-thoughts/OpenThoughts-TBLite.git",
                git_commit_id="5c37b41f00ce04719a4453061076ae9f46b74b7d",
                path=Path("simple-database-query-tool"),
            )],
            output_dir=root / "tasks",
        )
        task = Task(downloaded.paths[0])
        print(f"任务：{task.name}\n{task.instruction}", flush=True)

        # 模型的命令在真实容器中执行；主机上的 Agent 连接 localhost 模型服务。
        environment = DockerEnvironment(
            environment_dir=task.paths.environment_dir,
            environment_name="clm-tblite-database-5c37b41f",
            session_id=root.name, trial_paths=paths,
            task_env_config=task.config.environment,
            # verifier 在容器内写评分，Harbor 从主机的临时目录读取。
            mounts=[ServiceVolumeConfig(
                type="bind", source=str(paths.verifier_dir), target="/logs/verifier",
            )],
        )
        self.addAsyncCleanup(environment.stop, delete=False)
        print("启动任务容器（首次构建镜像可能需要几分钟）……", flush=True)
        await environment.start(force_build=False)

        context = AgentContext()  # 指标容器，不是模型的 messages。
        agent = ClmAgent(
            logs_dir=paths.agent_dir, model_name=model, api_base=api_base,
            max_steps=64,
            # 走读专用：将有效预算从 29952 降到 5120 token，增加上下文压力以观察 ctx edit。
            # 不保证模型一定编辑上下文；此配置不代表原 benchmark 配置下的成绩。
            context_budget_tokens=6144, context_budget_reserve_tokens=1024,
            max_tokens=2048, temperature=0, enable_thinking=False,
            persistent_bash=True, allow_edit_growth=False,
            observation_max_chars=12000, finalize_nudge_turns=2,
            cost_metric="usd",
        )
        self.addCleanup(agent._host_mirror.unlink, missing_ok=True)
        await agent.setup(environment)  # [断点 1] 进入真实环境初始化。
        await agent.run(task.instruction, environment, context)  # [断点 2] 真实模型主循环。
        extract_ctx_edits(paths.agent_dir)

        verifier = Verifier(task=task, trial_paths=paths, environment=environment)
        result = await verifier.verify()  # [断点 3] 官方测试检查模型写出的程序。
        print(paths.test_stdout_path.read_text(), flush=True)
        trajectory = json.loads((paths.agent_dir / "trajectory.json").read_text())
        usage = json.loads((paths.agent_dir / "usage.json").read_text())
        print(
            f"官方评分：{result.rewards}；模型调用 {usage['n_lm_calls']} 次，Bash {usage['n_bash']} 次，"
            f"上下文编辑 {usage['n_ctx_syncs']} 次，免费编辑 {usage['free_ctx_turns']} 次。",
            flush=True,
        )

        # 在这里打断点，可查看 result、trajectory、usage、context。
        self.assertEqual(result.rewards["reward"], 1.0)
        self.assertEqual(trajectory[-1]["role"], "tool")
        self.assertIn(SUBMIT_MARKER, trajectory[-1]["content"])
        self.assertFalse(usage["hit_lm_call_cap"])
        self.assertGreater(context.n_input_tokens, 0)
        self.assertGreater(context.n_output_tokens, 0)
        self.assertEqual(context.n_input_tokens, usage["prompt_tokens"])
        self.assertTrue((paths.agent_dir / "trajectory.ctx.json").is_file())


if __name__ == "__main__":
    os.environ["CLM_RUN_QWEN_TEST"] = "1"
    logging.basicConfig(format="%(message)s")
    logging.getLogger("clm_harness.walkthrough").setLevel(logging.DEBUG)
    unittest.main()
