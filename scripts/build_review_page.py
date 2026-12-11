#!/usr/bin/env python3
"""Build a self-contained offline paired-report reader. No model or network calls."""

import argparse
import base64
import hashlib
import json
import re
from html import escape, unescape
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ARMS = {"single": "单 Agent", "multi": "多 Agent"}
# The application's renderer emits [label](<url>) citations and escapes brackets
# in model-authored prose. Only exact URLs in the case's frozen corpus are resolved.
LINK = re.compile(r"(?<!\\)\[((?:\\.|[^\]\\\n])+)\]\(<([^<>\n]+)>\)")
MD_ESCAPE = re.compile(r"\\([\\`*_{}\[\]()#+\-.!|])")


def lines(path):
    return [
        json.loads(s)
        for s in path.read_text(encoding="utf-8").splitlines()
        if s.strip()
    ]


def ui(value):
    return escape(str(value), quote=True)


def literal(value):
    # Reverse the writer's plain_text for display, then escape exactly once
    # for this HTML context. Neither model HTML nor model URLs become live.
    return ui(unescape(MD_ESCAPE.sub(r"\1", value)))


def cite_text(raw, url_map):
    chunks, pos = [], 0
    for m in LINK.finditer(raw):
        chunks.append(literal(raw[pos : m.start()]))
        caption = literal(m[1])
        label = f"[{caption}]" if m[1].isdigit() else caption
        if m[2] in url_map:
            sid, source_title = url_map[m[2]]
            chunks.append(
                f'<button class="citation" type="button" data-source="{sid}" title="{ui(source_title)}" aria-haspopup="dialog">{label}</button>'
            )
        else:
            chunks.append(
                f'<span class="unresolved" title="此链接未匹配本题固定材料">{label}（来源未匹配）</span>'
            )
        pos = m.end()
    return "".join(chunks) + literal(raw[pos:])


def report_html(report, url_map):
    blocks = []
    for para in report.split("\n\n"):
        if not para.strip():
            continue
        if para.startswith("## ") and "\n" not in para:
            blocks.append(f"<h4>{literal(para[3:])}</h4>")
        elif para.startswith("# ") and "\n" not in para:
            blocks.append(f'<p class="report-title">{literal(para[2:])}</p>')
        else:
            blocks.append(
                "<p>"
                + "<br>".join(cite_text(s, url_map) for s in para.splitlines())
                + "</p>"
            )
    return "".join(blocks)


def token_stats(usage):
    i, o = usage.get("input_tokens"), usage.get("output_tokens")
    if usage.get("usage_complete") and isinstance(i, int) and isinstance(o, int):
        return f"{i + o:,}", f"输入 {i:,} · 输出 {o:,}"
    if i is not None or o is not None:
        return (
            "记录不全",
            f"已记录输入 {i if i is not None else '未知'} · 输出 {o if o is not None else '未知'}",
        )
    return "无记录", "未获得完整用量"


def arm_card(arm, row, sources):
    status = "missing" if row is None else row["status"]
    badge = {"missing": "未记录", "ok": "已生成", "failed": "失败"}[status]
    parts = [
        f'<article class="arm {arm}"><header><h3>{ARMS[arm]}</h3><span class="badge {status}">{badge}</span></header>'
    ]
    if row is None:
        return (
            "".join(parts)
            + '<p class="empty">本题本轮暂时没有这组的运行记录。</p></article>'
        )
    total, token_detail = token_stats(row.get("usage") or {})
    duration = (
        f"{row['duration_s']:,.1f} 秒"
        if isinstance(row.get("duration_s"), (float, int))
        else "无记录"
    )
    parts.append(
        '<dl class="metrics">'
        + "".join(
            f"<div><dt>{k}</dt><dd>{v}</dd><small>{sub}</small></div>"
            for k, v, sub in [
                ("耗时", duration, "本次尝试"),
                ("Token 数", ui(total), ui(token_detail)),
                (
                    "模型调用",
                    ui(row.get("model_calls", "未知")),
                    f"检索 {ui(row.get('search_queries', '未知'))} 次",
                ),
            ]
        )
        + "</dl>"
    )
    if status == "failed":
        parts.append(
            '<p class="empty">此轮未生成报告。运行时记录的错误如下。</p><pre class="error">'
            + ui(json.dumps(row.get("error", {}), ensure_ascii=False, indent=2))
            + "</pre>"
        )
    else:
        parts.append(
            '<div class="report">' + report_html(row["report"], sources) + "</div>"
        )
    trace = (row.get("details") or {}).get("messages") or []
    if trace:
        parts.append(
            f'<details class="trace"><summary>消息交接记录 · {len(trace)} 条</summary><ol>'
        )
        for msg in trace:
            parts.append(
                "<li><strong>"
                + ui(msg.get("kind", ""))
                + "</strong><div>"
                + ui(msg.get("sender", ""))
                + " → "
                + ui(msg.get("recipient", ""))
                + "</div><small>消息 "
                + ui(msg.get("message_id", ""))
                + "</small></li>"
            )
        parts.append("</ol></details>")
    parts.append("</article>")
    return "".join(parts)


CSS = """
:root{font:16px/1.65 -apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei",sans-serif;color:#202e37;background:#f4f3ee;--teal:#135d53;--orange:#834c2f;--line:#d4dbd7}
*{box-sizing:border-box}[hidden]{display:none!important}body{margin:0}main{max-width:88rem;margin:auto;padding:2.4rem 3vw 5rem}h1,h2,h3,h4,p{margin-top:0}
header.mast{border-top:4px solid #243e40;padding-top:1.2rem}.overline{color:#416353;font-weight:700;letter-spacing:.1em;font-size:.8rem}
h1{font-size:clamp(1.8rem,3vw,2.7rem);line-height:1.22;margin:.3rem 0 .7rem}h2{font-size:clamp(1.2rem,2.2vw,1.6rem);max-width:58em;line-height:1.5;margin:.25rem 0 1rem}
.meta{font-size:.92rem;color:#445457}.tally{display:flex;gap:.6rem;flex-wrap:wrap;padding:0;margin:1rem 0}.tally span{padding:.25rem .7rem;border:1px solid var(--line);border-radius:3px;background:#fbfbf8}
nav{display:flex;align-items:center;flex-wrap:wrap;gap:.9rem;background:#e9eee8;border-block:1px solid var(--line);padding:.8rem 1rem;margin:1.5rem 0}
nav label{display:flex;align-items:center;gap:.4rem;font-size:.9rem;font-weight:600}select,button{font:inherit}select{min-width:7rem;max-width:100%;border:1px solid #b5c1b8;border-radius:4px;background:white;padding:.28rem}button{cursor:pointer}
.pair{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:1.15rem;align-items:start}.arm{background:#fff;border:1px solid var(--line);border-top:4px solid var(--orange);border-radius:4px;min-width:0;overflow:hidden}
.arm.multi{border-top-color:var(--teal)}.arm header{display:flex;align-items:center;justify-content:space-between;padding:.95rem 1.25rem .65rem}.arm h3{margin:0;font-size:1.24rem}
.badge{font-size:.84rem;background:#e4eee6;color:#24543a;padding:.1rem .55rem;border-radius:20px}.badge.failed{background:#f8e6de;color:#7b3619}.badge.missing{color:#525a60;background:#edf0f1}
.metrics{margin:0;display:grid;grid-template-columns:1fr 1.4fr 1fr;border-block:1px solid #e3e6df;background:#fafbf8;padding:.65rem 1.25rem;gap:.4rem}.metrics dt{color:#556265;font-size:.77rem}.metrics dd{font-size:1.02rem;margin:0;font-variant-numeric:tabular-nums;font-weight:600}.metrics small{display:block;font-size:.73rem;color:#5f686b}
.report,.empty,.error{margin:1rem 1.25rem;overflow-wrap:anywhere}.report h4{font-size:1.08rem;padding-top:1rem;border-top:1px solid #e1e6df;margin:1rem 0 .35rem}.report p{margin:.4rem 0 .8rem;line-height:1.8}.report-title{font-size:.84rem;font-weight:600;color:#616d67}
.citation,.material{border:1px solid #abc7b9;color:#154d44;background:#f1f7f3;font-size:.85em;padding:.05em .35em;border-radius:4px}.citation:hover,.material:hover{background:#dcefe2}.citation:focus-visible,button:focus-visible,select:focus-visible{outline:3px solid #396984;outline-offset:3px}.unresolved{color:#875430}
details{border-top:1px solid var(--line);padding:.8rem 1.25rem}.trace li{margin:.6rem 0}.trace small{overflow-wrap:anywhere}.note{color:#56666b;font-size:.9rem}
summary{cursor:pointer}.case-materials{margin:1rem 0;padding:.6rem 0}.material{margin:.3rem .4rem .1rem 0}.error{font-size:.82rem}
dialog{max-width:min(46rem,92vw);max-height:80vh;overflow:auto;border:1px solid #b5c4b9;border-radius:6px;padding:1.5rem;background:#fff;color:inherit}dialog::backdrop{background:#15272380}dialog p{white-space:pre-wrap;overflow-wrap:anywhere}dialog button{padding:.3rem .8rem;background:#edf4ec;border:1px solid #b2bfb5;border-radius:4px}
@media (max-width:780px){.pair{grid-template-columns:1fr}main{padding:1.2rem .8rem 3rem}.metrics{padding:.6rem 1rem}nav{gap:.5rem}}
"""
JS = """
'use strict';
const caseSelect=document.querySelector('#case-select'), repeatSelect=document.querySelector('#repeat-select');
const panels=[...document.querySelectorAll('[data-pair]')], cases=[...document.querySelectorAll('[data-case-head]')];
function show(){for(const p of panels) p.hidden=p.dataset.pair!==caseSelect.value+'-'+repeatSelect.value;
for(const h of cases)h.hidden=h.dataset.caseHead!==caseSelect.value;
document.querySelector('#location').textContent='第 '+(caseSelect.selectedIndex+1)+' / '+caseSelect.options.length+' 题';}
caseSelect.addEventListener('change',show);repeatSelect.addEventListener('change',show);show();
const modal=document.querySelector('dialog'), body=document.querySelector('#source-content');
document.addEventListener('click',e=>{const b=e.target.closest('button[data-source]');if(!b)return;
const t=document.getElementById('doc-'+b.dataset.source);if(!t)return;
body.replaceChildren(t.content.cloneNode(true));modal.showModal();});
document.querySelector('#close-source').addEventListener('click',()=>modal.close());
"""


def build(data: Path, run: Path, out: Path):
    manifest = json.loads((run / "manifest.json").read_text(encoding="utf-8"))
    for name in ("cases", "corpus"):
        digest = hashlib.sha256((data / f"{name}.jsonl").read_bytes()).hexdigest()
        if manifest.get(f"{name}_sha256") != digest:
            raise ValueError(f"{name}.jsonl 与该次运行的 manifest 不匹配")
    case_rows = {c["id"]: c for c in lines(data / "cases.jsonl")}
    ids, repeats = manifest["cases"], manifest["repeats"]
    if (
        not ids
        or len(set(ids)) != len(ids)
        or not set(ids) <= case_rows.keys()
        or type(repeats) is not int
        or repeats < 1
    ):
        raise ValueError("manifest 的题号或轮数无效")
    by_case = {cid: {} for cid in ids}
    templates, sources = [], []
    for doc in lines(data / "corpus.jsonl"):
        cid = doc["case_id"]
        if cid not in by_case:
            continue
        sid = len(templates)
        if doc["url"] in by_case[cid]:
            raise ValueError("本题的来源 URL 重复")
        by_case[cid][doc["url"]] = (sid, doc["title"])
        templates.append(
            f'<template id="doc-{sid}"><span class="overline">{ui(doc["id"])} · 固定材料</span><h2>{ui(doc["title"])}</h2><p>{ui(doc["text"])}</p></template>'
        )
        sources.append((cid, sid, doc))
    rows = {}
    for row in lines(run / "raw.jsonl"):
        key = row["case_id"], row["repeat"], row["arm"]
        if (
            key in rows
            or key[0] not in ids
            or key[2] not in ARMS
            or type(key[1]) is not int
            or not 1 <= key[1] <= repeats
            or row["status"] not in {"ok", "failed"}
        ):
            raise ValueError("raw.jsonl 存在重复或不属于该运行的记录")
        rows[key] = row
    expected = len(ids) * repeats * len(ARMS)
    ok = sum(r["status"] == "ok" for r in rows.values())
    # Hash the one fixed program so generated/model text cannot register scripts.
    script_hash = base64.b64encode(hashlib.sha256(JS.encode()).digest()).decode()
    chunks = [
        f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'sha256-{script_hash}'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'"><title>报告对比 · 第十四题</title><style>{CSS}</style></head><body><main>
<header class="mast"><div class="overline">第十四题　/　配对实验</div><h1>单 Agent 与多 Agent 的调研报告</h1><p class="meta">模型 <strong>{ui(manifest["model"])}</strong>　·　{len(ids)} 道题　·　每组每题 {repeats} 轮</p></header>
<div class="tally"><span>预期 {expected} 份</span><span>已生成 {ok} 份</span><span>失败 {len(rows) - ok} 份</span><span>未记录 {expected - len(rows)} 份</span></div>
<p class="note">本页展示组别，适合答辩及核对结果。独立盲评请使用单独的匿名报告。点击报告中的引用编号即可查看本题固定材料。</p>
<nav aria-label="选择题目和轮次"><label>题目<select id="case-select">"""
    ]
    for i, cid in enumerate(ids):
        chunks.append(
            f'<option value="{i}">{ui(cid)} · {ui(case_rows[cid]["category"])}</option>'
        )
    chunks.append('</select></label><label>轮次<select id="repeat-select">')
    chunks.extend(
        f'<option value="{r}">第 {r} 轮</option>' for r in range(1, repeats + 1)
    )
    chunks.append('</select></label><span id="location" role="status"></span></nav>')
    for i, cid in enumerate(ids):
        c = case_rows[cid]
        hidden = "" if i == 0 else " hidden"
        chunks.append(
            f'<section data-case-head="{i}"{hidden}><div class="overline">{ui(cid)}　{ui(c["category"])}</div><h2>{ui(c["question"])}</h2><details class="case-materials"><summary>查看本题全部固定材料</summary>'
        )
        for _, sid, doc in (item for item in sources if item[0] == cid):
            chunks.append(
                f'<button type="button" class="material" data-source="{sid}" aria-haspopup="dialog">{ui(doc["id"])}　{ui(doc["title"])}</button>'
            )
        chunks.append("</details></section>")
        for r in range(1, repeats + 1):
            hidden = "" if i == 0 and r == 1 else " hidden"
            chunks.append(
                f'<section class="pair" data-pair="{i}-{r}" aria-label="第 {r} 轮配对报告"{hidden}>'
            )
            chunks.extend(
                arm_card(arm, rows.get((cid, r, arm)), by_case[cid]) for arm in ARMS
            )
            chunks.append("</section>")
    chunks.extend(templates)
    chunks.append(
        f'</main><dialog aria-label="固定材料原文"><div id="source-content"></div><button type="button" id="close-source" autofocus>返回报告</button></dialog><script>{JS}</script></body></html>'
    )
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("".join(chunks), encoding="utf-8")
    return expected, ok, len(rows) - ok


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--data", type=Path, default=ROOT / "eval")
    p.add_argument("--run", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True, help="Output HTML file")
    args = p.parse_args()
    expected, ok, failed = build(args.data, args.run, args.out)
    print(f"已生成 {args.out}，预期 {expected} 份，已生成 {ok} 份，失败 {failed} 份。")
