/**
 * The web cards show every word of what they ask to approve (2026-12).
 *
 * A chat app that cannot show a whole draft sends the person here. The chat card cut a draft at 240
 * characters and each call of several at 120, and the Dashboard's panel named the calls alone: a person
 * approved a post they had not read. The two cards run from their own files' code.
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
  return { KazmaBidi: page.KazmaBidi, kazmaT: (_key, words) => words, t: (key) => key, kazmaCount: (_key, n) => String(n),
    addEventListener() {} };
}

/** What the chat page draws of a card's calls and drafts. */
function chatCard(data) {
  const src = read("chat.js");
  const body = slice(src, "function ti(key, fallback) {", "/** A clarify") + slice(src, "var _PUBLIC_ACTION_LABELS = {", "\n  // A step's tool")
    + slice(src, "function escapeHtml(str) {", "// Tools where") + slice(src, "var EXEC_TOOLS = [", "// ── Keyboard shortcuts")
    + "function draw(data) {" + slice(src, "var tools = Array.isArray(data.tools) ? data.tools : [];\n    var toolsHtml",
      "var card = document.createElement('div');\n    card.className = 'hitl-approval-card';") + "return toolsHtml + proposalHtml; }";
  const ctx = vm.createContext({ window: pageWindow(), console });
  vm.runInContext(body, ctx);
  return ctx.draw(data);
}

/** What the Dashboard's panel draws of a waiting card. */
async function panelCard(item) {
  let drawn = "";
  const list = { set innerHTML(v) { drawn = v; }, get innerHTML() { return drawn; }, querySelectorAll: () => [] };
  const panel = { querySelector: (sel) => (sel === ".hitl-approval-list" ? list : null), classList: { add() {}, remove() {} } };
  const window = pageWindow();
  installLeaveHooks(window);
  vm.runInNewContext(read("hitl_approval.js"), { window, console, AbortController, setInterval: () => 1, clearInterval() {},
    setTimeout: () => 1, fetch: async () => ({ ok: true, json: async () => ({ pending: [item] }) }),
    document: { readyState: "complete", addEventListener() {}, getElementById: (id) => (id === "hitl-approvals-panel" ? panel : null) } });
  await new Promise(setImmediate);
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
