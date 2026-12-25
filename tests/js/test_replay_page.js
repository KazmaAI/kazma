/**
 * Time Travel: restore a chat to a step, or fork it from one.
 *
 * What goes wrong for the owner: the page shows one step while Restore and
 * Fork act on another; Fork clicked twice makes two chats; a restore the
 * server refused reads as done, or as "could not load the steps". A restore
 * takes back what was said later, so it must be the step on the screen.
 * The answers are the routes' own (replay_routes.py, thread_rewind.py).
 * Run: node --test tests/js/test_replay_page.js
 */
"use strict";

const assert = require("node:assert/strict");
const { test } = require("node:test");
const { openPage, settle } = require("./_page_script.js");

const step = (n) => ({ id: `s${n}`, turn_index: 1, step: n, message_count: n, model_used: "m", timestamp: "" });
const stepsOf = (...steps) => ({ snapshots: steps, turns: [{ turn_index: 1, steps }], count: steps.length });
const detail = (text) => ({ thread_id: "chat-1", model: "m", cost_usd: 0, message_count: 1,
  messages: [{ role: "user", content: text }] });

/** The page with a chat's two steps listed. */
async function replay(lang) {
  const parts = {};
  const part = () => ({ style: {}, dataset: {}, innerHTML: "", textContent: "", value: "",
    appendChild() {}, setAttribute() {}, addEventListener() {} });
  const page = openPage(["replay.js"], { lang, globals: { kazmaCount: (key, n) => `${key} ${n}`, document: {
    readyState: "loading", addEventListener() {}, documentElement: { lang }, createElement: part,
    getElementById: (id) => (parts[id] ||= part()), querySelector: () => null } } });
  page.window.tOr = (key, english) => page.window.kazmaT(key, english);
  const app = page.window.KazmaReplay;
  app.loadTimeline("chat-1");
  await page.last().reply(200, stepsOf(step(1), step(2)));
  const shown = () => (parts["replay-snapshot-detail"].style.display === "none" ? "" : parts["replay-detail-messages"].innerHTML);
  return Object.assign(page, { app, parts, shown, posts: () => page.sent.filter((r) => r.method === "POST") });
}

for (const lang of ["en", "ar"]) {
  test(`${lang}: restore asks, names the step, and a refusal is said as one`, async () => {
    const page = await replay(lang);
    page.app.viewSnapshot("s2");
    await page.last().reply(200, detail("مرحبا <img src=x>"));
    assert.ok(page.shown().includes("مرحبا &lt;img src=x&gt;"), "a message became HTML");
    page.confirms = false;
    page.app.restoreCurrent();
    await settle();
    assert.equal(page.posts().length, 0, "a declined restore was sent");
    assert.equal(page.asked[0].message, page.say("replay.confirm_restore", { turn: 1, step: 2 }));
    page.confirms = true;
    const gates = [{ tool: "shell_exec" }];
    for (const [status, body, said] of [
      [409, { ok: false, error: "turn_running", detail: "x" }, page.say("replay.refused_turn_running")],
      [409, { ok: false, error: "approval_pending", detail: "x", gates },
        page.say("replay.refused_approval_pending", { tools: "shell_exec" })],
      [503, { error: "graph not available" }, page.say("replay.restore_failed", { error: "graph not available" })],
      [0, null, page.say("replay.restore_request_failed")]]) {
      page.app.restoreCurrent();
      await settle();
      assert.deepEqual(page.lastSent(), ["/api/replay/restore", "POST", { thread_id: "chat-1", snapshot_id: "s2" }]);
      const sent = page.posts().length;
      page.app.restoreCurrent();
      await settle();
      assert.equal(page.posts().length, sent, "a second restore ran while the first was not answered");
      await page.last().reply(status, body);
      assert.deepEqual(page.toasts.splice(0), [["error", said]]);
    }
    page.app.restoreCurrent();
    await settle();
    await page.last().reply(200, { ok: true, thread_id: "chat-1", snapshot_id: "s2", message_count: 2 });
    assert.deepEqual(page.toasts, [["success", "replay.restored 2"]]);
    assert.equal(page.last().url, "/api/replay/snapshots/chat-1", "the steps taken back are still listed");
  });

  test(`${lang}: one click on Fork makes one chat, and a refusal none`, async () => {
    const page = await replay(lang);
    page.app.viewSnapshot("s1");
    await page.last().reply(200, detail("one"));
    page.app.forkCurrent();
    page.app.forkCurrent();
    assert.equal(page.posts().length, 1, "a second click made a second chat");
    assert.deepEqual(page.lastSent(), ["/api/replay/fork", "POST", { thread_id: "chat-1", snapshot_id: "s1" }]);
    await page.last().reply(404, { error: "not found" });
    page.app.forkCurrent();
    await page.last().lose();
    assert.deepEqual(page.toasts.splice(0), [["error", page.say("replay.fork_failed", { error: "not found" })],
      ["error", page.say("replay.fork_request_failed")]]);
    page.app.forkCurrent();
    await page.last().reply(200, { ok: true, new_thread_id: "t9", session_id: "c 9", title: "نسخة" });
    assert.equal(page.asked[0].message, page.say("replay.forked", { title: "نسخة" }));
    assert.equal(page.window.location.href, "/chat?s=c%209");
  });
}

test("Restore and Fork act on the step that is on the screen", async () => {
  const page = await replay("en");
  page.app.viewSnapshot("s1");
  const slow = page.last();
  page.app.viewSnapshot("s2");
  await page.last().reply(200, detail("second"));
  await slow.reply(200, detail("first"));
  assert.match(page.shown(), /second/, "the page shows step 1 and Fork would fork step 2");
  page.app.viewSnapshot("s1");
  page.app.forkCurrent();
  assert.equal(page.last().body.snapshot_id, "s2", "step 1 is not on the screen yet");
  await page.last().lose();
  await page.sent.at(-2).reply(404, { error: "not_found" });
  page.app.forkCurrent();
  assert.equal(page.last().body.snapshot_id, "s2", "step 1 could not be read, so step 2 is still the one shown");
});

test("the steps listed are those of the chat that is picked", async () => {
  const page = await replay("en");
  page.app.loadTimeline("chat-slow");
  const slow = page.last();
  page.app.loadTimeline("chat-2");
  await page.last().reply(200, stepsOf({ ...step(1), id: "mine" }));
  await slow.reply(200, stepsOf({ ...step(1), id: "theirs" }));
  assert.match(page.parts["replay-timeline-list"].innerHTML, /data-snapshot="mine"/, "another chat's steps are listed");
  page.app.loadTimeline("chat-3");
  await page.last().reply(503, { error: "store_unavailable" });
  assert.ok(page.parts["replay-timeline-list"].innerHTML.includes(page.say("replay.store_unavailable")));
});
