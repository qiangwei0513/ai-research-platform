# 最终独立验证（K01–K12）

第一次改造 v2 在 H01–H12 上降低了计算开销，却未提升主要质量指标。因此继续开发 v3，H 题从此属于已见资料。K 题由未见原题、报告、代码和评分的独立会话另行编写。[新题的生成条件与锁定哈希](../holdout-v3/README.md)用于复核本轮没有修改题目。

本轮一次性比较单 Agent、原始多 Agent（v1）、原句摘录版（v2）和独立事实编辑版（v3）。12 题各 4 份，共 48 个试次，各组都每题运行一次。以按题等权的有据必答点覆盖率为主要指标，同时公布节内事实支持率、完成率、逐题胜平负、耗时和 token。每组接受同样的模型、材料、检索和调用上限。旧版和单 Agent 从同一原始代码运行，新旧多 Agent 分批运行，服务器同时只处理一个试次。测试用固定短文，不能据此断言开放网络场景的结果。

K 集是本次最后一次新题评估。不基于 K 的强弱项再改生成代码，不追加筛选有利题目的结论。两名独立 AI 评阅者只阅读匿名报告、题中材料和评分点，分别判断表述与节内引文。每份成稿先平均两人评分，再按题等权求组均值。全部失败照样计入完成率和覆盖率，支持率只统计可评价的成稿。三个模型版本的区别是整套工作流，不构成每个模块的消融。

数据目录 `legacy/` 含单 Agent 和 v1，`intermediate/` 为 v2，`final/` 为 v3。每个目录的 `manifest.json` 和 `raw.jsonl` 给出运行条件和每次尝试。盲评只能发 `pack/public/`，揭盲后可查 `pack/private/`、`ratings/` 和 `scores.json`。另见[最终说明及审核入口](../../docs/topic14/v3-最终报告.md)。


## 复现及重新评分

以下命令从带 Git 历史的项目根目录执行。默认模型为本机 Ollama 的 Qwen3 4B Instruct 2507 Q4_K_M。新旧生成代码按冻结提交导出，共用锁定的依赖、兼容 API 和模型服务。生成会调用模型，评分复算无需模型。输出路径应不存在。

```sh
bash scripts/run_v2_comparison.sh final /tmp/topic14-four-way-rerun

cd agent-service
uv sync --locked
.venv/bin/python -m evaluation.version_comparison score \
  --data ../eval/holdout-v3 --pack ../eval/results-v3/pack \
  --rater ../eval/results-v3/ratings/a.csv --rater ../eval/results-v3/ratings/b.csv \
  --out /tmp/topic14-four-way-score.json
```

重验编辑采用的原句、候选算式、父消息、旧段归档及替换正文是否出现在成稿中，可在项目根目录执行 `agent-service/.venv/bin/python scripts/audit_v3_edits.py --data eval/holdout-v3 --run eval/results-v3/final`。此核查不连模型、不读评分答案。
