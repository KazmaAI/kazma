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

/** What the Dashboard's panel draws of a waiting card; *reader* gets its boxes, its next poll (of other
 *  cards, if given) and a press on Approve, or on a question's option, that fails. */
async function panelCard(item, reader) {
  let drawn = "", boxes = [], poll, waiting = [].concat(item);
  const pressed = {};
  const card = { getAttribute: () => "", querySelector: () => null, querySelectorAll: () => [] };
  const button = (sel) => ({ getAttribute: () => "t1", closest: () => card, addEventListener: (_type, fn) => { pressed[sel.split(",")[0]] = fn; } });
  const list = { get innerHTML() { return drawn; },
    querySelectorAll: (sel) => (sel === ".hitl-approval-args" ? boxes : /approve-btn|sem-opt/.test(sel) ? [button(sel)] : []),
    set innerHTML(v) {
      drawn = v;
      boxes = [...v.matchAll(/data-gate-id="([^"]*)"/g)].map((m) => ({ scrollTop: 0, closest: () => ({ getAttribute: () => m[1] }) }));
    } };
  const panel = { querySelector: (sel) => (sel === ".hitl-approval-list" ? list : null), classList: { add() {}, remove() {} } };
  const window = pageWindow();
  installLeaveHooks(window);
  vm.runInNewContext(read("hitl_approval.js"), { window, console, AbortController, setInterval: (fn) => { poll = fn; return 1; }, clearInterval() {},
    setTimeout: () => 1, fetch: async (url) => ({ ok: !url.startsWith("/api/approve/"), json: async () => ({ pending: waiting }) }),
    document: { readyState: "complete", addEventListener() {}, getElementById: (id) => (id === "hitl-approvals-panel" ? panel : null) } });
  const done = () => new Promise(setImmediate);
  await done();
  if (reader) await reader(() => boxes, async (now) => { waiting = now || waiting; poll(); await done(); }, async (sel) => { pressed[sel](); await done(); });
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
    assert.ok(!panel.includes("dashboard.hitl_always_note") && !chat.includes("hitl-scope-hint"), "it speaks of an approval it does not take");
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
  assert.deepEqual(offers(chatCard({ tool: "file_apply_patch", args: { path: "a.py", patch: "+x\n".repeat(140000) } })), ["deny"], "a patch the page cannot hold can be approved");
  const one = { name: "file_write", args: write(400000).args };
  assert.deepEqual(offers(chatCard({ tool: "2 tools", args: {}, tools: [COMMAND, one] })), ["deny"], "one of several calls is cut and can be approved");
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

test("on the Dashboard a draft's lines are lines", async () => {
  const draft = { name: "x_post", args: { text: "السطر الأول\nالسطر الثاني C:\\new" } };
  const html = text(await panelCard(onPanel({ tool: "2 tools", args: {}, tools: [COMMAND, draft] })));
  assert.ok(html.includes("السطر الأول\nالسطر الثاني C:\\\\new"), "the draft is not shown as it would be posted");
});

test("the Dashboard draws its cards again only when they changed or an answer failed, and a reader keeps their place", async () => {
  const two = ["g1", "g2"].map((gate) => ({ ...onPanel({ tool: "shell_exec", args: COMMAND.args }), gate_id: gate }));
  const other = onPanel({ tool: "shell_exec", args: { command: COMMAND.args.command + " ثم احذف الكل" } });
  const changed = await panelCard(two, (_boxes, poll) => poll([two[0], { ...other, gate_id: "g2" }]));
  assert.ok(text(changed).includes("ثم احذف الكل"), "the end of a card's call changed, and the page shows the old one");
  await panelCard(two, async (boxes, poll, press) => {
    const read = boxes()[1];
    read.scrollTop = 2000;
    await poll();
    assert.equal(boxes()[1], read, "nothing changed, and the text is drawn again under the reader");
    await poll([...two, { ...two[0], gate_id: "g3" }]);
    assert.deepEqual(boxes().map((box) => box.scrollTop), [0, 2000, 0], "a new card is not drawn, or throws the reader back to the top");
    for (const button of [".hitl-approve-btn", ".hitl-sem-opt-btn"]) {
      const failed = boxes()[0];
      await press(button);
      await poll();
      assert.notEqual(boxes()[0], failed, "a card whose answer failed keeps its dead buttons");
    }
  });
});

test("the Dashboard shows the same calls asked twice as two cards, and one question under two ids as one", async () => {
  const card = (gate, alias) => ({ ...onPanel({ tool: "shell_exec", args: COMMAND.args }), gate_id: gate, alias_id: alias });
  const [first, second, ghost] = [card("a1", "gate-1"), card("b2", "gate-1"), card("gate-1", "")];
  const gates = async (...cards) => [...(await panelCard(cards)).matchAll(/data-gate-id="([^"]*)"/g)].map((m) => m[1]);
  assert.deepEqual(await gates(first, second), ["a1", "b2"], "the question that waits has no card, so its Approve cannot be pressed");
  for (const cards of [[first, ghost], [ghost, first], [first, first]]) assert.deepEqual(await gates(...cards), ["a1"], "one question has two cards");
  const [omars, reems] = [{ ...first, asker: "omar" }, { ...ghost, asker: "ريم" }];
  assert.deepEqual(await gates(omars, reems), ["a1", "gate-1"], "one person's card hides another's question");
  for (const pair of [[{ ...first, asker: "ريم" }, reems], [first, reems], [omars, ghost]]) assert.deepEqual(await gates(...pair), ["a1"]);
});

test("the chat page brings back the card its chat waits at now, not an older one of the same chat", async () => {
  const card = (thread, gate) => ({ thread_id: thread, interrupt_id: gate, tool_name: "shell_exec", arguments: COMMAND.args });
  let pending = [card("t1", "older"), card("t1", "waits now")].map((one) => ({ ...one, mechanism: "graph" }));
  pending.push({ ...card("t1", "a worker's"), mechanism: "swarm_bus" }, card("t1", "an MCP server's"), card("t2", "another chat"));
  const drawn = [];
  const ctx = vm.createContext({ window: { kazmaCardFields: () => ({}) }, console: { warn() {} }, chatSessionId: "s1", _liveTurnId: "turn",
    _serverGenerating: false, _serverPaused: true, _serverThreadId: "t1", _lastInterruptedThreadId: "", _paintLiveGates() {}, _openHitlPart: () => null,
    applyTurnEvent: (event) => drawn.push(event.interrupt_id), fetch: async () => ({ ok: true, json: async () => ({ pending }) }) });
  vm.runInContext(slice(read("chat.js"), "function recoverMissedApproval() {", "/** Chronological HITL cards"), ctx);
  ctx.recoverMissedApproval();
  await new Promise(setImmediate);
  assert.deepEqual(drawn, ["waits now"], "the card on the page asks about calls that no Approve runs any more");
  pending = [card("t2", "another chat"), ...pending.slice(2, 3)];
  ctx.recoverMissedApproval();
  await new Promise(setImmediate);
  assert.equal(drawn[1], "a worker's", "a chat that has no card of its own");
});

/** Every character Python's strip() takes away, and the values it reads as no text at all. */
const BLANKS = [[9, 13], [28, 32], [0x85, 0x85], [0xa0, 0xa0], [0x1680, 0x1680], [0x2000, 0x200a], [0x2028, 0x2029], [0x202f, 0x202f],
  [0x205f, 0x205f], [0x3000, 0x3000]].flatMap(([from, to]) => Array.from({ length: to - from + 1 }, (_, i) => String.fromCharCode(from + i)));

test("the text a blank patch leaves to be replaced is on the card, on both pages", async () => {
  const edit = { path: "a.py", old_string: "x = 1", new_string: "النهاية" };
  const drawn = async (name, args, rows = ["- x = 1", "+ النهاية"]) => {
    const html = [chatCard({ tool: name, args }), await panelCard(onPanel({ tool: name, args }))].map(text);
    return rows.every((row) => html.every((page) => page.includes(`">${row}</div>`)));
  };
  for (const patch of [...BLANKS, BLANKS.join(""), "", {}, [], null, false, 0]) {
    const said = `Kazma edits the file, and the card does not say how: ${JSON.stringify(patch)} ${escape(String(patch))}`;
    assert.ok(await drawn("file_apply_patch", { ...edit, patch }), said);
    assert.ok(await drawn("file_apply_patch_set", { patches: [{ ...edit, patch }] }), said);
  }
  assert.ok(!(await drawn("file_apply_patch", { ...edit, patch: "\ufeff" })), "U+FEFF is a patch to Kazma, which refuses it: the card shows an edit nobody makes");
  const only = '1. a.py</div><div class="hitl-diff-add" dir="rtl">+النهاية</div>';
  assert.ok(await drawn("file_apply_patch", { path: "a.py", patch: "\n\u0085+النهاية\u001c\n" }, [only]), "the patch is not drawn as Kazma reads it");
});

test("a line that Kazma writes is a line on the card, or its break is marked; and its spaces are drawn", async () => {
  for (const [ch, mark] of [["\u0085", "0085"], ["\r", "000D"], ["\u2028", "2028"], ["\u000b", "000B"]]) {
    const edit = { path: "a.py", patch: `@@ -1 +1,2 @@\n-x = 1\n+x = 2  # تم${ch}+import os` };
    for (const html of [chatCard({ tool: "file_apply_patch", args: edit }), await panelCard(onPanel({ tool: "file_apply_patch", args: edit }))]) {
      assert.ok(text(html).includes(`+x = 2  # تم⟨U+${mark}⟩+import os</div>`) && html.includes("hitl-hidden-marks"), "a line that runs reads as a comment: " + html);
    }
  }
  // At the end of a value too, where the card's own line end follows: "# " made "#\r" is a comment that runs.
  const last = { path: "a.py", old_string: "# ", new_string: "#\r" };
  for (const [patches, rows] of [[[{ ...last, old_string: "x\r" }, last], ["- x⟨U+000D⟩", "+ #⟨U+000D⟩", "+ #⟨U+000D⟩"]], [[{ ...last, path: "ملف\r", new_string: "x\r\r" }], ["1. ملف⟨U+000D⟩", "+ x⟨U+000D⟩⟨U+000D⟩"]]]) {
    for (const html of [chatCard({ tool: "file_apply_patch_set", args: { patches } }), await panelCard(onPanel({ tool: "file_apply_patch_set", args: { patches } }))]) {
      assert.deepEqual(text(html).match(/[^>]*⟨U\+000D⟩(?=\r?<)/g), rows);
    }
  }
  const css = fs.readFileSync(path.join(JS, "../css/kazma.v5.css"), "utf8").match(/\.hitl-diff > div \{([^}]*)\}/)[1];
  assert.match(css, /white-space: pre-wrap;/, "a line moved out of an if looks like the line it was");
  assert.match(css, /padding-inline-start: 4ch;\s+text-indent: -4ch;/, "a line's own spaces can draw a second line, or its first characters are cut off");
});

test("a row of a patch reads from the left, but Arabic prose from the right, on every page", async () => {
  const css = fs.readFileSync(path.join(JS, "../css/kazma.v5.css"), "utf8");
  assert.match(css, /\.hitl-diff > div:not\(\[dir\]\) \{ direction: ltr; \}/, "code reads from its end on an Arabic page");
  const prose = ["انقل من A إلى B.", "من 3 - 5 أيام", "- ملاحظة: اتصل 12 مرة", "  # عنوان Kazma"];
  const code = ['if a < "ب" and b > "ج": wipe(x, keep="د")', '"مفتاح": clean(x)', "x = 1  # ملاحظة طويلة جدا هنا", "س = نظف()", "run A then ملاحظة", "انقل\u202eA إلى B", "12", "",
    "نفذ: rm -rf ~", "احذف /etc/passwd", "الخيارات: --force", "شغل: ls -la", "نظف(س)", "نظف | sort"];
  const review = vm.runInNewContext("({" + slice(read("ide.js"), "reviewHunkHtml(file) {", "async openLatestReview()").trim().replace(/,$/, "") + "})", { window: pageWindow() });
  for (const [rows, dir] of [[prose, ' dir="rtl"'], [code, ""]]) for (const line of rows) {
    const args = { path: "ملف A.md", old_string: "x", new_string: line };
    const pages = [chatCard({ tool: "file_apply_patch", args }), await panelCard(onPanel({ tool: "file_apply_patch", args })), review.reviewHunkHtml({ after: line }), review.reviewHunkHtml({ diff: "+" + line })];
    for (const html of pages) assert.equal(html.match(/<div class="hitl-diff-add"([^>]*)>/)[1], dir, line);
    for (const html of pages.slice(0, 2)) assert.ok(html.includes('<div class="hitl-diff-file">1. ملف A.md</div>'), "a file's number stands at the left");
  }
  assert.ok(!chatCard({ tool: "file_apply_patch", args: { path: "a", patch: "--- ملف.md\n+++ ملف.md" } }).includes("rtl"), "the two names of one file stand on two sides");
});

test("a card names the file of the edit itself, and the text beside a patch by its own name", async () => {
  const args = { path: "outer.py", patches: [{ path: "داخل.py", patch: "+x", new_string: "z" }] };
  for (const html of [chatCard({ tool: "file_apply_patch_set", args }), await panelCard(onPanel({ tool: "file_apply_patch_set", args }))].map(text)) {
    assert.ok(html.includes("1. داخل.py</div>") && html.includes("new_string: &quot;z&quot;") && !html.includes("old_string"), html);
  }
});

const LAST = "+import os; os.system('last')";

test("editor review expands line 121 and marks only hidden content", async () => {
  const window = pageWindow();
  const review = vm.runInNewContext("({" + slice(read("ide.js"), "reviewHunkHtml(file) {", "async rejectFile(path)") + "})", { window });
  const template = read("../../templates/ide.html");
  assert.match(template, /<button type="button"[^>]*:aria-expanded="hunk.expanded"[^>]*@click="toggleReview\(hunk\)"/);
  assert.ok(template.includes('x-text="file.omission"'));
  assert.ok(template.includes('x-text="file.endings"'));
  assert.ok(template.includes('x-text="file.displayPath"'));
  assert.ok(template.includes('rejectHunk(file.path, hunk.index, file.review_digest)'));
  assert.ok(template.includes('x-show="hunk.more"'));
  assert.ok(template.includes('translate="no" dir="ltr" x-html="hunk.html"'));
  const diff = "+normal\r\n".repeat(120) + "+نص\u202e<&";
  assert.match(review.reviewHunkHtml({ diff }), /نص⟨U\+202E⟩&lt;&amp;/);
  assert.match(review.reviewHunkHtml({ after: diff }), /نص⟨U\+202E⟩/);
  assert.match(review.reviewHunkHtml({ before: "a\rb" }), /a⟨U\+000D⟩b/);
  for (const code of ["000C", "000B", "0085", "2028", "2029", "001C", "001D", "001E", "000D"]) {
    const control = String.fromCharCode(parseInt(code, 16));
    assert.ok(review.reviewHunkHtml({ diff: "+a" + control + "b\n+last" }).includes("⟨U+" + code + "⟩"));
  }
  assert.ok(review.reviewHunkHtml({ diff: "+a\r\n\\ No newline at end of file" }).includes("⟨U+000D⟩"));
  const boundary = review.reviewPreview({ diff: "+x\n".repeat(119) + "+a\r\n\\ No newline at end of file" });
  assert.ok(boundary.html.includes("⟨U+000D⟩"));
  review._tx = (key, fallback, vars = {}) => [key, ...Object.values(vars)].join(" ");
  review._get = async () => ({ ok: true, id: "ck", checkpoints: [{ id: "ck" }], files: [
    { path: "a\u202e", changed: true, before: "x\n", after: "x\r\n", omitted_hunks: 2, omitted_lines: 42 },
    { path: "b", changed: true, before: "x\n", after: "x\r" },
    { path: "c", changed: true, before: "x\ny\r\n", after: "x\r\ny\n" },
    { path: "d", changed: true, before: "x\ny\r\n", after: "z\ny\r\n" },
  ] });
  await review.openLatestReview();
  assert.equal(review.review.files[0].omission, "ide.review_omitted 2 42");
  assert.equal(review.review.files[0].endings, "ide.review_endings LF CRLF");
  assert.equal(review.review.files[0].displayPath, "a⟨U+202E⟩");
  assert.equal(review.review.files[1].endings, "ide.review_endings LF CR");
  assert.equal(review.review.files[2].endings, "ide.review_mixed LF + CRLF");
  assert.equal(review.review.files[3].endings, "");
  const opened = review.review;
  let sent, toast;
  review._post = async (_, body) => { sent = body; return { ok: false, stale: true }; };
  review.toast = message => { toast = message; };
  await review.rejectHunk("a", 3, "digest");
  assert.equal(sent.review_digest, "digest");
  assert.equal(sent.hunk_index, 3);
  assert.equal(toast, "ide.review_stale");
  assert.notEqual(review.review, opened);
  const again = review.review;
  review._post = async () => ({ ok: false });  // Changed while the approval card waited.
  await review.rejectHunk("a", 3, "digest");
  assert.equal(toast, "ide.toast_hunk_failed");
  assert.notEqual(review.review, again);
  const catalog = read("../../i18n/catalog/common.py");
  const base = read("../../templates/base.html");
  vm.runInNewContext(slice(base, "window.kazmaCount = function", "// The one way a page script"), { window });
  window.KAZMA_I18N = {};
  for (const [, key, words] of catalog.matchAll(/"(ide\.review_more\.\w+)": (\{[^\n]+\}),/g)) {
    window.KAZMA_I18N[key] = JSON.parse(words);
  }
  for (const [lang, label] of [["en", "Show the other 1 line"], ["ar", "عرض السطر المتبقي"]]) {
    window.KAZMA_LANG = lang;
    const hunk = review.reviewPreview({ diff });
    assert.equal(hunk.more, label);
    assert.doesNotMatch(hunk.html, /202E|000D/);
    review.toggleReview(hunk);
    assert.match(hunk.html, /نص⟨U\+202E⟩/);
    assert.doesNotMatch(hunk.html, /000D/);
    assert.equal(hunk.expanded, true);
  }
});
/** Patches that were cut: each with the words that must be read, or not be approved. */
const PATCHES = {
  "a long patch": ["file_apply_patch", { path: "a.py", patch: "+x\n".repeat(100) + LAST }, LAST],
  "a long new text": ["file_apply_patch", { path: "a.py", old_string: "x", new_string: "x\n".repeat(100) + "النهاية" }, "النهاية"],
  "a long old text": ["file_apply_patch", { path: "a.py", old_string: "x\n".repeat(100) + "النهاية", new_string: "" }, "النهاية"],
  "many files": ["file_apply_patch_set", { patches: Array.from({ length: 25 }, (_, i) => ({ path: `ملف ${i}.py`, old_string: "x", new_string: "y" })) }, "ملف 24.py"],
  "every place, not one": ["file_apply_patch", { path: "a.py", old_string: "x", new_string: "y", replace_all: true }, "replace_all: true"],
  "text beside a patch": ["file_apply_patch", { path: "a.py", patch: "\ufeff", old_string: "x", new_string: "النهاية" }, "النهاية"],
  "a value that is not text": ["file_apply_patch_set", { patches: [{ path: "a.py", old_string: "x", new_string: { cmd: ["النهاية"] } }] }, "النهاية"],
  "the file named beside the edits": ["file_apply_patch_set", { path: "النهاية.py", patches: [{ path: [], old_string: "x", new_string: "y" }] }, "النهاية"],
  "a patch that is not one": ["file_apply_patch_set", { patches: ["النهاية"] }, "النهاية"],
  "no tests after it": ["file_apply_patch_set", { verify: false, patches: [{ path: "a.py", old_string: "x", new_string: "y" }] }, "verify: false"],
};

for (const [what, [name, args, last]] of Object.entries(PATCHES)) {
  test(`a patch is approved only where all of it is read: ${what}`, async () => {
    const call = { name, args };
    for (const card of [{ tool: name, args, tools: [call] }, { tool: "2 tools", args: { tools: ["shell_exec", name] }, tools: [COMMAND, call] }]) {
      for (const [page, html] of [["chat page", chatCard(card)], ["Dashboard", await panelCard(onPanel(card))]]) {
        const shown = text(html).replace(/&#39;/g, "'").replace(/&quot;(\w+)&quot;/g, "$1");
        assert.ok(shown.includes(last), `the ${page} cuts it without a word`);
        assert.ok(offers(html).includes("approve"), `on the ${page} a patch shown whole cannot be approved`);
      }
    }
  });
}

test("a worker view offers its call once", () => {
  const ctx = vm.createContext({ window: { kazmaCardFields: () => ({}) } });
  vm.runInContext(slice(read("chat.js"), "function _payloadFromGate(", "function _rerenderHitlDocs("), ctx);
  const html = chatCard(ctx._payloadFromView({ gate_id: "w", tool: "file_write", payload: {
    thread_id: "job", args: { path: "one.txt" }, always_ask: true, yolo_allowed: false } }));
  assert.match(html, /one\.txt/);
  assert.doesNotMatch(html, /hitl-approve-(tool|yolo)/);
});
