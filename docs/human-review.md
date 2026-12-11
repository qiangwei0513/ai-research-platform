# 在检索开始前审批计划

适用入口为登录后的「深入研究」。勾选「检索前由我确认计划」后，Planner 先提出 2～3 个子问题。此时任务进入 `awaiting_review`，没有搜索调用，也没有 Worker 占用。未勾选时沿用自动流程。快速问答和匿名同步研究不支持审批。

## 网页验收

1. 启动 MySQL、Redis 队列、Go API、Go Worker 和 Python 服务，登录网页并提交勾选了审批的研究任务。
2. 页面显示「研究计划等待你确认」。刷新页面，或从「我的历史」打开同一任务，点击「审阅研究计划」。
3. 改动一个容易辨认的检索词或研究目标，点击「按此计划开始检索」。也可以保留原稿直接批准，或关闭窗口后取消整个任务。
4. 在成品的「研究计划」核对修改后的词。「协作记录」可查看批准、分派、分支回执、证据分析和草稿的交接。「参考来源」按引用编号展示通过原文核对的摘录。v2 和 v3 按确认的查询词直接调用检索工具，可对照 `search.tasks[].executed_queries`。旧版 v1 曾允许 Search 改写查询。「我的历史」中仍可对照原稿和批准稿。
5. 另开一个待审任务并取消，确认历史中显示「已取消」且不会生成报告。再次读取、重放同一份批准请求不应创建第二次检索。

在 v3 的「协作记录」还可看到成稿前的事实编辑复核。展开章节可对照初稿、成稿和编辑依据。界面按写作来源编号核对每条引文，呈现能在该编号原始片段中逐字定位的内容。采用与拒绝的计数来自编辑回执，拒绝项不保存候选正文。编辑完成但没有采用修改、以及编辑未能完成，都会保留初稿，界面分别标明。这里的编辑是模型角色，检索前的人工审批仍由登录用户完成。旧版历史缺少编辑回执时不会出现此面板。

## 同一任务怎样跨过人工审批

`queued → running（规划）→ awaiting_review → queued → running（检索、写作）→ succeeded`。取消进入 `cancelled`。超过 24 小时未确认的任务由 Worker 回收为 `failed`，原因是 `review_expired`。模型或外部搜索失败沿用原有失败和重试逻辑。

- 规划阶段由 Worker 请求 Python 的 `POST /research/review`，指定 `phase=plan`，此阶段只允许返回计划。Go 在同一 MySQL 事务中保存原始计划、Planner 的阶段记录和消息，更新待审状态并释放租约。
- 审批接口检查任务归属、状态、版本及计划内容。每份计划必须有研究目标及 2～3 个不重复的检索词，每项需要说明理由。记录原始版本、最终版本、确认人、确认时间及决策 `approved`、`edited` 或待审时的 `cancelled`。
- 批准确定的版本会随 `phase=resume` 传给 Python，然后直接进入搜索与写作。保存报告前会核对 Python 返回的计划与批准版本。部署时需一起更新 Go、Worker 和 Python；旧版 Python 没有审批路由，会在检索前返回 404。等待审批期间有独立的 24 小时期限，批准后恢复 30 分钟执行窗口。增加一个成功规划所用的执行名额，避免它挤占失败重试名额。
- 同一份批准重复提交时返回当前状态，不重复入队。提交旧版本、对同一版本提出不同修改，或试图恢复已取消或过期任务，会得到 HTTP 409。
- SQL 迁移 `backend/internal/repository/migrations/005_plan_review.sql` 新增 `task_plan_reviews` 和 `report_messages`。前者关联原计划、审批、首阶段运行和消息，后者保存成功报告的全部消息头。审批和队列 outbox 在同一事务中写入，界面通过现有 SSE 或轮询观察状态。审批页面重新读取数据库，无需保持浏览器连接。

## API 约定

以下均使用当前用户的 Bearer Token。注册接口只创建账号，登录后才获得 Token。

| 操作 | 请求 | 关键信息 |
| --- | --- | --- |
| 创建 | `POST /api/tasks` | `{"mode":"research","query":"调研校园通勤","review_plan":true}`，返回 `task_id` |
| 查看状态 | `GET /api/tasks/{id}` | 等待 `status=awaiting_review` |
| 读取审批 | `GET /api/tasks/{id}/review` | 含 `version`、`original`，批准后还含 `approved`、`decision`、`reviewer`、`decided_at` |
| 批准或修改后批准 | `POST /api/tasks/{id}/review` | 提交刚读取的 `version` 和完整 `plan`，示例见下方 |
| 取消 | `POST /api/tasks/{id}/cancel` | 待审也可以取消 |
| 查看结果 | `GET /api/tasks/{id}/report` | 成功时含 `plan`、`search.tasks`、`result` 和 `messages`，v2 起返回 `search.evidence_review`，v3 还保存 `search.editor_review` |
| 过程佐证 | `GET /api/tasks/{id}/attempts`、`/runs`、`/usage` | 尚未审批时可在 attempts 中看到 Planner 已完成；runs 为最终执行记录 |

```json
{
  "version": 3,
  "plan": {
    "goal": "比较校园通勤时间及路线变更影响",
    "searches": [
      {"query": "学校班车时刻表 通勤时长", "reason": "核对目前的通勤时间"},
      {"query": "校园班车 最新线路调整通知", "reason": "确认哪些线路发生变化"}
    ]
  }
}
```

## 可复现检查

- 后端单元测试从 `backend/` 运行 `go test ./...`。如要覆盖 MySQL 事务及并发路径，先准备独立的测试数据库，再设置 `REVIEW_TEST_MYSQL_DSN` 并运行 `go test ./... -count=1`。测试会建表并保留测试用户及记录，请使用可丢弃的数据库。
- 整栈启动后，从仓库根目录运行 `python3 scripts/smoke_review.py --base-url http://127.0.0.1:8080 --output /tmp/review-smoke.json`。脚本默认创建一个测试账号，只跑一题，配成真实模型和搜索服务时会产生相应调用。可用环境变量 `REVIEW_EMAIL`、`REVIEW_PASSWORD` 指定已有测试账号；脚本不输出 Token 或口令。
- 验收脚本从网页同一套 HTTP 接口检查待审刷新、批准前零搜索、编辑内容传递、重复批准以及最终的检索任务和消息。它还会保留审批前的运行记录、审批版本、成稿和用量供独立查看。使用 `--require-v2` 可额外逐条验证实际检索词、原文出处、审批前后不同执行编号，以及包含全部分支的证据交接。当前 v3 使用 `--require-v3`，在同样的检查上增加 `draft.proposed → draft.reviewed → report.drafted` 的父消息和角色，以及已采用章节的原稿记录、逐字引文、渲染正文与实际引用链接。两个选项要求各分支检索成功，适用于资料齐全的功能验收题。这是一条功能验收用例，不能代替多 Agent 与单 Agent 的效果对比实验。

还可用 `frontend/tests/plan-review-ui.cjs` 独立回归网页。脚本使用真实无头 Chromium，以固定 HTTP 响应测试提交、刷新、编辑、成品消息页、逐字引文及修改前后对照。安装 playwright-core 及指定浏览器路径的方法见脚本开头。

## C01 整栈验收记录

两次验收都使用 C01 的固定公开材料、本地 Qwen 模型、MySQL、Redis、Go API、Worker 和冻结版本的 Python 服务。脚本以测试账号调用网页使用的审批接口，修改一条检索词后重复提交同一份批准请求。两次均在待审时只观察到 Planner，恢复后按批准的词检索并生成报告。原始记录含审批前后的状态、实际用量、来源、消息头、Python 提交号和逐项核对结果。

| 运行记录 | 冻结版本 | 已执行的确认查询 | 可核对的原文摘录 | 成稿交接 |
| --- | --- | --- | --- | --- |
| [C01 审批 v2](../eval/results-v2/approval-v2.json) | `fc7f413` | 2 条 | 3 条 | 共 10 条消息，Writer 直接向 renderer 交付草稿 |
| [C01 审批 v3](../eval/results-v3/approval-v3.json) | `acf107e` | 3 条 | 3 条 | 共 14 条消息，按序经过提稿、事实编辑复核和成稿 |

v3 编辑在这次 C01 运行中完成复核，提出修改 0 项，拒绝 0 项。该样例可验证复核链路和保留初稿的路径。上述带有修改前后对照、正确与错误引文的浏览器回归另行验证了有修改时的显示。这两次是带人工介入点的功能验收，未纳入质量对比样本。
