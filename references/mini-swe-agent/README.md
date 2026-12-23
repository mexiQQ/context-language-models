# mini-swe-agent 与 CLM 源码对照

[upstream/](./upstream/) 是 mini-swe-agent **2.4.6** 的完整源码快照，固定在 [04d809ce](https://github.com/SWE-agent/mini-swe-agent/tree/04d809ceab9df28f9adaed044884180159172930)，不含 Git 历史。[default.py](./upstream/src/minisweagent/agents/default.py) 在上游代码基础上增加了中文阅读注释，执行逻辑未改。这里只做源码对照，不需要安装或启动 mini-swe-agent。

## 从一轮 Agent Loop 开始

先看 [最小启动示例](./upstream/src/minisweagent/run/hello_world.py#L32) 如何把 Agent、Model 和 Environment 组合起来，再打开 [上游控制流图](./upstream/docs/advanced/control_flow.md)。下面按默认 Agent 的 Bash 工具调用路径对照，环境以 LocalEnvironment 为例。

| 关注点 | mini-swe-agent | CLM |
| --- | --- | --- |
| 谁把任务填入第一条 user 消息？ | [DefaultAgent.run](./upstream/src/minisweagent/agents/default.py#L111) | [ClmAgent.run](../../clm/clm_harness/clm_agent/harness.py#L477) |
| 每轮从哪里开始？ | [step：先 query，再 execute_actions](./upstream/src/minisweagent/agents/default.py#L159) | [主循环：发送前先检查上下文预算](../../clm/clm_harness/clm_agent/harness.py#L555) |
| 如何调用模型？ | [LitellmModel.query](./upstream/src/minisweagent/models/litellm_model.py#L81) | [_query_with_retry](../../clm/clm_harness/clm_agent/harness.py#L851) |
| 一轮能处理多少个工具调用？ | [解析多次调用](./upstream/src/minisweagent/models/utils/actions_toolcall.py#L30)，[逐个执行](./upstream/src/minisweagent/agents/default.py#L193) | [只取第一个调用](../../clm/clm_harness/clm_agent/harness.py#L148) |
| Bash 命令在哪里执行？ | [LocalEnvironment.execute](./upstream/src/minisweagent/environments/local.py#L24) | [ContextEnv.step：写镜像、执行命令、读回镜像](../../clm/clm_harness/context_env/env.py#L182) |
| 下一轮能看到哪些历史？ | [add_messages：追加消息](./upstream/src/minisweagent/agents/default.py#L89) | [接受编辑后原地替换历史](../../clm/clm_harness/context_env/env.py#L284)，[再追加本轮调用和结果](../../clm/clm_harness/clm_agent/harness.py#L699) |
| 如何识别提交？ | [检查输出首行和退出码，抛出 Submitted](./upstream/src/minisweagent/environments/local.py#L45)，[循环读到 exit 后退出](./upstream/src/minisweagent/agents/default.py#L143) | [检查结束策略、独立命令、退出码和输出标记](../../clm/clm_harness/clm_agent/harness.py#L928) |

**最值得跟踪的是写入消息的顺序。** mini-swe-agent 在 [query 返回前](./upstream/src/minisweagent/agents/default.py#L190) 就追加了 assistant 消息。CLM 则先把本轮消息作为 [pending 参数](../../clm/clm_harness/clm_agent/harness.py#L689) 传入：镜像只包含之前的可编辑历史，当前命令不会在执行时把自己删掉。

## Prompt 对照

逐段阅读：[默认版中英对照](./default.zh.md) · [工具调用版中英对照](./mini.zh.md)。译文仅保存在 Markdown 文档中，两个 YAML 配置仍为上游英文原文。

下方两份 YAML 与快照中的 [config/](./upstream/src/minisweagent/config/) 原文一致。CLM 的 [NOTICE](../../NOTICE) 说明终端任务提示词改编自上游默认配置，但没有指定当时的提交。

- [default.yaml](./default.yaml)（[上游原文](https://github.com/SWE-agent/mini-swe-agent/blob/04d809ceab9df28f9adaed044884180159172930/src/minisweagent/config/default.yaml)）：先看 `agent.instance_template`，与 CLM 的 [terminal_agent_tasks.yaml](../../clm/clm_harness/task_templates/terminal_agent_tasks.yaml) 对照工作流、提交命令和 Shell 状态。再看 `agent.system_template` 中的 Bash 代码块格式。
- [mini.yaml](./mini.yaml)（[上游原文](https://github.com/SWE-agent/mini-swe-agent/blob/04d809ceab9df28f9adaed044884180159172930/src/minisweagent/config/mini.yaml)）：使用 Bash 工具调用。动作格式要求主要在 `agent.instance_template`，适合与 CLM 的 [prompts.yaml](../../clm/clm_harness/clm_agent/prompts.yaml) 对照。CLM 还在系统提示词中加入了上下文镜像编辑规则。

上游文件采用 [MIT 许可证](./LICENSE.md)。

维护快照时注意：上游的忽略规则匹配两份已随快照导出的测试数据（[github_issue.traj.json](./upstream/tests/test_data/github_issue.traj.json)、[local.traj.json](./upstream/tests/test_data/local.traj.json)）。若要将完整快照纳入 Git，需对这两个文件单独使用 `git add -f`。
