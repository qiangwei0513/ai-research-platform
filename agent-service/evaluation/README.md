# 固定资料上的单 Agent 与多 Agent 对比

在 `agent-service` 下执行命令。使用项目已有的 `OPENAI_API_KEY`、`OPENAI_BASE_URL` 和 `RESEARCH_MODEL`，也可以用 `--model` 指定实际部署的模型。默认走 OpenAI 兼容的 Chat Completions 接口。需要支持函数调用和结构化输出，运行前应先验证一组配对样本。本地 Ollama 可设置 `OPENAI_BASE_URL=http://127.0.0.1:11434/v1` 和非空占位密钥。示例命令使用已由 `uv sync --locked` 安装的环境。

```sh
.venv/bin/python -m evaluation.run --data ../eval --out ../eval/results/course --repeats 2
.venv/bin/python -m evaluation.score --data ../eval --run ../eval/results/course --out ../eval/results/course/observed.json
.venv/bin/python -m evaluation.blind --data ../eval --run ../eval/results/course --out ../eval/results/course-packet
# 两位评阅者独立填写 course-packet 各自的 CSV，再生成含人工评阅的对比结果。
.venv/bin/python -m evaluation.score --data ../eval --run ../eval/results/course --out ../eval/results/course/scores.json \
  --rater ../eval/results/course-packet/rater1.csv --rater ../eval/results/course-packet/rater2.csv
.venv/bin/python -m unittest -v evaluation.test_evaluation evaluation.test_sdk
```

## 实验条件

* 生成器只打开 `cases.jsonl` 和 `corpus.jsonl`。盲评时另读 `gold.jsonl`。每道题单独检索其固定文档，检索器用中文单字与二元组、英文/数字词的重叠评分，标题权重为正文的两倍。只返回正分结果，分数相同时按文档 ID 升序，每次至多 3 条。两组文档可见范围相同。由于检索词由各组自行决定，实际返回的片段可以不同。
* 多 Agent 组运行生产代码 `run_research_workflow(question)`，包含规划、检索与写作。单 Agent 组由同一角色在一段上下文中自主多轮检索和写作。检索阶段只启用工具，定稿阶段保留全部工具消息并切换到结构化输出，避免部分兼容端点无法在同一轮兼顾工具选择与报告格式。两组都用 `ReportDraft`、`prepare_sources` 与 `render_report`。同一个模型 ID、同一检测标准，每次检索至多 3 篇，每份报告至多 3 次检索，每个片段最多 900 字符。实验不开人工审批。
* 两组共用附加提示，要求每节一至两句、具体且避免重复，建议每节不超过 120 个汉字；原文保存在 manifest 的 report_instruction 中。两组默认同样有 300 秒端到端限时、12 次逻辑模型调用上限（SDK 钩子计数，不含 HTTP 重试）和每次模型调用 1024 个输出 token 上限。这些是相同的上限，实际消耗可以不同。多 Agent 保留生产流程的各阶段较短超时。不能据此声称两组实际 token 相等。
* `--parallel 1` 可避免两个试次争用模型，优先用于延迟测量。批次按 `--seed` 打乱题目和组别顺序，此参数只控制运行顺序。模型本身的结果可能波动。建议报告重复数、模型标识、资源上限、失败与适用范围。冻结资料集适合检验课程调研任务，不代表一般网页搜索表现。
* 每完成一个试次，立即向 `raw.jsonl` 写入报告、状态、阶段细节、检索命中与资源消耗。记录远端用量不全时，token 汇总保持未知。`usage.search_calls` 属于生产网络搜索遥测，本地检索应看 `search_queries`。令牌计数仅在供应商提供完整用量时参与均值。
* `manifest.json` 记录生成代码和数据的 SHA-256、SDK 版本及配置。在相同参数、代码和输入条件下追加 `--resume`，会保留已完成试次（包括失败），补跑剩余项。做小样可重复提供 `--case <ID>`；独立小样要使用不同输出目录。

## 评分口径

盲评文件夹只包含匿名报告、材料与必答点、评分规则、两份评分模板。分组映射留在运行目录的 `blind-key.jsonl`，不要交给评阅者。盲评者应只看匿名文件，工具不能验证人员身份或独立性。导出时会检查两组是否完成全部配对尝试，失败也有记录。人工评分前可单用 `evaluation.score` 查看成本、耗时和完成率。

每个已完成试次先跨评阅者取平均，然后在每题、每组内跨重复取平均，最后每题等权。报告失败时覆盖率计 0，支持率无定义。覆盖率是具有正确表述及引用支持的必答点占比。支持率是已获所在节所引材料支持的可核验事实主张占比，无可核验主张时不计。无足够资料却下定论会影响相应的必答点与事实支持率。评阅表中可以记录错误引文、不确定性的处理和分歧。胜/平/负根据同一题两组平均覆盖率比较，小样本不宜外推。代码不会将“来源链接存在”自动计为“引文支持结论”。

输出 `arms` 是每组指标，`per_case` 是逐题指标。每组的 `completion` 是完成率，`seconds` 是包含失败的平均耗时，`tokens` 仅统计完整用量记录，`coverage_all` 包含失败试次，`support_completed` 只统计生成了报告且可评分的事实主张。当某组没有成功报告或没有可核验主张时，相应支持率为 null。denominators 给出各组成功数、有完整 token 记录的试次和题数，以及有可评分主张的试次和题数，便于核对均值覆盖范围。成本若以 token 表示，只使用 usage_complete 为真的观测，不代表供应商账单。不同口径应分别报告。
