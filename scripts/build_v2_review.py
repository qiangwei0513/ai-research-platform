#!/usr/bin/env python3
r"""Build a standalone, unblinded HTML reader from version_comparison packets and scores.

Usage:
    python3 scripts/build_v2_review.py --suite 开发集 PACK SCORE.json \
        --suite 独立留出集 OTHER_PACK OTHER_SCORE.json --out review.html
    # Optionally repeat --rater SUITE CSV for each sheet used to compute a score.
    # Optionally give context with --review-note SUITE TEXT.
    # Override historical version labels with --arm-label SUITE new_multi "多 Agent v3".
"""

import argparse
import csv
import hashlib
import json
import math
import statistics
from pathlib import Path

ARMS = ("single", "legacy_multi", "new_multi")
FOUR_ARMS = ("single", "legacy_multi", "intermediate_multi", "new_multi")
TEAM_ARMS = ("single", "legacy_multi", "strong_single", "new_multi")
SEALED = ("public/reports.jsonl", "public/reference.jsonl", "private/blind-key.jsonl")
COST = ("seconds", "model_calls", "searches", "tokens")


def require(test, message):
    if not test:
        raise ValueError(message)


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def rows(path):
    return [
        json.loads(s)
        for s in path.read_text(encoding="utf-8").splitlines()
        if s.strip()
    ]


def index(records, field):
    mapping = {r[field]: r for r in records}
    require(len(mapping) == len(records), f"重复的 {field}")
    return mapping


def close(actual, expected):
    if expected is None:
        return actual is None
    return type(actual) in (int, float) and math.isclose(
        actual, expected, abs_tol=1e-10
    )


def mean(values):
    present = [v for v in values if v is not None]
    return statistics.mean(present) if present else None


def load_sheet(path, keys, refs):
    with path.open(encoding="utf-8-sig", newline="") as handle:
        sheet = index(list(csv.DictReader(handle)), "blind_id")
    require(
        set(sheet) == {bid for bid, k in keys.items() if k["status"] == "ok"},
        f"评分表与已完成报告不匹配 {path}",
    )
    result = {}
    for bid, row in sheet.items():
        cid = keys[bid]["case_id"]
        point_ids = [p["id"] for p in refs[cid]["points"]]
        covered = (
            row["covered_ids"].strip().split("|") if row["covered_ids"].strip() else []
        )
        n, m = int(row["claims_total"]), int(row["claims_supported"])
        require(
            row["case_id"] == cid
            and row["reviewed"].strip() == "1"
            and row["possible_point_ids"] == "|".join(point_ids)
            and len(set(covered)) == len(covered)
            and set(covered) <= set(point_ids)
            and 0 <= m <= n,
            f"评分无效 {bid}",
        )
        result[bid] = {
            "covered": covered,
            "total": n,
            "supported": m,
            "notes": row["notes"],
        }
    return result


def load_suite(label, packet, score_path, raters, note, names=None):
    meta = read(packet / "private/manifest.json")
    hashes = {f: hashlib.sha256((packet / f).read_bytes()).hexdigest() for f in SEALED}
    layout = {
        1: (ARMS, {"legacy", "new"}),
        2: (FOUR_ARMS, {"legacy", "intermediate", "new"}),
        3: (TEAM_ARMS, {"legacy", "new"}),
    }.get(meta["schema_version"])
    require(
        layout and set(meta["runs"]) == layout[1] and hashes == meta["artifacts"],
        f"{label} 盲评包校验失败",
    )
    arms = layout[0]
    arm_names = {"single": "单 Agent", "legacy_multi": "多 Agent v1"}
    if "intermediate_multi" in arms:
        arm_names["intermediate_multi"] = "多 Agent v2"
    arm_names["new_multi"] = (
        "多 Agent v3" if "intermediate_multi" in arms else "多 Agent v2"
    )
    if arms == TEAM_ARMS:
        require(meta["runs"]["new"].get("team_pair") is True, f"{label} 实验组标记缺失")
        arm_names.update(
            legacy_multi="多 Agent v3",
            strong_single="强单 Agent",
            new_multi="多 Agent v4",
        )
    require(
        all(a in arms and name.strip() for a, name in (names or {}).items()),
        f"{label} 实验组或显示名称无效",
    )
    arm_names.update(names or {})
    require(
        len(set(arm_names.values())) == len(arms), f"{label} 实验组显示名称不可重复"
    )
    sc = read(score_path)
    require(
        all(sc[k] == meta[k] for k in ("conditions", "runs")),
        f"{label} 分数与运行清单不符",
    )
    cids, repeats = sc["conditions"]["cases"], sc["conditions"]["repeats"]
    ref = index(rows(packet / SEALED[1]), "case_id")
    rep = index(rows(packet / SEALED[0]), "blind_id")
    keys = index(rows(packet / SEALED[2]), "blind_id")
    scores = index(sc["per_case"], "case_id")
    require(
        len(cids) == len(set(cids)) == sc["case_count"]
        and cids
        and repeats > 0
        and set(cids) == set(ref) == set(scores)
        and set(rep) == set(keys)
        and len(keys) == sc["attempts"] == len(cids) * repeats * len(arms)
        and set(sc["arms"]) == set(sc["denominators"]) == set(arms),
        f"{label} 题目或报告数量不一致",
    )
    require(
        not raters
        or (
            len(raters) == sc["rater_count"]
            and len({p.resolve() for p in raters}) == len(raters)
        ),
        f"{label} 需提供计分时使用的所有评分表",
    )
    sheets = [load_sheet(p, keys, ref) for p in raters]
    matrix = {}
    for bid, key in keys.items():
        cid, r, a, ok = (key[k] for k in ("case_id", "repeat", "arm", "status"))
        report = rep[bid]
        require(
            cid in ref
            and type(r) is int
            and 1 <= r <= repeats
            and a in arms
            and ok in ("ok", "failed")
            and ok == report["status"]
            and cid == report["case_id"]
            and ref[cid]["question"] == report["question"]
            and (cid, r, a) not in matrix
            and (ok == "ok") == bool(report["report"].strip()),
            f"{label} 报告身份或状态不符 {bid}",
        )
        grades = [s[bid] for s in sheets] if ok == "ok" else []
        matrix[cid, r, a] = {**key, "text": report["report"], "grades": grades}
    cases = []
    for cid in cids:
        trials = [{a: matrix[cid, r, a] for a in arms} for r in range(1, repeats + 1)]
        for arm in arms:
            group = [trial[arm] for trial in trials]
            expected = {k: mean(t[k] for t in group) for k in COST}
            expected["completion"] = mean(t["status"] == "ok" for t in group)
            if sheets:
                n = len(ref[cid]["points"])
                expected["coverage_all"] = mean(
                    mean(len(g["covered"]) / n for g in t["grades"])
                    if t["status"] == "ok"
                    else 0
                    for t in group
                )
                expected["support_completed"] = mean(
                    mean(g["supported"] / g["total"] for g in t["grades"] if g["total"])
                    for t in group
                )
            for k, v in expected.items():
                require(
                    close(scores[cid][arm][k], v),
                    f"{label} {cid} {arm} 的 {k} 与输入不符",
                )
        cases.append({**ref[cid], "trials": trials, "metrics": scores[cid]})
    for arm, stats in sc["arms"].items():
        for metric, value in stats.items():
            require(
                close(value, mean(scores[c][arm][metric] for c in cids)),
                f"{label} {arm} 总表与分题指标不匹配",
            )
        d = sc["denominators"][arm]
        group = [t for (_, _, a), t in matrix.items() if a == arm]
        require(
            (d["attempts"], d["completed"], d["attempts_with_complete_tokens"])
            == (
                len(group),
                sum(t["status"] == "ok" for t in group),
                sum(t["tokens"] is not None for t in group),
            ),
            f"{label} {arm} 分母不匹配",
        )
        require(
            d["cases_with_complete_tokens"]
            == sum(scores[c][arm]["tokens"] is not None for c in cids),
            f"{label} {arm} 含 Token 记录的题数不符",
        )
        if sheets:
            scored_reports = sum(any(g["total"] for g in t["grades"]) for t in group)
            scored_cases = sum(
                scores[c][arm]["support_completed"] is not None for c in cids
            )
            require(
                (
                    d["reports_with_scorable_claims"],
                    d["cases_with_scorable_claims"],
                    d["cases_for_coverage"],
                )
                == (scored_reports, scored_cases, len(cids)),
                f"{label} {arm} 评分分母不匹配",
            )
    comparisons = sc.get("paired_case_coverage", {})
    pairs = (
        {(a, b) for i, a in enumerate(arms) for b in arms[:i]}
        if sc["rater_count"]
        else set()
    )
    require(
        set(comparisons) == {f"{a}_vs_{b}" for a, b in pairs},
        f"{label} 配对项缺失或多余",
    )
    for key, pair in comparisons.items():
        first, second = pair["first_arm"], pair["second_arm"]
        require(
            (first, second) in pairs and key == f"{first}_vs_{second}",
            f"{label} 配对项错位",
        )
        diffs = [
            scores[c][first]["coverage_all"] - scores[c][second]["coverage_all"]
            for c in cids
        ]
        require(
            (pair["wins"], pair["ties"], pair["losses"], pair["cases"])
            == (
                sum(x > 1e-9 for x in diffs),
                sum(abs(x) <= 1e-9 for x in diffs),
                sum(x < -1e-9 for x in diffs),
                len(cids),
            )
            and close(pair["mean_delta"], mean(diffs)),
            f"{label} 逐题配对结果与覆盖率不符",
        )
    summary = {
        k: sc[k]
        for k in (
            "rater_count",
            "arms",
            "denominators",
            "conditions",
            "case_count",
            "attempts",
        )
    }
    return {
        "label": label,
        "note": note,
        "arm_labels": {a: arm_names[a] for a in arms},
        "cases": cases,
        **summary,
        "paired": list(sc.get("paired_case_coverage", {}).values()),
    }


CSS = """
:root{font-family:system-ui,-apple-system,"Microsoft YaHei",sans-serif;color:#203236;background:#f4f5f0;
--line:#cbd6d3;--teal:#155b52;--white:#fff;--ink:#25383b}
*{box-sizing:border-box}[hidden]{display:none!important}body{margin:0}main{width:min(96%,94rem);margin:2rem auto 5rem}
header{border-top:5px solid var(--teal);padding:1rem 0 .3rem}h1{font-size:clamp(1.8rem,4vw,3rem);margin:.1em 0}
h2,h3,h4{line-height:1.45}h2{margin:1.6rem 0 .4rem}p{line-height:1.65}header small{color:var(--teal);font-weight:700;letter-spacing:.09em}
button,select{font:inherit}button,select,summary{cursor:pointer}button,select{border:1px solid #859996;border-radius:.4rem;background:white;color:var(--ink);padding:.4rem .85rem}
button[aria-pressed=true]{background:var(--teal);color:#fff}button:focus-visible,select:focus-visible,summary:focus-visible{outline:3px solid #c37428;outline-offset:2px}
nav,.controls{display:flex;gap:.6rem;align-items:center;flex-wrap:wrap;margin:1rem 0}.controls label{display:flex;gap:.35rem;align-items:center}
.scroll{overflow-x:auto;margin:.65rem 0}table{width:100%;border-collapse:collapse;background:white;font-variant-numeric:tabular-nums;font-size:.92rem}
td,th{padding:.55rem .7rem;text-align:left;border-bottom:1px solid var(--line);white-space:nowrap}thead th{background:#e7eeea}
.cards{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:.85rem;margin:1rem 0}
.cards.four{grid-template-columns:repeat(4,minmax(0,1fr))}
article,details.panel{background:white;border:1px solid var(--line);border-radius:.55rem;padding:.9rem 1rem}
article{border-top:4px solid #546d87}article.legacy_multi{border-top-color:#9b784e}article.intermediate_multi,article.strong_single{border-top-color:#7763a4}article.new_multi{border-top-color:var(--teal)}
h3,h4{margin:.25rem 0 .5rem}details{margin:.55rem 0}summary{color:var(--teal);font-weight:600}
.note{color:#486164}.report,.source,.review,.raw{overflow-wrap:anywhere;white-space:pre-wrap;line-height:1.7}
a{color:#075d5a}.raw{font-family:ui-monospace,monospace;font-size:.9rem}ol{padding-left:1.5rem}.docs details{border-bottom:1px solid var(--line);padding:.35rem 0}
@media(max-width:78rem){.cards.four{grid-template-columns:repeat(2,minmax(0,1fr))}}@media(max-width:62rem){.cards{grid-template-columns:repeat(2,minmax(0,1fr))}}@media(max-width:46rem){.cards,.cards.four{grid-template-columns:1fr}}@media print{nav,.controls{display:none}.cards{display:block}article{break-inside:auto}body{background:white}}
"""

HTML = """<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>写作报告版本对照</title><style>__CSS__</style><main>
<header><small>题目十四 / 实验复核</small><h1>写作报告版本对照</h1><p>选择数据集、题目和轮次，可并排查阅原报告、对照必答点，并核对固定材料中的引文。</p></header>
<noscript>请启用本地 JavaScript 查看报告。页面不会连接网络。</noscript>
<nav id="tabs" aria-label="选择数据集"></nav><section id="overview" aria-live="polite"></section>
<div class="controls"><label>题目<select id="cases"></select></label><label>轮次<select id="repeats"></select></label></div>
<section id="detail"></section></main><script type="application/json" id="data">__DATA__</script><script>__JS__</script></html>"""

JS = r"""
'use strict';
const data=JSON.parse(document.getElementById('data').textContent);
const by=id=>document.getElementById(id);
const el=(tag,txt,cls)=>{const n=document.createElement(tag);if(txt!=null)n.textContent=txt;if(cls)n.className=cls;return n};
const add=(p,tag,txt,cls)=>p.appendChild(el(tag,txt,cls));
const fmt=(v,n=1)=>v==null?'—':v.toLocaleString('zh-CN',{maximumFractionDigits:n});
const pct=v=>v==null?'—':fmt(v*100,1)+'%';
const tally=(m,n)=>fmt(m,0)+' / '+fmt(n,0);
const metrics=m=>[pct(m.completion),pct(m.coverage_all),pct(m.support_completed),fmt(m.seconds),fmt(m.model_calls),fmt(m.searches),fmt(m.tokens)];
const metricNames=['完成率','必答点覆盖率','主张支持率','耗时（秒）','模型调用','检索次数','Token'];
function table(parent,heads,rows){
 const t=add(add(parent,'div',null,'scroll'),'table');const h=add(add(t,'thead'),'tr');
 heads.forEach(x=>{const th=add(h,'th',x);th.scope='col'});const b=add(t,'tbody');
 rows.forEach(cells=>{const r=add(b,'tr');cells.forEach((x,i)=>{const col=add(r,i?'td':'th',x);if(!i)col.scope='row'})});return t;
}
function box(p,title,cls='panel'){const d=add(p,'details',null,cls);add(d,'summary',title);return d;}
function resetOptions(select,labels){select.replaceChildren(...labels.map((t,i)=>{const o=el('option',t);o.value=i;return o}));}
function drawSummary(s){
 const arms=s.arm_labels, armKeys=Object.keys(arms);
 const p=by('overview');p.replaceChildren();add(p,'h2',s.label+' · 整体结果');
 const c=s.conditions;add(p,'p',armKeys.length+' 个实验组，'+s.case_count+' 道题，每题每组 '+c.repeats+' 轮，共 '+s.attempts+' 次尝试。使用 '+c.model+'，计分表 '+s.rater_count+' 份。');
 if(s.note)add(p,'p',s.note,'note');
 table(p,['实验组',...metricNames],armKeys.map(a=>[arms[a],...metrics(s.arms[a])]));
 const d=box(p,'评分口径、分母与实验条件');
 add(d,'p','各题等权，先在题内对评阅表和重复试次按评分规则求平均，再对题目求平均。失败计入完成率和覆盖率，覆盖率记零。无可核验主张时支持率无定义；缺少完整 Token 记录时该条不参与 Token 均值。破折号表示未评或无有效分母。');
 table(d,['实验组','成功 / 尝试','支持率适用报告 / 尝试','支持率适用题 / 总题','完整 Token 记录 / 尝试'],armKeys.map(a=>{const x=s.denominators[a];return [arms[a],tally(x.completed,x.attempts),x.reports_with_scorable_claims==null?'—':tally(x.reports_with_scorable_claims,x.attempts),x.cases_with_scorable_claims==null?'—':tally(x.cases_with_scorable_claims,s.case_count),tally(x.attempts_with_complete_tokens,x.attempts)]}));
 add(d,'p','每份报告最多 '+c.model_call_cap+' 次模型调用、'+c.query_cap+' 次检索，每次最多 '+c.hits_per_query+' 条材料。单次输出上限 '+c.output_tokens_per_call_cap+' tokens，总时限 '+c.wall_clock_cap_s+' 秒。人工介入'+(c.hitl?'开启。':'关闭。'));
 add(d,'p','共同写作要求　'+c.report_instruction);
 if(s.paired.length){
  table(d,['覆盖率对照','前者胜 / 平 / 负（题）','平均差（百分点）'],s.paired.map(r=>[arms[r.first_arm]+' 对 '+arms[r.second_arm],[r.wins,r.ties,r.losses].join(' / '),fmt(r.mean_delta*100,2)]));
 }
 add(p,'p','解读时请按数据集分别比较。重复试次共享题目和材料，独立样本单位是题目。开发集可用于诊断；留出集的小样本结果也仅适用于本次材料、模型和预算。该页面已揭盲，不适合发给仍在打分的评阅者。','note');
}
function report(p,text,docs){
 const main=add(p,'div',null,'report');let pos=0;
 // Only exact, frozen URLs become local links. Everything else stays literal.
 const re=/(?<!\\)\[((?:\\.|[^\]\\\n])+)\]\(<([^<>\n]+)>\)/g;
 for(const m of text.matchAll(re)){
   const i=docs.findIndex(x=>x.url===m[2]);if(i<0)continue;
   main.append(document.createTextNode(text.slice(pos,m.index)));
   const a=add(main,'a','['+m[1]+']');a.href='#doc-'+i;
   a.onclick=e=>{e.preventDefault();const dest=by('doc-'+i);dest.parentElement.open=true;dest.open=true;const title=dest.querySelector('summary');title.focus();title.scrollIntoView({block:'nearest'})};
   pos=m.index+m[0].length;
 }
 main.append(document.createTextNode(text.slice(pos)));add(box(p,'查看未加工的原报告',''),'pre',text,'raw');
}
function drawCase(s){
 const arms=s.arm_labels, armKeys=Object.keys(arms);
 const c=s.cases[Number(by('cases').value)], j=Number(by('repeats').value);
 const p=by('detail');p.replaceChildren();add(p,'h2',c.case_id+' · '+c.question);
 const d=box(p,'本题各组均值（含本题所有轮次）');
 table(d,['实验组',...metricNames],armKeys.map(a=>[arms[a],...metrics(c.metrics[a])]));
 const ref=box(p,'必答点与依据材料 · '+c.points.length+' 项');const ol=add(ref,'ol');
 c.points.forEach(x=>add(ol,'li',x.id+'　'+x.text+'　〔'+x.sources.join('、')+'〕'));
 const cards=add(p,'div',null,armKeys.length===4?'cards four':'cards');
 armKeys.forEach(a=>{
   const t=c.trials[j][a], card=add(cards,'article',null,a);add(card,'h3',arms[a]);add(card,'small',t.blind_id);
   add(card,'p',(t.status==='ok'?'已完成':'生成失败')+' · '+fmt(t.seconds)+' 秒 · 模型 '+fmt(t.model_calls)+' 次 · 检索 '+fmt(t.searches)+' 次 · '+fmt(t.tokens)+' Token','note');
   if(t.status!=='ok'){add(card,'p','此轮没有报告。评分时必答点覆盖率计零，主张支持率无有效分母。');return;}
   const g=box(card,'查看本报告的评分','');
   if(!t.grades.length)add(g,'p',s.rater_count?'此页未附逐报告评分表，可查看上方本题均值。':'此次计分未提供评分表。');
   t.grades.forEach((v,i)=>{add(g,'h4','评分表 '+(i+1));add(g,'p','覆盖 '+tally(v.covered.length,c.points.length)+' 项'+(v.covered.length?'（'+v.covered.join('、')+'）':'')+'。支持主张 '+tally(v.supported,v.total)+' 条，支持率 '+(v.total?pct(v.supported/v.total):'—（无可评分主张）')+'。');if(v.notes)add(g,'p',v.notes,'review')});
   report(card,t.text,c.documents);
 });
 const docs=box(p,'固定来源原文 · '+c.documents.length+' 份','panel docs');
 c.documents.forEach((o,i)=>{const f=box(docs,o.id+' · '+o.title,'');f.id='doc-'+i;add(f,'p',o.text,'source');add(f,'small',o.url,'source')});
}
let current;
function choose(i){current=data[i];[...by('tabs').children].forEach((b,j)=>b.setAttribute('aria-pressed',String(i===j)));
 drawSummary(current);resetOptions(by('cases'),current.cases.map(c=>c.case_id));resetOptions(by('repeats'),Array.from({length:current.conditions.repeats},(_,j)=>'第 '+(j+1)+' 轮'));drawCase(current);
}
data.forEach((s,i)=>{const b=add(by('tabs'),'button',s.label);b.type='button';b.onclick=()=>choose(i)});
by('cases').onchange=()=>drawCase(current);by('repeats').onchange=()=>drawCase(current);choose(0);
"""


def render(suites):
    # JSON is placed in a raw-text element. Escape all HTML delimiters before insertion.
    payload = json.dumps(
        suites, ensure_ascii=False, allow_nan=False, separators=(",", ":")
    )
    payload = (
        payload.replace("&", r"\u0026").replace("<", r"\u003c").replace(">", r"\u003e")
    )
    return (
        HTML.replace("__CSS__", CSS).replace("__JS__", JS).replace("__DATA__", payload)
    )


def main():
    p = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    p.add_argument(
        "--suite",
        nargs=3,
        action="append",
        metavar=("LABEL", "PACK", "SCORE"),
        required=True,
    )
    p.add_argument(
        "--rater", nargs=2, action="append", default=[], metavar=("LABEL", "CSV")
    )
    p.add_argument(
        "--review-note", nargs=2, action="append", default=[], metavar=("LABEL", "TEXT")
    )
    p.add_argument(
        "--arm-label",
        nargs=3,
        action="append",
        default=[],
        metavar=("LABEL", "ARM", "TEXT"),
        help="Override a version label for this suite only",
    )
    p.add_argument("--out", type=Path, required=True)
    args = p.parse_args()
    labels = [x[0] for x in args.suite]
    try:
        require(
            len(set(labels)) == len(labels) and all(x.strip() for x in labels),
            "无效或重复的数据集标签",
        )
        require(
            all(x in labels for x, _ in args.rater + args.review_note),
            "评分选项中存在未知数据集标签",
        )
        aliases = {}
        for label, arm, name in args.arm_label:
            group = aliases.setdefault(label, {})
            require(
                label in labels and arm not in group,
                "实验组显示名称对应未知数据集或重复设置",
            )
            group[arm] = name
        notes = dict(args.review_note)
        require(len(notes) == len(args.review_note), "同一数据集不能重复添加说明")
        target = args.out.resolve()
        require(target.suffix.lower() in (".html", ".htm"), "请输出至 HTML 文件")
        suites = []
        for label, raw, score in args.suite:
            packet = Path(raw)
            require(
                not target.is_relative_to((packet / "public").resolve()),
                "揭盲结果不能写入盲评公共目录",
            )
            suites.append(
                load_suite(
                    label,
                    packet,
                    Path(score),
                    [Path(path) for suite, path in args.rater if suite == label],
                    notes.get(label, ""),
                    aliases.get(label),
                )
            )
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(render(suites), encoding="utf-8")
    except (OSError, KeyError, TypeError, ValueError) as exc:
        p.exit(2, f"无法生成查看器：{exc}\n")
    print(target)


if __name__ == "__main__":
    main()
