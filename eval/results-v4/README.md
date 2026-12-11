# L 题四臂实验的复现与评分

本目录保留一次固定题集实验的记录。目标和预算见[实验前约定](实验约定.md)。下列命令在含有冻结提交历史的项目根目录执行。复现时另选新目录，保留首次实验的数据。一个新目录下会产生新的匿名编号，来自其他批次的评分表不能混用。

| 批次目录 | 评分字段 | 系统 |
| --- | --- | --- |
| `legacy/` | `single`、`legacy_multi` | 原单 Agent、v3 多 Agent |
| `team/` | `strong_single`、`new_multi` | 增强单 Agent、v4 多 Agent |

## 核对并复现生成

脚本读取本目录的 `experiment-versions.json`。其中 `legacy_commit`、`team_commit`、`data_commit` 分别固定旧版代码、新版代码与 L 题资料。只核对 Git 对象与依赖锁可运行第一条命令，无需模型、网络或评分表。

```bash
bash scripts/run_v4_comparison.sh check
bash scripts/run_v4_comparison.sh generate /tmp/topic14-v4-rerun
```

生成需要 Bash、Git、tar、Python 3、uv，以及已经启动并装有 `qwen3:4b-instruct-2507-q4_K_M` 的 Ollama。默认地址为 `http://127.0.0.1:11434/v1`，兼容 API 的本机地址也可通过 `OPENAI_BASE_URL` 指定。脚本通过 Ollama 的 `/api/tags` 和 `/api/version` 读取权重摘要与服务版本，保存到复现目录的 `model-environment.json`。可把摘要与首次运行的环境记录比对。uv 如无本地依赖缓存，首次安装需要联网。

脚本用 `git archive` 分别提取两版生成代码及同一版题目材料。两版须有相同的 `uv.lock`，并共用按该锁安装的 Python 环境。生成时资料目录只含 `cases.jsonl` 和 `corpus.jsonl`。两批次顺序执行，每系统每题一次，每次至多 12 个逻辑模型调用，每个调用最多输出 1,024 个 token，限时 300 秒。固定检索器每题最多查三次，每次最多返回三条材料。并发为一。种子 20261211 控制题目与组别的运行顺序，模型采样没有固定种子，因此逐字输出、计时及覆盖率可能变化。

## 匿名评阅与复算

四臂生成结束后，脚本才提取金标并制作 `pack/`。两位评阅者各自只接收 `pack/public/`，阅读其中的匿名报告、参考材料、必答点和评分说明，独立填写一份 CSV。不向评阅者提供 `pack/private/`、原始运行目录、另一人的评分表或揭盲结果。只有成功交付的报告需要填写。将两份完成的表另存为下例中的文件，保留空白表供复核。

```bash
RUN=/tmp/topic14-v4-rerun
bash scripts/run_v4_comparison.sh score "$RUN" "$RUN/ratings/a.csv" "$RUN/ratings/b.csv"
```

评分命令按此次运行保存的三个提交提取评分器和资料，校验封包指纹、题目材料、匿名编号及评分完整性，全程不调用模型。它会写出各系统原始汇总 `scores.json`、配对审计 `paired-summary.json` 和便于阅读的 `paired-summary.md`。已有同名文件时脚本会退出。要独立复算一个已评分的包，可在末尾指定尚不存在的输出目录。

```bash
bash scripts/run_v4_comparison.sh score "$RUN" "$RUN/ratings/a.csv" "$RUN/ratings/b.csv" /tmp/topic14-v4-rescore
```

## 怎样读数字

- **主要指标**为有据必答点覆盖率。答案和所在节引用均能支撑某个必答点，该点才计分。每份报告先平均两份评分，然后每题等权。失败试次覆盖率为零，仍占该系统的一个交付机会。
- **配对差值**为同一道题上 v4 多 Agent 的覆盖率减去相应对照，再在全部题上取平均，单位为百分点。胜平负按题计数。JSON 保留未格式化的差值，Markdown 表显示两位小数。
- **预设门槛**要求 v4 对原单 Agent、增强单 Agent 的覆盖率均至少提高 10 个百分点，且交付数均不低于相应对照。与 v3 的比较单列。达到这项工程目标本身不提供统计显著性结论。
- **描述性区间**采用配对分层重抽样。每次在各题型内按原有题数有放回抽题，同一题的四臂数据一起移动。全题平均差的描述性 95% 区间默认用 10,000 次抽样、随机种子 20261211。它仅反映这套小型固定题集内的波动。三个题型各自的平均覆盖率和差值另表展示。
- **支持率与花费**可在 `scores.json` 的 `arms` 和 `denominators` 中对照查看。`support_completed` 只纳入含可核验事实主张的报告，和覆盖率的分母不同。`seconds`、`searches`、`model_calls` 描述实际开销。`tokens` 只汇总完整记录的用量，未知值没有记为零，须同时查看 `attempts_with_complete_tokens`。各臂的相同上限允许实际开销不同。

单独检查汇总器选项可运行 `python3 scripts/v4_paired_summary.py --help`。对一份既有评分作敏感性分析时，将结果写入另一个目录，并保留使用的随机种子和抽样次数。

## 打开成品与诊断

[独立实验报告](../../docs/topic14/v4-独立实验.md)和[逐题离线阅读页](../../docs/topic14/v4-四组报告对照.html)供审核用。[首次运行环境](experiment-versions.json)记录模型权重摘要、机器、上下文及冻结提交。可在仓库根目录用 `python3 scripts/audit_v4_sources.py` 复算[引文所需文档的检索情况](retrieval-audit.json)。它只衡量检索是否返回必需文档。是否理解材料、答全问项和正确引用，仍以独立评分为准。

同一工作区既有实验的重算命令如下。最后一个参数请使用尚不存在的目录。

```bash
bash scripts/run_v4_comparison.sh score eval/results-v4 \
  eval/results-v4/ratings/a.csv eval/results-v4/ratings/b.csv /tmp/topic14-v4-rescore
```
