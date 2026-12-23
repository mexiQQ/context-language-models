# Benchmark 运行入口

使用仓库 `.venv` 和本地 `http://127.0.0.1:8000/v1` 的 Qwen3.6-27B。
TBLite、TB2.1 和当前 EdgeBench 入口使用 Harbor / Docker；BCP 直接使用上游本地 runner。
如模型服务未启动，先执行 `bash local_ops/qwen36/start.sh`。
日志直接显示在终端；Harbor 结果保存在 `runtime/benchmarks/<benchmark>/<运行时间>/`，
BCP 结果保存在 `runtime/benchmarks/bcp/`。这些产物不纳入 Git。

| 入口 | 配置 | 数据准备状态 |
|---|---|---|
| `bash scripts/bash/run_tblite.sh` | `configs/tblite.yaml` | 自动下载固定提交的 100 个任务 |
| `bash scripts/bash/run_tb21.sh` | `configs/tb21.yaml` | 固定上游提交，排除 4 个任务后运行 85 题子集 |
| `bash scripts/bash/run_bcp.sh run` | `configs/bcp.yaml` | 上游本地流程；先 prepare 数据并启动 search，作答后单独 grade |
| `bash scripts/bash/run_edgebench.sh` | `configs/edgebench.yaml` | 需提供论文 10 个任务的 Harbor 适配器和 judge |

所有相对路径以仓库根目录为基准。EdgeBench 的任务路径在 YAML 的 `datasets[0].path` 中填写；
入口会检查任务目录，但仍需验证 judge，并记录本地适配器的来源和版本。

## TB2.1 子集

`configs/tb21.yaml` 通过 Harbor 的 `exclude_task_names` 排除 `crack-7z-hash`、
`feal-differential-cryptanalysis`、`feal-linear-cryptanalysis` 和 `password-recovery`。
固定的上游提交包含 89 个任务，筛选后评测 85 个；结果保存在 `runtime/benchmarks/tb21-subset/`。
论文评测完整 89 题，因此本子集成绩不能直接作为论文完整 TB2.1 的复现结果。
这里固定的提交是当前核对过的版本，未确认与论文当时使用的任务版本完全相同。

使用本地 Qwen，开启 thinking（沿用服务端模板默认值），上下文预算 32000、每次输出上限 4096、
最多 64 个任务步骤、单条命令上限 180 秒，任务总时限为原任务配置的 4 倍。

## BCP 本地流程

直接调用上游 [BCP 复现工具](../clm/clm_harness/deep_research_tools/browsecomp_plus/README.md)。
Agent 参数来自上游 `PAPER_AGENT_KWARGS`；YAML 只配置各入口的 CLI 参数、本地路径和服务地址。
与上游保持相同的数据准备、检索、任务执行和评分逻辑。
模型的 Bash 命令在主机的逐题工作目录执行，使用启动用户的权限。

先准备检索环境（当前 `.venv` 已有作答、数据准备和评分依赖）：

```bash
uv venv --python .venv/bin/python runtime/venvs/bcp-search
uv pip install --python runtime/venvs/bcp-search/bin/python faiss-cpu sentence-transformers torch pyarrow numpy
bash scripts/bash/run_bcp.sh prepare
```

`prepare` 使用上游固定版本下载 830 道题、语料和索引（约 3.4 GB）。
检索服务首次启动还需下载 Qwen3-Embedding-8B，GPU 上约需 16 GB 显存。
配置暂选 GPU 2，运行前确认该卡空闲；也可修改 `search.device` 或使用已有检索服务地址。

在两个终端中分别启动检索和评测，日志直接显示在终端：

```bash
# 终端 1：保持检索服务运行；结束后 Ctrl-C 停止。
bash scripts/bash/run_bcp.sh search

# 终端 2：先试 1 题，再运行全部；默认跳过已有结果。
bash scripts/bash/run_bcp.sh run --limit 1
bash scripts/bash/run_bcp.sh run
```

评测结束后，按上游说明另外启动 Qwen3.5-27B judge，核对 YAML 的 `grade` 服务地址和模型名，然后执行：

```bash
bash scripts/bash/run_bcp.sh grade
```

每个阶段都可追加上游 CLI 参数，例如 `prepare --help`、`run --qid-file <题号文件>`。
对任务子集评分时，`grade` 也需传入同一个 `--qid-file`；默认分母为完整 830 题。
按上游逻辑，已有结果（包括失败结果）会被跳过；需要重跑时指定题号并加 `--force`。

结果位于 `runtime/benchmarks/bcp/results/strict/`，轨迹和上下文快照位于 `traj/<题号>/`，
工作目录位于 `work/`，评分汇总位于 `eval/summary.json`。沿用上游关闭 `emit_ctx_trajectory` 的默认值，
仍保留普通轨迹和快照，但不生成 `trajectory.ctx.json` 及其 FLOPs 汇总。
预算沿用上游的 28672（有效阈值 26624）；论文写的 23560 与其仍有差异。
精确模板预算计数、`preserve_thinking` 都保持上游默认关闭。
当前继续使用本地 vLLM 服务；上游 BCP 示例使用未设置 reasoning parser 的 SGLang，因此不能称为完全相同的服务配置。

## EdgeBench 任务环境要求

上游使用 SForge；需要先适配为 Harbor 的 `task.toml`、`instruction.md`、`environment/` 和 `tests/`。
适配器须提供 `edgebench-submit`、评分历史、定时提交以及独立 judge，最终评分取最佳提交与最终状态评分的较高值。
每个任务的 `[environment].network_mode` 应为 `"no-network"`；运行入口会检查这一点。
模型 API 请求在主机上执行，因此不需要向任务容器开放互联网。

配置选择论文的 10 个任务，每题重复 3 次，每次上限 12 小时，默认串行，最多 360 小时任务运行时间。
这是单 Agent 设置；上游现已支持可选 subagent，但本配置没有启用。

参考：[CLM 论文附录 E](https://arxiv.org/html/2609.37725#A5)、
[BrowseComp-Plus](https://github.com/texttron/BrowseComp-Plus)、
[EdgeBench / SForge](https://github.com/ByteDance-Seed/EdgeBench)。
