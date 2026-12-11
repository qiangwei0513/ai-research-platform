"use strict";

// 当前报告留在内存；账号模块管理登录和服务端历史，模型调用始终经过同源 Go 接口。
const $ = (id) => document.getElementById(id);
const form = $("research-form");
const queryInput = $("query");
const tabs = [...document.querySelectorAll("[data-tab]")];
const state = { busy: false, result: null, query: "", mode: "research", startedAt: 0, taskId: null, ownerId: null };
let toastTimer;
let taskWatchTimer;
let taskWatchVersion = 0;
let pendingSubmission = null;
let stopTaskEvents;
let taskElapsedTimer;
const activeTaskKey = "zhixu.activeTask.v1";

function rememberTask() {
  try {
    if (state.taskId && state.ownerId) sessionStorage.setItem(activeTaskKey, JSON.stringify({ id: state.taskId, ownerId: state.ownerId }));
    else sessionStorage.removeItem(activeTaskKey);
  } catch { /* The history API remains available without browser storage. */ }
}

function forgetTask() { try { sessionStorage.removeItem(activeTaskKey); } catch {} }

function currentMode() {
  return form.elements.mode.value;
}

function updateInput() {
  const length = Array.from(queryInput.value.trim()).length;
  $("query-count").textContent = `${length} / 5000`;
  $("query-count").classList.toggle("over-limit", length > 5000);
  queryInput.setCustomValidity(length > 5000 ? "问题不能超过 5000 个字符。" : "");
  $("form-error").hidden = true;
}

function updateMode() {
  const research = currentMode() === "research";
  $("review-option").hidden = !research;
  $("review-plan").disabled = state.busy || !research || !Account.currentUser();
  $("submit-label").textContent = research ? "生成研究报告" : "发送问题";
  $("mode-description").textContent = research
    ? "规划搜索，交叉整理资料，生成带来源的报告。"
    : "直接回答，必要时搜索。每次提问独立处理。";
}

function setView(view) {
  for (const name of ["empty", "waiting", "error", "success"]) {
    $(`${name}-state`).hidden = name !== view;
  }
  $("result-placeholder").hidden = view !== "empty";
  $("result-actions").hidden = view !== "success";
  $("result-card").setAttribute("aria-busy", String(view === "waiting"));
}

function setBusy(busy) {
  state.busy = busy;
  queryInput.disabled = busy;
  $("mode-switch").disabled = busy;
  $("submit-button").disabled = busy;
  $("fresh-search").disabled = busy;
  $("review-plan").disabled = busy || currentMode()!=="research" || !Account.currentUser();
  Account.setBusy(busy);
  document.querySelectorAll("[data-example]").forEach((button) => { button.disabled = busy; });
  if (busy) $("submit-label").textContent = state.mode === "research" ? "正在研究…" : "正在回答…";
  else updateMode();
}

function notify(message) {
  clearTimeout(toastTimer);
  $("toast").textContent = message;
  $("toast").hidden = false;
  toastTimer = setTimeout(() => { $("toast").hidden = true; }, 3200);
}

function announce(message) {
  $("live-status").textContent = message;
}

function formatElapsed(milliseconds) {
  const seconds = Math.floor(milliseconds / 1000);
  return `${String(Math.floor(seconds / 60)).padStart(2, "0")}:${String(seconds % 60).padStart(2, "0")}`;
}

function safeURL(value) {
  if (typeof value !== "string" || !/^https?:\/\//i.test(value) || /[\s<>\\\u0000-\u001f\u007f]/u.test(value)) return null;
  try {
    const url = new URL(value);
    if (!["https:", "http:"].includes(url.protocol) || url.username || url.password) return null;
    return url;
  } catch { return null; }
}

function element(tag, className, content) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (typeof content === "string") node.textContent = content;
  return node;
}

function renderMarkdown(markdown) {
  const panel = $("panel-report");
  // Markdown 转换器不负责安全过滤；所有输出都先经过严格白名单清洗。
  // 去掉图片、样式、事件、表单，避免自动加载第三方资源。
  const fragment = DOMPurify.sanitize(marked.parse(markdown, { gfm: true, breaks: false }), {
    RETURN_DOM_FRAGMENT: true,
    ALLOWED_TAGS: ["h1", "h2", "h3", "h4", "h5", "h6", "p", "br", "hr", "strong", "em", "del", "s", "ul", "ol", "li", "blockquote", "pre", "code", "table", "thead", "tbody", "tr", "th", "td", "a"],
    ALLOWED_ATTR: ["href", "title", "start"],
    ALLOW_DATA_ATTR: false,
    ALLOW_ARIA_ATTR: false,
  });
  fragment.querySelectorAll("a").forEach((link) => {
    const url = safeURL(link.getAttribute("href"));
    if (!url) {
      link.replaceWith(...link.childNodes);
      return;
    }
    link.href = url.href;
    link.target = "_blank";
    link.rel = "noopener noreferrer";
  });
  panel.replaceChildren(fragment);
}

function renderPlan(data) {
  const panel = $("panel-plan");
  panel.replaceChildren();
  const goal = element("div", "plan-goal");
  goal.append(element("h3", "", "研究目标"), element("p", "", data.plan.goal || "未返回研究目标。"));
  panel.append(goal);
  const tasks = Array.isArray(data.search?.tasks) ? data.search.tasks : [];
  data.plan.searches.forEach((item, index) => {
    const task = tasks[index];
    const card = element("article", "plan-item");
    const header = element("div", "plan-item-header");
    header.append(element("h3", "", `搜索 ${String(index + 1).padStart(2, "0")}`));
    if (task) {
      const status = ["success", "empty", "failed"].includes(task.status) ? task.status : "unknown";
      header.append(element("span", `task-status ${status}`, { success: "已获得资料", empty: "暂无资料", failed: "搜索未完成" }[status] || "状态未知"));
    }
    card.append(header, element("p", "plan-query", item.query), element("p", "plan-reason", item.reason));
    if (task?.cache_status) {
      const cacheLabels = { hit: "复用近期搜索资料", miss: "本次重新获取资料", bypass: "已跳过搜索缓存", disabled: "搜索缓存未启用", error: "缓存不可用，已直接搜索" };
      if (cacheLabels[task.cache_status]) card.append(element("p", "cache-note", cacheLabels[task.cache_status]));
    }
    if (task?.fetched_at && Number.isFinite(Date.parse(task.fetched_at))) card.append(element("p", "cache-note", `资料获取于 ${new Date(task.fetched_at).toLocaleString("zh-CN", { hour12: false })}`));
    if (task?.error) card.append(element("p", "task-error", "本次搜索未能完成，请结合其他来源阅读报告。"));
    if (task?.summary) {
      const details = element("details", "task-summary");
      details.append(element("summary", "", "查看搜索摘要"), element("p", "", task.summary));
      card.append(details);
    }
    panel.append(card);
  });
}

// Numbering mirrors prepare_sources in research/writer_agent.py. Link safety is
// checked separately: hiding a link must never shift later citation numbers.
function writerSourceRows(sources) {
  const trim = value => value.replace(/^[\p{White_Space}\u001c-\u001f]+|[\p{White_Space}\u001c-\u001f]+$/gu, "");
  let numbered = 0;
  return sources.map(source => {
    const address = typeof source.url === "string" ? trim(source.url) : "";
    const raw = Array.isArray(source.snippets)
      ? source.snippets.filter(v => typeof v === "string").map(trim).filter(Boolean) : [];
    const hasNetloc = /^https?:\/\/[^/?#]+/i.test(address.replace(/^[\u0000-\u0020]+/, ""));
    const eligible = numbered < 9 && hasNetloc && !/[\p{White_Space}\u001c-\u001f<>]/u.test(address) && raw.length;
    return {source, address, raw, id: eligible ? ++numbered : null,
      snippets: eligible ? raw.slice(0, 2).map(v => Array.from(v).slice(0, 900).join("")) : [], quotes: []};
  });
}

const editorSectionNames = new Map([
  ["conclusion", "结论"], ["analysis", "分析"], ["applicability", "适用条件"], ["limitations", "局限与资料缺口"]
]);

// This receipt describes changes applied by the server. Only label a proof as
// an original quote if it matches the numbered, bounded source in this result.
function renderEditorReview(review, sources) {
  const panel = element("section", "editor-review");
  panel.append(element("h3", "", "事实编辑复核"));
  const edits = Array.isArray(review.edits) ? review.edits : null;
  const rejected = Number.isInteger(review.rejected) && review.rejected >= 0 ? review.rejected : null;
  const reviewed = review.status === "reviewed", unavailable = review.status === "unavailable";
  panel.append(element("p", "editor-status", reviewed ? "编辑已完成复核。" : unavailable ? "编辑未能完成复核，保留撰写者的初稿。" : "无法确认此次编辑状态。"));
  if (!reviewed && !unavailable) return panel;
  panel.append(element("p", "", `记录采用 ${edits?.length ?? "未知"} 项修改，拒绝 ${rejected ?? "未知"} 项。`));
  if (!edits || rejected === null) panel.append(element("p", "", "复核记录不完整。"));
  if (!reviewed) return panel;
  if (edits?.length === 0) panel.append(element("p", "", "没有已采用的节修改，成稿沿用初稿。"));
  const indexed = new Map(writerSourceRows(sources).filter(r => r.id).map(r => [r.id, r]));
  for (const edit of (edits || []).slice(0, 4)) {
    if (!edit || !editorSectionNames.has(edit.section)) { panel.append(element("p", "", "有一项修改缺少可识别的章节。")); continue; }
    const item = element("details", "editor-change");
    item.append(element("summary", "", editorSectionNames.get(edit.section) + " · 查看修改前后与依据"));
    const prior = review.prior_sections?.[edit.section];
    const passage = (label, text) => {
      item.append(element("h4", "", label), element("p", "editor-passage", typeof text === "string" && text.trim() ? text : "此项内容未保存。"));
    };
    passage("修改前", prior?.text);
    if (Array.isArray(prior?.source_ids))
      item.append(element("p", "editor-meta", "初稿引用编号　" + (prior.source_ids.filter(Number.isInteger).join("、") || "无")));
    passage("修改后", edit.replacement);
    if (typeof edit.expression === "string" && edit.expression.trim())
      item.append(element("p", "editor-expression", "核算表达式　" + edit.expression));
    const proofs = Array.isArray(edit.proofs) ? edit.proofs : [];
    let unmatched = 0;
    item.append(element("h4", "", "修改依据"));
    for (const proof of proofs.slice(0, 8)) {
      const row = indexed.get(proof?.source_id), quote = typeof proof?.quote === "string" ? proof.quote.trim() : "";
      const size = Array.from(quote).length;
      if (!row || size < 2 || size > 280 || !row.snippets.some(s => s.includes(quote))) { unmatched++; continue; }
      item.append(element("p", "editor-meta", `来源 ${row.id} · ${typeof row.source.title === "string" ? row.source.title : "未提供标题"}`),
        element("blockquote", "evidence-quote editor-proof", quote));
    }
    unmatched += Math.max(0, proofs.length - 8);
    if (unmatched) item.append(element("p", "editor-warning", `${unmatched} 条依据无法按当前来源核对，未展示为原文。`));
    if (!proofs.length) item.append(element("p", "editor-warning", "没有保存可核对的修改依据。"));
    panel.append(item);
  }
  if (edits?.length > 4) panel.append(element("p", "editor-warning", "修改记录超出可识别的四个章节。"));
  if (edits?.length) panel.append(element("p", "editor-meta", "原文匹配仅核对出处。适用条件与推断仍需结合报告判断。"));
  return panel;
}

// The two memos are independent inputs to the Composer. Resolve sentence IDs
// against the same bounded snippets and source numbering used for the report.
function renderTeamEvidence(team, sources) {
  const panel = element("section", "editor-review team-evidence");
  panel.append(element("h3", "", "团队核证"),
    element("p", "", "撰稿前，两个角色分别阅读同一组资料，独立提交答题意见和反证意见。成稿可能采用或舍弃这些建议。"),
    element("p", "editor-meta", "每条引文均按编号在本次检索片段中定位。原文是否支持该项判断、计算条件是否适用，仍需结合上下文核对。"));
  const rows = new Map(writerSourceRows(sources).filter(r => r.id).map(r => [r.id, r]));
  const passages = new Map();
  const text = v => typeof v === "string" && v.trim().length > 0;
  for (const p of Array.isArray(team.passages) ? team.passages : []) {
    if (!Number.isSafeInteger(p?.id) || p.id < 1) continue;
    const row = rows.get(p.source_id);
    // Ambiguous IDs must not be silently resolved to one of the competing rows.
    if (passages.has(p.id) || !row || !text(p.quote) || !row.snippets.some(s => s.includes(p.quote))) {
      passages.set(p.id, null);
    } else {
      passages.set(p.id, {row, quote:p.quote});
    }
  }
  function appendQuote(parent, row, quote, prefix) {
    const title = text(row.source.title) ? row.source.title : "未提供标题";
    parent.append(element("p", "editor-meta", prefix + "来源 " + row.id + " · " + title),
      element("blockquote", "evidence-quote team-quote", quote));
  }
  // Compare only uniquely paired questions with traceable excerpts. A difference
  // merits attention, never an automatic choice between two model answers.
  const uniquePoints = memo => {
    const byPoint = new Map();
    if (memo?.available !== true || !Array.isArray(memo.findings)) return byPoint;
    for (const f of memo.findings.slice(0, 8)) {
      if (!text(f?.point) || !text(f.answer) || !Array.isArray(f.evidence_ids) ||
          !f.evidence_ids.length || !f.evidence_ids.every(id => passages.get(id))) continue;
      const key = f.point.normalize("NFKC").replace(/[?。\s]/gu, "");
      if (key) byPoint.set(key, byPoint.has(key) ? null : f);
    }
    return byPoint;
  };
  const quantity = answer => {
    const hits = [...answer.normalize("NFKC").matchAll(/([+-]?\d+(?:\.\d+)?)\s*(分钟|小时|公里|毫升|千克|千米|元|人|份|片|条|次|个|件|张|户|种|组|票|瓶|杯|天|日|米|升|%)/gu)];
    return hits.length === 1 && Number.isFinite(Number(hits[0][1])) ? hits[0] : null;
  };
  const counter = uniquePoints(team.checks);
  for (const [key, lead] of uniquePoints(team.answers)) {
    const check = counter.get(key);
    if (!lead || !check) continue;
    const a = quantity(lead.answer), b = quantity(check.answer);
    if (!a || !b || a[2] !== b[2] || Number(a[1]) === Number(b[1])) continue;
    const warning = element("details", "editor-change team-discrepancy");
    warning.append(element("summary", "", "数字待核对 · " + lead.point),
      element("p", "editor-meta", "两份意见给出不同数字。请核对原文、统计口径与算式，两者都可能有误。"),
      element("p", "", "答题意见　" + lead.answer), element("p", "", "反证意见　" + check.answer));
    for (const id of new Set([...lead.evidence_ids, ...check.evidence_ids])) {
      const p = passages.get(id);
      appendQuote(warning, p.row, p.quote, `证据句 ${id} · `);
    }
    panel.append(warning);
  }
  for (const [key, label] of [["answers", "答题意见"], ["checks", "反证意见"]]) {
    const memo = team[key], detail = element("details", "editor-change team-memo");
    detail.append(element("summary", "", label));
    panel.append(detail);
    if (!memo || typeof memo.available !== "boolean" || !Array.isArray(memo.findings) || !Array.isArray(memo.calculations)) {
      detail.append(element("p", "", "本份意见的记录不完整。"));
      continue;
    }
    if (!memo.available) {
      detail.append(element("p", "", "本次未取得该角色的意见。"));
      continue;
    }
    if (!memo.findings.length && !memo.calculations.length) detail.append(element("p", "", "本份意见未保留建议或计算。"));
    if (Number.isSafeInteger(memo.rejected) && memo.rejected > 0)
      detail.append(element("p", "editor-meta", `有 ${memo.rejected} 项记录未通过输入校验。`));
    for (const f of memo.findings.slice(0, 8)) {
      if (!text(f?.point) || !text(f.answer)) { detail.append(element("p", "", "有一项建议缺少事项或回答。")); continue; }
      const item = element("section", "team-finding");
      item.append(element("h4", "", f.point), element("p", "editor-passage", f.answer));
      const ids = Array.isArray(f.evidence_ids) ? [...new Set(f.evidence_ids)] : [];
      if (!ids.length) item.append(element("p", "editor-meta", "此项未提供证据句编号。"));
      for (const id of ids) {
        const p = passages.get(id);
        if (p) appendQuote(item, p.row, p.quote, `证据句 ${id} · `);
        else item.append(element("p", "editor-meta", "有一条引用无法定位到当前来源中的原文。"));
      }
      detail.append(item);
    }
    for (const calc of memo.calculations.slice(0, 3)) {
      const r = calc?.result, inputs = r?.sources;
      if (r?.ok !== true || !text(r.formula) || !text(r.boundary) || !Array.isArray(inputs) || !inputs.length) {
        detail.append(element("p", "", "有一项计算记录不完整。")); continue;
      }
      // The receipt stores the source number as a string and snippet_index is zero-based.
      const bound = inputs.map(input => {
        const row = typeof input?.source_id === "string" && /^[1-9]\d*$/.test(input.source_id) ? rows.get(Number(input.source_id)) : null;
        if (!row || !text(input.quote) || !Number.isInteger(input.snippet_index) || !row.snippets[input.snippet_index]?.includes(input.quote)) return null;
        return {row, quote:input.quote};
      });
      if (bound.some(x => !x)) {
        detail.append(element("p", "editor-meta", "有一项计算的输入无法定位到当前来源，未展示算式。")); continue;
      }
      const item = element("section", "team-calculation");
      item.append(element("h4", "", "计算记录"), element("p", "editor-passage", r.formula),
        element("h4", "", "计算适用条件"), element("p", "", r.boundary));
      for (const {row, quote} of bound) appendQuote(item, row, quote, "计算输入 · ");
      detail.append(item);
    }
  }
  const delivery = team.delivery;
  if (delivery && Array.isArray(delivery.added_passage_ids)) {
    const inserted = delivery.added_passage_ids.filter(id => passages.get(id));
    const desc = [];
    if (inserted.length) desc.push("分析中补入原句 " + inserted.join("、"));
    if (delivery.verified_range === true) desc.push("结论采用了有出处的区间计算");
    if (desc.length) panel.append(element("p", "editor-meta", "交付复核　" + desc.join("，") + "。"));
  }
  const audit = team.composition;
  if (audit && typeof audit.retried === "boolean" && ["first", "revision"].includes(audit.selected)
      && Array.isArray(audit.initial_problems) && Array.isArray(audit.repaired_sections)) {
    const section = element("details", "editor-change team-composition");
    const outcome = audit.selected === "revision" ? "采用修订稿"
      : audit.retried ? "已请求修订，保留初稿" : "未请求修订";
    section.append(element("summary", "", "成稿检查 · " + outcome));
    const problems = audit.initial_problems.filter(text);
    if (problems.length) {
      section.append(element("p", "editor-meta", "初稿检查提示，供对照成稿和来源复核"));
      const list = element("ul");
      const labels = {conclusion:"结论", analysis:"分析", applicability:"适用条件", limitations:"局限与资料缺口"};
      for (const problem of problems.slice(0, 20)) {
        const description = problem.replace(/^(conclusion|analysis|applicability|limitations)\b/, key => labels[key]);
        list.append(element("li", "", description));
      }
      section.append(list);
    } else {
      section.append(element("p", "", "初稿未触发格式、算式或遗漏来源提示。"));
    }
    const sections = {conclusion:"结论", analysis:"分析"};
    const repaired = [...new Set(audit.repaired_sections)]
      .filter(key => Object.hasOwn(sections, key)).map(key => sections[key]);
    if (repaired.length) section.append(element("p", "", "以下章节采用了分析员带出处的答复：" + repaired.join("、") + "。"));
    section.append(element("p", "editor-meta", "检查无法判定所有事实与引用是否相符，请以原文为准。"));
    panel.append(section);
  }
  return panel;
}

function renderSources(sources, review) {
  const panel = $("panel-sources"), rows = writerSourceRows(sources);
  panel.replaceChildren();
  const ledger = review && Array.isArray(review.records) ? review : null;
  let unverified = 0;
  if (ledger) {
    const indexed = new Map(rows.filter(r => r.id).map(r => [r.id, r]));
    for (const item of ledger.records) {
      const row = indexed.get(item?.source_id), quote = item?.quote;
      if (!row || typeof quote !== "string" || !quote.trim() || !row.snippets.some(s => s.includes(quote))) {
        unverified++;
      } else if (!row.quotes.includes(quote)) row.quotes.push(quote);
    }
    const count = rows.reduce((n, r) => n + r.quotes.length, 0);
    const section = element("section", "evidence-review");
    section.append(element("h3", "", `已核对出处的原文摘录 · ${count} 条`),
      element("p", "", "可在下方按报告来源编号核对摘录。文字能在片段中找到，并不保证它支持报告的全部结论。"));
    if (Array.isArray(ledger.facets) && ledger.facets.length) {
      const details = element("details"), list = element("ul");
      details.append(element("summary", "", "查看需要回答的问项"));
      ledger.facets.filter(v => typeof v === "string").forEach(f => list.append(element("li", "", f)));
      details.append(list); section.append(details);
    }
    if (ledger.fallback === true) section.append(element("p", "", "本次使用了原文回退规则。"));
    if (Number.isInteger(ledger.rejected_records) && ledger.rejected_records > 0)
      section.append(element("p", "", `分析阶段已丢弃 ${ledger.rejected_records} 条无效候选摘录。`));
    if (unverified) section.append(element("p", "", `另有 ${unverified} 条记录无法与当前片段对应，未作为核对摘录展示。`));
    panel.append(section);
  } else {
    panel.append(element("p", "source-intro", "以下为搜索返回的来源与片段。点击标题可以前往原始网页，核对完整内容。"));
  }
  const extras = element("details", "extra-hits");
  const extraCount = rows.filter(row => row.id === null).length;
  extras.append(element("summary", "", `查看未进入写作材料的检索结果 · ${extraCount} 条`));
  for (const row of rows) {
    const card = element("article", "source-card"), content = element("div"), heading = element("h3");
    const url = safeURL(row.address), title = (typeof row.source.title === "string" && row.source.title.trim()) || "未提供来源标题";
    if (url) {
      const link = element("a", "source-link", title);
      link.href = url.href; link.target = "_blank"; link.rel = "noopener noreferrer"; heading.append(link);
    } else heading.textContent = title;
    content.append(heading, element("p", "source-domain", url ? url.hostname : "来源地址不可用"));
    for (const quote of row.quotes) content.append(element("blockquote", "evidence-quote", quote));
    if (row.raw.length && row.raw.some(snippet => !row.quotes.includes(snippet))) {
      const details = element("details");
      details.append(element("summary", "", `查看搜索片段 · ${row.raw.length} 条`));
      row.raw.forEach(snippet => details.append(element("p", "", snippet)));
      content.append(details);
    }
    card.append(element("span", "source-number", row.id ? String(row.id).padStart(2, "0") : "—"), content);
    (row.id ? panel : extras).append(card);
  }
  if (extraCount) panel.append(extras);
  if (!sources.length) panel.append(element("p", "source-intro", "本次响应没有独立的参考来源列表。"));
}

function selectTab(name, focus = false) {
  tabs.forEach((tab) => {
    const selected = tab.dataset.tab === name;
    tab.setAttribute("aria-selected", String(selected));
    tab.tabIndex = selected ? 0 : -1;
    $(`panel-${tab.dataset.tab}`).hidden = !selected;
    if (selected && focus) tab.focus();
  });
}

function showResult(data, duration = Date.now() - state.startedAt) {
  if (!data || typeof data.result !== "string" || !data.result.trim()) throw new Error("服务没有返回有效内容，请稍后重试。");
  const research = state.mode === "research";
  const hasPlan = research && data.plan && Array.isArray(data.plan.searches);
  const hasSources = research && Array.isArray(data.search?.sources);
  const sources = hasSources ? data.search.sources.filter((item) => item && typeof item === "object") : [];
  renderMarkdown(data.result);
  $("panel-plan").replaceChildren();
  $("panel-sources").replaceChildren();
  if (hasPlan) renderPlan(data);
  if (hasSources) renderSources(sources, data.search.evidence_review);
  const editor = research && data.search?.editor_review;
  const hasEditor = editor && typeof editor === "object" && !Array.isArray(editor);
  const team = research && data.search?.team_evidence;
  const hasTeam = team && typeof team === "object" && !Array.isArray(team);
  const messages = Array.isArray(data.messages) ? data.messages.filter(m => m && typeof m === "object") : [];
  $("tab-trace").hidden = !messages.length && !hasEditor && !hasTeam;
  PlanReview.trace($("panel-trace"), messages);
  if (hasEditor) $("panel-trace").prepend(renderEditorReview(editor, sources));
  if (hasTeam) {
    const teamPanel = renderTeamEvidence(team, sources);
    $("panel-trace").prepend(teamPanel);
    const flags = teamPanel.querySelectorAll(".team-discrepancy");
    if (flags.length) {
      const link = element("button", "secondary-button team-check-link", `两份意见有 ${flags.length} 处数字不同，查看原文并复核`);
      link.type = "button";
      link.addEventListener("click", () => {
        selectTab("trace");
        flags[0].open = true;
        flags[0].querySelector("summary").focus();
      });
      $("panel-report").prepend(link);
    }
  }
  if (hasSources && Array.isArray(data.search.evidence_review?.records) && !$("tab-trace").hidden) {
    const evidenceLink = element("button", "secondary-button", "查看本次分析采用的原文摘录");
    evidenceLink.type = "button";
    evidenceLink.addEventListener("click", () => selectTab("sources", true));
    $("panel-trace").prepend(evidenceLink);
  }
  $("tab-plan").hidden = !hasPlan;
  $("tab-sources").hidden = !hasSources;
  $("tab-report").textContent = research ? "研究报告" : "回答内容";
  $("sources-count").textContent = String(sources.length);
  $("result-query").textContent = state.query;
  $("result-mode").textContent = research ? "深入研究" : "快速问答";
  $("result-duration").textContent = Number.isFinite(duration) ? `用时 ${formatElapsed(Math.max(0, duration))}` : "";
  $("result-source-count").textContent = hasSources ? `${sources.length} 个参考来源` : "";
  $("partial-notice").hidden = data.search?.status !== "partial";
  $("result-saved").textContent = data.task_id ? "已保存到我的历史" : "匿名结果 · 请及时下载";
  state.taskId = data.task_id || null;
  state.result = data.result;
  selectTab("report");
  setView("success");
  announce(research ? "研究已完成，可以查看报告、计划和参考来源。" : "回答已生成。");
}

async function submitResearch(event) {
  event.preventDefault();
  if (state.busy) return;
  const query = queryInput.value.trim();
  if (!query || Array.from(query).length > 5000) {
    $("form-error").textContent = !query ? "先写下一个你想了解的问题吧。" : "问题不能超过 5000 个字符，请精简后再试。";
    $("form-error").hidden = false;
    queryInput.focus();
    return;
  }
  resetResult(false);
  state.query = query;
  state.mode = currentMode();
  state.result = null;
  state.taskId = null;
  state.ownerId = Account.currentUser()?.id || null;
  state.startedAt = Date.now();
  $("form-error").hidden = true;
  $("error-history-button").hidden = true;
  $("waiting-title").textContent = state.mode === "research" ? "正在研究你的问题" : "正在整理回答";
  $("waiting-description").textContent = state.mode === "research" ? "报告、计划和参考来源将在完成后一起呈现。" : "答案将在处理完成后呈现，请稍等片刻。";
  $("waiting-note").textContent = state.mode === "research" ? "深入研究最多等待约 5 分钟，请保持页面打开。" : "快速问答最多等待约 2 分钟，请保持页面打开。";
  $("elapsed").textContent = "00:00";
  setBusy(true);
  setView("waiting");
  announce($("waiting-title").textContent);
  if (window.matchMedia("(max-width: 800px)").matches) $("result-card").scrollIntoView({ behavior: "auto", block: "start" });
  const timer = setInterval(() => { $("elapsed").textContent = formatElapsed(Date.now() - state.startedAt); }, 1000);
  try {
    const body = { query, mode: state.mode, fresh: $("fresh-search").checked };
    const health = state.ownerId ? await Account.api("/health", { auth: "none" }) : null;
    if (health) Account.setEventSupport(health.task_events);
    if (state.mode === "research" && $("review-plan").checked && state.ownerId) {
      if (!health?.async_tasks) throw new Error("当前服务未启用异步任务，无法执行计划审批。");
      body.review_plan = true;
    }
    if (health?.async_tasks) {
      const fingerprint = JSON.stringify([state.ownerId, body]);
      if (pendingSubmission?.fingerprint !== fingerprint) {
        // getRandomValues also works when testing through a plain HTTP server IP.
        const key = Array.from(crypto.getRandomValues(new Uint8Array(16)), (byte) => byte.toString(16).padStart(2, "0")).join("");
        pendingSubmission = { fingerprint, key };
      }
      const accepted = await Account.api("/api/tasks", { method: "POST", body, idempotencyKey: pendingSubmission.key });
      state.taskId = accepted.task_id;
      if (!state.taskId) throw new Error("服务未返回任务编号，请先在历史中检查是否已提交。");
      pendingSubmission = null;
      rememberTask();
      $("waiting-title").textContent = "任务已提交";
      $("waiting-note").textContent = "任务在后台执行，离开页面不会停止。你可以继续提问，或稍后从历史中查看结果。";
      $("async-actions").hidden = false;
      watchTask(state.taskId, taskWatchVersion);
    } else {
      const data = await Account.api("/api/research", {
        method: "POST", body, auth: "optional",
        timeout: state.mode === "research" ? 320000 : 140000,
      });
      showResult(data);
    }
  } catch (error) {
    const message = error instanceof Error ? error.message : "请求失败，请稍后重试。";
    state.taskId = error.taskId || state.taskId;
    $("error-history-button").hidden = !Account.currentUser();
    $("error-message").textContent = message;
    setView("error");
    announce(`请求未完成。${message}`);
  } finally {
    clearInterval(timer);
    setBusy(false);
    if (!$("error-state").hidden) $("error-title").focus({ preventScroll: true });
  }
}

function stopTaskWatch() {
  stopTaskEvents?.();
  stopTaskEvents = null;
  taskWatchVersion++;
  clearTimeout(taskWatchTimer);
  clearInterval(taskElapsedTimer);
  $("async-actions").hidden = true;
  $("review-current-task").hidden = true;
}

async function watchTask(id, ticket) {
  if (ticket !== taskWatchVersion) return;
  clearInterval(taskElapsedTimer);
  taskElapsedTimer = setInterval(() => {
    if (ticket === taskWatchVersion) $("elapsed").textContent = formatElapsed(Date.now() - state.startedAt);
  }, 1000);
  if (await Account.canStream()) {
    if (ticket !== taskWatchVersion || Account.currentUser()?.id !== state.ownerId) return;
    stopTaskEvents?.();
    let current = { id, mode: state.mode, started_at: new Date(state.startedAt).toISOString() };
    stopTaskEvents = Account.followTask(id, {
      onEvent: (event) => {
        if (ticket !== taskWatchVersion) return;
        current = event.type === "snapshot" ? event.data.task : { ...current, ...event.data };
        TaskProgress.render($("task-progress"), current, event.data.progress);
        updateTaskWaiting(current);
        if (TaskEvents.terminal(current.status)) {
          // Fetch the durable task/report after the terminal event; never call the model again.
          void pollTask(id, ticket);
        }
      },
      onConnection: (status) => {
        if (ticket === taskWatchVersion) $("event-connection").textContent = { connecting: "正在连接实时进度…", live: "实时进度已连接", reconnecting: "连接中断，正在恢复进度；后台任务继续执行。" }[status];
      },
      onFatal: (message) => { if (ticket === taskWatchVersion) $("event-connection").textContent = message; },
    });
  } else void pollTask(id, ticket);
}

function updateTaskWaiting(task) {
  $("review-current-task").hidden = task.status !== "awaiting_review";
  if (task.status === "awaiting_review") {
    $("waiting-title").textContent = "研究计划等待你确认";
    $("waiting-description").textContent = "尚未开始检索。你可以修改研究目标、检索词和理由。";
    $("waiting-note").textContent = "计划保留 24 小时，稍后可从「我的历史」重新打开。";
    return;
  }
  $("elapsed").textContent = formatElapsed(Date.now() - new Date(task.started_at).getTime());
  $("waiting-title").textContent = task.status === "queued" ? "任务正在排队" : task.status === "succeeded" ? "正在读取已保存的报告" : "正在后台处理";
  $("waiting-description").textContent = `已开始 ${task.attempt || 0} / ${task.max_attempts || 3} 次执行。搜索计数包含已结束的成功、空结果或失败搜索。`;
  $("waiting-note").textContent = "可以继续提问或离开页面，稍后在「我的历史」查看报告。";
}

async function pollTask(id, ticket) {
  const active = () => ticket === taskWatchVersion && Account.currentUser()?.id === state.ownerId;
  if (!active()) return;
  try {
    const task = await Account.api(`/api/tasks/${encodeURIComponent(id)}`);
    if (!active()) return;
    $("elapsed").textContent = formatElapsed(Date.now() - new Date(task.started_at).getTime());
    if (task.status === "succeeded") {
      const report = await Account.api(`/api/tasks/${encodeURIComponent(id)}/report`);
      if (!active()) return;
      stopTaskWatch();
      showResult({ ...report, task_id: id }, new Date(task.finished_at) - new Date(task.started_at));
      forgetTask();
      return;
    }
    if (task.status === "failed" || task.status === "cancelled") {
      stopTaskWatch();
      forgetTask();
      $("error-message").textContent = task.error_message || "任务未完成，可以在历史中查看尝试记录。";
      $("error-history-button").hidden = false;
      setView("error");
      return;
    }
    updateTaskWaiting(task);
  } catch (error) {
    if (!active()) return;
    $("waiting-note").textContent = `${error.message} 已提交的任务继续在后台执行，可稍后从历史中查看。`;
  }
  if (active()) taskWatchTimer = setTimeout(() => pollTask(id, ticket), 5000);
}

async function cancelCurrentTask() {
  const id = state.taskId;
  const ticket = taskWatchVersion;
  if (!id) return;
  $("cancel-current-task").disabled = true;
  try {
    await Account.api(`/api/tasks/${encodeURIComponent(id)}/cancel`, { method: "POST" });
    if (ticket === taskWatchVersion) {
      clearTimeout(taskWatchTimer);
      await pollTask(id, ticket);
    }
  } catch (error) { if (ticket === taskWatchVersion) notify(error.message); }
  finally { $("cancel-current-task").disabled = false; }
}

$("review-current-task").addEventListener("click", () => {
  const id = state.taskId;
  if (id) PlanReview.open(id, () => {
    if (id === state.taskId) {
      clearTimeout(taskWatchTimer);
      void pollTask(id, taskWatchVersion);
    }
  });
});
$("cancel-current-task").addEventListener("click", cancelCurrentTask);
$("waiting-history").addEventListener("click", () => Account.openHistory());

function resetResult(clearQuery = true) {
  stopTaskWatch();
  if (clearQuery) pendingSubmission = null;
  state.result = null;
  state.query = "";
  state.taskId = null;
  state.ownerId = null;
  forgetTask();
  $("task-progress").replaceChildren();
  $("task-progress").hidden = true;
  $("event-connection").textContent = "";
  if (clearQuery) queryInput.value = "";
  for (const name of ["report", "plan", "sources"]) $(`panel-${name}`).replaceChildren();
  $("result-query").textContent = "";
  $("error-message").textContent = "";
  $("error-history-button").hidden = true;
  setView("empty");
  updateInput();
}

function useSavedQuestion(task) {
  resetResult();
  queryInput.value = task.query;
  form.elements.mode.value = task.mode === "chat" ? "chat" : "research";
  updateInput();
  updateMode();
  queryInput.focus();
  queryInput.scrollIntoView({ behavior: "auto", block: "center" });
}

function openSavedReport(task, report) {
  stopTaskWatch();
  forgetTask();
  // 先校验响应，避免坏响应覆盖正在阅读的报告。
  if (typeof report.result !== "string" || !report.result.trim()) throw new Error("这份报告暂不可读，请刷新后重试。");
  state.query = task.query;
  state.mode = task.mode;
  state.ownerId = Account.currentUser()?.id || null;
  state.startedAt = Date.parse(task.started_at);
  queryInput.value = task.query;
  form.elements.mode.value = task.mode === "chat" ? "chat" : "research";
  updateInput();
  updateMode();
  showResult({ ...report, task_id: task.id }, Date.parse(task.finished_at) - state.startedAt);
  $("result-card").scrollIntoView({ behavior: "auto", block: "start" });
}

async function copyReport() {
  if (!state.result) return;
  try {
    if (navigator.clipboard && window.isSecureContext) await navigator.clipboard.writeText(state.result);
    else {
      const scratch = element("textarea", "sr-only");
      scratch.value = state.result;
      document.body.append(scratch);
      scratch.select();
      let copied;
      try { copied = document.execCommand("copy"); } finally { scratch.remove(); $("copy-button").focus(); }
      if (!copied) throw new Error("copy unavailable");
    }
    notify("已复制 Markdown，可粘贴到笔记或文档中。");
  } catch { notify("浏览器未允许复制，可以使用下载按钮保存报告。"); }
}

function downloadReport() {
  if (!state.result) return;
  const name = Array.from(state.query.replace(/[\\/:*?"<>|\u0000-\u001f]/g, "")).slice(0, 40).join("").trim() || "研究报告";
  const url = URL.createObjectURL(new Blob([state.result], { type: "text/markdown;charset=utf-8" }));
  const link = element("a");
  link.href = url;
  link.download = `${name}.md`;
  document.body.append(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
  notify("已发起下载，请查看浏览器下载列表。");
}

async function checkService() {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 5000);
  try {
    const response = await fetch("/ping", { signal: controller.signal, cache: "no-store" });
    const data = await response.json();
    if (!response.ok || data.message !== "pong") throw new Error("unavailable");
    $("service-status").className = "service-status connected";
    $("service-label").textContent = "服务已连接";
    $("service-status").title = "网页已连接到服务入口；模型和搜索服务状态以实际请求为准。";
  } catch {
    $("service-status").className = "service-status unavailable";
    $("service-label").textContent = "服务暂不可达";
    $("service-status").title = "暂时无法连接服务入口，请检查网络或联系站点维护者。";
  } finally { clearTimeout(timer); }
}

form.addEventListener("submit", submitResearch);
queryInput.addEventListener("input", updateInput);
queryInput.addEventListener("keydown", (event) => {
  if ((event.metaKey || event.ctrlKey) && event.key === "Enter" && !event.isComposing) {
    event.preventDefault();
    form.requestSubmit();
  }
});
$("mode-switch").addEventListener("change", updateMode);
document.querySelectorAll("[data-example]").forEach((button) => button.addEventListener("click", () => {
  queryInput.value = button.dataset.example;
  updateInput();
  queryInput.focus();
}));
tabs.forEach((tab) => {
  tab.addEventListener("click", () => selectTab(tab.dataset.tab));
  tab.addEventListener("keydown", (event) => {
    const visible = tabs.filter((item) => !item.hidden);
    let index = visible.indexOf(tab);
    if (event.key === "ArrowRight") index = (index + 1) % visible.length;
    else if (event.key === "ArrowLeft") index = (index - 1 + visible.length) % visible.length;
    else if (event.key === "Home") index = 0;
    else if (event.key === "End") index = visible.length - 1;
    else return;
    event.preventDefault();
    selectTab(visible[index].dataset.tab, true);
  });
});
$("retry-button").addEventListener("click", () => form.requestSubmit());
$("error-history-button").addEventListener("click", Account.openHistory);
$("copy-button").addEventListener("click", copyReport);
$("download-button").addEventListener("click", downloadReport);
$("reset-button").addEventListener("click", () => {
  resetResult();
  queryInput.focus();
  announce("可以开始新的研究。");
});
$("help-button").addEventListener("click", () => $("help-dialog").showModal());
$("close-help").addEventListener("click", () => $("help-dialog").close());
$("help-dialog").addEventListener("click", (event) => {
  if (event.target === $("help-dialog")) {
    const rect = $("help-dialog").getBoundingClientRect();
    if (event.clientX < rect.left || event.clientX > rect.right || event.clientY < rect.top || event.clientY > rect.bottom) $("help-dialog").close();
  }
});
window.addEventListener("online", checkService);
window.addEventListener("offline", () => {
  $("service-status").className = "service-status unavailable";
  $("service-label").textContent = "网络已断开";
});
$("shortcut-hint").textContent = /Mac|iPhone|iPad/.test(navigator.platform) ? "⌘ ↵" : "Ctrl ↵";
Account.init({
  onNotice: notify,
  onSessionChange: updateMode,
  onOpenReport: openSavedReport,
  onReuseQuestion: useSavedQuestion,
  onSessionEnd: () => { if (state.ownerId && !state.busy) resetResult(); },
});
async function restoreActiveTask() {
  const ticket = taskWatchVersion;
  let saved;
  try { saved = JSON.parse(sessionStorage.getItem(activeTaskKey)); } catch { return; }
  if (!saved?.id || saved.ownerId !== Account.currentUser()?.id) { forgetTask(); return; }
  try {
    const task = await Account.api(`/api/tasks/${encodeURIComponent(saved.id)}`);
    if (ticket !== taskWatchVersion || saved.ownerId !== Account.currentUser()?.id) return;
    state.taskId = task.id; state.ownerId = saved.ownerId;
    state.query = task.query; state.mode = task.mode;
    state.startedAt = Date.parse(task.started_at);
    queryInput.value = task.query;
    form.elements.mode.value = task.mode;
    updateInput(); updateMode();
    setView("waiting");
    $("async-actions").hidden = TaskEvents.terminal(task.status);
    updateTaskWaiting(task);
    void watchTask(task.id, ticket);
  } catch (error) {
    if (ticket === taskWatchVersion) notify(`暂时无法恢复任务：${error.message} 可在历史中查看。`);
  }
}
window.addEventListener("pagehide", stopTaskWatch);
void restoreActiveTask();
updateMode();
updateInput();
checkService();
