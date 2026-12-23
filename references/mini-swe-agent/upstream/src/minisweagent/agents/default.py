"""Basic agent class. See https://mini-swe-agent.com/latest/advanced/control_flow/ for visual explanation
or https://minimal-agent.com for a tutorial on the basic building principles.
"""

import json
import logging
import time
import traceback
from pathlib import Path

from jinja2 import StrictUndefined, Template
from pydantic import BaseModel

from minisweagent import Environment, Model, __version__
from minisweagent.exceptions import FormatError, InterruptAgentFlow, LimitsExceeded, TimeExceeded
from minisweagent.utils.serialize import recursive_merge


# 阅读顺序：方法的定义顺序不是执行顺序。以一次新建 Agent 后的正常运行为例：
#   __init__（创建对象）→ run（传入任务，启动循环）
#   ├─ 初始化：_render_template → get_template_vars，分别渲染 system 和 user，再用 add_messages 追加
#   └─ 每轮循环：
#      1. step → query → model.query → add_messages（记录 assistant 的决定）
#      2. step → execute_actions → env.execute（逐个执行动作）
#         → get_template_vars → model.format_observation_messages → add_messages（记录执行结果）
#      3. run 的 finally → save → serialize（生成轨迹，按需写盘）
#      4. run 检查最后一条消息：角色为 exit 则结束，否则回到第 1 步。
# 提交和超限会中断正常步骤，直接进入 run 的异常分支；不一定会产生工具结果。

# 这是配置的字段定义和默认值。实际值由创建 Agent 时传入的配置决定。
class AgentConfig(BaseModel):
    """Check the config files in minisweagent/config for example settings."""

    # 前两个模板分别生成行为规则和具体任务；任务文本通过 {{task}} 填入后者。
    system_template: str
    """Template for the system message (the first message)."""
    instance_template: str
    """Template for the first user message specifying the task (the second message overall)."""
    # 下面四项限制设为 0 表示关闭对应检查。step_limit 按模型调用次数计，不按命令条数计。
    step_limit: int = 0
    """Maximum number of steps the agent can take."""
    cost_limit: float = 3.0
    """Stop agent after exceeding (!) this cost."""
    wall_time_limit_seconds: int = 0
    """Stop agent after this many seconds of wall-clock time. 0 means no limit."""
    max_consecutive_format_errors: int = 3
    """Exit after this many format errors in a row (0 = no limit)."""
    output_path: Path | None = None
    """Save the trajectory to this path."""


class DefaultAgent:
    def __init__(self, model: Model, env: Environment, *, config_class: type = AgentConfig, **kwargs):
        """See the `AgentConfig` class for permitted keyword arguments."""
        # 创建 Agent 时只初始化状态，不开始推理。model 负责生成和解析动作，env 负责执行动作。
        self.config = config_class(**kwargs)
        # 跟踪这个列表就能看懂主循环：它既是下一次查询的输入，也是最终轨迹的消息来源。
        self.messages: list[dict] = []
        self.model = model
        self.env = env
        self.extra_template_vars = {}
        self.logger = logging.getLogger("agent")
        self.cost = 0.0
        self.n_calls = 0
        self.n_consecutive_format_errors = 0
        # 计时从构造对象开始。再次调用同一对象的 run 不会重置计时、累计费用或调用次数。
        self._start_time = time.time()

    def get_template_vars(self, **kwargs) -> dict:
        # 汇总模板可引用的变量，而不是把所有变量都发给模型。嵌套字典递归合并，同名值以后者为准。
        # 例如 {{task}} 来自 run 写入的 extra_template_vars，{{system}} 可由环境提供。
        return recursive_merge(
            self.config.model_dump(),
            self.env.get_template_vars(),
            self.model.get_template_vars(),
            {
                "n_model_calls": self.n_calls,
                "model_cost": self.cost,
                "elapsed_seconds": int(time.time() - self._start_time),
            },
            self.extra_template_vars,
            kwargs,
        )

    def _render_template(self, template: str) -> str:
        # 把一份 Jinja 模板渲染成消息正文。直接引用未定义的变量会报错，避免把缺失的任务当成空串。
        return Template(template, undefined=StrictUndefined).render(**self.get_template_vars())

    def add_messages(self, *messages: dict) -> list[dict]:
        # 只在历史末尾追加；返回的是本次新增的消息，不是全部历史。
        # 对照 CLM：这里没有把旧消息映射到文件、再用编辑结果替换历史的步骤。
        self.logger.debug(messages)  # set log level to debug to see
        self.messages.extend(messages)
        return list(messages)

    def handle_uncaught_exception(self, e: Exception) -> list[dict]:
        # 将意外异常及堆栈记入 exit 消息，便于从轨迹定位故障。run 之后仍会向调用方抛出原异常。
        return self.add_messages(
            self.model.format_message(
                role="exit",
                content=str(e),
                extra={
                    "exit_status": type(e).__name__,
                    "submission": "",
                    "exception_str": str(e),
                    "traceback": traceback.format_exc(),
                },
            )
        )

    def run(self, task: str = "", **kwargs) -> dict:
        """Run step() until agent is finished. Returns dictionary with exit_status, submission keys."""
        # 任务入口：把题目绑定到模板变量，清空旧消息，再按 system、user 的顺序放入初始上下文。
        self.extra_template_vars |= {"task": task, **kwargs}
        self.messages = []
        self.add_messages(
            self.model.format_message(role="system", content=self._render_template(self.config.system_template)),
            self.model.format_message(role="user", content=self._render_template(self.config.instance_template)),
        )
        # 正常一轮结束后，历史从 [system, user] 变为 [system, user, assistant, 工具结果…]。
        # 下一轮直接使用更新后的历史，不会重新渲染最初的两条消息。
        while True:
            try:
                self.step()
                self.n_consecutive_format_errors = 0  # reset on any clean step
            except FormatError as e:
                # 模型已生成回复，但动作解析失败。先补记费用，再把错误反馈交给模型纠正。
                # 连续出错达到阈值时再追加 exit；一次正常完成的 step 会清零连续错误计数。
                # The call was billed before parsing failed, so query() never got to charge it.
                self.cost += e.messages[0].get("extra", {}).get("cost", 0.0)
                self.n_consecutive_format_errors += 1
                if 0 < self.config.max_consecutive_format_errors <= self.n_consecutive_format_errors:
                    self.add_messages(
                        *e.messages,
                        {
                            "role": "exit",
                            "content": "RepeatedFormatError",
                            "extra": {"exit_status": "RepeatedFormatError", "submission": ""},
                        },
                    )
                else:
                    self.add_messages(*e.messages)
            except InterruptAgentFlow as e:
                # 这是预期的控制流。提交（Submitted）或超限等异常把消息带回这里。
                # 不在这里直接 break：是否结束取决于追加后的最后一条消息是不是 exit。
                self.add_messages(*e.messages)
            except Exception as e:
                # 与提交不同，意外故障需要让外层调用方也知道；重新抛出前仍会执行 finally。
                self.handle_uncaught_exception(e)
                raise
            finally:
                # 每轮都保存一次当前轨迹，包括正常执行、格式错误和提交退出的轮次。
                self.save(self.config.output_path)
            if self.messages[-1].get("role") == "exit":
                break
        # 正常退出时只返回最后一条消息的元数据（如退出原因、提交内容），而不是整个消息列表。
        return self.messages[-1].get("extra", {})

    def step(self) -> list[dict]:
        """Query the LM, execute actions."""
        # Python 先计算内层的 self.query()，再把返回的 assistant 消息交给 execute_actions。
        # 一次 step 查询一次模型，但这条回复可以包含多个动作。返回值是本轮新增的观察消息。
        return self.execute_actions(self.query())

    def query(self) -> dict:
        """Query the model and return model messages. Override to add hooks."""
        # 发起下一次查询前才检查预算。例如上一次调用使费用达到上限，本次就不再请求模型。
        if 0 < self.config.step_limit <= self.n_calls or 0 < self.config.cost_limit <= self.cost:
            raise LimitsExceeded(
                {
                    "role": "exit",
                    "content": "LimitsExceeded",
                    "extra": {"exit_status": "LimitsExceeded", "submission": ""},
                }
            )
        # 这里检查累计运行时间，不会强行中断已经在执行的命令或模型请求。
        if 0 < self.config.wall_time_limit_seconds <= int(time.time() - self._start_time):
            raise TimeExceeded(
                {
                    "role": "exit",
                    "content": "TimeExceeded",
                    "extra": {"exit_status": "TimeExceeded", "submission": ""},
                }
            )
        # 调用前计数，因此即使返回内容格式错误，这次尝试也占用调用额度。
        self.n_calls += 1
        message = self.model.query(self.messages)
        self.cost += message.get("extra", {}).get("cost", 0.0)
        # 注意顺序：先把 assistant 消息写入历史，随后 step 才会执行其中的动作。
        self.add_messages(message)
        return message

    def execute_actions(self, message: dict) -> list[dict]:
        """Execute actions in message, add observation messages, return them."""
        # 模型适配器已把动作解析到 extra.actions，例如 [{"command": "ls -la"}]。
        # 环境按顺序执行；若其中一个动作触发 Submitted，剩余动作和下方的结果格式化都会跳过。
        outputs = [self.env.execute(action) for action in message.get("extra", {}).get("actions", [])]
        # 原始输出（如退出码、stdout）还不是对话消息。由模型适配器按协议格式化后再追加。
        return self.add_messages(*self.model.format_observation_messages(message, outputs, self.get_template_vars()))

    def serialize(self, *extra_dicts) -> dict:
        """Serialize agent state to a json-compatible nested dictionary for saving."""
        # 将配置、费用、调用次数、退出信息和消息历史组织成轨迹字典，不写文件。
        # 运行中也会调用此方法；若最后一条还不是退出消息，退出状态和提交内容通常为空。
        last_message = self.messages[-1] if self.messages else {}
        last_extra = last_message.get("extra", {})
        agent_data = {
            "info": {
                "model_stats": {
                    "instance_cost": self.cost,
                    "api_calls": self.n_calls,
                },
                "config": {
                    "agent": self.config.model_dump(mode="json"),
                    "agent_type": f"{self.__class__.__module__}.{self.__class__.__name__}",
                },
                "mini_version": __version__,
                "exit_status": last_extra.get("exit_status", ""),
                "submission": last_extra.get("submission", ""),
            },
            "messages": self.messages,
            "trajectory_format": "mini-swe-agent-1.1",
        }
        # 补充模型和环境各自的记录，最后合并调用方提供的额外字段。
        return recursive_merge(agent_data, self.model.serialize(), self.env.serialize(), *extra_dicts)

    def save(self, path: Path | None, *extra_dicts) -> dict:
        """Save the trajectory of the agent to a file if path is given. Returns full serialized data.
        You can pass additional dictionaries with extra data to be (recursively) merged into the output data.
        """
        # 无论有没有路径都返回轨迹字典。有路径时覆盖写入完整 JSON，而非逐轮追加到文件末尾。
        data = self.serialize(*extra_dicts)
        if path:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(data, indent=2))
        return data
