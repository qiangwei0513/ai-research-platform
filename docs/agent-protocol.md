# 研究写作流程与 Agent 消息协议

## 从一个题目到一份报告

以“调研两个交换项目的费用及住宿安排”为例，Planner 根据问题提出研究目标，拆成“查费用”和“查住宿”两个互补任务。人工审核开启时，系统在搜索前展示计划；用户可以把“费用”改成“费用是否包含住宿费”。恢复后两个 Search 实例分别执行确认的检索。Writer 同时获得任务摘要、来源链接和工具实际取回的片段，对照原始片段写出结论、分析、适用条件和资料局限。这个例子说明数据如何流转，不代表一次实测或质量评分。

```text
研究问题
  └─ Planner 生成 SearchPlan
       └─ 协调程序
            ├─ 自动路径直接使用计划
            └─ 审核路径返回计划，在持久化审批完成后使用确认版继续
                 ↓ 两条路径在此汇合
            给每个子问题分发 SearchItem（2～3 个子任务，最多并发 2 个）
                 ├─ Search → search_web → 工具片段和摘要
                 ├─ Search → search_web → 工具片段和摘要
                 └─ 可选的第三个子任务
                       ↓
            协调程序按 URL 合并来源，保留空结果和错误
                       ↓
            Writer 读取问题、计划和证据 → ReportDraft
                       ↓
            程序检查正文和引用编号 → 渲染带来源的 Markdown
```

Planner、Search、Writer 是三种调用模型的角色。协调和渲染由 Python 执行。Search 的摘要只用来辅助写作，事实与引用须核对工具片段。报告只引用材料中已有的来源编号。当前渲染器能拒绝越界引用，无法判断某一真实网址是否支持正文中的具体结论，后者需要在质量评测中单独检查。

## 协议 1.0

同一次 Python 执行内，发送方把载荷和消息头封装，接收方通过 `Handoffs.receive` 验证类型、角色、任务、执行编号及上游关系，然后消费解析后的载荷。接收方拒绝未知版本、错误的目标角色、重复的消息编号及没有被本次执行接收的父消息。并行时各个子问题单独交接。Writer 只接收与已分派任务完整对应的汇总。

| 类型 | 发送方 → 接收方 | 载荷 | 上游 |
| --- | --- | --- | --- |
| `plan.created` | planner → coordinator | SearchPlan，含目标和 2～3 个查询及理由 | 自动或规划阶段的首条消息 |
| `plan.review_requested` | coordinator → human | 待审 SearchPlan | plan.created |
| `plan.approved` | human → coordinator | 已确认的 SearchPlan，可包含人工修改 | 恢复执行的首条消息 |
| `search.assigned` | coordinator → search | SearchItem，含一个查询和理由 | 相应的计划 |
| `search.returned` | search → coordinator | BranchResult，含 SearchTaskResult 和此次工具返回的 SearchSource 列表 | 对应的分派 |
| `evidence.ready` | coordinator → writer | WritingInput，含问题、计划、按 URL 合并的 SearchBundle | 全部 2～3 条分支回执 |
| `report.drafted` | writer → renderer | ReportDraft，各节含正文和来源编号 | evidence.ready |

下面是单条分派消息的结构示意。父编号指向先前已接收的计划消息。

```json
{
  "version": "1.0",
  "task_id": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
  "run_id": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
  "message_id": "22222222222222222222222222222222",
  "parents": ["11111111111111111111111111111111"],
  "kind": "search.assigned",
  "sender": "coordinator",
  "recipient": "search",
  "created_at": "2026-12-11T00:00:00Z",
  "payload": {"query": "交换项目的费用包含住宿吗", "reason": "确认总费用的计算边界"}
}
```

运行结果的 `messages` 字段和结构化交接日志仅包含消息头。报告响应原有的 `plan`、`search` 字段仍可用来查看计划及证据。登录用户创建的任务使用 Go 的持久化任务 ID，审批前后任务 ID 相同。每次执行或重试会得到新的 `run_id`，`parents` 只引用本次执行。审批前后的关联通过任务及其审批记录查找。原有 NDJSON 和浏览器 SSE 继续负责运行进度传输。

## 失败处理

- 一个搜索失败时发送状态为 `failed` 的分支回执，其他分支继续。如有可用片段，Writer 继续写作并在报告中披露失败。
- 全部搜索失败返回 `search_failed`。没有可用于写作的片段返回 `no_sources`。两种情况均不调用 Writer。
- 经检查的计划需要 2～3 个不重复查询。人工提交与模型输出使用相同规则。Writer 生成的引用超出来源集合、所有章节都没有引用，或正文内混入 URL，渲染器会拒绝发布。
- Python 接口错误响应可包含当前已经记录的消息头。Go 的失败任务历史目前保存阶段及错误码，不保存这些部分消息头。取消、断连或进程终止时无法保证这一执行的最终响应抵达客户端。

## 调用和验证

Python 服务保留 `POST /research`。普通 `research` 模式省略 `phase` 即可执行全流程。仅规划时传 `phase="plan"`，返回空报告、待审计划、阶段和消息头。恢复时传 `phase="resume"` 和 `plan` 对象，直接搜索并写作。生产环境中，Go Worker 将审批的两个阶段发给专用内部入口 `POST /research/review`。旧 Python 服务会对该地址返回 404，防止它忽略阶段字段而提前执行搜索。专用入口拒绝未指定阶段的请求。Go 服务验证任务归属、审核动作及版本，Python 仅承接内部执行请求。普通 `chat` 保持原有行为。

在 `agent-service/` 下运行离线测试：

```bash
uv run --locked python -m unittest discover -s tests -p test_protocol_workflow.py
```

测试覆盖错误路由、版本、跨任务及重复消息，缺少分支的汇总，默认路径的父子关系，全部检索失败，以及通过 HTTP/NDJSON 暂停并以编辑后的计划恢复。模型和检索在这些测试中使用固定替身，不计入生成质量评测。

源码包括 [消息及其校验规则](../agent-service/research/protocol.py)、[全流程及分阶段编排](../agent-service/research/workflow.py)、[并行分支](../agent-service/research/searcher.py) 和 [写作与渲染](../agent-service/research/writer_agent.py)。
