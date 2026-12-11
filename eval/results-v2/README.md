# 三种调研流程的比较与复核

完整解读见[三版实验结果](../../docs/topic14/v2-实验结果.md)。[新流程](../../docs/topic14/v2-写作流程设计.md)基于旧 12 题复盘设计。12 道新题由未见原题、评分点、模型报告和实现的命题会话单独编写。生成代码在 `fc7f413` 冻结，独立新题的运行结果不用于修改这个版本。全部数据均为短篇固定材料。

## 事先选定的比较

- 主要读数为独立新题上每题等权的“有证据的必答点覆盖率”。同时报告事实主张支持率、完成率、耗时和总 token。支持率只评价有可计数主张的成稿；失败报告覆盖计零。
- 旧版多 Agent 运行该历史版本的真实工作流。单 Agent 沿用同一角色自主检索和写作的原基线。新版做整套改造，三组都用同一模型、资料池、输出结构和调用上限。查看新对旧、新对单的逐题胜平负，保留无差别或负面的结果。
- 新题分简单、跨来源、资料不足或冲突三类，各 4 题。逐类只作探索性描述；不合并两套题估计泛化胜率，不把开发集的两次重复当作独立题。
- 开发集保留原有 48 次生成，重新加上新版的 24 次；留出集三组各运行 12 次。两套分别打包，组别与成本从盲评者的输入中移除。每份报告由两份独立 AI 评阅核对，评分不等于真人验收。注意写作风格可能使盲评者猜出流程。评分均衡性和证据归属可以从逐份评语复核。
- 运行顺序跨版本分批，让模型一次只生成一份。延迟来自本机实测，不控制其他系统进程。用量是服务端返回的输入加输出 token，不是费用。采样未锁定，重新生成的报告和分数不保证一样。
- 数值工具、提示词、角色分工和检查一起改变。没有对单独组件做消融实验，三组差异不能归因于某一个 Agent 或任一条提示。

## 文件和复现入口

| 路径 | 用途 |
| --- | --- |
| `holdout-legacy/`、`holdout-new/` | 新题的历史两组和新版运行的配置、逐试次报告与检索记录 |
| [原两组开发集](../results/qwen3-4b/)、`dev-new/` | 开发集三组完整输出 |
| `{holdout,dev}-pack/public/` | 匿名报告、材料、答案要点、两份空白评分表。给评阅者时只发这个子目录 |
| `{holdout,dev}-pack/private/` | 揭盲密钥、配对、运行与文件哈希。评分结束后才打开 |
| `ratings/`、`holdout-scores.json`、`dev-scores.json` | 实际评分表、题级结果、各指标分母和配对汇总 |
| `environment.json` | 模型权重指纹、机器、运行时和计时说明 |
| `approval-v2.json` | 另跑的整栈人工审批流程样例，不参与效果评测 |

从含 Git 历史的仓库根目录运行下列命令。生成命令按提交导出新旧代码，使用同一套锁定依赖，一次运行一个试次。默认使用本机 Ollama。如需其他服务请先配置兼容的模型和环境变量。压缩包未携带 Git 历史时，可直接离线查看附带的结果。

```sh
# 重新生成会有实际模型开销；输出路径必须是新目录
bash scripts/run_v2_comparison.sh holdout /tmp/topic14-fresh-holdout
bash scripts/run_v2_comparison.sh dev /tmp/topic14-fresh-dev

# 复算已归档的评分，不需要模型；输出至自己选择的新文件
cd agent-service
uv sync --locked
.venv/bin/python -m evaluation.version_comparison score \
  --data ../eval/holdout-v2 --pack ../eval/results-v2/holdout-pack \
  --rater ../eval/results-v2/ratings/holdout-a.csv --rater ../eval/results-v2/ratings/holdout-b.csv \
  --out /tmp/topic14-holdout-scores.json
.venv/bin/python -m evaluation.version_comparison score \
  --data ../eval --pack ../eval/results-v2/dev-pack \
  --rater ../eval/results-v2/ratings/dev-a.csv --rater ../eval/results-v2/ratings/dev-b.csv \
  --out /tmp/topic14-dev-scores.json
cd ..
python3 scripts/audit_v2_evidence.py eval/results-v2/holdout-new/raw.jsonl
```
