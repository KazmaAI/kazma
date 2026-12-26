/**
 * The Swarm page's approval panel shows what a worker asks to publish exactly, or offers Deny alone.
 *
 * A post too long for a chat card is approved here. A character no page draws hid what "sales<RLO>gpj.exe" is,
 * and a record that lost its end still offered Approve. The panel runs from its own file's code.
 */
"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const { test } = require("node:test");

const JS = path.join(__dirname, "../../kazma-ui/kazma_ui/static/js");
const read = (name) => fs.readFileSync(path.join(JS, name), "utf8").replace(/\r\n/g, "\n");

/** The panel for a waiting request: what it says, and whether Approve is offered. */
function panel(args) {
  const window = { document: { readyState: "loading", addEventListener() {} }, t: (key) => key };
  window.window = window;
  vm.runInNewContext(read("bidi.js"), window);
  const src = read("swarm.js");
  const cut = (from, to) => src.slice(src.indexOf(from), src.indexOf(to));
  const approve = { style: {} };
  const parts = { "swarm-approval-body": {}, "swarm-approval-actions": { style: {}, querySelector: () => approve } };
  const ctx = vm.createContext({ window, $: (id) => parts[id], t: window.t });
  vm.runInContext(cut("  function esc(str) {", "  function escapeMermaidLabel") + cut("  var approvalPoll", "  function loadApproval()"), ctx);
  ctx.renderApproval({ tool: "x_post", status: "pending", arguments: args });
  return { said: parts["swarm-approval-body"].innerHTML, approve: approve.style.display !== "none",
    shown: parts["swarm-approval-actions"].style.display };
}

test("a whole post can be approved, its invisible characters shown and said", () => {
  const { said, approve } = panel(JSON.stringify({ text: "كلمة ".repeat(900) + "sales\u202egpj.exe" }));
  assert.ok(said.includes("كلمة ".repeat(900) + "sales⟨U+202E⟩gpj.exe"), "the post is not shown as it is");
  assert.ok(said.includes("chat.hitl_hidden_marks"), "nothing says what the marks are");
  assert.ok(approve, "a post shown whole cannot be approved");
});

test("a post whose end the record lost can only be denied", () => {
  const { said, approve, shown } = panel(JSON.stringify({ text: "كلمة ".repeat(9000) }).slice(0, 20000));
  assert.ok(said.includes("chat.hitl_note_text_missing"), "nothing says that text is missing");
  assert.deepEqual([approve, shown], [false, "flex"], "it offers more than Deny, or no Deny");
});
