const assert = require("node:assert/strict");
const fs = require("node:fs/promises");
const path = require("node:path");
const { after, before, test } = require("node:test");
const { chromium } = require(process.env.AGENTHUB_PLAYWRIGHT || "playwright-core");

const root = path.resolve(__dirname, "..");
let browser;
before(async () => {
  const executablePath = process.env.AGENTHUB_BROWSER_EXE;
  browser = await chromium.launch(executablePath ? { executablePath } : process.env.CI ? {} : { channel: "msedge" });
});
after(() => browser?.close());

async function testPage(run, action) {
  const page = await browser.newPage();
  page.setDefaultTimeout(3000);
  try {
    await page.route("http://agenthub.test/**", async (route) => {
      const request = route.request();
      const url = new URL(request.url());
      if (url.pathname === "/api/v040/model") {
        return route.fulfill({ json: { schema: "test", source: "live", projects: [] } });
      }
      const reply = action(url, request);
      if (reply) return route.fulfill(reply);
      if (/^\/(?:assets\/)?[\w.-]+\.(?:js|css|html|svg)$/.test(url.pathname)) {
        const file = path.join(root, "ui", url.pathname.slice(1));
        if (url.pathname === "/testing.html") {
          const html = await fs.readFile(file, "utf8");
          return route.fulfill({ contentType: "text/html", body: html.replace("__L05_STATE_TOKEN__", "test-only") });
        }
        return route.fulfill({ path: file });
      }
      return route.fulfill({ status: 404, json: { ok: false, error: "Route unavailable" } });
    });
    await run(page);
  } finally {
    await page.close();
  }
}

for (const status of ["READY", "REGISTERED_NOT_READY", "REJECTED"]) {
  test("unified import presents " + status + " and preserves unfinished form", async () => {
    const ready = status === "READY";
    const registered = status === "REGISTERED_NOT_READY";
    const projectPath = "C:\\Work\\示例工程";
    let plans = 0;
    let applies = 0;
    await testPage(async (page) => {
      await page.goto("http://agenthub.test/index.html?view=projects");
      await page.locator('#view [data-act="import"]').first().click();
      await page.locator("#importPath").fill(projectPath);
      await page.locator("#importName").fill("例子");
      await page.locator('[data-act="import-run"]').click();
      await page.locator('[data-act="import-apply"]').click();
      if (ready) {
        await page.getByText("工程导入成功", { exact: true }).first().waitFor();
        assert.equal(await page.locator("#modal").isVisible(), false);
      } else {
        await page.locator("#importResultBox").getByText("服务端说明 " + status, { exact: false }).first().waitFor();
        assert.equal(await page.locator("#modal").isVisible(), true);
        assert.equal(await page.locator("#importPath").inputValue(), projectPath);
        assert.equal(await page.locator("#importName").inputValue(), "例子");
        assert.equal(await page.getByText("工程导入成功", { exact: true }).count(), 0);
        if (registered) {
          assert.equal(await page.getByText("打开项目管理", { exact: true }).count(), 1);
        } else {
          await page.locator('[data-act="import-run"]').click();
          await page.locator('[data-act="import-apply"]').waitFor();
          assert.equal(plans, 2);
        }
      }
      assert.equal(applies, 1);
    }, (url, request) => {
      if (url.pathname !== "/api/s03/action") return;
      const input = request.postDataJSON();
      if (input.action === "import-plan") {
        plans += 1;
        assert.equal(input.path, projectPath);
        return { json: { ok: true, can_apply: true, token: "plan-" + plans, project_id: "demo" } };
      }
      assert.equal(input.action, "import-apply");
      assert.equal(input.token, "plan-1");
      applies += 1;
      return { json: {
        ok: ready, status, code: "TEST_" + status, task_ready: ready, project_id: "demo",
        message: "服务端说明 " + status,
      } };
    });
  });
}

test("installed testing studio queries the mounted testing API", async () => {
  const paths = [];
  await testPage(async (page) => {
    await page.goto("http://agenthub.test/testing.html");
    await page.waitForResponse((res) => new URL(res.url()).pathname.endsWith("/overview")).catch(() => {});
    assert.ok(paths.includes("/api/l05/testing/overview"), "observed " + paths.join(", "));
    assert.ok(paths.every((pathname) => pathname.startsWith("/api/l05/testing/")));
  }, (url) => {
    if (!url.pathname.startsWith("/api/")) return;
    paths.push(url.pathname);
    return { json: { ok: true, data: { targets: [], runs: [] } } };
  });
});

test("draft tracking waits for the correct ledger and only reads status", async () => {
  let reads = 0;
  const writes = [];
  const source = "n02-test", tid = "N02-TC-T1";
  await testPage(async page => {
    await page.goto("http://agenthub.test/index.html?view=tasks");
    await page.locator('[data-act="new-draft"]').first().click();
    await page.locator("#draftGoal").fill("检查草稿");
    await page.locator('[data-act="draft-preview"]').click();
    await page.locator('[data-act="draft-write"]').click();
    const track = page.locator("#draftTrack");
    await track.click();
    await page.locator("#draftTrackStatus").getByText(/未能读取/).waitFor();
    await track.click();
    await page.locator("#draftTrackStatus").getByText(/暂时无法确认/).waitFor();
    await track.click();
    await page.waitForURL("**/task_center.html?*");
    assert.equal(new URL(page.url()).searchParams.get("task"), source + "::" + tid);
    assert.deepEqual(writes, ["draft-compose", "draft-write"]);
  }, (url, req) => {
    if (url.pathname === "/api/taskcenter/form") return {json: {sources: [
      {id: source, state: "ok", projects: [{id: "prj", name: "Test", state: "ok"}]}]}};
    if (url.pathname === "/api/taskcenter/action") {
      const name = req.postDataJSON().action;
      writes.push(name);
      return {json: name === "draft-compose" ? {check: {ok: true}, draft: {task_id: tid}}
        : {result: {written: true, path: "inbox/test"}}};
    }
    if (url.pathname === "/api/taskcenter/task") {
      assert.equal(req.method(), "GET");
      assert.equal(url.searchParams.get("task_id"), tid);
      assert.equal(url.searchParams.get("source"), source);
      if (++reads === 1) return {status: 404, json: {error: "pending"}};
      return {json: {source: {id: source}, task: {task_id: tid, state: "RECEIVED"},
        ledger: {state: reads === 2 ? "APPROVED" : "RECEIVED"}}};
    }
  });
});
