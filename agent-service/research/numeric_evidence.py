"""Small, deterministic checks over explicit quantities in retrieved Chinese snippets.

Each candidate preserves its source sentence. No network, executable expressions,
gold answers, generated summaries or numerical joins across unrelated documents.
"""

import re
from datetime import timedelta
from decimal import Decimal

_CLOCK = r"(?<![\d:：])(?:[01]?\d|2[0-3])[:：][0-5]\d(?![\d:：])"
_NUM = r"(?<![\d.,，\-−])\d{1,8}(?:\.\d{1,4})?(?![\d.])"
_MONEY = rf"({_NUM})\s*元(?!\s*[/／起])"
_UNCERTAIN = re.compile(
    r"可选|自选|可另|可能|预计|大约|不超过|至多|至少|起价|免收|不收|不另|未确定|备选|作废|停运|取消|未执行|未采用|并非|并未|不适用|示例|假设"
)
_MAX_HINTS = 4


def _minutes(clock):
    hour, minute = re.split("[:：]", clock)
    return int(hour) * 60 + int(minute)


def _clock_later(clock, minutes):
    end = timedelta(minutes=_minutes(clock) + minutes)
    return ("次日" if end.days == 1 else (f"{end.days}日后" if end.days else "")) + (
        f"{end.seconds // 3600:02}:{(end.seconds % 3600) // 60:02}"
    )


def _fmt(number):
    return (
        format(number, "f").rstrip("0").rstrip(".")
        if "." in format(number, "f")
        else format(number, "f")
    )


def _days(text):
    days = set(
        re.findall(r"(?:星期|礼拜|周)([一二三四五六日天])", text.replace("天", "日"))
    )
    if "周末" in text:
        days.update("六日")
    if "工作日" in text:
        days.update("一二三四五")
    return days


def _source_sentences(sources):
    for source in sources[:9]:
        sid = source.get("id")
        if type(sid) is not int or sid < 1:
            continue
        for raw in source.get("snippets", [])[:2]:
            if isinstance(raw, str):
                for sentence in re.split(r"[。！？!?；;\n]", raw[:900]):
                    sentence = sentence.strip()
                    if sentence and len(sentence) <= 180:
                        yield sid, source.get("title", ""), sentence


def numeric_hints(question: str, sources: list[dict]) -> list[dict]:
    """Return at most four conditional calculations with actual input IDs and quotes."""
    if not question:
        return []
    deadline = re.search(
        rf"({_CLOCK})(?:之?前|以前)\s*(?:到达|赶到|抵达|到)\s*([\u4e00-\u9fff]{{1,12}})(?=[，。？！、；,;?\s]|$)",
        question,
    )
    wants_time = bool(
        re.search(r"何时|几点|时长|耗时|用时|赶上|余量|赶得上|抵达|到达|时刻", question)
    )
    wants_ratio = bool(
        re.search(
            r"比例|占比|百分比|百分之几|占多少|通过率|合格率|回收率|参与率", question
        )
    )
    wants_money = bool(
        re.search(
            r"费用|金额|预算|总价|成本|总额|合计|价差|差价|便宜|节省|花费|多少钱",
            question,
        )
    )
    if not (wants_time or wants_ratio or wants_money):
        return []
    hints = []
    seen = set()

    def add(priority, op, formula, sid, quote):
        key = (op, formula, sid)
        if key not in seen:
            seen.add(key)
            hints.append(
                (
                    priority,
                    {
                        "operation": op,
                        "formula": formula,
                        "source_ids": [sid],
                        "evidence": quote,
                    },
                )
            )

    for sid, title, s in _source_sentences(sources):
        qdays, sdays = _days(question), _days(str(title) + " " + s)
        if qdays and sdays and not qdays.intersection(sdays):
            continue
        if _UNCERTAIN.search(s):
            continue
        if deadline and not re.search(r"次日|翌日|隔日|跨夜|跨日", question + s):
            end, place = deadline.groups()
            # Match the destination with a word boundary. A station entrance is
            # not automatically the final destination named in the question.
            arrival = re.findall(
                rf"({_CLOCK})\s*(?:到达|抵达|到)\s*{re.escape(place)}(?=[，、。；,;\s]|$)",
                s,
            )
            if len(arrival) == 1:
                diff = _minutes(end) - _minutes(arrival[0])
                if 0 <= diff <= 12 * 60:
                    add(
                        0,
                        "time_margin",
                        f"同日到{place}：题设截止 {end} − 到达 {arrival[0]} = {diff} 分钟",
                        sid,
                        s,
                    )
        if wants_time:
            elapsed = re.findall(
                r"(?:单程|用时|历时|时长|持续)\s*(?:为|共)?\s*(\d{1,3})\s*(分钟|小时)",
                s,
            )
            start = re.findall(
                rf"({_CLOCK})\s*(?:发车|发出|出发|开始|开演|开场|启动|启程)", s
            )
            # Avoid silently interpreting a list of departures or legs as one journey.
            if len(elapsed) == len(start) == len(re.findall(_CLOCK, s)) == 1:
                n, unit = elapsed[0]
                mins = int(n) * (60 if unit == "小时" else 1)
                if mins > 0:
                    add(
                        1,
                        "end_time",
                        f"{start[0]} + {int(n)} {unit} = {_clock_later(start[0], mins)}",
                        sid,
                        s,
                    )
        if wants_ratio:
            # Require a single, explicit same-unit whole/subset construction.
            # Other respondent/ballot conversions need a domain-specific warrant.
            ratio = re.search(
                rf"(?:总计|合计|共有|共计|共|总数为|总数是)\s*({_NUM})\s*(人次|人|份|件|张|个|册|套|次|笔)(?![次时日均])[^，,。；;]{{0,10}}[，,]\s*其中[^，,。；;0-9]{{0,16}}({_NUM})\s*\2(?![次时日均])",
                s,
            )
            if ratio and len(re.findall(_NUM, s)) == 2:
                whole, unit, part = ratio.groups()
                total, count = Decimal(whole), Decimal(part)
                if total > 0 and 0 <= count <= total:
                    exact = count * 100 / total
                    rounded = exact.quantize(Decimal("0.01"))
                    eq = "=" if rounded == exact else "≈"
                    add(
                        1,
                        "ratio",
                        f"{part}{unit} ÷ {whole}{unit} × 100% {eq} {_fmt(rounded)}%",
                        sid,
                        s,
                    )
        if wants_money:
            unit_cost = re.search(
                rf"每([件张册套份个])\s*(?:单价|售价|价格|为|收费)?\s*{_MONEY}[^。；;]{{0,12}}?(?:购入|购买|订购|买入|买|购|订)\s*({_NUM})\s*\1",
                s,
            )
            addon = re.search(
                rf"{_MONEY}\s*[，,]\s*(?:另收|加收|另付|另需支付)[^\d，,。；;]{{0,8}}{_MONEY}",
                s,
            )
            change = re.search(
                rf"原价\s*{_MONEY}\s*[，,]\s*(?:现价|优惠价|折后价)\s*{_MONEY}", s
            )
            if len(re.findall(_NUM, s)) != 2:
                continue
            if unit_cost:
                unit, price, qty = unit_cost.groups()
                add(
                    1,
                    "subtotal",
                    f"{price}元/{unit} × {qty}{unit} = {_fmt(Decimal(price) * Decimal(qty))}元",
                    sid,
                    s,
                )
            elif addon:
                a, b = addon.groups()
                add(
                    1,
                    "combined_fee",
                    f"所列两项：{a}元 + {b}元 = {_fmt(Decimal(a) + Decimal(b))}元",
                    sid,
                    s,
                )
            elif change:
                a, b = change.groups()
                add(
                    1,
                    "price_change",
                    f"原价减现价：{a}元 − {b}元 = {_fmt(Decimal(a) - Decimal(b))}元",
                    sid,
                    s,
                )
    hints.sort(key=lambda item: item[0])
    return [hint for _, hint in hints[:_MAX_HINTS]]
