# 研究写作流程与 Agent 消息协议

## 一份报告是怎样写成的

以「交换项目报价含住宿吗？两项费用分别适用于谁？」为例，Planner 把问题拆成查询报价条款、核对住宿条件等子任务。用户可以在检索前修改查询。检索程序执行确认的查询，按 URL 合并返回的片段。Evidence Analyst 从每个编号来源中摘录包含金额、对象和例外的原文。Writer 用这些原文逐项回答，给各节附上来源编号。独立事实编辑对照原文核查各节，只有能提供原句的修改才可能进入终稿。读者可在报告的「参考来源」核对原句。这个例子仅用来解释分工。

```text
研究问题 → Planner 生成 2～3 个互补查询
               ├─ 自动执行
               └─ 可选人工审核 → 原样批准或修改后批准
                       ↓
             检索程序按最终计划查询，每次最多并行 2 个分支
                       ↓
             协调程序合并来源并保留各分支成功、失败或空结果
                       ↓  evidence.collected
             Evidence Analyst 提取问题中的待答事项与带编号原句
                       ↓  evidence.ready
             Writer 对照问题、原文和可复算的候选算式起草报告
                       ↓  draft.proposed
             独立事实编辑提出逐节修订并提供原句与算式
                       ↓  draft.reviewed
             Writer 接收通过验证的修改
                       ↓  report.drafted
             渲染程序检查格式、编号，生成 Markdown
```

v3 有四个模型角色，分别负责规划、证据分析、撰写和事实编辑。检索、协议校验、算术与渲染使用程序执行。每个检索分支直接使用分派的查询词，调用一次检索工具。缓存、网络重试和使用固定资料的实验会影响实际外部 HTTP 次数。界面和 Go 的任务阶段依次为 `planner`、`search`、`writer`，证据分析仍归在 `search` 阶段，具体角色可从消息头区分。

## 协议 3.0 的交接

| 消息 | 发送方 → 接收方 | 接收的载荷 | 必需的父消息 |
| --- | --- | --- | --- |
| `plan.created` | planner → coordinator | SearchPlan，含目标与查询理由 | 无，自动执行或生成待审计划的起点 |
| `plan.review_requested` | coordinator → human | 待审 SearchPlan | plan.created |
| `plan.approved` | human → coordinator | 批准或修改后批准的 SearchPlan | 无，恢复执行的起点 |
| `search.assigned` | coordinator → search | 单项 SearchItem | 当前执行的计划 |
| `search.returned` | search → coordinator | BranchResult，含任务状态、执行词与工具来源 | 该项分派 |
| `evidence.collected` | coordinator → analyst | WritingInput，含原问题、计划和按 URL 合并的 SearchBundle | 计划内全部分支的 search.returned |
| `evidence.ready` | analyst → writer | EvidenceLedger，含待答事项、编号原文及回退记录 | evidence.collected |
| `draft.proposed` | writer → editor | ReportDraft 初稿 | evidence.ready |
| `draft.reviewed` | editor → writer | ReviewReceipt，含修改节、原段、依据、修订状态 | draft.proposed |
| `report.drafted` | writer → renderer | 四节终稿，必须由已接收的建议应用于初稿得出 | draft.reviewed |

每条消息携带 `version`、`task_id`、`run_id`、`message_id`、`parents`、`kind`、`sender`、`recipient`、`created_at` 和类型化载荷。例如，一项分派引用本次运行中已接收的计划。

```json
{
  "version": "3.0",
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

接收方通过 `Handoffs.receive` 检查版本、角色、载荷、任务和父消息，拒绝重复交付、漏掉分支、串用其他任务的资料或引用了错误来源的摘录。每次恢复或重试都有新的 `run_id`，父消息限于同一次运行。审批前后的两段执行共享 Go 持久化的任务 ID，通过审批记录关联。HTTP 结果及交接日志只在 `messages` 中公开消息头。完整的计划、资料和核对过的摘录分别保存在结果的 `plan`、`search.sources` 和 `search.evidence_review`。Worker 的 NDJSON 和浏览器的 SSE 负责传输进度。

## 原文怎样核对

1. `prepare_sources` 遍历已合并的来源，保留有主机部分的 HTTP(S) 地址，过滤带空白或尖括号的地址，以及没有非空片段的来源。按保留顺序从 1 编号，最多 9 个来源。每个来源保留前两个非空片段，每段去除两端空白后最多 900 个 Unicode 字符。原始检索结果的数组下标不能直接当作引用编号。
2. Analyst 建议最多 6 个待答事项，每项须是问题中的连续原文。模型建议的事项长度为 2～160 字符。每条摘录同样必须逐字出现在对应编号的一段原文中。选错来源、改写成句或长度超出 2～280 字符的候选会被丢弃。短片段（不超过 240 字符）整段保留。长片段的摘录扩展至句子边界，每次最多 280 字符、每段最多两条。合计最多 36 条，同来源内相同摘录去重。
3. Analyst 限一次模型调用、35 秒。没有有效待答事项时，程序从原题分句。长片段没有有效摘录时，程序保留从该片段开头截取的有界原文。使用回退或发现无效候选会记录 `fallback=true`，被拒绝的摘录条数单独记录在 `rejected_records`。取消整个任务仍会终止执行。
4. Writer 收到题目、待答事项、已核对原文和算式提示。人工审核时另附批准后的计划。写作阶段最多让独立事实编辑复核一次。每次改动必须绑定来自正确编号的原句；需要推导的新数值须能从题设、所引原句或已核算式子中得到。丢弃无依据修改；编辑不可用时保留初稿。可在 `search.editor_review` 查阅被采纳的修改、原段、拒收数量及状态。当终稿包含越界编号、整篇无引用、正文 URL 或不合规章节时，渲染仍会拒绝。

「参考来源」按写作编号展示可核对摘录，只有摘录仍能在同编号片段中逐字找到才显示。回退和拒绝数会单独提示。读者可展开原返回片段。以旧版存储的报告仍可看检索结果。**逐字核对可以发现错引和改写，却不能证明报告的概括、主体、数值关系都成立。** 长片段还可能截断例外条件，固定资料或搜索片段也不能代表网页全文。此类问题需要人工评阅或独立对照实验。

## 失败与人工介入

- 部分检索失败仍交付对应回执。如果存在可用材料就继续写作，报告会披露失败或空结果。全部检索失败返回 `search_failed`，过滤后没有可写片段返回 `no_sources`，均不调用 Writer。
- 普通 `POST /research` 的 research 模式默认执行全流程。仅规划时指定 `phase="plan"`。恢复时传 `phase="resume"` 和已批准的 `plan`。Go Worker 为审批请求使用专用 `POST /research/review`，由 Go 检查归属、待审状态、版本及提交动作。Python 的专用入口拒绝缺失阶段的请求，旧版服务没有该入口。普通 chat 沿用问答流程。详情见[检索前人工审批](human-review.md)。
- Python 的失败响应可以含已经接收的消息头。Go 的失败任务历史目前保存阶段和错误码，未保存这些部分消息头。取消、断连或进程终止时，不能保证最终响应送达。

## 读取协议 1.0 的历史报告

v1 的模型分工为 Planner、Search、Writer。各 Search 实例可改写查询，并在本分支生成自由文本摘要。协调程序汇总证据后直接向 Writer 发送 `evidence.ready`，载荷是 WritingInput。v1 没有独立的 Analyst、`evidence.collected` 或 `search.evidence_review`。阅读[旧版真实审批样例](../eval/results/approval-C01.json)时，可按原消息版本核对分支回执、来源片段和成稿。若需查看完整旧规约，可运行 `git show 18d9628:docs/agent-protocol.md`。历史结果不会重新解释为 v2 校验通过。

## 运行与验证

在 `agent-service/` 下运行 `uv run --locked python -m unittest discover -s tests`，覆盖协议父子关系、同编号原文核查、数值辅助、写作复核、分支失败及暂停恢复。测试使用固定替身，与真实模型效果评测分别记录。实现可从[协议校验](../agent-service/research/protocol.py)、[阶段编排](../agent-service/research/workflow.py)、[摘录与回退](../agent-service/research/evidence_agent.py)和[写作与渲染](../agent-service/research/writer_agent.py)开始阅读。

历史 v1 和 v2 的报告原样保留，可看[第一轮对比](topic14/v2-实验结果.md)。v3 的功能设计见[最终版写作流程](topic14/v3-写作流程.md)。
