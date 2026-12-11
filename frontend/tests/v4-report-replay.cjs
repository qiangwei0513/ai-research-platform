// Replay the archived v4 results entirely in memory. No model, live API or login needed.
// Run with NODE_PATH and CHROME_BIN as described in plan-review-ui.cjs.
const { chromium } = require("playwright-core");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const root = path.resolve(__dirname, "../..");
const rows = f => fs.readFileSync(path.join(root, f), "utf8").trim().split("\n").map(JSON.parse);
const tasks = new Map(rows("eval/holdout-v4/cases.jsonl").map(r => [r.id, r.question]));
const reports = rows("eval/results-v4/team/raw.jsonl").filter(r => r.arm === "multi" && r.status === "ok");

(async () => {
  const browser = await chromium.launch({ headless:true, executablePath:process.env.CHROME_BIN });
  const errors = [], flagged = [];
  try {
    const page = await browser.newPage({viewport:{width:1440, height:960}});
    page.on("pageerror", e => errors.push(e.message));
    await page.route("**/*", async route => {
      const url = new URL(route.request().url());
      if (url.origin !== "http://replay.test") return route.abort();
      if (url.pathname === "/health") return route.fulfill({json:{status:"ok",async_tasks:false}});
      const file = path.resolve(root, "frontend", url.pathname === "/" ? "index.html" : "." + url.pathname);
      if (file.startsWith(path.join(root, "frontend") + path.sep) && fs.existsSync(file) && fs.statSync(file).isFile())
        return route.fulfill({path:file});
      return route.fulfill({status:404});
    });
    await page.goto("http://replay.test/");
    for (const r of reports) {
      await page.evaluate(({record, question}) => {
        state.mode = "research";
        state.query = question;
        showResult({...record.details, result:record.report}, record.duration_s * 1000);
      }, {record:r, question:tasks.get(r.case_id)});
      assert.equal(await page.locator(".team-memo").count(), 2);
      assert.equal(await page.locator(".team-composition").count(), 1);
      const link = page.locator("#panel-report .team-check-link");
      if (!await link.count()) continue;
      flagged.push(r.case_id);
      await link.click();
      const comparison = page.locator("details.team-discrepancy").first();
      assert.ok(await comparison.isVisible());
      assert.ok(await comparison.locator(".team-quote").count());
      if (r.case_id === "L02") {
        const text = await comparison.innerText();
        assert.match(text, /8片/);
        assert.match(text, /4片/);
        if (process.env.REPLAY_SCREENSHOT) {
          await page.locator(".team-evidence").screenshot({path:process.env.REPLAY_SCREENSHOT});
        }
      }
    }
    assert.ok(flagged.includes("L02"));
    assert.deepEqual(errors, []);
    console.log("Replayed", reports.length, "archived reports. Flagged cases:", flagged.join(", "));
  } finally { await browser.close(); }
})().catch(error => {console.error(error);process.exitCode=1});
