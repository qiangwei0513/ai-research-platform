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
    assert.deepEqual(errors,[]);
    console.log("PASS  logged-in plan approval, refresh, edited search term, message trace tab");
  } finally { await browser?.close();server.close(); }
}
main().catch(e=>{console.error(e);process.exitCode=1;});
