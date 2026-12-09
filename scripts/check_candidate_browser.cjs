/* Read-only browser evidence against the installed loopback console. No mocks. */
const assert = require("node:assert/strict");
const path = require("node:path");
const { parseArgs } = require("node:util");

async function check(chromium, base, buildId, executablePath) {
  const browser = await chromium.launch(executablePath
    ? { executablePath, headless: true }
    : { channel: "msedge", headless: true });
  try {
    const context = await browser.newContext({ serviceWorkers: "block" });
    await context.route("**/*", (route) => {
      const url = new URL(route.request().url());
      return url.origin === base ? route.continue() : route.abort();
    });
    const first = await context.newPage();
    const second = await context.newPage();
    const errors = [];
    for (const page of [first, second]) {
      page.setDefaultTimeout(15000);
      page.on("pageerror", (error) => errors.push(error.message));
    }
    await first.goto(base + "/?view=projects");
    await second.goto(base + "/?view=tasks");
    async function active(page, view) {
      await page.locator(`.nav-item[data-view="${view}"][aria-current="page"]`).waitFor();
      await page.locator("#view h1").waitFor();
      assert.notEqual(await page.locator("#view h1").first().textContent(), "无法读取界面数据");
    }
    await active(first, "projects");
    await active(second, "tasks");
    const views = ["home", "projects", "tasks", "ai", "workspace", "testing", "dev", "settings"];
    for (const view of views) {
      await first.locator(`.nav-item[data-view="${view}"]`).click();
      await active(first, view);
    }
    // Navigation and model broadcasts must not change the other tab's route.
    await active(second, "tasks");
    assert.equal(new URL(second.url()).searchParams.get("view"), "tasks");
    for (const page of [first, second]) {
      const model = await page.evaluate(async () => {
        const response = await fetch("/api/v040/model", { cache: "no-store" });
        if (!response.ok) throw new Error("Live model HTTP " + response.status);
        const document = await response.json();
        const fetched = document.data || document;
        const rendered = window.__AH_MODEL__ || {};
        return { fetched: { source: fetched.source, build_id: fetched.build_id },
          rendered: { source: rendered.source, build_id: rendered.build_id } };
      });
      for (const observed of [model.fetched, model.rendered]) {
        assert.equal(observed.source, "live");
        assert.equal(observed.build_id, buildId);
      }
    }
    assert.deepEqual(errors, [], "Browser JavaScript errors");
    return { outcome: "PASS", evidence: "REAL", tabs: 2, rendered_views: views,
      build_id: buildId, source: "live", read_only: true };
  } finally {
    await browser.close();
  }
}

async function main() {
  const { values } = parseArgs({ options: {
    port: { type: "string" }, "build-id": { type: "string" },
    "browser-exe": { type: "string" },
  } });
  const port = Number(values.port);
  assert.ok(Number.isInteger(port) && port > 0 && port <= 65535, "A loopback port is required");
  assert.ok(values["build-id"], "A candidate build id is required");
  const { chromium } = require(path.join(__dirname, "../tools/browser/node_modules/playwright-core"));
  console.log(JSON.stringify(await check(chromium, `http://127.0.0.1:${port}`,
    values["build-id"], values["browser-exe"])));
}

module.exports = { check };
if (require.main === module) main().catch((error) => {
  console.error(error.message);
  process.exitCode = 1;
});
