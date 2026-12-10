import assert from "node:assert/strict";
import test from "node:test";

// TEST_ONLY: synthetic view model; no service, provider or approval is invoked.
globalThis.location = { search: "" };
globalThis.localStorage = { getItem: () => null };
globalThis.matchMedia = () => ({ matches: false });
globalThis.window = { __AH_SUBVIEW__: { tasks: "approvals" } };
const { approvalCommand, state } = await import("../ui/core.js");
const { renderTasks } = await import("../ui/views.js");

test("blocked task copy never invents a budget approval command", () => {
  const copied = approvalCommand({ kind: "task", task_id: "TEST_ONLY", id: "test",
    command: "", confirm_phrase: "", availability: { ok: false, code: "APPROVAL_EXPIRED" } });
  assert.doesNotMatch(copied, /budget-approve|task-run|确认短语/);
  assert.match(copied, /APPROVAL_EXPIRED/);
});

test("task copy without command does not become a budget action", () => {
  assert.doesNotMatch(approvalCommand({ kind: "task", task_id: "TEST_ONLY" }), /budget-approve/);
});

test("budget and valid task copy preserve their own commands", () => {
  assert.match(approvalCommand({ kind: "budget", id: "budget-test" }), /budget-approve budget-test/);
  const copied = approvalCommand({ kind: "task", command: "agenthub-admin.cmd task-approve TEST_ONLY",
    confirm_phrase: "APPROVE TEST_ONLY abc" });
  assert.match(copied, /task-approve TEST_ONLY/);
  assert.match(copied, /APPROVE TEST_ONLY abc/);
});

test("task approvals view renders revoked availability without budget command", () => {
  location.search = "?sub=approvals";
  const m = { source: "synthetic", projects: [], tasks: { approvals: [{
    kind: "task", task_id: "TEST_ONLY", id: "test", state: "APPROVED", command: "",
    availability: { ok: false, code: "AUTHORIZATION_EPOCH_ROLLED_BACK" }, note: "恢复不恢复旧授权",
  }] } };
  state.model = m;
  const html = renderTasks(m);
  assert.match(html, /AUTHORIZATION_EPOCH_ROLLED_BACK/);
  assert.match(html, /当前不可审批或执行/);
  assert.doesNotMatch(html, /budget-approve|task-run/);
});
