"""Calculate with quantities traceable to original source text. No model or I/O.

The caller supplies trusted source IDs and original text, never a model's rewritten
summaries. Mechanical checks validate the quoted inputs and arithmetic. The
caller must still assess source authority, scope, and the question being answered.
"""

import re
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal, localcontext
from fractions import Fraction
from itertools import combinations
from typing import Literal

from pydantic import BaseModel, ConfigDict, ValidationError


class Operand(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    source_id: str
    quote: str
    value: str
    unit: str
    subject: str


class CalculationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    op: Literal[
        "add",
        "subtract",
        "multiply",
        "divide",
        "percent",
        "union_bounds",
        "intersection_bounds",
        "union",
        "intersection",
    ]
    operands: list[Operand]
    population: Operand | None  # required + nullable for strict SDK output schemas


CALCULATION_INSTRUCTIONS = (
    "只有题目需要且来源能支持计算时才提交。每个操作数须给来源编号字符串、逐字短引quote、"
    "原文中的阿拉伯数字value（字符串）、紧随数值的原文unit、同一分句标明该数量的原词subject。"
    "保留至少、已确认、未核完等限定。add可列2–8项，其余普通运算列两项；"
    "subtract、divide、percent按所列顺序算，percent为部分除以总体。"
    "两个集合的去重总量或共有数量未知时，用union_bounds或intersection_bounds。先列两集合大小，"
    "第3项可填资料确认的共有数量下限；没有则只列两项。已核完且给出完整交集时，用union列A、B、交集；"
    "intersection求精确交集需列A、B、完整并集。population只填明确覆盖两个集合的总体操作数，否则null。"
    "各集合必须按同一对象、范围及单位计数，不能把未匹配、疑似、已确认下限当作完整交集。"
)

_FOLD = str.maketrans("０１２３４５６７８９．％／：，−＋－", "0123456789.%/:,-+-")
_VALUE = re.compile(
    r"[-+]?(?:[0-9]{1,15}|[0-9]{1,3}(?:,[0-9]{3}){1,4})(?:\.[0-9]{1,9})?"
)
_NUMBER = re.compile(
    r"(?<![0-9A-Za-z_.+\-])[+-]?[0-9]+(?:,[0-9]{3})*(?:\.[0-9]+)?(?![0-9]|\.[0-9])"
)
_UNIT = re.compile(r"[%A-Za-z\u4e00-\u9fff²³]+(?:/[%A-Za-z\u4e00-\u9fff²³]+)?")
# Prevent cutting a unit out of a longer common unit, e.g. 人 from 人次.
_COMPOUND = (
    "人次",
    "人天",
    "人日",
    "人时",
    "人年",
    "人均",
    "元钱",
    "小时",
    "分钟",
    "万元",
    "亿元",
    "平方米",
    "立方米",
    "千米",
    "千克",
    "公里",
    "公斤",
    "毫升",
    "毫克",
    "吨次",
    "台次",
    "个百分点",
    "个月",
    "个体户",
)
_COUNT = {
    "人",
    "名",
    "位",
    "户",
    "家",
    "个",
    "件",
    "份",
    "条",
    "项",
    "台",
    "张",
    "种",
    "类",
    "款",
    "场",
    "册",
    "套",
    "笔",
    "辆",
    "组",
    "批",
    "例",
    "所",
    "座",
    "本",
    "只",
    "枚",
    "间",
    "站",
    "班",
    "单",
    "人员",
    "记录",
    "样本",
    "项目",
    "机构",
    "企业",
    "人数",
}
_ALIAS = {
    "名": "人",
    "位": "人",
    "人员": "人",
    "人数": "人",
    "公斤": "千克",
    "公里": "千米",
}
_SEPARATOR = re.compile(r"[，,、；;。！？!?\n]")
_SENTENCE = re.compile(r"[；;。！？!?\n]")
_LOWER = re.compile(
    r"至少|最少|不少于|不低于|下限|at least|no fewer than", re.IGNORECASE
)
_UPPER = re.compile(
    r"至多|最多|不超过|不高于|上限|不足|不到|小于|大于|超过|多于|少于|大约|约(?:为|有)?\s*\d|近\s*\d|余[人名个位]|左右|以上|以下|at most|up to|about\s+\d",
    re.IGNORECASE,
)
_DOUBT = re.compile(
    r"可能|疑似|估[计算]|预计|预测|作废|撤销|未经核实|未[能予获]?确认|尚待确认|未核实|并非|误(?:录|写|报)为|假设|示例|provisional|estimated|unconfirmed|suspected",
    re.IGNORECASE,
)
_OPEN = re.compile(
    r"未(?:核[实完对]|完成|完全|全部|匹配)|待(?:核[实对]|匹配)|尚有|尚未|至少|仅(?:已)?确认|目前确认|已(?:经)?(?:确认|核实|匹配|核对出|识别)|confirmed so far|at least|pending",
    re.IGNORECASE,
)
_EXHAUSTIVE = re.compile(
    r"全部(?:已)?(?:核对|核实|匹配|确认)(?:完毕|完成)|已全部核[清实]|核对完毕|完整交集|完整并集|exhaustive|fully reconciled",
    re.IGNORECASE,
)
_OVERLAP = re.compile(
    r"交集|(?:都|均)(?:已)?(?:出现|参加|参与|登记|检出|列入)|重[合叠复]|共有成员|共同(?:拥有|出现|成员|包含|登记|记录)|同时(?:出现|在|属于|登记|参加|参与|计入|命中|列入|报名)|两[边侧者组表份库方].{0,10}(?:均有|都有|均出现|都出现|相同)|双方.{0,6}(?:均有|都有)|[个名人条项件]共有(?:成员|记录|条目|对象)|完全一致的(?:成员|记录|条目|对象)|intersection|overlap|in both",
    re.IGNORECASE,
)
_NO_OVERLAP = re.compile(
    r"(?:不|未|无|非|并非|没有|尚未)(?:发生|发现|确认|出现)?(?:重复|重合|重叠|交集|匹配)|(?:重合|匹配)(?:失败|未确认)|不一致|unmatched|non.overlap|not in both",
    re.IGNORECASE,
)
_UNION = re.compile(
    r"并集|去重|至少一[个方项]|不重复|任一[组方]|distinct total|union|in either",
    re.IGNORECASE,
)
_POPULATION = re.compile(
    r"总体|全体|总人数|总样本|总数|全[部校院市县区班组场体]|母集|覆盖.{0,8}(?:两|双)|population|universe|overall|entire",
    re.IGNORECASE,
)
# Only strong mismatches on generic counters. An unclassified term is not proof
# that two records refer to the same entity.
_KINDS = [
    ("person", r"学生|教师|人员|受访者|志愿者|居民|会员"),
    ("organization", r"企业|机构|公司|学校|医院|单位"),
    ("equipment", r"设备|机器|车辆|仪器"),
    ("record", r"条目|记录|表单|凭证"),
    ("project", r"项目|课题|工程"),
]
_SETS = {"union_bounds", "intersection_bounds", "union", "intersection"}


class _Refusal(ValueError):
    pass


def _require(condition, message):
    if not condition:
        raise _Refusal(message)


def _canonical(unit):
    return "/".join(_ALIAS.get(part, part) for part in unit.split("/"))


def _span(text, start, stop, breaks):
    """Find the local clause without treating commas in thousands as separators."""
    left = max(0, start - 128)
    right = min(len(text), stop + 128)
    for match in breaks.finditer(text, left, right):
        p = match.start()
        if (
            text[p] == ","
            and p
            and p + 1 < len(text)
            and text[p - 1].isdigit()
            and text[p + 1].isdigit()
        ):
            continue
        if p < start:
            left = p + 1
        elif p >= stop:
            return left, p
    return left, right


_PERIOD = re.compile(r"[0-9]+(?:年度|学年|季度|月份|月|年|日|季|期)")


def _linked(pattern, text, left, right, start, stop, *, allow_periods=False):
    """A role/label in the same clause cannot jump across another number."""
    return any(
        not _NUMBER.search(_PERIOD.sub("", gap) if allow_periods else gap)
        for hit in pattern.finditer(text, left, right)
        for gap in [text[min(hit.end(), stop) : max(hit.start(), start)]]
    )


def _unit_end(text, pos, unit):
    i = pos
    while i < len(text) and text[i] in " \t\u3000":
        i += 1
    if not text.startswith(unit, i):
        return None
    if any(
        u.startswith(unit) and u != unit and text.startswith(u, i) for u in _COMPOUND
    ):
        return None
    tail = text[i + len(unit) :]
    if re.match(r"\s*[/／]", tail) or (
        unit[-1].isascii() and unit[-1].isalpha() and re.match(r"[A-Za-z]", tail)
    ):
        return None
    return i + len(unit)


@dataclass
class _Bound:
    item: Operand
    value: Fraction
    unit: str
    kind: str | None
    snippet: int
    offset: int
    context: str

    def receipt(self):
        return {
            **self.item.model_dump(),
            "snippet_index": self.snippet,
            "offset": self.offset,
            "context": self.context,
        }


def _bind(item, sources, role):
    key, quote, subject = item.source_id, item.quote, item.subject
    digits = item.value.strip().translate(_FOLD)
    unit = item.unit.strip().translate(_FOLD)
    _require(0 < len(key) <= 100 and key in sources, "来源编号无效")
    _require(
        1 <= len(quote.strip()) <= 300
        and 1 <= len(subject.strip()) <= 64
        and subject in quote,
        "引文无效或引文中找不到数量标签",
    )
    _require(
        _VALUE.fullmatch(digits) and len(unit) <= 18 and _UNIT.fullmatch(unit),
        "仅支持有限十进制数字和可逐字匹配的单位",
    )
    n = Fraction(digits.replace(",", ""))
    snippets = sources[key]
    if isinstance(snippets, str):
        snippets = [snippets]
    _require(isinstance(snippets, (tuple, list)), "来源正文格式无效")
    matches = []
    for idx, original in enumerate(snippets):
        if not isinstance(original, str) or quote not in original:
            continue
        # All translations preserve codepoint offsets into the original text.
        txt = original.translate(_FOLD)
        start = original.find(quote)
        while start >= 0:
            end = start + len(quote)
            for m in _NUMBER.finditer(txt, max(0, start - 1), min(len(txt), end + 1)):
                if (
                    m.start() < start
                    or m.end() > end
                    or not _VALUE.fullmatch(m.group())
                ):
                    continue
                uend = _unit_end(txt, m.end(), unit)
                if (
                    uend is None
                    or uend > end
                    or Fraction(m.group().replace(",", "")) != n
                ):
                    continue
                lo, hi = _span(txt, m.start(), uend, _SEPARATOR)
                label = subject.translate(_FOLD)
                # The label must be in the quantity's own clause, with no
                # intervening number. "甲12人、乙9人" cannot bind 9 to 甲.
                if not _linked(
                    re.compile(re.escape(label)),
                    txt,
                    max(lo, start),
                    min(hi, end),
                    m.start(),
                    m.end(),
                ):
                    continue
                clause = txt[lo:hi]
                a, b = _span(txt, m.start(), uend, _SENTENCE)
                context = original[a:b]
                relation = (
                    _OVERLAP
                    if role in ("floor", "overlap")
                    else _UNION
                    if role == "union"
                    else None
                )
                if relation:
                    _require(
                        _linked(
                            relation,
                            txt,
                            lo,
                            hi,
                            m.start(),
                            m.end(),
                            allow_periods=True,
                        ),
                        "该数量没有逐字资料表明所需集合关系",
                    )
                if role in ("floor", "overlap"):
                    _require(not _DOUBT.search(txt[a:lo]), "引文前文未确认该集合关系")
                    _require(
                        not _NO_OVERLAP.search(clause),
                        "未匹配或不重复的数量不能充当共有数量",
                    )
                if role == "population":
                    _require(
                        _linked(_POPULATION, txt, lo, hi, m.start(), m.end()),
                        "资料未将此数标为覆盖范围的总体数量",
                    )
                # '不超过' includes '超过', and '不少于' includes '少于'.
                # Ranges such as 8人至12人 or 8–12人 do not state exact operands.
                _require(
                    not re.match(r"\s*[至到~～—–-]\s*[0-9]", txt[uend:hi])
                    and not re.search(
                        r"[0-9]\s*[^0-9，。；;]{0,8}[至到~～—–-]\s*$",
                        txt[lo : m.start()],
                    ),
                    "不能把数量区间的一端当作精确操作数",
                )
                clean = _LOWER.sub("", clause)
                _require(
                    not _DOUBT.search(clause) and not _UPPER.search(clean),
                    "来源数字带有上限、估计或未确认限定",
                )
                if role != "floor":
                    _require(not _LOWER.search(clause), "不能把数量下限用作精确值")
                if role in ("overlap", "union"):
                    # A following sentence can qualify the apparent exact count.
                    nearby = txt[a : min(len(txt), b + 100)]
                    _require(
                        not re.search(
                            r"不足以.{0,12}(?:比对|核对|匹配)|(?:其余|剩余|其他|尚有).{0,16}(?:未|待|不足以)|是否还(?:有|存在)",
                            nearby,
                        ),
                        "资料说明比对尚不完整",
                    )
                    _require(
                        not _OPEN.search(context)
                        or (
                            _EXHAUSTIVE.search(context)
                            and not _LOWER.search(context)
                            and not re.search(r"尚未|待核|未完成|未核完", context)
                        ),
                        "不能将仅确认部分当作完整集合",
                    )
                after = txt[uend:hi]
                kind = None
                if unit in {"个", "条", "项", "件", "份", "组"}:
                    for name, pattern in _KINDS:
                        if re.match(rf"\s*(?:{pattern})", after) or re.search(
                            rf"(?:{pattern})$", subject
                        ):
                            kind = name
                            break
                matches.append(
                    _Bound(item, n, _canonical(unit), kind, idx, m.start(), context)
                )
                _require(
                    len(matches) <= 1, "引文重复或数量定位不唯一，请给出更明确的原文"
                )
            start = original.find(quote, start + 1)
    _require(matches, "无法在指定来源中逐字定位同一分句的标签、数值和完整单位")
    return matches[0]


def _common(items):
    _require(len({x.unit for x in items}) == 1, "操作数的计量单位不一致")
    _require(len({x.kind for x in items if x.kind}) <= 1, "原文标明的计数对象不同")
    return items[0].unit


def _format(q):
    """Display at most six decimal places; retain an exact rational separately."""
    with localcontext() as ctx:
        ctx.prec = 72
        display = (
            format(Decimal(q.numerator) / Decimal(q.denominator), ".6f")
            .rstrip("0")
            .rstrip(".")
        )
    return "0" if display == "-0" else display


def _exact(result, n, unit, formula):
    shown = _format(n)
    rounded = Fraction(shown) != n
    return {
        **result,
        "value": shown,
        "exact": str(n),
        "rounded": rounded,
        "unit": unit,
        "formula": f"{formula} {'≈' if rounded else '='} {shown}{unit}",
    }


def _compute(plan, sources):
    op, items = plan.op, plan.operands
    size = len(items)
    if op == "add":
        valid = 2 <= size <= 8
    elif op.endswith("_bounds"):
        valid = size in (2, 3)
    else:
        valid = size == (3 if op in {"union", "intersection"} else 2)
    _require(valid, "此运算所需的操作数数量不符")
    _require(op in _SETS or plan.population is None, "此运算不使用总体字段")
    third_role = {
        "union": "overlap",
        "intersection": "union",
        "union_bounds": "floor",
        "intersection_bounds": "floor",
    }.get(op)
    terms = [
        _bind(t, sources, third_role if i == 2 else None) for i, t in enumerate(items)
    ]
    pop = _bind(plan.population, sources, "population") if plan.population else None
    all_terms = terms + ([pop] if pop else [])
    _require(
        len({(x.item.source_id, x.snippet, x.offset) for x in all_terms})
        == len(all_terms),
        "同一来源的同一数量不能重复充当独立操作数",
    )
    result = {
        "ok": True,
        "op": op,
        "sources": [x.receipt() for x in all_terms],
        "source_ids": list(dict.fromkeys(x.item.source_id for x in all_terms)),
        "boundary": "仅在引文中的各项按所列顺序、适用范围和单位可以合并或比较时成立。",
    }
    a, b = terms[:2]
    vals = [x.value for x in terms]
    labels = [f"{x.item.value}{x.item.unit}" for x in terms]
    if op in _SETS:
        unit = _common(all_terms)
        _require(
            unit in _COUNT
            and all(x.value >= 0 and x.value.denominator == 1 for x in all_terms),
            "集合大小须为同单位的非负整数计数",
        )
        total = a.value + b.value
        lo, hi = max(0, total - pop.value) if pop else 0, min(a.value, b.value)
        _require(not pop or max(a.value, b.value) <= pop.value, "子集数量超过总体")
        result["boundary"] = "仅适用于两集合范围一致、各自按同一标识去重计数的情形。"
        if pop:
            scopes = [x.item.subject in pop.item.quote for x in (a, b)]
            _require(
                not (
                    any(scopes)
                    and not all(scopes)
                    and not re.search(r"两[组表方]|双方|两者|总体|母集", pop.item.quote)
                ),
                "总体引文只标明了一个集合的范围",
            )
            result["boundary"] += "总体须覆盖两集合。"
        if op.endswith("_bounds"):
            if size == 3:
                _require(vals[2] <= hi, "已确认交集超过较小集合")
                lo = max(lo, vals[2])
                result["boundary"] += "已确认的共有数量只作交集下限。"
            left, right = (total - hi, total - lo) if op == "union_bounds" else (lo, hi)
            givens = [f"A={labels[0]}", f"B={labels[1]}"]
            candidates = ["0"]
            if pop:
                givens.append(f"覆盖总体N={pop.item.value}{pop.item.unit}")
                candidates.append("A+B−N")
            if size == 3:
                givens.append(f"已确认共有c={labels[2]}")
                candidates.append("c")
            lb = (
                candidates[0]
                if len(candidates) == 1
                else "max(" + ", ".join(candidates) + ")"
            )
            rule = f"交集范围 [{lb}, min(A, B)] = [{lo}, {hi}]{unit}"
            if op == "union_bounds":
                rule += "，并集 = A + B − 交集"
            result["boundary"] += (
                "上下限含端点；仅凭这些数量不能在区间内选定一个值。"
                if left != right
                else "上下限相等。"
            )
            return {
                **result,
                "unit": unit,
                "lower": str(left),
                "upper": str(right),
                "formula": f"{'，'.join(givens)}，{rule}，结果范围 [{left}, {right}]{unit}",
            }
        overlap = vals[2] if op == "union" else total - vals[2]
        _require(lo <= overlap <= hi, "所列交集、并集或总体与两集合大小矛盾")
        result["boundary"] += (
            "第三项须是完整交集。" if op == "union" else "第三项须是完整并集。"
        )
        return _exact(
            result, total - vals[2], unit, f"{labels[0]} + {labels[1]} − {labels[2]}"
        )
    if op in {"add", "subtract", "percent"}:
        unit = _common(terms)
        if op == "add":
            return _exact(result, sum(vals), unit, " + ".join(labels))
        if op == "subtract":
            return _exact(result, vals[0] - vals[1], unit, " − ".join(labels))
        _require(
            0 <= a.value <= b.value and b.value > 0,
            "占比须满足总体大于零且部分不超过总体",
        )
        result["boundary"] = "分子须是分母所覆盖总体中的一部分，且统计口径、范围一致。"
        return _exact(
            result, 100 * a.value / b.value, "%", " ÷ ".join(labels) + " × 100%"
        )
    if op == "divide":
        _require(b.value != 0, "分母不能为零")
        if a.unit == b.unit:
            _common(terms)
            unit = ""
        else:
            _require(
                "/" not in a.unit + b.unit and "%" not in (a.unit, b.unit),
                "不支持此复合单位的商",
            )
            unit = f"{a.unit}/{b.unit}"
        return _exact(result, a.value / b.value, unit, " ÷ ".join(labels))
    for x, y in ((a, b), (b, a)):
        if x.unit in ("%", "倍"):
            _require(y.unit not in ("%", "倍"), "此运算不支持两个比例因子")
            return _exact(
                result,
                a.value * b.value / (100 if x.unit == "%" else 1),
                y.unit,
                " × ".join(labels),
            )
    for x, y in ((a, b), (b, a)):
        if "/" in x.unit:
            num, denom = x.unit.split("/")
            _require(denom == y.unit, "单价或速率的分母单位与乘数不匹配")
            return _exact(result, a.value * b.value, num, " × ".join(labels))
    unit = f"{a.unit}·{b.unit}"
    return _exact(result, a.value * b.value, unit, " × ".join(labels))


def calculate_grounded(plan, sources):
    """Return a JSON-safe receipt or {ok: false, op, error}. No partial result.

    sources maps string IDs to original text or a list of unjoined snippets.
    Numeric values are strings. An exact operation includes its rational 'exact'
    value and a 'rounded' flag. Bounds are closed integer intervals.
    """
    op = plan.op if isinstance(plan, CalculationRequest) else None
    try:
        if not isinstance(plan, CalculationRequest):
            _require(isinstance(plan, dict), "计算请求必须是对象")
            op = plan.get("op")
            plan = CalculationRequest.model_validate({"population": None, **plan})
        _require(isinstance(sources, Mapping), "来源必须按编号索引")
        return _compute(plan, sources)
    except ValidationError:
        message = "计算请求、操作数类型或运算名无效"
    except _Refusal as exc:
        message = str(exc)
    return {"ok": False, "op": op if isinstance(op, str) else None, "error": message}


# Suggestions operate on explicit cardinalities, never on a question ID or an
# answer key. They route through exactly the same checks as model proposals.
_DISTINCT = re.compile(
    r"去重|不重复|互异|只计一次|各计一次|独立(?:的)?(?:成员|对象|编号|用户|客户)|集合(?:大小|规模|共有|有)"
)
_REPEATED = re.compile(
    r"未去重|没有去重|尚未去重|包括重复|含重复|可重复|人次|累[计加]次数|按次数"
)
_ASK_UNION = re.compile(
    r"并集|去重|只[算计记]一次|合并[后总]|不重复|不同.{0,8}(?:共有|总数|数量|多少)|唯一(?:对象|成员|编号)"
)
_ASK_INTERSECTION = re.compile(
    r"交集|共有成员|重合(?:数|量|范围|的数量|多少)|共同(?:成员|对象)的?数量"
)
_ASK_AMOUNT = re.compile(
    r"几[个位名件条类种项家]|多[少大]|上下[界限]|[最极][大小多少]|范围|区间|上限|下限|唯一数值|总数[是为]|可确定.{0,8}数量"
)
_ASK_RATIO = re.compile(r"占比|占.{0,6}(?:百分之几|多少)|百分比|比例|[\u4e00-\u9fff]率")
_TOTAL = re.compile(r"总[数量](?:为|是)?|(?:合计|共计|共有|共|总计|总体有)$")
_PART = re.compile(r"^\s*其中")
_HINT_UNITS = tuple(sorted(_COUNT, key=lambda u: (-len(u), u)))
_SCOPE_SUFFIXES = re.compile(
    r"([\u4e00-\u9fff]{2})(样地|园区|校区|营地|分馆|场馆|校队|赛区|分公司|基地|门店|站点)"
)
# Remove generic connective words so they cannot alone justify a cross-document
# join. Literal shared subject and scope words must survive.
_FILLER = re.compile(
    r"出现过|出现|报名|去重|不重复|登记|集合|名单|清单|记录|不同|数量|确认|按编号|独立|至少|都在|其中|合计|共有|总数|允许|样地|校区|园区|范围|计数"
)
_GLYPHS = re.compile(r"[\u4e00-\u9fffA-Za-z]{2,}")
_QUANTIFIER = re.compile(r"草案|已作废|已撤销|仅供示例")


@dataclass
class _Fact:
    operand: Operand
    clause: str
    snippet: str
    snippet_index: int
    sentence_start: int
    offset: int


def _keys(s):
    keys = set(_PERIOD.findall(s))
    for word in _GLYPHS.findall(_FILLER.sub(" ", s)):
        keys.update(word[i : i + 2] for i in range(len(word) - 1))
    return keys


def _facts(sources):
    for sid, raw in sources.items():
        if not isinstance(sid, str):
            continue
        snippets = [raw] if isinstance(raw, str) else raw
        if not isinstance(snippets, (list, tuple)):
            continue
        for idx, original in enumerate(snippets):
            if not isinstance(original, str) or len(original) > 12000:
                continue
            txt = original.translate(_FOLD)
            if _QUANTIFIER.search(txt):
                continue
            for m in _NUMBER.finditer(txt):
                if not _VALUE.fullmatch(m.group()):
                    continue
                for unit in _HINT_UNITS:
                    stop = _unit_end(txt, m.end(), unit)
                    if stop is not None:
                        break
                else:
                    continue
                lo, hi = _span(txt, m.start(), stop, _SEPARATOR)
                a, b = _span(txt, m.start(), stop, _SENTENCE)
                before = original[lo : m.start()]
                # Shortest meaningful noun/label near the number. Preserve its
                # original spelling and the whole sentence for the final audit.
                match = re.search(r"[\u4e00-\u9fffA-Za-z]{1,12}(?=\s*$)", before)
                if not match:
                    continue
                label = match.group()
                yield _Fact(
                    Operand(
                        source_id=sid,
                        quote=original[a:b],
                        value=m.group(),
                        unit=unit,
                        subject=label,
                    ),
                    txt[lo:hi],
                    original,
                    idx,
                    a,
                    m.start(),
                )


def _same_scope(texts):
    named = [set(_SCOPE_SUFFIXES.findall(t)) for t in texts]
    for suffix in {s for pairs in named for _, s in pairs}:
        groups = [{v for v, s in pairs if s == suffix} for pairs in named]
        groups = [g for g in groups if g]
        if len(groups) > 1 and not set.intersection(*groups):
            return False
    return True


def _requested_union(question, pair, bridge):
    a, b = pair
    operands = (a, b, bridge)
    if len({_canonical(f.operand.unit) for f in operands}) != 1 or not _same_scope(
        [question, *(f.snippet for f in operands)]
    ):
        return False
    distinct = [_keys(f.clause) for f in pair]
    prompt = _keys(question)
    links = _keys(bridge.clause)
    times = set(_PERIOD.findall(question))
    if times and any(
        periods and not periods & times
        for f in operands
        for periods in [set(_PERIOD.findall(f.clause))]
    ):
        return False
    # The comparison record must refer to BOTH distinct periods or categories.
    # For a single compact passage "两表"/"双方" can resolve to the only two
    # named, individually counted sets immediately preceding it.
    same_passage = len({(f.operand.source_id, f.snippet_index) for f in operands}) == 1
    if same_passage:
        if not all((distinct[i] - distinct[1 - i]) & (links | prompt) for i in (0, 1)):
            return False
        if not (
            distinct[0] & distinct[1] & prompt
            or all((distinct[i] - distinct[1 - i]) & prompt for i in (0, 1))
        ):
            return False
        direct = re.search(r"两[张份个处组表边方者]|双方|二者", bridge.clause)
        if not direct and not all(
            (distinct[i] - distinct[1 - i]) & links for i in (0, 1)
        ):
            return False
        return (
            max(f.sentence_start for f in operands)
            - min(f.sentence_start for f in operands)
            < 260
        )
    if not all((distinct[i] - distinct[1 - i]) & links & prompt for i in (0, 1)):
        return False
    # Require an independent common object or identifier besides the two group
    # labels, and a scope found in all documents (including location sentences).
    object_keys = distinct[0] & distinct[1] & links & prompt
    if not object_keys:
        return False
    shared = set.intersection(*(_keys(f.snippet) for f in operands))
    return any(set(key).isdisjoint(obj) for key in shared for obj in object_keys)


def verified_hints(question, sources):
    """Return only unambiguous grounded receipts for explicitly asked quantities.

    Supports two internally distinct sets with a confirmed minimum overlap,
    and an explicit whole/subset percentage in one sentence. Ambiguous
    operands, competing records and unrelated questions produce no suggestion.
    """
    if not isinstance(question, str) or not isinstance(sources, Mapping):
        return []
    scope = question.translate(_FOLD)
    ops = []
    if _ASK_AMOUNT.search(scope):
        for pattern, op in [
            (_ASK_UNION, "union_bounds"),
            (_ASK_INTERSECTION, "intersection_bounds"),
        ]:
            if pattern.search(scope):
                ops.append(op)
    ratio = bool(_ASK_RATIO.search(scope))
    if re.search(
        r"(?:不问|无需|不必|不要)(?:再)?(?:计算|求|给出|核算|估算)?(?:合并|并集|去重|交集|重合|占比|比例|百分比|上下[界限])",
        scope,
    ):
        return []
    if not ops and not ratio:
        return []
    facts = list(_facts(sources))
    if len(facts) > 100:  # avoid combinatorial work on long, unfiltered bundles
        return []
    results = []

    def candidate(op, terms):
        return calculate_grounded(
            CalculationRequest(
                op=op, operands=[t.operand for t in terms], population=None
            ),
            sources,
        )

    for op in ops:
        sizes = [
            f
            for f in facts
            if _DISTINCT.search(f.clause)
            and (not _OVERLAP.search(f.clause) or _NO_OVERLAP.search(f.clause))
            and not _REPEATED.search(f.snippet)
        ]
        floors = [
            f
            for f in facts
            if _OVERLAP.search(f.clause)
            and not _NO_OVERLAP.search(f.clause)
            and not _EXHAUSTIVE.search(f.snippet)
            and (
                _LOWER.search(f.clause)
                or _OPEN.search(f.snippet)
                or re.search(
                    r"不足以.{0,12}(?:比对|核对|匹配)|是否还(?:存在|有)|仅能确认",
                    f.snippet,
                )
            )
        ]
        # A second plausible pair or overlap is a real ambiguity, even if one
        # combination yields a contradiction. Never choose the combination by
        # its arithmetic outcome.
        proposals = []
        for bridge in floors:
            for pair in combinations(sizes, 2):
                if _requested_union(scope, pair, bridge):
                    proposals.append((*pair, bridge))
                    if len(proposals) > 1:
                        break
            if len(proposals) > 1:
                break
        if len(proposals) == 1:
            ret = candidate(op, proposals[0])
            if ret["ok"]:
                results.append(ret)
    if ratio:
        proposals = []
        for part in facts:
            if not _PART.search(part.clause):
                continue
            if not _same_scope((scope, part.snippet)):
                continue
            if (
                (p := set(_PERIOD.findall(scope)))
                and (q := set(_PERIOD.findall(part.clause)))
                and not p & q
            ):
                continue
            query_kinds = {name for name, rule in _KINDS if re.search(rule, scope)}
            doc_kinds = {
                name for name, rule in _KINDS if re.search(rule, part.operand.quote)
            }
            if query_kinds and doc_kinds and not query_kinds & doc_kinds:
                continue
            # Require the requested subset name to occur in the numerator clause.
            if not (_keys(part.clause) & _keys(scope)):
                continue
            for whole in facts:
                if whole is part or (
                    whole.operand.source_id,
                    whole.snippet_index,
                    whole.sentence_start,
                ) != (part.operand.source_id, part.snippet_index, part.sentence_start):
                    continue
                prefix = re.split(r"[0-9]", whole.clause, maxsplit=1)[0].strip()
                if _TOTAL.search(prefix) and whole.offset < part.offset:
                    proposals.append((part, whole))
        if len(proposals) == 1:
            ret = candidate("percent", proposals[0])
            if ret["ok"]:
                results.append(ret)
    return results
