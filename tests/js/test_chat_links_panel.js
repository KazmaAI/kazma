/**
 * My account -> Chat apps: a code to link a chat app, and Unlink.
 *
 * What goes wrong for a person: the page names another account than the one just
 * linked, so a stranger's link reads as their own; an unlinked account comes back, or
 * a refused unlink is said to be done; a code that has run out is still shown. The
 * answers are the routes' own (chat_links_api.py).
 */
"use strict";
const assert = require("node:assert/strict");
const { test } = require("node:test");
const { openPage, settle } = require("./_page_script.js");

const NOW = 1_800_000_000_000;
/** An account linked *after* the code was made (in seconds; before it: less than 0), as the server says it. */
const link = (id, platform = "telegram", after = -86_400) => ({ platform, label: platform === "telegram" ? "Telegram" : "Slack",
  user_id: id, linked_at: new Date(NOW + after * 1000).toISOString().replace(".000Z", "+00:00") });
const listed = (links, allowed = true) => ({ ok: true, enforced: true, allowed, links, code_ttl_s: 600,
  platforms: [{ id: "telegram", label: "Telegram", bot: "https://t.me/tide_bot" }, { id: "slack", label: "Slack", bot: "" }] });
const CODE = { ok: true, code: "ABCD2345", platform: "telegram", expires_at: NOW / 1000 + 600, ttl_s: 600, send: "/link ABCD2345" };

/** The panel with *links* read, on a clock the test moves. */
async function panel(lang, links) {
  const clock = { now: NOW, timers: new Map(), id: 0 };
  class FakeDate extends Date { static now() { return clock.now; } }
  const page = openPage(["chat_links.js"], { lang, globals: { Date: FakeDate, clearInterval: (id) => clock.timers.delete(id),
    setInterval: (fn, ms) => { clock.id += 1; clock.timers.set(clock.id, { fn, ms }); return clock.id; } } });
  const app = page.window.chatLinksPanel();
  app.init();
  await page.sent[0].reply(200, listed(links));
  const every = (ms) => [...clock.timers.values()].filter((t) => t.ms === ms).forEach((t) => t.fn());
  return Object.assign(page, { app, clock, poll: () => every(3000), tick: () => every(1000) });
}

for (const lang of ["en", "ar"]) {
  test(`${lang}: the account just linked is the one named`, async () => {
    const page = await panel(lang, [link("111")]);
    page.app.getCode("telegram");
    page.app.getCode("slack");
    assert.equal(page.sent.length, 2, "a second click asked for a second code");
    assert.deepEqual(page.lastSent(), ["/api/account/chat-links/code", "POST", { platform: "telegram" }]);
    await page.last().reply(200, CODE);
    assert.deepEqual([page.app.sendText, page.app.botUrl], ["/link ABCD2345", "https://t.me/tide_bot"]);
    assert.equal(page.app.remaining(), page.say("chat_links.expires_in", { time: "10:00" }));
    // Linked in another tab, before this code was made and with a Slack code: this one is still to be used.
    const others = [link("111"), link("333"), link("222", "slack", 2)];
    page.poll();
    await page.last().reply(200, listed(others));
    assert.deepEqual([page.app.justLinked, page.app.code, page.app.links.length], ["", "ABCD2345", 3],
      "an account this code did not link is said to be the one just linked");
    page.poll();
    await page.last().reply(200, listed([...others, link("222", "telegram", 5)]));
    assert.equal(page.app.justLinked, page.say("chat_links.done", { platform: "Telegram", id: "222" }),
      "the page named an account that was linked before");
    assert.deepEqual([page.app.code, page.app.sendText, page.clock.timers.size], ["", "", 0], "the used code stayed");
  });

  test(`${lang}: a code that ran out is taken away and said`, async () => {
    const page = await panel(lang, []);
    page.app.getCode("telegram");
    await page.last().reply(200, CODE);
    for (const [after, code, timers] of [[599_000, "ABCD2345", 2], [600_000, "", 0]]) {
      page.clock.now = NOW + after;
      page.tick();
      assert.deepEqual([page.app.code, page.clock.timers.size], [code, timers]);
    }
    assert.equal(page.app.codeProblem, page.say("chat_links.expired"));
  });

  test(`${lang}: a refused code is said in words`, async () => {
    const page = await panel(lang, [link("111")]);
    for (const [status, error, key] of [[409, "spaces_off", "err_spaces_off"], [503, "identity_unavailable", "err_unavailable"],
      [403, "own_sign_in_only", "err_code"]]) {
      page.app.getCode("telegram");
      await page.last().reply(status, { ok: false, error, message: "x" });
      assert.deepEqual([page.app.codeProblem, page.app.code, page.app.busy], [page.say(`chat_links.${key}`), "", false]);
    }
    page.app.getCode("telegram");
    await page.last().lose();
    assert.equal(page.app.codeProblem, page.say("chat_links.err_code"));
    page.app.getCode("telegram"); // switched off by the owner meanwhile: the links stay, to be unlinked
    await page.last().reply(403, { ok: false, error: "chat_apps_off", message: "x" });
    await page.last().reply(200, listed([link("111")], false));
    assert.deepEqual([page.app.allowed, page.app.links.length, page.app.codeProblem], [false, 1, ""]);
  });

  test(`${lang}: unlink asks, sends that account only, and says the truth`, async () => {
    const page = await panel(lang, [link("111"), link("222")]);
    const unlink = (n) => { page.app.unlink(page.app.links[n]); return settle(); };
    page.confirms = false;
    await unlink(1);
    assert.equal(page.asked[0].title, page.say("chat_links.unlink_title", { platform: "Telegram" }));
    assert.equal(page.sent.length, 1, "a declined unlink sends nothing");
    page.confirms = true;
    for (const answer of [(r) => r.reply(503, { ok: false, error: "identity_unavailable" }), (r) => r.lose()]) {
      await unlink(1);
      await answer(page.last());
      assert.deepEqual(page.toasts.pop(), ["error", page.say("chat_links.unlink_failed")]);
      await page.last().reply(200, listed([link("111"), link("222")]));
      assert.equal(page.app.links.length, 2);
    }
    await unlink(1);
    const request = page.last();
    assert.deepEqual(page.lastSent(), ["/api/account/chat-links", "DELETE", { platform: "telegram", user_id: "222" }]);
    await unlink(0);
    assert.equal(page.last(), request, "a second Unlink ran while the first was not answered");
    await request.reply(200, { ok: true });
    await page.last().reply(200, listed([link("111")]));
    assert.deepEqual(page.toasts, [["success", page.say("chat_links.unlinked", { platform: "Telegram" })]]);
    assert.deepEqual(page.app.links.map((l) => l.user_id), ["111"]);
  });
}

test("an older reading does not bring back what was unlinked, nor hide what was linked", async () => {
  const page = await panel("en", [link("111")]);
  page.app.getCode("slack");
  await page.last().reply(200, { ...CODE, platform: "slack" });
  page.poll();
  const older = page.last();
  page.app.unlink(page.app.links[0]);
  await settle();
  await page.last().reply(200, { ok: true });
  await page.last().reply(200, listed([]));
  await older.reply(200, listed([link("111")]));
  assert.equal(page.app.links.length, 0, "the unlinked account is shown again");
  page.poll();
  const late = page.last();
  page.poll();
  await page.last().reply(200, listed([link("U9", "slack")]));
  await late.reply(200, listed([]));
  assert.deepEqual(page.app.links.map((l) => l.user_id), ["U9"], "the new link is gone from the list");
});

test("a list that could not be read is not an empty one", async () => {
  const page = await panel("en", [link("111")]);
  page.app.load();
  await page.last().reply(503, { ok: false, error: "identity_unavailable" });
  assert.deepEqual([page.app.failed, page.app.links.length], [true, 1]);
  const { window, sent } = openPage(["chat_links.js"]);
  const app = window.chatLinksPanel();
  app.init();
  await sent[0].lose();
  assert.deepEqual([app.failed, app.linksLoaded], [true, false]);
});
