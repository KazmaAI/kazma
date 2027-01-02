"use strict";
const assert = require("node:assert/strict");
const vm = require("node:vm");
const src = require("node:fs").readFileSync(
  require("node:path").join(__dirname, "../../kazma-ui/kazma_ui/static/js/memory_console.js"), "utf8");
const nodes = {};
const ctx = {document: {getElementById: id => nodes[id] ||= {style: {}}},
  _mt: k => k, _memSetBadge: (el, tone) => el.tone = tone, _memSetTone: (el, tone) => el.tone = tone};
vm.runInNewContext(src.slice(src.indexOf("function renderMemoryState("), src.indexOf("function fmtNum(")), ctx);
for (const [state, tone, reason] of [["attention", "warning", "dead_letters"],
  ["limited", "danger", "sweep_failing"], ["working", "success", ""]]) {
  ctx.renderMemoryState({page_state: state, page_reason: reason, queue: {failed: Number(!!reason)}});
  for (const id of ["memory-status-badge", "v2-status-badge"]) {
    assert.equal(nodes[id].textContent, "memory.page." + state);
    assert.equal(nodes[id].tone, tone);
  }
  assert.equal(nodes["v2-alert-banner"].style.display, reason ? "block" : "none");
  if (reason) assert.equal(nodes["v2-alert-banner-text"].textContent, "memory.page." + reason);
}
ctx.renderMemoryState({page_state: "attention", page_reason: "dead_letters",
  queue: {failed_id: "task1", failed_job: "native_pg_offsite"}});
assert.equal(nodes["v2-alert-banner-text"].textContent, "memory.page.job.native_pg_offsite");
assert.equal(nodes["memory-issue-link"].href, "#queue-task1");
ctx.renderMemoryState({page_state: "working", page_reason: "not_started"});
assert.equal(nodes["memory-status-desc"].textContent, "memory.console.v2_no_db");
require("node:test").test("only unresolved failures offer a retry", async () => {
  const tasks = [false, true].map(done_since => ({id: done_since ? "old" : "task1",
    status: "failed", task_type: "native_pg_offsite", done_since}));
  Object.assign(ctx, {_esc: String, _attr: String, window: {kazmaCount: String},
    fetch: async () => ({ok: true, json: async () => ({tasks})})});
  nodes["v2-queue-table"] = {querySelectorAll: () => []};
  vm.runInNewContext(src.slice(src.indexOf("async function loadV2Queue("),
    src.indexOf("document.getElementById('v2-queue-clear-failed')")), ctx);
  await ctx.loadV2Queue();
  const html = nodes["v2-queue-table"].innerHTML;
  assert.match(html, /id="queue-task1".*data-retry="task1".*id="queue-old".*memory.page.done_since/);
  assert.doesNotMatch(html, /data-retry="old"/);
});
