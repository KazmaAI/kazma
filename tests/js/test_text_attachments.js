"use strict";
const assert = require("node:assert/strict");
const { test } = require("node:test");
const vm = require("node:vm");
const source = require("node:fs").readFileSync(
  require("node:path").join(__dirname, "../../kazma-ui/kazma_ui/static/js/chat.js"), "utf8");
const noop = () => {};
const settle = () => new Promise(resolve => setImmediate(resolve));
const file = (name, text) => ({ name, text, type: "", size: Buffer.byteLength(text) });

function page() {
  const strip = {}, reads = [], sent = [], uploads = [], bubbles = [];
  const zone = { addEventListener(name, fn) { this[name] = fn; }, classList: { toggle: noop } };
  const ctx = {
    noop, AbortController, kazmaAddLeaveHook: noop, addEventListener: noop, setInterval: noop, setTimeout: noop,
    document: { readyState: "loading", addEventListener: noop, querySelector: () => null,
      getElementById: id => ({ "chat-attachments": strip, "chat-input-area": zone })[id] },
    KazmaStream: { toast: noop, sse: (_, body) => sent.push(JSON.parse(JSON.stringify(body))) },
    FileReader: class {
      readAsText(f) { reads.push(() => this.onload({ target: { result: f.text } })); }
    },
    FormData: class { append(key, value) { this[key] = value; } },
    fetch(url, { body }) {
      assert.equal(url, "/api/chat/upload");
      return new Promise((resolve, reject) => uploads.push({ file: body.file, reject,
        finish: id => resolve({ ok: true, json: () => ({ id, filename: body.file.name }) }) }));
    },
    bubbles, zone, sent, uploads, reads, strip,
    type(words) { ctx.box.value = words; },
    remove(i) { ctx.removePendingAttachment([...strip.innerHTML.matchAll(/data-remove-attach="([^"]+)"/g)][i][1]); },
    names() { return [...strip.innerHTML.matchAll(/class="chat-attach-name"[^>]*>([^<]+)/g)].map(m => m[1]); },
  };
  ctx.window = ctx;
  vm.runInNewContext(source.slice(0, source.lastIndexOf("})();")) + `
    inputEl = window.box = { value: "read" }; chatSessionId = "example";
    _memoryChoiceHolds = _clearComposer = disableInput = noteSessionActivity = noop;
    _startReconciler = _outboxWrite = scrollToBottomForce = noop;
    appendMessage = (role, words, names) => bubbles.push(names);
    setupChatDropZone();
    Object.assign(window, { onFileSelected, sendMessage, removePendingAttachment });
  })();`, ctx, { timeout: 2000 });
  return ctx;
}

test("two small texts both reach the send even when the first read finishes last", async () => {
  const p = page(), a = file("one.md", "a"), b = file("اثنان.py", "ب");
  p.onFileSelected({ target: { files: [a, b] } });
  p.uploads.forEach(u => u.finish("two"));
  await settle();
  p.reads.reverse().forEach(done => done());
  p.sendMessage();
  assert.deepEqual(p.sent[0].attachments.map(u => u.filename), [b.name]);
  assert.equal(p.uploads[0].file, b);
  assert.deepEqual(p.sent[0].text_attachment, { name: a.name, text: a.text });
  assert.equal(p.sent[0].message, "read");
  assert.equal(p.bubbles[0], "one.md, اثنان.py");
});

test("a file of keys is uploaded, its text never goes with the message", () => {
  const p = page(), names = [".env", "prod.env", ".env.local"];
  p.onFileSelected({ target: { files: names.map(n => ({ ...file(n, "API_KEY=example"), type: "text/plain" })) } });
  assert.equal(p.reads.length, 0);
  assert.deepEqual(p.uploads.map(u => u.file.name), names);
});

test("a 9000 character drop uploads the whole original file", async () => {
  const p = page(), long = file("long.log", "ش".repeat(8999) + "Z");
  p.zone.drop({ preventDefault: noop, dataTransfer: { files: [long] } });
  p.reads.forEach(done => done());
  assert.equal(p.uploads.length, 1);
  assert.equal(p.uploads[0].file, long);
  p.uploads[0].finish("long");
  await settle();
  p.sendMessage();
  assert.equal(p.sent[0].text_attachment, null);
  assert.equal(p.sent[0].attachments[0].id, "long");
});

test("paste keeps order and removing one duplicate or a pending read removes only that chip", async () => {
  const p = page(), files = ["a.txt", "b.txt", "c.txt", "d.txt"].map(name => file(name, "same"));
  p.zone.paste({ preventDefault: noop, clipboardData: { files } });
  p.sendMessage();
  assert.equal(p.sent.length, 0);
  assert.deepEqual(p.names(), files.map(f => f.name));
  p.remove(0);
  p.reads[0]();
  p.uploads.reverse().forEach(u => u.finish("same-hash"));
  await settle();
  p.remove(1);
  assert.deepEqual(p.names(), ["b.txt", "d.txt"]);
  p.sendMessage();
  assert.equal(p.sent[0].text_attachment, null);
  assert.deepEqual(p.sent[0].attachments.map(u => u.filename), p.bubbles[0].split(", "));
});

test("words copied from Excel or Word paste as words, a copied picture or file attaches", () => {
  const p = page(), picture = file("image.png", "x"), clip = (types, plain) =>
    ({ files: [picture], types, getData: () => plain });
  let stopped = 0;
  const paste = clipboardData => p.zone.paste({ preventDefault: () => { stopped += 1; }, clipboardData });
  paste(clip(["text/plain", "text/html", "Files"], "a table"));
  assert.equal(stopped, 0);
  assert.ok(!p.strip.innerHTML);
  paste(clip(["text/html", "Files"], ""));
  paste(clip(["text/plain", "Files"], "image.png"));
  assert.deepEqual([stopped, p.names().length], [2, 2]);
});

test("a failed upload blocks send until removed, 8000 code points fit inline", async () => {
  const p = page(), first = file("a.txt", "😀".repeat(8000));
  p.onFileSelected({ target: { files: [first, file("b.txt", "two")] } });
  p.reads[0]();
  assert.equal(p.uploads.length, 1);
  p.uploads[0].reject(new Error("offline"));
  await settle();
  p.sendMessage();
  assert.equal(p.sent.length, 0);
  assert.match(p.strip.innerHTML, /Upload failed: offline/);
  assert.match(p.strip.innerHTML, /data-remove-attach="text"/);
  p.remove(1);
  p.sendMessage();
  assert.equal(p.sent[0].text_attachment.text, first.text);
});

test("send never silently drops the eleventh upload", async () => {
  const p = page();
  p.onFileSelected({ target: { files: Array.from({length: 12}, (_, i) => file(i + ".txt", "x")) } });
  p.reads[0]();
  p.uploads.forEach(u => u.finish("same"));
  await settle();
  p.type("/reset");  // held before the page clears anything: this stub has no transcript to clear
  p.sendMessage();
  p.type("read");
  p.sendMessage();
  assert.equal(p.sent.length, 0);
  p.remove(1);
  p.sendMessage();
  assert.equal(p.sent[0].attachments.length, 10);
});
