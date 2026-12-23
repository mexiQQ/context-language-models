# Benchmark 运行入口

使用仓库 `.venv`、Docker 和本地 `http://127.0.0.1:8000/v1` 的 Qwen3.6-27B。
如模型服务未启动，先执行 `bash local_ops/qwen36/start.sh`。
日志直接显示在终端；Harbor 将配置、评分和轨迹保存在
`runtime/benchmarks/<benchmark>/<运行时间>/`。这些产物不纳入 Git。

| 入口 | 配置 | 数据准备状态 |
|---|---|---|
| `bash scripts/bash/run_tblite.sh` | `configs/tblite.yaml` | 自动下载固定提交的 100 个任务 |
| `bash scripts/bash/run_tb21.sh` | `configs/tb21.yaml` | 固定上游提交，排除 4 个任务后运行 85 题子集 |
| `bash scripts/bash/run_bcp.sh` | `configs/bcp.yaml` | 需提供 830 个已适配的 Harbor 任务及检索、评分环境 |
| `bash scripts/bash/run_edgebench.sh` | `configs/edgebench.yaml` | 需提供论文 10 个任务的 Harbor 适配器和 judge |

BCP 和 EdgeBench 的任务路径在各自 YAML 的 `datasets[0].path` 中填写；相对路径以仓库根目录为基准。
入口会检查任务目录；目录检查通过不代表检索服务或 judge 已通过端到端验证。
本地任务的具体版本由提供的目录决定，应保存其来源和提交版本，不能称为已固定的论文任务版本。

## TB2.1 子集

`configs/tb21.yaml` 通过 Harbor 的 `exclude_task_names` 排除 `crack-7z-hash`、
`feal-differential-cryptanalysis`、`feal-linear-cryptanalysis` 和 `password-recovery`。
固定的上游提交包含 89 个任务，筛选后评测 85 个；结果保存在 `runtime/benchmarks/tb21-subset/`。
论文评测完整 89 题，因此本子集成绩不能直接作为论文完整 TB2.1 的复现结果。
这里固定的提交是当前核对过的版本，未确认与论文当时使用的任务版本完全相同。

使用本地 Qwen，开启 thinking（沿用服务端模板默认值），上下文预算 32000、每次输出上限 4096、
最多 64 个任务步骤、单条命令上限 180 秒，任务总时限为原任务配置的 4 倍。

## BCP 任务环境要求

- 使用 BrowseComp-Plus 固定语料，提供模型可通过 Bash 使用的检索和文档读取命令，并在任务说明中介绍它们。
- 对齐论文时，搜索返回 top 10、每条 snippet 上限 512 tokens，文档读取上限 8192 tokens。
- verifier 使用论文指定的 Qwen3.5-27B、temperature 0 和 BrowseComp-Plus 评分模板。它是独立于作答模型的评分模型。
- 评分模型的地址和凭据应按任务适配器的接口配置；本配置没有替换成当前 Qwen3.6-27B，也没有把作答 API key 当作评分配置。
- 标准答案和隐藏评分文件应只供 verifier 使用。

当前公开 Harbor BCP 任务有外部索引挂载、占位搜索设置、不同的默认评分流程，不能仅下载后就视为论文环境。
本入口因此要求已准备好的任务目录，没有自动下载并启用该适配器。
上游现已提供独立的 [BCP 复现工具](../clm/clm_harness/deep_research_tools/browsecomp_plus/README.md)，
包含数据准备、检索和评分入口；本目录的 BCP 脚本仍使用 Harbor 任务目录接口。
预算沿用本仓库发布配置的 28672（有效阈值 26624）；论文写的 23560 与其有差异，尚未对齐。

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
