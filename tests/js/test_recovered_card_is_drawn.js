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

/** The part the page holds of the waiting request *item*, and what the page says of it; *views* are the server's word,
 *  *overlay* an answer given here a moment ago, and *before* a card the page already had. */
async function recovered(item, { views = [], overlay = {}, before } = {}) {
  const window = {};
  const ctx = vm.createContext({ window, console: { warn() {} }, chatSessionId: "s1", _liveTurnId: "turn", _serverGenerating: false,
    _serverPaused: true, _serverThreadId: "t1", _lastInterruptedThreadId: "", _serverGateViews: views, _hitlOverlay: overlay,
    _paintLiveGates() {}, _openHitlPart: () => null, fetch: async () => ({ ok: true, json: async () => ({ pending: [item] }) }) });
  window.window = window;
  vm.runInContext(read("modules/turn_document.js"), ctx);
  const store = read("stores/agentStore.js");
  vm.runInContext(store.slice(store.indexOf("function kazmaCardFields() {"), store.indexOf("function registerAgentStore() {")), ctx);
  vm.runInContext("var doc = window.KazmaTurnDocument.empty('turn'); function applyTurnEvent(ev) { doc = window.KazmaTurnDocument.applyEvent(doc, ev); }\n"
    + slice("function _hitlInterruptIdOf(", "function _hitlCardIsClaimed(") + slice("function recoverMissedApproval() {", "/** Chronological HITL cards")
    + slice("function _gateViewById(iid) {", "/**\n   * Build the card for one gate."), ctx);
  if (before) ctx.applyTurnEvent({ type: "hitl", interrupt_id: "g2", payload: {}, ...before });
  ctx.recoverMissedApproval();
  await new Promise(setImmediate);
  const part = ctx.window.KazmaTurnDocument.hitlPartOf(ctx.doc.parts);
  return { id: part.interrupt_id, state: ctx._hitlDisplayState(part), buttons: ctx._hitlShouldLock(part), payload: part.payload };
}
const said = ({ id, state, buttons }) => ({ id, state, buttons });

test("a card the page asked for is drawn, with its buttons", async () => {
  assert.deepEqual(said(await recovered(WAITS)), { id: "g2", state: "pending", buttons: true });
});

test("the card holds all that it asks: every call, a question's answers, a repeat's own answers and the time left", async () => {
  // The message that comes later is taken for a repeat and completes nothing.
  const asks = { tools: [{ name: "file_write" }, { name: "shell_exec", args: { command: "rm -rf ~/عمل" } }], items: [{ options: [{ id: "cancel" }] }],
    effect_card: { choices: ["again"] }, approval_deadline: 1798000000, card_notes: [{ code: "text_missing" }] };
  const { payload } = await recovered({ ...WAITS, ...asks });
  for (const [field, value] of Object.entries(asks)) assert.deepEqual(JSON.parse(JSON.stringify(payload[field] ?? null)), value, field);
});

test("another chat's request is not drawn here with buttons", async () => {
  assert.equal((await recovered({ ...WAITS, thread_id: "t2" })).buttons, false, "Approve would answer a chat the person does not see");
});

test("the server's word on the card stays the first: an answered one gets no buttons back", async () => {
  const answered = { gate_id: "g2", interrupt_id: "g2", state: "approved", interactive: false, slot: "settled" };
  assert.deepEqual(said(await recovered(WAITS, { views: [answered] })), { id: "g2", state: "approved", buttons: false });
  assert.equal((await recovered(WAITS, { overlay: { g2: { view: { state: "inflight", interactive: false } } } })).buttons, false);
  assert.deepEqual(said(await recovered(WAITS, { before: { state: "denied" } })), { id: "g2", state: "denied", buttons: false });
});

test("a request that no record holds is not drawn as one that can be answered", async () => {
  for (const item of [{ ...WAITS, mechanism: undefined }, { ...WAITS, interrupt_id: "" }]) assert.equal((await recovered(item)).buttons, false);
});

test("status repaints answered worker cards only where named", () => {
  const drawn = [], views = ["approved", "denied"].map(state => ({gate_id: state, state, interactive: false}));
  const ctx = vm.createContext({ window: {KazmaTurnDocument: {hitlPartsOf: p => p}}, _hitlOverlay: {}, _serverGateViews: views,
    _docs: ["approved", "denied", "history"].map(interrupt_id => ({parts: [{interrupt_id, state: "pending"}]})),
    _viewIsPending: v => v.interactive, renderTurn: d => drawn.push([ctx._hitlDisplayState(d.parts[0]), ctx._hitlShouldLock(d.parts[0])]) });
  vm.runInContext(slice("function _hitlInterruptIdOf(", "function _hitlCardIsClaimed(") +
    slice("function _gateViewById(iid) {", "/**\n   * Build the card for one gate.") +
    slice("function _rerenderHitlDocs(", "function _paintLiveGates()"), ctx);
  ctx._rerenderHitlDocs(views); ctx._rerenderHitlDocs(views);
  assert.deepEqual(drawn, [["approved", false], ["denied", false]]);
  views[0].state = "denied";
  ctx._rerenderHitlDocs(views);
  assert.deepEqual(drawn.slice(2), [["denied", false]]);
  ctx._rerenderHitlDocs();
  assert.equal(drawn.length, 5);
});
test("refused answers use the page translation", () => {
  const notices = [], window = { kazmaT: key => key, showToast: text => notices.push(text) };
  for (const status of [403, 409, 500, 503]) vm.runInNewContext(slice("if (res.status >= 400 && !(acceptedView", "if (res.status === 409) {"), { window, acceptedView: null, res: {status, body: {error: "not_recorded"}} });
  assert.deepEqual(notices, Array(4).fill("chat.approval_failed"));
  vm.runInNewContext(slice("if (res.status >= 400 && !(acceptedView", "if (res.status === 409) {"), { window, acceptedView: null, res: {status: 409, body: {reason: "missing", error: "why"}} });
  assert.equal(notices[4], "why");
});
