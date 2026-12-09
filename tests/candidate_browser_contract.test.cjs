/* Synthetic protocol tests for the probe; these are not live browser evidence. */
const assert = require("node:assert/strict");
const { test } = require("node:test");
const { check } = require("../scripts/check_candidate_browser.cjs");

function fixture({ modelBuild = "test-build", renderedSource = "live", pageError = false } = {}) {
  let closed = false;
  let routeHandler;
  const pages = [];
  const context = {
    async route(_pattern, handler) { routeHandler = handler; },
    async newPage() {
      const page = {
        view: "", address: "", setDefaultTimeout() {},
        on(event, handler) { if (pageError && event === "pageerror") handler(new Error("synthetic JS failure")); },
        async goto(url) { this.address = url; this.view = new URL(url).searchParams.get("view"); },
        url() { return this.address; },
        async evaluate() { return { fetched: { source: "live", build_id: modelBuild },
          rendered: { source: renderedSource, build_id: modelBuild } }; },
        locator(selector) {
          const wanted = selector.match(/data-view="([^"]+)"/);
          const locator = {
            async waitFor() {
              if (wanted && selector.includes("aria-current")) assert.equal(page.view, wanted[1]);
            },
            first() { return this; },
            async textContent() { return "Synthetic heading"; },
            async click() { page.view = wanted[1]; },
          };
          return locator;
        },
      };
      pages.push(page);
      return page;
    },
  };
  const chromium = { async launch() { return {
    async newContext() { return context; }, async close() { closed = true; },
  }; } };
  return { chromium, pages, isClosed: () => closed, route: () => routeHandler };
}

test("probe visits all views and keeps the second tab's route", async () => {
  const f = fixture();
  const result = await check(f.chromium, "http://127.0.0.1:1234", "test-build");
  assert.equal(result.rendered_views.length, 8);
  assert.equal(result.tabs, 2);
  assert.equal(f.pages[1].view, "tasks");
  assert.equal(f.isClosed(), true);
  let action;
  await f.route()({ request: () => ({ url: () => "https://example.invalid/" }),
    continue: () => { action = "continue"; }, abort: () => { action = "abort"; } });
  assert.equal(action, "abort");
});

test("wrong candidate identity fails and closes the browser", async () => {
  const f = fixture({ modelBuild: "wrong-build" });
  await assert.rejects(check(f.chromium, "http://127.0.0.1:1234", "test-build"));
  assert.equal(f.isClosed(), true);
});

test("JavaScript errors fail even when the model identity matches", async () => {
  const f = fixture({ pageError: true });
  await assert.rejects(check(f.chromium, "http://127.0.0.1:1234", "test-build"), /Browser JavaScript errors/);
  assert.equal(f.isClosed(), true);
});

test("a live API cannot promote a rendered fallback model to PASS", async () => {
  const f = fixture({ renderedSource: "legacy" });
  await assert.rejects(check(f.chromium, "http://127.0.0.1:1234", "test-build"));
  assert.equal(f.isClosed(), true);
});
