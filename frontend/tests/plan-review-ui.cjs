// Optional headless browser regression. npm install --prefix /tmp/review-ui playwright-core
// NODE_PATH=/tmp/review-ui/node_modules CHROME_BIN=/path/to/chrome node frontend/tests/plan-review-ui.cjs
// The application and all DOM interactions are real. Only HTTP responses are fixtures.
const assert = require("node:assert/strict");
const fs = require("node:fs"), path = require("node:path"), http = require("node:http");
const { chromium } = require("playwright-core");
const webRoot = path.resolve(__dirname, "..");

async function main() {
  const server=http.createServer((req,res)=>{
    const filename=path.resolve(webRoot, "."+(req.url==="/"?"/index.html":req.url));
    if (!filename.startsWith(webRoot+path.sep) || !fs.existsSync(filename)) { res.writeHead(404).end();return; }
    const type=({".js":"text/javascript",".css":"text/css",".svg":"image/svg+xml",".html":"text/html"})[path.extname(filename)] || "application/octet-stream";
    res.writeHead(200,{"Content-Type":type});fs.createReadStream(filename).pipe(res);
  });
  await new Promise(resolve=>server.listen(0,"127.0.0.1",resolve));
  let browser;
  try {
    browser=await chromium.launch({executablePath:process.env.CHROME_BIN,headless:true});
    const page=await browser.newPage();
    const errors=[];page.on("pageerror",e=>errors.push(e.message));
    let status="awaiting_review",approved=null,submitted=0,approvedCount=0;
    const owner="1".repeat(32), id="2".repeat(32);
    const original={goal:"调研班车",searches:[{query:"校园班车",reason:"核对线路"},{query:"发车时间",reason:"了解班次"}]};
    const task=()=>({id,mode:"research",review_plan:true,query:"调研班车",async:true,status,attempt:1,max_attempts:3,started_at:new Date().toISOString(),version:3});
    const message={kind:"plan.approved",sender:"human",recipient:"coordinator",parents:[],task_id:id,run_id:"3".repeat(32),message_id:"4".repeat(32)};
    const json=(route,v)=>route.fulfill({json:v});
    await page.route("**/health",r=>json(r,{async_tasks:true,task_events:false,status:"ok"}));
    await page.route("**/api/**",async r=>{
      const req=r.request(),p=new URL(req.url()).pathname;
      if(p==="/api/tasks" && req.method()==="POST"){submitted++;assert.equal(req.postDataJSON().review_plan,true);return json(r,{task_id:id});}
      if(p==="/api/tasks")return json(r,{items:[task()],total:1});
      if(p.endsWith("/review") && req.method()==="POST"){approvedCount++;const data=req.postDataJSON();assert.equal(data.version,3);approved=data.plan;status="succeeded";return json(r,task());}
      if(p.endsWith("/review"))return json(r,{status,version:3,original,approved,decision:approved?"edited":""});
      if(p.endsWith("/report"))return json(r,{result:"报告",mode:"research",plan:approved,search:{sources:[],tasks:[]},messages:[message]});
      if(p.endsWith("/runs")||p.endsWith("/attempts"))return json(r,{items:[]});
      if(p.endsWith(id)) return json(r,task());
      return r.fulfill({status:404});
    });
    await page.addInitScript(({owner})=>sessionStorage.setItem("zhixu.session.v1",JSON.stringify({user:{id:owner,email:"ui-test@example.test"},accessToken:"test-token",expiresAt:Date.now()+3600000})),{owner});
    await page.goto("http://127.0.0.1:"+server.address().port);
    await page.locator("#query").fill("调研班车");await page.locator("#review-plan").check();await page.locator("#submit-button").click();
    await page.locator("#review-current-task").waitFor(); await page.reload(); await page.locator("#review-current-task").click();
    await page.locator('#review-fields [data-key="query"]').first().fill("东校区班车");
    await page.locator("#approve-plan").click();
    await page.locator("#tab-trace").click(); await page.getByText("human → coordinator · plan.approved").waitFor();
    assert.equal(approved.searches[0].query,"东校区班车");assert.equal(submitted,1);assert.equal(approvedCount,1);
    // Exhibit stale/unsupported citations alongside valid ones. The browser
    // checks the quote against the Writer's filtered and truncated source.
    const long = "🌿".repeat(899) + "终越界";
    const sources = [
      {title:"旧协议", url:"ftp://example.test/a", snippets:["不参与编号"]},
      {title:"无片段", url:"https://example.test/b", snippets:["  "]},
      {title:"暂不可点击", url:"https://account@example.test/a", snippets:["甲的原文"]},
      {title:"可核对", url:"https://example.test/c", snippets:["  ", long, "乙的原文", "第三段不入稿"]},
      ...Array.from({length:8}, (_,i)=>({title:"材料 "+i,url:"https://example.test/docs/"+i,snippets:["片段 "+i]}))
    ];
    const review={facets:["截止时间"],records:[
      {source_id:1,quote:"甲的原文"},{source_id:2,quote:"🌿终"},{source_id:2,quote:"乙的原文"},
      {source_id:2,quote:"终越界"},{source_id:2,quote:"第三段不入稿"},{source_id:10,quote:"片段 7"}
    ],fallback:true,rejected_records:1};
    await page.evaluate(({sources,review,message})=>showResult({result:"新版",search:{sources,evidence_review:review},messages:[message]}),{sources,review,message});
    await page.locator("#tab-trace").click();
    await page.getByRole("button",{name:"查看本次分析采用的原文摘录"}).click();
    const sourcePanel=page.locator("#panel-sources");
    assert.equal(await sourcePanel.isVisible(),true);
    assert.equal(await sourcePanel.locator(".source-card:visible").count(),9);
    assert.equal(await sourcePanel.locator(".evidence-quote").count(),3);
    assert.equal(await sourcePanel.getByText("另有 3 条记录无法与当前片段对应，未作为核对摘录展示。").count(),1);
    assert.equal(await sourcePanel.getByText("本次使用了原文回退规则。").count(),1);
    const first=sourcePanel.locator(".source-card:visible").first();
    assert.equal(await first.locator(".source-number").innerText(),"01");
    assert.equal(await first.locator("a").count(),0);
    const second=sourcePanel.locator(".source-card:visible").nth(1);
    assert.equal(await second.locator(".source-number").innerText(),"02");
    assert.equal(await second.locator("a").getAttribute("href"),"https://example.test/c");
    assert.deepEqual(await second.locator("blockquote").allTextContents(),["🌿终","乙的原文"]);
    await sourcePanel.locator(".extra-hits > summary").click();
    assert.equal(await sourcePanel.locator(".extra-hits .source-card:visible").count(),3);
    const edit={section:"analysis",replacement:"乙材料适用。",expression:"8 - 5",
      proofs:[{source_id:2,quote:"  乙的原文 "},{source_id:1,quote:"乙的原文"},{source_id:2,quote:"第三段不入稿"}]};
    const editor={status:"reviewed",rejected:2,edits:[edit],prior_sections:{analysis:{text:"<img src=x onerror=alert(1)>甲材料适用。",source_ids:[1]}}};
    const showEditor=async editor=>page.evaluate(({editor,sources})=>showResult({result:"复核稿",search:{sources,editor_review:editor},messages:[]}),{editor,sources});
    await showEditor(editor);
    await page.locator("#tab-trace").click();
    const trace=page.locator("#panel-trace");
    await trace.getByText("记录采用 1 项修改，拒绝 2 项。").waitFor();
    await trace.getByText("分析 · 查看修改前后与依据").click();
    assert.equal(await trace.locator("img").count(),0);
    assert.deepEqual(await trace.locator(".editor-passage").allTextContents(),[editor.prior_sections.analysis.text,edit.replacement]);
    assert.deepEqual(await trace.locator(".editor-proof").allTextContents(),["乙的原文"]);
    await trace.getByText("来源 2 · 可核对").waitFor();
    await trace.getByText("2 条依据无法按当前来源核对，未展示为原文。").waitFor();
    await trace.getByText("核算表达式　8 - 5").waitFor();
    await showEditor({status:"reviewed",edits:[],rejected:1,prior_sections:{}});
    await page.locator("#tab-trace").click();await trace.getByText("没有已采用的节修改，成稿沿用初稿。").waitFor();
    await showEditor({status:"unavailable",edits:[],rejected:0,prior_sections:{}});
    await page.locator("#tab-trace").click();await trace.getByText("编辑未能完成复核，保留撰写者的初稿。").waitFor();
    await showEditor({status:"reviewed",edits:[null,{}],rejected:"invalid"});
    await page.locator("#tab-trace").click();await trace.getByText("复核记录不完整。").waitFor();
    assert.equal(await trace.locator(".editor-proof").count(),0);
    const teamSources=[
      {url:"ftp://example.test/archive",title:"未编号",snippets:["旧数据"]},
      {url:"https://example.test/north",title:"北区记录",snippets:["北区登记 8 户。"]},
      {url:"https://example.test/south",title:"南区记录",snippets:["南区登记 5 户。"]},
    ];
    const teamNotes={
      delivery:{added_passage_ids:[17,999],verified_range:true},
      composition:{retried:true,selected:"revision",initial_problems:["核对意见 <script>alert(1)</script>"],repaired_sections:["analysis"]},
      passages:[{id:17,source_id:1,quote:"北区登记 8 户。"},{id:26,source_id:2,quote:"南区登记 5 户。"},
        {id:3,source_id:2,quote:"实际未出现的句子"},{id:4,source_id:1,quote:"北区登记 8 户。"},{id:4,source_id:2,quote:"南区登记 5 户。"}],
      answers:{available:true,rejected:1,findings:[{point:"两个区各登记了多少户？",answer:"<img src=x onerror=alert(1)>北区 8 户，南区 5 户。",evidence_ids:[17,26,3,4]}],calculations:[]},
      checks:{available:true,rejected:0,findings:[{point:"两区能直接相加吗？",answer:"需要核对重复登记。",evidence_ids:[26]}],
        calculations:[{result:{ok:true,formula:"8 户 + 5 户 = 13 户",boundary:"仅当登记口径相同且两区不重叠时适用。",
          sources:[{source_id:"1",snippet_index:0,quote:"北区登记 8 户。"},{source_id:"2",snippet_index:0,quote:"南区登记 5 户。"}]}},
          {result:{ok:true,formula:"不应展示的计算",boundary:"未核实",sources:[{source_id:"2",snippet_index:0,quote:"北区登记 8 户。"}]}}]}
    };
    const showTeam=async team=>page.evaluate(({team,sources})=>showResult({result:"团队报告",search:{sources,team_evidence:team},messages:[]}),{team,sources:teamSources});
    await showTeam(teamNotes);
    await page.locator("#tab-trace").click();
    const teamPanel=trace.locator(".team-evidence"), memos=teamPanel.locator("details.team-memo");
    await teamPanel.getByRole("heading",{name:"团队核证"}).waitFor();
    await teamPanel.getByText(/撰稿前，两个角色分别阅读同一组资料/).waitFor();
    assert.equal(await memos.count(),2);
    await memos.nth(0).locator("summary").click();
    await memos.nth(1).locator("summary").click();
    const firstFinding=memos.nth(0).locator(".team-finding");
    assert.equal(await teamPanel.locator("img").count(),0);
    assert.equal(await firstFinding.locator(".editor-passage").innerText(),teamNotes.answers.findings[0].answer);
    assert.deepEqual(await firstFinding.locator(".team-quote").allTextContents(),["北区登记 8 户。","南区登记 5 户。"]);
    await firstFinding.getByText("证据句 26 · 来源 2 · 南区记录").waitFor();
    assert.equal(await firstFinding.getByText("有一条引用无法定位到当前来源中的原文。").count(),2);
    const calculation=memos.nth(1).locator(".team-calculation");
    await calculation.getByText("8 户 + 5 户 = 13 户").waitFor();
    await calculation.getByText("仅当登记口径相同且两区不重叠时适用。").waitFor();
    assert.deepEqual(await calculation.locator(".team-quote").allTextContents(),["北区登记 8 户。","南区登记 5 户。"]);
    assert.equal(await memos.nth(1).getByText("不应展示的计算").count(),0);
    await teamPanel.getByText("交付复核　分析中补入原句 17，结论采用了有出处的区间计算。").waitFor();
    const composition=teamPanel.locator("details.team-composition");
    await composition.getByText("成稿检查 · 采用修订稿").click();
    assert.equal(await composition.locator("script").count(),0);
    assert.match(await composition.innerText(), /核对意见 <script>/);
    assert.match(await composition.innerText(), /分析员带出处的答复：分析/);
    await showTeam({...teamNotes,composition:{...teamNotes.composition,selected:"first"},checks:{available:false,rejected:0,findings:[],calculations:[]}});
    await page.locator("#tab-trace").click();await memos.nth(1).locator("summary").click();
    await memos.nth(1).getByText("本次未取得该角色的意见。").waitFor();
    await composition.getByText("成稿检查 · 已请求修订，保留初稿").waitFor();
    const pending = (point, answer, id) => ({available:true,findings:[{point,answer,evidence_ids:[id]}],calculations:[]});
    const two = {passages:teamNotes.passages,answers:pending("总登记数？","共8户。",17),checks:pending("总登记数","共5户。",26)};
    await showTeam(two);
    const jump = page.locator("#panel-report .team-check-link");
    await jump.click();
    const warning = teamPanel.locator(".team-discrepancy");
    assert.equal(await warning.locator(".team-quote").count(),2);
    assert.match(await warning.innerText(), /两者都可能有误/);
    assert.equal(await warning.evaluate(el=>el.open),true);
    for (const nonmatch of [pending("总登记数","共8户。",26),pending("总登记数","共5人。",26),
      pending("总登记数","共5户。",3),pending("其他问题","共5户。",26)]) {
      await showTeam({...two,checks:nonmatch}); assert.equal(await jump.count(),0);
    }
    await page.evaluate(({sources,message})=>showResult({result:"旧版历史",search:{sources},messages:[message]}),{sources,message});
    await page.locator("#tab-sources").click(); assert.equal(await sourcePanel.locator(".evidence-review").count(),0);
    await page.locator("#tab-trace").click(); assert.equal(await page.getByRole("button",{name:"查看本次分析采用的原文摘录"}).count(),0);
    assert.equal(await trace.locator(".editor-review").count(),0);
    assert.equal(await trace.locator(".team-evidence").count(),0);
    assert.deepEqual(errors,[]);
    console.log("PASS  logged-in plan approval, refresh, edited search term, v1/v2/v3/v4 trace, independent pre-draft memos, source-bound calculation inputs, editor diff and proof provenance, verified excerpts, citation numbering, old histories");
  } finally { await browser?.close();server.close(); }
}
main().catch(e=>{console.error(e);process.exitCode=1;});
