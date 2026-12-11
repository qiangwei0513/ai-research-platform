"use strict";

const PlanReview = (() => {
  const byId = id => document.getElementById(id);
  let revision = 0, active = null;
  const tag = (name, text) => { const e = document.createElement(name); e.textContent = text || ""; return e; };
  function close() { revision++; active = null; byId("review-dialog").close(); byId("review-fields").replaceChildren(); }
  function field(label, value, max, key, parent, readonly) {
    const l = tag("label", label), e = tag("textarea");
    e.value=value; e.maxLength=max; e.rows=2; e.required=true; e.readOnly=readonly; e.dataset.key=key;
    l.append(e); parent.append(l);
  }
  async function open(id, changed) {
    const ticket=++revision, dialog=byId("review-dialog"), panel=byId("review-fields");
    active=null; panel.replaceChildren(); byId("review-error").hidden=true; byId("approve-plan").hidden=true;
    byId("review-help").textContent="正在读取保存的研究计划…"; if(!dialog.open) dialog.showModal();
    try {
      const r=await Account.api(`/api/tasks/${encodeURIComponent(id)}/review`);
      if(ticket!==revision || !dialog.open) return;
      const editable=r.status==="awaiting_review";
      byId("review-title").textContent=editable?"审阅研究计划":"计划审批记录";
      byId("review-help").textContent=editable?"检索尚未开始。检查研究目标和子问题，确认后将按此版本检索。":
        ({approved:"已按原计划批准",edited:"已修改计划并批准",cancelled:"用户取消了此计划"}[r.decision] || (r.original?"本次计划已结束":"尚未生成待审计划"))+(r.decided_at?" · "+new Date(r.decided_at).toLocaleString():"");
      if (!r.original) return;
      const p=r.approved || r.original;
      field("研究目标",p.goal,2000,"goal",panel,!editable);
      p.searches.forEach((s,i)=>{ const group=tag("fieldset"); group.append(tag("legend",`子问题 ${i+1}`));
        field("检索词",s.query,500,"query",group,!editable);field("检索理由",s.reason,1000,"reason",group,!editable);panel.append(group);});
      if(r.decision==="edited") {
        const old=tag("details"); old.append(tag("summary","对照 Planner 的原始计划"),tag("p",r.original.goal));
        for(const s of r.original.searches) old.append(tag("p",s.query+" · "+s.reason)); panel.append(old);
      }
      if(editable){ active={id,version:r.version,changed,ticket}; byId("approve-plan").hidden=false;byId("approve-plan").disabled=false; }
    } catch(e){if(ticket===revision){byId("review-help").textContent=e.message;}}
  }
  byId("review-dialog").addEventListener("close",()=>{active=null;});
  byId("close-review").addEventListener("click",close);
  byId("plan-approval").addEventListener("submit",async event=>{
    event.preventDefault(); if(!active || byId("approve-plan").disabled)return;
    const {id,version,changed,ticket}=active,panel=byId("review-fields");
    const plan={goal:panel.querySelector('[data-key="goal"]').value,searches:[...panel.querySelectorAll("fieldset")].map(f=>({query:f.querySelector('[data-key="query"]').value,reason:f.querySelector('[data-key="reason"]').value}))};
    byId("approve-plan").disabled=true;byId("review-error").hidden=true;
    try {
      await Account.api(`/api/tasks/${encodeURIComponent(id)}/review`,{method:"POST",body:{plan,version}});
      if(ticket===revision){ close(); changed?.(); }
    } catch(e){if(ticket===revision){byId("review-error").textContent=e.message;byId("review-error").hidden=false;}}
    finally{if(ticket===revision)byId("approve-plan").disabled=false;}
  });
  function trace(panel,messages){
    panel.replaceChildren(); if(!Array.isArray(messages)||!messages.length)return;
    panel.append(tag("h3","Agent 消息交接记录"));
    const list=tag("ol");list.className="trace-list";
    for(const m of messages){ const item=tag("li"), details=tag("details");
      details.append(tag("summary",`${m.sender} → ${m.recipient} · ${m.kind}`));
      details.append(tag("pre",JSON.stringify(m,null,2)));item.append(details);list.append(item);
    }
    panel.append(list);
  }
  return {open,close,trace};
})();
