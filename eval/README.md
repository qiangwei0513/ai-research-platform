# 中文调研报告测试集

原有 12 题在第二版改造中作为开发集。另有[独立留出的 12 道新题](holdout-v2/README.md)，其结果单列于[三版实验](../docs/topic14/v2-实验结果.md)。第二轮改造使用另一套[独立最终验证题 K01–K12](holdout-v3/README.md)，见[四组对照](../docs/topic14/v3-最终报告.md)。

本版有 12 道题、46 份短材料和 37 个按来源核查的必答点。共分三类，每类 4 题。设计用途是比较同一基础模型在小型固定材料包内的检索和写作表现，不能代表开放网络上的长篇调研水平。

| 文件 | 使用者 | 内容 |
| --- | --- | --- |
| `cases.jsonl` | 生成与评分 | 题号、问题、任务类别 |
| `corpus.jsonl` | 检索工具与评分 | 题内材料、唯一编号和固定本机 URL |
| `gold.jsonl` | 评分 | 每个必答点的含义和参考材料。允许有证据的同义表述 |
| `provenance.jsonl` | 核查数据来源 | 公开题目映射到固定版本的上游行、原问题哈希和材料编号；标注哪些条目为课程自编 |

## 六道公开材料改编题

W01–W06 依据 [WebCPM](https://github.com/thunlp/WebCPM) 的公开衍生集 [Outline Enhanced WebCPM，固定版本 c7ce325](https://huggingface.co/datasets/forag/webcpm_oe/tree/c7ce325cbd815ce673a90ceab01c6ffb2c8f4c83) 选材。该版本的数据卡标注 Apache-2.0，附[许可文本](LICENSE-WebCPM-OE.txt)。原项目为 Qin 等发表于 ACL 2023 的 [WebCPM 论文](https://aclanthology.org/2023.acl-long.499/)。

课程版对问题和材料作了中文改写，把部分长片段拆成短材料，并增加范围提示或干扰项。必答点评分规则为本项目编写。没有导入上游的提纲或参考回答参与生成；本次成绩也不代表原始 WebCPM 基准成绩。要检查溯源，可从上述固定版本下载 `webcpm_oe.jsonl`，按 `upstream_row_1based` 定位，核对 `query` 的 UTF-8 SHA-256 和 `doc` 字段中的段落编号。

## 六道校园题

C01–C06 是虚构的课程材料，涵盖图书馆、器材室、校车、问卷、彩印和场地选择。日期、金额、人次和校内规定仅在题内成立。所有参数先于正式生成确定，不根据某一组的回答改答案。

每组可在本题材料包里自主构造查询；相同查询的排序与返回结果相同。区域、对象和时间不同的材料可能提供相互冲突的数字。资料不足的题目允许得出“无法确定”，应说明具体缺少哪项证据。

在仓库根目录运行 `python3 scripts/view_sources.py`，即可在本机打开报告引用和[资料索引](http://127.0.0.1:8765/)。生成和评分直接读取 JSONL，即使不启动索引也可以运行。实验命令见[评测说明](../agent-service/evaluation/README.md)。
