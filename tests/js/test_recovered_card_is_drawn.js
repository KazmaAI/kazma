/**
 * A card the chat page asks the server for is drawn (2026-12-26).
 *
 * recoverMissedApproval (chat.js) finds an approval this page never got, or
 * asks for one a moment before its own message comes. It handed the card on
 * without its view, and a card without a view is not drawn: the page reported
 * "gate-missing" and loaded the chat again. The browser test
 * test_chunked_stream_browser.py met it now and then, and two pull requests
 * left the merge queue. The real functions run here on the real turn document.
 */
"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const { test } = require("node:test");

const JS = path.join(__dirname, "../../kazma-ui/kazma_ui/static/js");
const read = (name) => fs.readFileSync(path.join(JS, name), "utf8").replace(/\r\n/g, "\n");
const chat = read("chat.js");

function slice(from, to) {
  const start = chat.indexOf(from);
  const end = chat.indexOf(to, start);
  assert.ok(start >= 0 && end > start, "markers not found: " + from);
  return chat.slice(start, end);
}

const WAITS = { thread_id: "t1", gate_id: "g2", interrupt_id: "g2", mechanism: "graph", kind: "security", tool_name: "file_write",
  arguments: { path: "ملاحظة.md" } };

/** The part the page holds of the waiting request *item*, and what the page says of it; *views* are the server's word. */
async function recovered(item, views = []) {
  const window = { kazmaCardFields: () => ({}) };
  const ctx = vm.createContext({ window, console: { warn() {} }, chatSessionId: "s1", _liveTurnId: "turn", _serverGenerating: false,
    _serverPaused: true, _serverThreadId: "t1", _lastInterruptedThreadId: "", _serverGateViews: views, _hitlOverlay: {},
    _paintLiveGates() {}, _openHitlPart: () => null, fetch: async () => ({ ok: true, json: async () => ({ pending: [item] }) }) });
  window.window = window;
  vm.runInContext(read("modules/turn_document.js"), ctx);
  vm.runInContext("var doc = window.KazmaTurnDocument.empty('turn'); function applyTurnEvent(ev) { doc = window.KazmaTurnDocument.applyEvent(doc, ev); }\n"
    + slice("function _hitlInterruptIdOf(", "function _hitlCardIsClaimed(") + slice("function recoverMissedApproval() {", "/** Chronological HITL cards")
    + slice("function _gateViewById(iid) {", "/**\n   * Build the card for one gate."), ctx);
  ctx.recoverMissedApproval();
  await new Promise(setImmediate);
  const part = ctx.window.KazmaTurnDocument.hitlPartOf(ctx.doc.parts);
  return { id: part.interrupt_id, state: ctx._hitlDisplayState(part), buttons: ctx._hitlShouldLock(part) };
}

test("a card the page asked for is drawn, with its buttons", async () => {
  assert.deepEqual(await recovered(WAITS), { id: "g2", state: "pending", buttons: true });
});

test("the server's word on the card stays the first: an answered one gets no buttons back", async () => {
  const answered = { gate_id: "g2", interrupt_id: "g2", state: "approved", interactive: false, slot: "settled" };
  assert.deepEqual(await recovered(WAITS, [answered]), { id: "g2", state: "approved", buttons: false });
});

test("a request that no record holds is not drawn as one that can be answered", async () => {
  for (const item of [{ ...WAITS, mechanism: undefined }, { ...WAITS, interrupt_id: "" }]) assert.equal((await recovered(item)).buttons, false);
});
