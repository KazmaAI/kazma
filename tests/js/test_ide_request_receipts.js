"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const { webcrypto } = require("node:crypto");

const source = fs.readFileSync(path.join(__dirname, "../../kazma-ui/kazma_ui/static/js/ide.js"), "utf8");
const storage = new Map();
const keys = [];
let fault = true;
function page(prompt) {
  const context = vm.createContext({
    window: { crypto: webcrypto, prompt }, crypto: webcrypto, TextEncoder, Uint8Array,
    sessionStorage: { getItem: k => storage.get(k), setItem: (k, v) => storage.set(k, v), removeItem: k => storage.delete(k) },
    fetch: async (url, options) => {
      keys.push(options.headers["Idempotency-Key"]);
      if (fault) { fault = false; throw new Error("response lost after execution"); }
      return { ok: true, json: async () => ({ ok: true }) };
    },
  });
  vm.runInContext(source, context);
  return vm.runInContext("ideApp()", context);
}

(async () => {
  const first = page();
  await assert.rejects(() => first._post("/api/ide/write", { path: "a.txt", content: "once" }));
  assert.equal(storage.size, 1);
  assert.ok(!JSON.stringify([...storage]).includes("once"), "storage holds only digest and operation ID");
  const reloaded = page();
  await reloaded._post("/api/ide/write", { path: "a.txt", content: "once" });
  assert.equal(keys[0], keys[1], "retry after reload uses the admitted operation");
  assert.equal(storage.size, 0);
  await reloaded._post("/api/ide/write", { path: "a.txt", content: "once" });
  assert.notEqual(keys[1], keys[2], "new deliberate action gets a new operation");
  console.log("IDE operation identity survives response loss and reload");
})().catch(error => { console.error(error); process.exitCode = 1; });

(async () => {
  for (const text of ["mine", "نصي"]) {
    let name = "new";
    const app = page(() => name), sent = [], notices = [];
    let disk = "second", buffer;
    Object.assign(app, {
      _get: async url => ({ok: true, mark: url.slice(-1), content: "old"}),
      _post: async (_, body) => {
        sent.push(body.over);
        return body.over === disk ? {ok: true, mark: "saved"} : {ok: false, changed: disk};
      },
      setContent(value) { buffer = value; }, getContent() { return buffer; },
      _scheduleLspDiagnostics() {}, showResult() {}, toast(msg) { notices.push(msg); },
      _tx: key => key,
    });
    await app.open("a");
    buffer = text;
    await app.save();
    assert.deepEqual(sent, ["a"]);
    assert.equal(notices.at(-1), "ide.save_changed");
    await app.open("b");
    await app.save();
    app.switchTab("a");
    const post = app._post;
    app._post = async () => { throw new Error("lost"); };
    await app.save();
    assert.equal(app._activeTab().asked?.mark, "second");
    app._post = post;
    disk = "third";
    await app.save();
    assert.equal(notices.at(-1), "ide.save_changed");
    await app.save();
    await app.save();
    app.switchTab("b");
    buffer = text + "!";
    await app.save();
    assert.deepEqual(sent, ["a", "b", "second", "third", "saved", "b"]);
    await app.newFile();
    await app.save();
    assert.equal(sent.at(-1), "gone");
    name = "a";
    await app.newFile();
    assert.equal(app.tabs.length, 3);
    assert.equal(buffer, text);
    const writes = [];
    app._post = async (_, body) => { writes.push(body.content); return {ok:true, mark:"next"}; };
    const first = app.save();
    buffer += "!";
    await first;
    assert.ok(app.dirty);
    const pending = app.save();
    buffer += "?";
    await app.save();
    await pending;
    assert.deepEqual(writes, [text, text + "!", buffer]);
    assert.equal(app._extractPathFromResult("Wrote 1 lines, 3 bytes to a.txt"), "a.txt");
    const other = app.tabs.find(tab => tab.path !== app.currentFile), before = other.original;
    await app._maybeRefreshOpenFile("file_write", "Wrote 1 lines, 3 bytes to " + other.path);
    assert.equal(other.original, before);
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
