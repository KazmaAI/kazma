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

/** The panel for a waiting request: what it says, whether Approve is offered, and its next poll. */
function panel(args, more) {
  const window = { document: { readyState: "loading", addEventListener() {} }, t: (key) => key };
  window.window = window;
  vm.runInNewContext(read("bidi.js"), window);
  const src = read("swarm.js");
  const cut = (from, to) => src.slice(src.indexOf(from), src.indexOf(to));
  const approve = { style: {} };
  let said = "", box = null, draws = 0;
  const body = { get innerHTML() { return said; }, set innerHTML(html) { said = html; draws += 1; box = { scrollTop: 0 }; }, querySelector: () => box };
  const parts = { "swarm-approval": { dataset: { approvalId: "a1" } }, "swarm-approval-body": body, "swarm-approval-actions": { style: {}, querySelector: () => approve } };
  const ctx = vm.createContext({ window, $: (id) => parts[id], t: window.t });
  vm.runInContext(cut("  function esc(str) {", "  function escapeMermaidLabel") + cut("  var approvalPoll", "  function decideApproval(")
    + "var activeTasks = {}, polls = 0, stopped = []; function setInterval() { return ++polls; } function clearInterval(poll) { stopped.push(poll); }"
    + cut("  function destroySwarmMouth() {", "  // Added to the leave hooks"), ctx);
  const request = { tool: "x_post", status: "pending", arguments: args, ...more };
  const poll = (now) => { ctx.renderApproval({ ...request, ...now }); return { box, draws, said }; };
  /** The page asks the server, which answers *status*. */
  const load = async (status) => {
    ctx.fetch = async () => ({ status, json: async () => ({ ok: status === 200, approval: request }) });
    ctx.loadApproval();
    await new Promise(setImmediate);
    return draws;
  };
  poll();
  return { ctx, body, said, approve: approve.style.display !== "none", shown: parts["swarm-approval-actions"].style.display, poll, load };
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

test("a reader of a long post keeps their place while the panel asks again", () => {
  const { poll } = panel(JSON.stringify({ text: "كلمة ".repeat(900) }));
  poll().box.scrollTop = 900;
  assert.equal(poll().draws, 1, "nothing changed, and the post is drawn again under the reader");
  const now = { deadline_at: "2026-12-25T10:00:00Z", decided_by: "Reem" };
  const { box, draws } = poll(now);
  assert.deepEqual([draws, box.scrollTop], [2, 900], "a change is not shown, or throws the reader back to the top");
  const other = poll({ ...now, arguments: JSON.stringify({ text: "كلمة ".repeat(899) + "النهاية" }) });
  assert.ok(other.said.includes("النهاية"), "the post changed, and Approve stands beside the old one");
});

test("no word of a request is taken for the page's own code", () => {
  const html = '<img src=x onerror="fetch(1)"> نص';
  const { said } = panel(JSON.stringify({ text: html }), { tool: html, decided_by: html, decided_on: html, arguments_digest: html });
  assert.ok(!said.includes("<img"), "a post can run code in the page of the person who approves it");
  assert.equal(said.split("&lt;img src=x onerror=").length, 6, "words of the request are not shown");
  assert.ok(!panel("{}", { status: html }).said.includes("<img"), "a request's state can run code in the page");
});

test("a request that was gone, or a page left and opened again, is drawn", async () => {
  const { ctx, body, load } = panel(JSON.stringify({ text: "كلمة" }));
  await load(404);
  assert.deepEqual([body.textContent, ctx.stopped.join()], ["swarm.approval.not_found", "1"], "it does not say the request is gone, or goes on asking");
  assert.equal(await load(200), 2, "the request is back, and the page still says it is gone");
  ctx.destroySwarmMouth();
  assert.equal(ctx.stopped.join(), "1,2", "the page was left, and goes on asking");
  assert.equal(await load(200), 3, "the page opened again stays empty");
  assert.equal(ctx.polls, 3, "the page opened again does not ask for news");
});

test("a card that is answered in a chat app says so in the server's words", async () => {
  const src = read("swarm.js"), from = src.indexOf("  function decideApproval("), said = [];
  const answer = async (status, body) => {
    vm.runInNewContext(src.slice(from, src.indexOf("\n  }\n", from) + 4) + "\ndecideApproval('approve');", {
      $: () => ({ dataset: { approvalId: "a1" } }), document: { querySelectorAll: () => [] }, t: (key) => key,
      window: { kazmaSave: async () => { throw Object.assign(new Error(), { status, body }); } },
      showError: (text) => said.push(text), showToast: () => said.push("done"), renderApproval() {},
    });
    await new Promise(setImmediate);
  };
  await answer(403, { status: "refused", error: "Answer this in Telegram." });
  await answer(503, { status: "refused", error: "Please try again." });
  await answer(403, { error: "not_yours" });
  await answer(403, { error: "admin_required", message: "Admin role required" });
  assert.deepEqual(said, ["Answer this in Telegram.", "Please try again.", "swarm.approval.not_yours", "swarm.approval.forbidden"]);
});
