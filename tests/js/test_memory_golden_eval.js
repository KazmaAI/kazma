"use strict";
// The Quick recall check button is shown only when kazmaInstallSettings() allows
// it, and runGoldenEval checks that before writing the running status.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const { test } = require("node:test");

const SRC = path.join(__dirname, "../../kazma-ui/kazma_ui/static/js/memory_console.js");
const read = () => fs.readFileSync(SRC, "utf8").replace(/\r\n/g, "\n");

function loadHarness(code, isAdmin) {
  const calls = [];
  const listeners = {};
  const input = { value: "Sara" };
  const out = { innerHTML: "", textContent: "", querySelectorAll: () => [] };
  const btn = (id) => ({ addEventListener: (ev, fn) => { listeners[id + ":" + ev] = fn; } });
  const doc = {
    getElementById(id) {
      if (id === "v2-probe-input") return input;
      if (id === "v2-probe-results") return out;
      if (id === "v2-probe-path-btn" && out.innerHTML.includes('id="v2-probe-path-btn"')) return btn(id);
      if (id === "v2-eval-golden-btn" && out.innerHTML.includes('id="v2-eval-golden-btn"')) return btn(id);
      return null;
    },
  };
  const ps = code.indexOf("  async function runV2Probe() {");
  const pe = code.indexOf("  var _openBelief = null, _drawerAsked = 0;", ps);
  const es = code.indexOf("  async function runGoldenEval() {");
  const ee = code.indexOf("  document.getElementById('v2-probe-btn')?.addEventListener", es);
  assert.ok(ps >= 0 && pe > ps && es >= 0 && ee > es, "memory_console slices not found");

  const mt = (_k, en, vars) => {
    let text = en;
    if (vars) for (const k of Object.keys(vars)) text = text.split("{" + k + "}").join(String(vars[k]));
    return text;
  };
  const fetch = async (url, init) => {
    calls.push({ url, init });
    if (url === "/api/memory/v2/probe") {
      return { ok: true, json: async () => ({ ok: true, beliefs: [{ content: "Sara likes tea", score: 0.9, sources: ["fts"] }] }) };
    }
    if (url === "/api/memory/v2/eval/golden") {
      return { ok: true, json: async () => ({ ok: true, passed: 1, total: 1, pass_rate: 1, cases: [{ id: "c1", query: "Sara", status: "pass" }] }) };
    }
    throw new Error("unexpected fetch: " + url);
  };
  const context = {
    document: doc, window: { kazmaErrorText: (_d, fb) => fb, kazmaCount: null },
    kazmaInstallSettings: () => isAdmin, fetch, JSON, Number, String,
    _mt: mt, _esc: String, _errText: (_k, fb) => fb, _v2gCollectSeedsFromHits() {}, _v2gLastQuerySeeds: [],
    _hitForget: () => "", _wholeMemoryFold: () => "", _memoryDegradedBanner: () => "",
    _mirrorUnreadBanner: () => "", _wireHitForgets() {}, _bindWholeMemory() {}, _v2gApplyPathFromQuery() {},
  };
  vm.runInNewContext(code.slice(ps, pe) + "\n" + code.slice(es, ee), context);
  return { context, out, calls, listeners };
}

test("admin sees the quick recall check button and clicking it runs the check", async () => {
  const { context, out, calls, listeners } = loadHarness(read(), true);
  await context.runV2Probe();
  assert.ok(out.innerHTML.includes('id="v2-eval-golden-btn"'));
  await listeners["v2-eval-golden-btn:click"]();
  assert.deepEqual(calls.map((c) => c.url), ["/api/memory/v2/probe", "/api/memory/v2/eval/golden"]);
  assert.ok(out.innerHTML.includes("Quick recall check") && out.innerHTML.includes("pass 1/1"));
});

test("member does not see the button and a direct call leaves results unchanged", async () => {
  const { context, out, calls, listeners } = loadHarness(read(), false);
  await context.runV2Probe();
  assert.ok(out.innerHTML.includes("Sara likes tea") && !out.innerHTML.includes('id="v2-eval-golden-btn"'));
  assert.equal(listeners["v2-eval-golden-btn:click"], undefined);
  assert.deepEqual(calls.map((c) => c.url), ["/api/memory/v2/probe"]);
  out.textContent = "previous text";
  out.innerHTML = "<p>previous html</p>";
  await context.runGoldenEval();
  assert.equal(out.textContent, "previous text");
  assert.equal(out.innerHTML, "<p>previous html</p>");
  assert.equal(calls.length, 1);
});

test("negative control: old button and late guard expose the button and overwrite results", async () => {
  const oldCode = read()
    .replace(
      "const evalBtn = (typeof kazmaInstallSettings !== 'function' || kazmaInstallSettings())",
      "const evalBtn = true",
    )
    .replace(
      "  async function runGoldenEval() {\n    if (typeof kazmaInstallSettings === 'function' && !kazmaInstallSettings()) return;",
      "  async function runGoldenEval() {",
    )
    .replace(
      "    try {\n      const resp = await fetch('/api/memory/v2/eval/golden', {",
      "    try {\n      if (typeof kazmaInstallSettings === 'function' && !kazmaInstallSettings()) return;\n      const resp = await fetch('/api/memory/v2/eval/golden', {",
    );
  const { context, out, calls } = loadHarness(oldCode, false);
  await context.runV2Probe();
  assert.ok(out.innerHTML.includes('id="v2-eval-golden-btn"'));
  out.textContent = "previous text";
  await context.runGoldenEval();
  assert.equal(out.textContent, "Running the quick recall check…");
  assert.equal(calls.length, 1);
});
