/**
 * What Kazma knows about you: Correct and "No longer true".
 *
 * What goes wrong for a person: the page says a fact is corrected or ended
 * and Kazma still holds the old one; the words they typed are lost when the
 * server refuses; or a failed reading looks like "Kazma knows nothing". The
 * answers are the routes' own: 200 with {"ok": false, "error": <code>}
 * (memory_api.py, kazma_core/memory/about_you.py).
 * Run: node --test tests/js/test_memory_you_page.js
 */
"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { test } = require("node:test");
const { openPage, settle } = require("./_page_script.js");

const HOME = { id: "b/1 ٣", name: "lives_in", label: "lives in", kind: "functional", value: "الكويت", since: 1_800_000_000,
  started: "", when: {}, source: "you", history: [] };
const WORK = { ...HOME, id: "b2", name: "works_at", label: "works at", value: "Initech", source: "reading" };
const DOG = "بيكسل <img src=x>";

/** Every refusal the server's own code can answer with. */
const SERVER = fs.readFileSync(path.join(__dirname, "../../kazma-core/kazma_core/memory/about_you.py"), "utf8");
const CODES = [...new Set([...SERVER.matchAll(/"error": "(\w+)"/g)].map((m) => m[1]))];

async function you(lang, facts = [HOME, WORK]) {
  const page = openPage(["memory_you.js"], { lang });
  const app = page.window.memoryYou();
  app.$nextTick = () => {};
  app.init();
  assert.equal(page.sent[0].url, "/api/memory/v2/you");
  await page.sent[0].reply(200, { ok: true, facts });
  return Object.assign(page, { app });
}

for (const lang of ["en", "ar"]) {
  test(`${lang}: a correction is sent once, as typed, and said only when kept`, async () => {
    const page = await you(lang);
    const { app } = page;
    app.edit(app.facts[1]);
    app.draft = DOG;
    app.save(app.facts[1]);
    app.save(app.facts[1]); // Enter again
    assert.equal(page.sent.length, 2, "one correction was sent twice");
    assert.deepEqual(page.lastSent(), ["/api/memory/v2/you/b2/correct", "POST", { value: DOG }]);
    assert.ok(CODES.includes("unchanged") && CODES.length > 4, CODES);
    for (const code of CODES) {
      await page.last().reply(200, { ok: false, error: code });
      assert.deepEqual([app.errorFor, app.error], ["b2", page.say(`memory.you.err_${code}`)]);
      assert.deepEqual([app.said, app.editing, app.draft], ["", "b2", DOG], "a refusal must not lose what was typed");
      app.save(app.facts[1]);
    }
    await page.last().lose();
    assert.deepEqual([app.error, app.said, app.busy], [page.say("memory.you.err_failed"), "", ""]);

    app.save(app.facts[1]);
    assert.equal(app.error, "", "the old refusal stays over a new try");
    await page.last().reply(200, { ok: true, belief_id: "b3", replaced: "b2" });
    assert.equal(page.last().url, "/api/memory/v2/you", "the page must read what is held now");
    await page.last().reply(200, { ok: true, facts: [HOME, { ...WORK, id: "b3", value: DOG, source: "you" }] });
    assert.deepEqual([app.said, app.editing, app.facts[1].value], [page.say("memory.you.corrected"), "", DOG]);
  });

  test(`${lang}: "No longer true" asks first and ends that fact only`, async () => {
    const page = await you(lang);
    const { app } = page;
    page.confirms = false;
    app.end(app.facts[0]);
    await settle();
    assert.equal(page.asked[0].message, page.say("memory.you.end_message"));
    assert.equal(page.sent.length, 1, "a declined question must send nothing");
    page.confirms = true;
    app.end(app.facts[0]);
    await settle();
    assert.deepEqual([page.last().url, page.last().method],
      [`/api/memory/v2/you/${encodeURIComponent(HOME.id)}/end`, "POST"]);
    app.end(app.facts[1]);
    await settle();
    assert.equal(page.sent.length, 2, "a second fact was ended before the first was answered");
    await page.last().reply(200, { ok: false, error: "not_found" });
    assert.deepEqual([app.errorFor, app.error, app.said], [HOME.id, page.say("memory.you.err_not_found"), ""]);
    assert.equal(app.facts.length, 2);
    app.end(app.facts[0]);
    await settle();
    await page.last().reply(200, { ok: true, ended: HOME.id });
    await page.last().reply(200, { ok: true, facts: [WORK] });
    assert.deepEqual([app.said, app.facts.map((f) => f.id)], [page.say("memory.you.ended"), ["b2"]]);
  });

  test(`${lang}: a failed reading is not "nothing known"`, async () => {
    const page = await you(lang);
    page.app.load();
    await page.last().lose();
    assert.deepEqual([page.app.failed, page.app.facts.length], [true, 2]);
    page.app.load();
    await page.last().reply(200, { ok: false, error: "no_account" });
    assert.deepEqual([page.app.failed, page.app.loadError], [true, page.say("memory.you.err_no_account")]);
    page.app.load();
    await page.last().reply(200, { ok: true, facts: [] });
    assert.deepEqual([page.app.failed, page.app.loaded, page.app.facts.length], [false, true, 0]);
  });
}
