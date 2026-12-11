# Python Agent 阅读索引

启动与模型配置见[项目 README](../README.md#本地启动完整功能)。程序从 `main.py` 进入，普通问答与完整研究复用底层工具。

## 主流程

```text
POST /research                      POST /research/review（Go 的审批阶段入口）
  └─ 请求 ID、执行槽与用量               ├─ plan → 待审计划 → Go 持久化并暂停
       ├─ chat → Research Assistant    └─ resume → 以用户批准的计划继续
       └─ research → Planner 生成计划                  │
                          ↓                          │
                     按计划进行并行检索 ←──────────────┘
                          ↓
                     按 URL 合并与编号
                          ↓
                     Evidence Analyst 核对原始片段
                          ↓
                     Writer 撰写 → Factual Editor 复核 → 渲染报告
                          ↓
                     JSON 或面向 Worker 的 NDJSON 进度与结果
```

深入研究的四个模型角色是 Planner、Evidence Analyst、Writer、Factual Editor。检索程序执行计划中确定的词，证据分析位于已有的 `search` 进度阶段。「协作记录」可查看各角色的消息头，「参考来源」可以按写作编号核对原文。完整的写作流程、消息版本和失败边界见[研究写作与消息协议](../docs/agent-protocol.md)，人工介入见[审批流程](../docs/human-review.md)。

| 文件 | 职责与阅读重点 |
| --- | --- |
| [main.py](main.py) | FastAPI 输入、模式和审批阶段分发、错误映射、断连取消 |
| [research/research_agent.py](research/research_agent.py)、[research/tools.py](research/tools.py) | 普通问答 Agent 与笔记、搜索等工具 |
| [research/schemas.py](research/schemas.py)、[research/evidence_types.py](research/evidence_types.py) | 研究计划、来源、报告与证据摘录的结构 |
| [research/workflow.py](research/workflow.py)、[research/protocol.py](research/protocol.py) | 三个阶段的状态、带版本的交接、人工审批后恢复 |
| [research/planner_agent.py](research/planner_agent.py) | 研究目标与 2～3 项互补查询 |
| [research/searcher.py](research/searcher.py)、[research/search_agent.py](research/search_agent.py) | 并行调度、直接执行查询、保留真实片段和分支状态 |
| [research/source_merge.py](research/source_merge.py)、[research/web_search.py](research/web_search.py) | 合并同 URL 的来源，管理 Tavily 调用、重试与预算 |
| [research/evidence_agent.py](research/evidence_agent.py) | 提取待答事项、逐来源核实原句、超时或未匹配时保留有界原文 |
| [research/numeric_evidence.py](research/numeric_evidence.py)、[research/writer_agent.py](research/writer_agent.py) | 有明确关系的数值候选、起草、按需复核与文内来源编号 |
| [research/factual_editor.py](research/factual_editor.py)、[research/review_types.py](research/review_types.py) | 独立核对草稿、验证引文及算式、保存修改前后文本 |
| [research/cache.py](research/cache.py)、[research/timeouts.py](research/timeouts.py) | 搜索缓存、绕过缓存、阶段及总超时 |
| [research/progress.py](research/progress.py)、[research/streaming.py](research/streaming.py) | 请求隔离、NDJSON 队列、心跳与断连 |
| [research/telemetry.py](research/telemetry.py)、[research/__init__.py](research/__init__.py) | 模型设置、用量、结构化日志、可选追踪和 .env 加载 |
| [tests/](tests/)、[evaluation/](evaluation/README.md) | 离线功能测试，以及在固定公开材料上的成对质量评测 |

## 配置与边界

在本目录运行 `uv sync --locked` 安装锁定依赖，运行 `uv run --locked python -m unittest discover -s tests` 验证功能。示例模型为 `deepseek-flash`，可通过 `RESEARCH_MODEL` 设置为实际服务支持的模型。真实密钥保存在本地环境中。

普通问答总预算为 120 秒，完整研究为 300 秒。Go 分别等待 130 和 310 秒。搜索缓存默认 900 秒，`fresh=true` 可绕过。每次执行的搜索调用预算包括网络重试。用量缺失用 `null` 表示，取消或超时可能拿不到完整用量。应用观测值不能替代供应商账单。Tracing 默认关闭。

深入研究只读取搜索结果片段。原文摘录、数值辅助和引用编号能帮助复核，仍需人判断证据是否支持报告结论。部分分支失败会披露缺口，全部失败不会生成报告。[质量评测说明](evaluation/README.md)列出实际对比的方法及约束。
