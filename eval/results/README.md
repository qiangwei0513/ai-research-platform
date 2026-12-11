# 第十四题运行证据

本目录记录固定资料上的真实 Qwen 4B 输出。模型配置和错误记录随试次保留。整栈人工审批示例另存为 `approval-C01.json`，不进入单／多 Agent 自动对照统计。

| 想检查什么 | 打开 |
| --- | --- |
| 两组的主要结果、逐题差异和反例 | [实验结果](../../docs/topic14/实验结果.md) |
| 并排阅读、点击引文核对资料 | [离线报告对照 HTML](../../docs/topic14/报告对照.html)，下载后在浏览器打开 |
| 按题查看原始措辞 | [Markdown 报告索引](qwen3-4b/reports/README.md) |
| 配置与代码版本 | [运行清单](qwen3-4b/manifest.json)、[本机环境](qwen3-4b/environment.json) |
| 全部报告、工具命中、用量和协作交接 | [逐次原始记录](qwen3-4b/raw.jsonl) |
| 客观运行指标与包含评分的统计 | [无评分统计](qwen3-4b/observed.json)、[含评分统计](qwen3-4b/scores.json) |
| 本次两份模型辅助评分及扣分理由 | [评阅 A](model-ratings/rater-a.csv)、[评阅 B](model-ratings/rater-b.csv) |
| 新的独立人工复核 | 只把 [blind-packet](blind-packet/) 发给评阅者，内含材料、遮名报告和两份空白 CSV。分组映射保存在运行目录，评分结束前不要打开 |
| 确认修改计划如何影响检索 | [真实审批记录](approval-C01.json)、[验收说明](../../docs/topic14/功能验收.md) |

要重算本次评分，在 `agent-service` 下执行以下命令，输出到临时目录以保留交付的原始统计。

```sh
.venv/bin/python -m evaluation.score --data ../eval --run ../eval/results/qwen3-4b \
  --rater ../eval/results/model-ratings/rater-a.csv --rater ../eval/results/model-ratings/rater-b.csv \
  --out /tmp/q14-checked-scores.json
```
