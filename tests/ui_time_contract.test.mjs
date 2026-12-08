import assert from "node:assert/strict";
import test from "node:test";

globalThis.location = { search: "" };
globalThis.localStorage = { getItem: () => null };
globalThis.matchMedia = () => ({ matches: false });
const { fmtTime } = await import("../ui/core.js");

test("formats UTC task expiry in the user's local time zone", () => {
  assert.equal(fmtTime("2026-12-08T16:05:53Z"), "12-09 00:05");
});

test("keeps missing and invalid time values explicit", () => {
  assert.equal(fmtTime(""), "—");
  assert.equal(fmtTime("not-a-timestamp"), "not-a-timestamp");
});
