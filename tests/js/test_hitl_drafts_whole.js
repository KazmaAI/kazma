/**
 * The web cards show every word of what they ask to approve (2026-12).
 *
 * A chat app that cannot show a whole draft sends the person here. The chat card cut a draft at 240
 * characters and each call of several at 120, and the Dashboard's panel named the calls alone: a person
 * approved a post they had not read. A card whose record lost text offers Deny alone. The two cards run
 * from their own files' code.
 */
"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const { test } = require("node:test");
const { installLeaveHooks } = require("./_leave_hooks.js");

const JS = path.join(__dirname, "../../kazma-ui/kazma_ui/static/js");
const read = (name) => fs.readFileSync(path.join(JS, name), "utf8").replace(/\r\n/g, "\n");
const END = "النهاية <b>هنا</b>";
const DRAFT = "كلمة ".repeat(1500) + "sales\u202egpj.exe " + END;
const SHOWN = "sales⟨U+202E⟩gpj.exe النهاية &lt;b&gt;هنا&lt;/b&gt;";
const POST = { name: "x_post", args: { text: DRAFT }, proposal: { proposal_id: "p1", items: [{ id: "p1:1", text: DRAFT }] } };
const COMMAND = { name: "shell_exec", args: { command: "echo " + "a".repeat(5000) + " && rm -rf ~/ " + END } };

function slice(src, from, to) {
  const start = src.indexOf(from);
  const end = src.indexOf(to, start);
  assert.ok(start >= 0 && end > start, "markers not found: " + from);
  return src.slice(start, end);
}

function pageWindow() {
  const page = { document: { readyState: "loading", addEventListener() {}, documentElement: { getAttribute: () => "rtl" } } };
  page.window = page;
  vm.runInNewContext(read("bidi.js"), page);
  return { KazmaBidi: page.KazmaBidi, kazmaT: (_key, words) => words, t: (key) => "[" + key + "]", kazmaCount: (_key, n) => String(n),
    addEventListener() {} };
}

/** The chat page's card. */
function chatCard(data) {
  const src = read("chat.js");
  const body = slice(src, "function ti(key, fallback) {", "// The chat this page") + slice(src, "var _PUBLIC_ACTION_LABELS = {", "\n  // A step's tool")
    + slice(src, "function escapeHtml(str) {", "// Tools where") + slice(src, "var EXEC_TOOLS = [", "// ── Keyboard shortcuts")
    + slice(src, "var _HITL_BUTTON_CLASS = {", "function _hitlFillForgetExamples(") + slice(src, "function _hitlMessageHtml(", "/** Localized state")
    + slice(src, "function _hitlInterruptIdOf(", "function _hitlCardIsClaimed(") + "function draw(data) {"
    + slice(src, "var tools = Array.isArray(data.tools) ? data.tools : [];\n    var toolsHtml", "_markHitlWaiting(card,")
    + "return card.innerHTML; }";
  const element = () => ({ classList: { add() {} }, setAttribute() {} });
  const ctx = vm.createContext({ window: pageWindow(), console, document: { createElement: element,
    documentElement: { getAttribute: () => "ar" } } });
  vm.runInContext(body, ctx);
  return ctx.draw(data);
}

/** What the Dashboard's panel draws of a waiting card; *reader* gets its boxes and its next poll. */
async function panelCard(item, reader) {
  let drawn = "", boxes = [], poll;
  const list = { get innerHTML() { return drawn; }, querySelectorAll: (sel) => (sel === ".hitl-approval-args" ? boxes : []),
    set innerHTML(v) {
      drawn = v;
      boxes = [...v.matchAll(/data-gate-id="([^"]*)"/g)].map((m) => ({ scrollTop: 0, closest: () => ({ getAttribute: () => m[1] }) }));
    } };
  const panel = { querySelector: (sel) => (sel === ".hitl-approval-list" ? list : null), classList: { add() {}, remove() {} } };
  const window = pageWindow();
  installLeaveHooks(window);
  vm.runInNewContext(read("hitl_approval.js"), { window, console, AbortController, setInterval: (fn) => { poll = fn; return 1; }, clearInterval() {},
    setTimeout: () => 1, fetch: async () => ({ ok: true, json: async () => ({ pending: [].concat(item) }) }),
    document: { readyState: "complete", addEventListener() {}, getElementById: (id) => (id === "hitl-approvals-panel" ? panel : null) } });
  await new Promise(setImmediate);
  if (reader) await reader(() => boxes, async () => { poll(); await new Promise(setImmediate); });
  return drawn;
}

const text = (html) => html.replace(/<\/?bdi[^>]*>/g, "");

test("the chat card shows a stored draft to its end, whichever tool publishes it", () => {
  for (const name of ["x_post", "http_request"]) {
    const html = chatCard({ tool: name, args: {}, tools: [{ ...POST, name, args: {} }] });
    assert.ok(html.includes("كلمة ".repeat(1500) + SHOWN), name + ": the draft is cut, or its hidden mark is not shown");
    assert.ok(html.includes("hitl-hidden-marks"), name + ": nothing says what the mark is");
  }
});

test("the chat card shows each of several calls to its end", () => {
  const html = text(chatCard({ tool: "2 tools", args: { tools: ["shell_exec", "x_post"] }, tools: [COMMAND, { ...POST, proposal: null }] }));
  assert.ok(html.includes("rm -rf ~/ النهاية"), "the command is cut");
  assert.ok(html.includes(SHOWN), "the post is cut");
});

test("the Dashboard's card shows each of several calls to its end", async () => {
  const html = text(await panelCard({ thread_id: "t1", interrupt_id: "i1", tool_name: "2 tools", message: "",
    arguments: { tools: ["shell_exec", "x_post"] }, tools: [COMMAND, POST] }));
  assert.ok(html.includes("hitl-approve-btn"), "the card offers no Approve");
  assert.ok(html.includes("rm -rf ~/ النهاية") && html.includes(SHOWN), "it is approved from the tools' names alone");
});

/** The buttons a card offers. */
const offers = (html) => [...html.matchAll(/<button class="btn btn-sm btn-\w+ hitl-([\w-]+?)(?:-btn)?"/g)].map((m) => m[1]);
const CARD = { thread_id: "t1", interrupt_id: "i1", gate_id: "i1", message: "" };
const onPanel = (card) => ({ ...CARD, ...card, tool_name: card.tool, arguments: card.args });

test("a card whose text is missing can only be denied, on both pages, and says why", async () => {
  const missing = [{ code: "text_missing" }];
  const card = { tool: "shell_exec", args: {}, tools: [COMMAND] };
  for (const more of [{}, { always_ask: true }, { effect_card: { kind: "unknown", answers: ["again", "went_out", "skip"] } }]) {
    const chat = chatCard({ ...card, ...more, card_notes: missing });
    const panel = await panelCard(onPanel({ ...card, ...more, card_notes: missing }));
    assert.deepEqual([offers(chat), offers(panel)], [["deny"], ["deny"]], "a call that is not shown can be approved");
    assert.ok(chat.includes("text is missing here"), "the chat page does not say why");
    assert.ok(panel.includes("chat.hitl_note_text_missing"), "the Dashboard does not say why");
    assert.ok(!panel.includes("dashboard.hitl_always_note"), "it speaks of an approval it does not take");
  }
  const all = ["approve", "approve-tool", "approve-yolo", "deny"];
  assert.deepEqual([offers(chatCard(card)), offers(await panelCard(onPanel(card)))], [all, all], "a whole call lost a button");
});

test("the chat card shows a long call to its end, and one past its bound can only be denied", () => {
  const write = (length) => ({ tool: "file_write", args: { content: "a".repeat(length) + END, path: "a.txt" } });
  const html = text(chatCard(write(30000)));
  assert.ok(html.includes("النهاية") && html.includes("a.txt"), "the call is cut");
  assert.ok(offers(html).includes("approve"), "a call shown whole cannot be approved");
  assert.deepEqual(offers(chatCard(write(400000))), ["deny"], "a call the page cut can be approved");
});

test("a card the chat page missed asks about each of several calls, not about their names", async () => {
  const drawn = [];
  const hit = { ...CARD, tool_name: "2 tools", arguments: { tools: ["shell_exec", "x_post"] }, tools: [COMMAND, POST] };
  const ctx = vm.createContext({ window: { kazmaCardFields: () => ({}) }, console: { warn() {} }, _serverGenerating: false,
    _serverPaused: false, _serverThreadId: "t1", _lastInterruptedThreadId: "", chatSessionId: "", _liveTurnId: "",
    _paintLiveGates() {}, _openHitlPart: () => null, applyTurnEvent: (event) => drawn.push(chatCard(event.payload)),
    fetch: async () => ({ ok: true, json: async () => ({ pending: [hit] }) }) });
  vm.runInContext(slice(read("chat.js"), "function recoverMissedApproval() {", "/** Chronological HITL cards") + "recoverMissedApproval();", ctx);
  await new Promise(setImmediate);
  assert.equal(drawn.length, 1, "the missed card is not drawn");
  assert.ok(text(drawn[0]).includes("rm -rf ~/ النهاية") && drawn[0].includes(SHOWN), "it is approved from the tools' names alone");
});

test("a batch keeps a follow card's list and a draft that is only in the store", async () => {
  const follow = { name: "github_follow", args: { logins: ["x"] }, login_lines: "1. octo-first\n2. octo-last" };
  const stored = { ...POST, args: { proposal_id: "p1" } };
  const card = { tool: "2 tools", args: { tools: ["github_follow", "x_post"] }, tools: [follow, stored] };
  for (const html of [chatCard(card), await panelCard(onPanel(card))].map(text)) {
    assert.ok(html.includes("octo-last"), "nothing says who is followed");
    assert.ok(html.includes(SHOWN), "the draft is not shown");
  }
});

test("on the Dashboard a draft's lines are lines, and a reader keeps their place when the panel is drawn again", async () => {
  const draft = { name: "x_post", args: { text: "السطر الأول\nالسطر الثاني C:\\new" } };
  const two = ["g1", "g2"].map((gate) => ({ ...onPanel({ tool: "2 tools", args: {}, tools: [COMMAND, draft] }), gate_id: gate }));
  const html = text(await panelCard(two, async (boxes, poll) => {
    boxes()[1].scrollTop = 2000;
    const before = boxes()[1];
    await poll();
    assert.notEqual(boxes()[1], before, "the panel was not drawn again: this test shows nothing");
    assert.deepEqual(boxes().map((box) => box.scrollTop), [0, 2000], "the reader is thrown back to the top");
  }));
  assert.ok(html.includes("السطر الأول\nالسطر الثاني C:\\\\new"), "the draft is not shown as it would be posted");
});
