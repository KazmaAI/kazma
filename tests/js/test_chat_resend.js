"use strict";
// Run the chat closure without booting the page. Only the send stub records text.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const { test } = require("node:test");
const js = path.join(__dirname, "../../kazma-ui/kazma_ui/static/js");
const source = fs.readFileSync(path.join(js, "chat.js"), "utf8");
const noop = () => {};

function page(account = "reader", personal = false, storage = new Map()) {
  const rows = [], sent = [], copied = [];
  const input = { value: "draft", focus: noop };
  const meta = { "kazma-account": account, "kazma-spaces-enforced": personal === null ? "" : "1" };
  function element() {
    const attributes = new Map(), parts = {};
    return {
      className: "", dataset: {}, parts,
      get classList() { return { contains: name => this.className.split(" ").includes(name) }; },
      setAttribute: (key, value) => attributes.set(key, value),
      getAttribute: key => attributes.get(key) || null,
      querySelector(sel) {
        if (sel === ".message-actions") return this.actions;
        const part = parts[sel] ||= element();
        part.parentElement = this;
        return part;
      },
      querySelectorAll: () => [],
      appendChild(child) { this.child = child; child.parentElement = this; },
      addEventListener(kind, handler) { this[kind] = handler; },
      closest(sel) { return this.classList.contains(sel.slice(1)) ? this : this.parentElement?.closest(sel); },
      get previousElementSibling() { return rows[rows.indexOf(this) - 1]; },
      remove() { rows.splice(rows.indexOf(this), 1); },
      get actions() { return parts[".message-content"].child; },
      press(action) { this.actions.click({ target: { closest: () => ({ dataset: { action } }) } }); },
    };
  }
  const messages = {
    set innerHTML(html) { rows.length = 0; },
    appendChild(row) { rows.push(row); row.parentElement = this; },
    querySelector: () => null, getAttribute: () => "", contains: row => rows.includes(row),
    querySelectorAll(sel) {
      const users = rows.filter(row => row.classList.contains("message-user"));
      if (sel === ".message-user .message-text") return users.map(row => row.parts[".message-text"]);
      return sel.includes("message-user") ? users : rows.slice();
    },
  };
  const ctx = {
    AbortController, setInterval: noop, setTimeout: noop, addEventListener: noop, kazmaAddLeaveHook: noop,
    document: { readyState: "loading", addEventListener: noop, createElement: element,
      querySelector: sel => ({ getAttribute: () => meta[sel.split('"')[1]] }) },
    KazmaStream: { markdown: String, toast: noop }, KazmaPersonColours: require(path.join(js, "person_colours.js")),
    kazmaSpace: { id: "here", spaces: [{ id: "here", personal }],
      storageKey: key => personal === null ? key : key + ":" + account + ":here" },
    kazmaT: (key, fallback) => fallback,
    kazmaCopyText: text => { copied.push(text); return Promise.resolve({}); },
    localStorage: { getItem: k => storage.get(k), setItem: (k,v) => storage.set(k,v), removeItem: k => storage.delete(k) },
    fetch: async url => ({ ok: true, json: async () => url.endsWith("/status") ? {} : ctx.historyRows }),
    input, messages, rows, sent, copied, noop,
  };
  ctx.window = ctx;
  vm.runInNewContext(source.slice(0, source.lastIndexOf("})();")) + `
    messagesEl = messages; inputEl = input;
    formatMsgTime = fullMsgDate = _paintMetaTail = _paintMyPhoto = updateContextBadgeSoon = noop;
    scrollToBottom = scrollToBottomForce = disableInput = onInputResize = noop;
    endTurn = _resetSessionTurnState = persistSessionId = _syncPrefsSession = _applyChatModel = noop;
    renderSessionList = resetSessionStats = _ingestStatus = _resyncDelivery = updateContextBadge = refreshCapacity = noop;
    _memoryChoiceHolds = () => window.held;
    sendMessage = () => sent.push(inputEl.value);
    _headerModel = () => ({ phase: "failed", canRetry: true });
    _headerElapsedText = _headerCountsText = noop;
    window.api = { appendMessage, regenerateFrom, editMessage, retry, beginObservedTurn, beginVoiceTurn,
      _buildTurnHeader, _paintTurnHeader, loadSession, _refreshMessageActions,
      _outboxWrite, _restoreUndeliveredOutbox };
  })();`, ctx, { timeout: 2000 });
  ctx.row = (content, author, author_name = "") => {
    const row = ctx.api.appendMessage("user", content, null, null, { author, author_name });
    row.parts[".message-text"].textContent = content;
    return row;
  };
  return ctx;
}

function actions(row) {
  return [...row.actions.innerHTML.matchAll(/data-action="(\w+)"/g)].map(match => match[1]);
}
const all = ["edit", "copy", "regenerate"];

test("Regenerate cannot send another account's words even with the same display name", () => {
  for (const text of ["أنا اسمي علي", "I live in Salmiya"]) {
    const p = page();
    const other = p.row(text, "other", "reader");
    p.api.regenerateFrom(other);
    assert.deepEqual(p.sent, [], "Regenerate sent another member's words");
    assert.equal(p.input.value, "draft");
  }
});

test("shared history keeps Copy alone and guards stale clicks, Edit and Retry", () => {
  for (const [reader, author] of [["reader", "other"], ["reader", ""], ["", "other"], ["", ""]]) {
    const p = page(reader);
    p.row("earlier", "reader");
    const row = p.row("أنا ساكن بالسالمية", author);
    row.press("copy");
    assert.deepEqual(p.copied, ["أنا ساكن بالسالمية"]);
    p.api.retry();
    row.press("edit");
    row.press("regenerate");
    assert.deepEqual(p.sent, []);
    assert.equal(p.input.value, "draft");
    assert.equal(p.rows.length, 2);
    assert.deepEqual(actions(row), ["copy"]);
  }
});

test("personal and own shared requests keep all actions and respect pending memory choices", () => {
  for (const [reader, personal, author] of [["", null, ""], ["", null, "owner"],
    ["", null, "sara"], ["", true, ""], ["", true, "reader"],
    ["reader", true, ""], ["reader", true, "reader"], ["reader", false, "reader"]]) {
    const p = page(reader, personal);
    const row = p.row("my request", author, "old name");
    assert.deepEqual(actions(row), all);
    p.held = true;
    row.press("regenerate");
    p.api.retry();
    assert.equal(p.input.value, "draft");
    assert.deepEqual(p.sent, []);
    p.held = false;
    row.press("regenerate");
    p.api.retry();
    assert.deepEqual(p.sent, ["my request", "my request"]);
    p.input.value = "";
    row.press("edit");
    assert.equal(p.input.value, "my request");
    assert.equal(p.sent.length, 2);
    assert.equal(p.rows.length, personal === false ? 1 : 0, "a shared chat keeps what follows");
  }
});

test("reload and fork use recorded authors, even when the personal space list arrives late", async () => {
  const p = page();
  p.kazmaSpace.spaces = [];
  p.historyRows = [{ role: "user", content: "old" },
    { role: "user", content: "/help", author: "reader" },
    { role: "user", content: "/help", author: "other" }];
  p.api.loadSession("old");
  await new Promise(setImmediate);
  assert.deepEqual(p.rows.map(actions), [["copy"], all, ["copy"]]);
  p.kazmaSpace.spaces = [{ id: "here", personal: true }];
  p.api._refreshMessageActions();
  assert.deepEqual(p.rows.map(actions), [all, all, ["copy"]]);
  const first = page("", false);
  const row = first.row("المكتوب قبل", "reader");
  first.kazmaSpace.spaces = [{ id: "here", personal: true }];
  first.api._refreshMessageActions();
  assert.deepEqual(actions(row), all, "a first page that names no account");
  assert.match(source, /'kazma:spaces', function\(\) \{\s+if [^\r\n]+\s+_refreshMessageActions\(\);/);
  p.api.loadSession("fork");
  await new Promise(setImmediate);
  assert.deepEqual(p.rows.map(actions), [all, all, ["copy"]]);
});

test("live frames use accounts, including another tab and local voice", () => {
  const p = page();
  for (const author of ["reader", "other", ""]) {
    assert.ok(p.api.beginObservedTurn({ content: "مرحبا", author, author_name: "reader" }));
    assert.deepEqual(actions(p.rows.at(-1)), author === "reader" ? all : ["copy"]);
  }
  p.api.beginVoiceTurn("voice");
  assert.deepEqual(actions(p.rows.at(-1)), all);
  assert.deepEqual(actions(page("reader", true).row("foreign", "other")), ["copy"]);
});

test("Retry belongs to the failed answer even after another person speaks", () => {
  for (const mine of [true, false]) {
    const p = page();
    p.row("first", mine ? "reader" : "other");
    const answer = p.api.appendMessage("assistant", "");
    const header = p.api._buildTurnHeader("turn");
    const content = answer.parts[".message-content"];
    // TurnView paints a header before inserting it.
    p.api._paintTurnHeader(header, {}, content);
    content.appendChild(header);
    p.row("later", mine ? "other" : "reader");
    const button = header.parts[".turn-header-retry"];
    button.click({ preventDefault: noop });
    assert.deepEqual(p.sent, mine ? ["first"] : []);
    assert.equal(button.hidden, !mine);
  }
});

test("Retry passes an earlier part of the answer in a personal chat only", () => {
  for (const [personal, sent] of [[null, ["q"]], [true, ["q"]], [false, []]]) {
    const p = page("reader", personal);
    p.row("older", "reader");
    p.row("q", "reader");
    p.messages.appendChild(Object.assign(p.document.createElement("div"), { className: "context-compacted-chip" }));
    p.api.retry(p.api.appendMessage("assistant", "part one"));
    assert.deepEqual(p.sent, ["q"], "a compaction chip is passed over");
    p.api.retry(p.api.appendMessage("assistant", "part two"));
    assert.deepEqual(p.sent.slice(1), sent);
  }
  // The turn header, a failed answer and an empty one all ask whose request it was.
  assert.equal(source.match(/_canResend\(_requestFor\(/g).length, 3);
});

test("a message parked before its key named the sender is shown in a personal chat only", () => {
  for (const personal of [true, false]) {
    const storage = new Map([["kazma_outbox_", JSON.stringify({ text: "لم تصل" })]]);
    const p = page("reader", personal, storage);
    p.api._restoreUndeliveredOutbox([]);
    assert.equal(p.rows.length, personal ? 2 : 0);
    assert.deepEqual([...storage.keys()], [personal ? "kazma_outbox_:reader:here" : "kazma_outbox_"]);
  }
});

test("a shared browser restores an undelivered request only for its writer", () => {
  const storage = new Map();
  page("writer", false, storage).api._outboxWrite("not delivered");
  const reader = page("reader", false, storage);
  reader.api._restoreUndeliveredOutbox([]);
  assert.equal(reader.rows.length, 0);
  const writer = page("writer", false, storage);
  writer.api._restoreUndeliveredOutbox([{ role: "user", author: "other", content: "not delivered" }]);
  assert.deepEqual(actions(writer.rows[0]), all);
  writer.rows[0].parts[".message-text"].textContent = "not delivered";
  const button = writer.rows[1].parts[".message-text"].child;
  writer.row("later", "reader");
  button.click();
  assert.deepEqual(writer.sent, ["not delivered"]);
});
