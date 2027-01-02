/**
 * Time Travel: restore a chat to a step, or fork it from one.
 *
 * What goes wrong for the owner: the page shows one step while Restore and Fork act on
 * another, or on another chat; Fork clicked twice makes two chats; a restore the server
 * refused reads as done. The answers are the routes' own (replay_routes.py, thread_rewind.py).
 */
"use strict";
const assert = require("node:assert/strict");
const { test } = require("node:test");
const { openPage, settle } = require("./_page_script.js");

const step = (n) => ({ id: `s${n}`, turn_index: 1, step: n, message_count: n, model_used: "m", timestamp: "" });
const stepsOf = (...steps) => ({ snapshots: steps, turns: [{ turn_index: 1, steps }], count: steps.length });
const detail = (text) => ({ model: "m", cost_usd: 0, message_count: 1, messages: [{ role: "user", content: text }] });

/** The page with a chat's two steps listed. */
async function replay(lang) {
  const parts = {}, settled = [];
  const part = () => ({ style: {}, dataset: {}, innerHTML: "", textContent: "", value: "",
    appendChild() {}, setAttribute() {}, addEventListener() {} });
  const page = openPage(["replay.js"], { lang, globals: { kazmaCount: (key, n) => `${key} ${n}`,
    KazmaSettleCard: { offer: async (chat) => { settled.push(chat); return true; } }, document: {
    readyState: "loading", addEventListener() {}, documentElement: { lang }, createElement: part,
    getElementById: (id) => (parts[id] ||= part()), querySelector: () => null } } });
  page.window.tOr = (key, english) => page.window.kazmaT(key, english);
  const app = page.window.KazmaReplay;
  app.loadTimeline("chat-1");
  await page.last().reply(200, stepsOf(step(1), step(2)));
  const shown = () => (parts["replay-snapshot-detail"].style.display === "none" ? "" : parts["replay-detail-messages"].innerHTML);
  const view = (id, text) => { app.viewSnapshot(id); return page.last().reply(200, detail(text)); };
  return Object.assign(page, { app, settled, shown, view, listed: () => parts["replay-timeline-list"].innerHTML,
    posts: () => page.sent.filter((r) => r.method === "POST") });
}

test("Replay sleeps while hidden and refreshes on return, including after retry", () => {
  const events = {};
  const document = { readyState: "loading", getElementById: () => null,
    addEventListener(name, fn) { events[name] = fn; },
    removeEventListener(name, fn) { if (events[name] === fn) delete events[name]; } };
  let tick;
  const page = openPage(["replay.js"], { globals: { document, kazmaAddLeaveHook() {},
    setInterval(fn, ms) { assert.equal(ms, 10000); tick = fn; return 1; } } });
  const app = page.window.KazmaReplay;
  for (const start of ["init", "retry"]) {
    app[start]();
    const count = page.sent.length;
    document.hidden = true;
    events.visibilitychange?.();
    tick();
    assert.equal(page.sent.length, count);
    document.hidden = false;
    events.visibilitychange();
    assert.equal(page.sent.length, count + 1);
    tick();
    assert.equal(page.sent.length, count + 2);
    assert.equal(page.last().url, "/api/replay/threads");
  }
  app.destroy();
  assert.equal(events.visibilitychange, undefined);
});

for (const lang of ["en", "ar"]) {
  test(`${lang}: a successful restore announces each part that failed`, async () => {
    const cut = "replay.transcript_failed", steps = "replay.steps_failed", unknown = "replay.transcript_kept";
    for (const keys of [[unknown], [cut], [steps], [cut, steps], [unknown, steps]]) {
      const page = await replay(lang);
      await page.view("s1", "tea");
      await page.app.restoreCurrent();
      await page.last().reply(200, { ok: true, message_count: 2, restore_notices: keys });
      assert.deepEqual(page.toasts, [["success", "replay.restored 2"],
        ...keys.map((key) => ["warning", page.say(key)])]);
      assert.equal(page.last().url, "/api/replay/snapshots/chat-1");
    }
  });

  test(`${lang}: a fork that is not there is no offer, one that is only temporary says so`, async () => {
    const lost = await replay(lang);
    await lost.view("s1", "tea");
    lost.app.forkCurrent();
    await lost.last().reply(200, { ok: false, chat_saved: false, error: "fork_unsaved" });
    assert.deepEqual([lost.asked, lost.toasts], [[], [["error", lost.say("replay.fork_unsaved")]]]);
    for (const saved of [true, false]) {
      const page = await replay(lang);
      await page.view("s1", "tea");
      page.app.forkCurrent();
      await page.last().reply(200, { ok: true, chat_saved: saved, title: "T", new_thread_id: "new" });
      assert.equal(page.asked.length, 1);
      assert.equal(JSON.stringify(page.asked[0]).includes(page.say("replay.fork_temporary")), !saved);
    }
  });

  test(`${lang}: restore asks, names the step, and a refusal is said as one`, async () => {
    const page = await replay(lang);
    await page.view("s2", "مرحبا <img src=x>");
    assert.ok(page.shown().includes("مرحبا &lt;img src=x&gt;"), "a message became HTML");
    const restore = () => { page.app.restoreCurrent(); return settle(); };
    page.confirms = false;
    await restore();
    assert.equal(page.posts().length, 0, "a declined restore was sent");
    assert.equal(page.asked[0].message, page.say("replay.confirm_restore", { turn: 1, step: 2 }));
    page.confirms = true;
    for (const [status, body, said] of [
      [409, { ok: false, error: "turn_running", detail: "x" }, page.say("replay.refused_turn_running")],
      [409, { ok: false, error: "approval_pending", gates: [{ tool: "shell_exec" }] },
        page.say("replay.refused_approval_pending", { tools: "shell_exec" })],
      [503, { error: "graph not available" }, page.say("replay.restore_failed", { error: "graph not available" })],
      [0, null, page.say("replay.restore_request_failed")]]) {
      await restore();
      assert.deepEqual(page.lastSent(), ["/api/replay/restore", "POST", { thread_id: "chat-1", snapshot_id: "s2" }]);
      const sent = page.posts().length;
      await restore();
      assert.equal(page.posts().length, sent, "a second restore ran while the first was not answered");
      await page.last().reply(status, body);
      assert.deepEqual(page.toasts.splice(0), [["error", said]]);
    }
    await restore();
    await page.last().reply(200, { ok: true, thread_id: "chat-1", snapshot_id: "s2", message_count: 2 });
    assert.deepEqual(page.toasts, [["success", "replay.restored 2"]]);
    assert.equal(page.last().url, "/api/replay/snapshots/chat-1", "the steps taken back are still listed");
  });

  test(`${lang}: one click on Fork makes one chat, and a refusal none`, async () => {
    const page = await replay(lang);
    await page.view("s1", "one");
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
  for (const late of [[200, detail("first")], [0]]) {
    page.app.viewSnapshot("s1");
    const older = page.last();
    await page.view("s2", "second");
    await older.reply(...late);
    assert.match(page.shown(), /second/, "the page shows step 1 and Fork would fork step 2");
  }
  assert.equal(page.toasts.length, 0, "the step on the screen is said not to have loaded");
  page.app.viewSnapshot("s1");
  page.app.forkCurrent();
  assert.equal(page.last().body.snapshot_id, "s2", "step 1 is not on the screen yet");
  await page.last().lose();
  await page.sent.at(-2).reply(404, { error: "not_found" });
  page.app.forkCurrent();
  assert.equal(page.last().body.snapshot_id, "s2", "step 1 could not be read, so step 2 is still the one shown");
});

test("a chat opened while another's fork or restore runs is neither blocked nor changed by it", async () => {
  const page = await replay("en");
  const open = async (chat, id) => {
    page.app.loadTimeline(chat);
    await page.last().reply(200, stepsOf({ ...step(1), id }));
    await page.view(id, chat);
  };
  await open("chat-1", "s1");
  page.app.forkCurrent();
  const fork = page.last();
  await open("chat-2", "b1");
  page.app.restoreCurrent();
  await settle();
  const restore = page.last();
  assert.equal(restore.body?.thread_id, "chat-2", "Restore did nothing, and said nothing");
  await open("chat-3", "c1");
  await fork.reply(409, { ok: false, error: "effect_unknown" });
  assert.deepEqual([page.settled, page.posts().length], [["chat-1"], 2], "another chat was settled or forked");
  await restore.reply(200, { ok: true, message_count: 1 });
  assert.match(page.shown(), /chat-3/, "the step on the screen went away");
  page.app.forkCurrent();
  await page.last().reply(409, { ok: false, error: "effect_unknown" });
  assert.deepEqual(page.posts().slice(2).map((r) => r.body.thread_id), ["chat-3", "chat-3"], "settled, the fork is asked again");
});

test("the steps listed are those of the chat that is picked", async () => {
  const page = await replay("en");
  for (const late of [[200, stepsOf({ ...step(1), id: "theirs" })], [0]]) {
    page.app.loadTimeline("chat-slow");
    page.app.viewSnapshot("s1");
    const [list, one] = page.sent.slice(-2);
    page.app.loadTimeline("chat-2");
    await page.last().reply(200, stepsOf({ ...step(1), id: "mine" }));
    await list.reply(...late);
    await one.reply(200, detail("theirs"));
    assert.match(page.listed(), /data-snapshot="mine"/, "another chat's steps are listed");
    assert.equal(page.shown(), "", "another chat's step is on the screen");
  }
  page.app.loadTimeline("chat-3");
  await page.last().reply(503, { error: "store_unavailable" });
  assert.ok(page.listed().includes(page.say("replay.store_unavailable")));
});
