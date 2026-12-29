/**
 * The setup guide: the first provider, its key and its model.
 *
 * What goes wrong for the owner: the key they typed for one company is saved under
 * another, which then receives it; a model that did not answer is saved all the same;
 * or the guide says Kazma is ready when it is not. The answers are setup_api.py's own.
 */
"use strict";
const assert = require("node:assert/strict");
const { test } = require("node:test");
const { openPage } = require("./_page_script.js");

const KEY = "typed for the first provider";
const PRESETS = ["openai", "deepseek"].map((id) => ({ id, guided: true, default_model: "" }));
const CHECK = ["/api/setup/check", "POST", { provider: "openai", api_key: KEY, model: "m2" }];

/** The guide with the first provider's models listed. */
async function guide(lang) {
  const page = openPage(["setup_guide.js"], { lang });
  const app = page.window.setupGuide();
  app.init();
  await page.last().reply(200, { presets: PRESETS, ready: false, active_provider: "", active_model: "" });
  app.choose("cloud");
  app.apiKey = KEY;
  app.connect();
  assert.deepEqual(page.lastSent(), ["/api/setup/models", "POST", { provider: "openai", api_key: KEY }]);
  await page.last().reply(200, { ok: true, models: ["m1", "m2"] });
  app.pickModel("m:m2");
  return Object.assign(page, { app });
}

for (const lang of ["en", "ar"]) {
  test(`${lang}: a late local search leaves the current provider alone`, async () => {
    const { app, last } = await guide(lang);
    app.choose("local");
    const local = last();
    assert.equal(local.url, "/api/setup/local");
    app.choose("cloud");
    app.connect();
    const current = last();
    assert.ok(app.busy);
    await local.lose();
    assert.deepEqual([app.busy, app.error, app.localLoading], [true, "", false]);
    await current.reply(200, { ok: true, models: ["m1"] });
    assert.equal(app.models[0], "m1");
  });

  test(`${lang}: only the current search can change the local server list`, async () => {
    const page = await guide(lang);
    const { app, last } = page;
    app.choose("local");
    const old = last();
    app.choose("cloud");
    app.choose("local");
    const fresh = last();
    await old.reply(200, { servers: [{ id: "old" }] });
    assert.deepEqual([app.localLoading, app.servers.length], [true, 0]);
    await fresh.lose();
    assert.deepEqual([app.localLoading, app.error], [false, page.say("setup.err.network")]);

    app.findLocal();
    await last().reply(200, { servers: [{ id: "new" }] });
    assert.deepEqual([app.servers[0].id, app.localLoading, app.error], ["new", false, ""]);
    app.findLocal();
    app.go(1);
    await last().lose();
    assert.deepEqual([app.localLoading, app.error], [false, ""]);
  });

  test(`${lang}: looking up a server address takes precedence over local discovery`, async () => {
    const { app, last } = await guide(lang);
    app.choose("local");
    const search = last();
    app.lanAddress = "192.168.1.20:8000";
    app.useLan();
    const address = last();
    await search.lose();
    assert.deepEqual([app.busy, app.localLoading, app.error], [true, false, ""]);
    app.findLocal();
    assert.equal(last(), address);
    await address.lose();
    assert.ok(app.error);
  });

  test(`${lang}: nothing is saved until the model answered, nor called ready until it was saved`, async () => {
    const page = await guide(lang);
    const { app } = page;
    const failed = (lead, words) => assert.deepEqual([app.errorLead, app.error, app.tested, app.ready, app.busy, app.apiKey],
      [lead && page.say(lead), page.say(words), false, false, false, KEY]);
    app.useModel();
    await page.last().reply(200, { ok: false, error: "key_refused", detail: "401" });
    assert.deepEqual(page.lastSent(), CHECK, "a model that did not answer was saved");
    failed("setup.check_failed", "setup.err.key_refused");
    app.useModel();
    await page.last().reply(200, { ok: true, ms: 9 });
    assert.deepEqual(page.lastSent(), ["/api/setup/bootstrap", ...CHECK.slice(1)]);
    await page.last().reply(200, { error: "save_failed", ready: false });
    failed("setup.save_failed", "setup.err.save_failed");
    app.useModel();
    await page.last().lose();
    failed("", "setup.err.network");
    app.useModel();
    await page.last().reply(200, { ok: true, ms: 9 });
    await page.last().reply(200, { ready: true });
    assert.deepEqual([app.tested, app.ready, app.apiKey, app.activeLabel()], [true, true, "", "openai · m2"]);
  });
}

/** Another provider, picked in the list: it is not closed while a request runs. */
const pick = (app, provider) => { app.provider = provider; app.providerChanged(); };

test("what was asked for one provider does nothing once another is picked", async () => {
  const { app, sent, last, lastSent } = await guide("en");
  app.useModel();
  app.useModel(); // Enter again
  pick(app, "deepseek");
  app.apiKey = "typed for the second";
  await last().reply(200, { ok: true, ms: 9 });
  assert.deepEqual([lastSent(), sent.length], [CHECK, 3], "tested twice, or a provider the owner moved away from was saved");
  assert.deepEqual([app.tested, app.busy, app.apiKey], [false, false, "typed for the second"]);
  for (const [status, answer, saving] of [[200, { ok: true, models: ["m1"] }], [0], [200, { ok: false, error: "http_401" }],
    [200, { error: "save_failed" }, true]]) {
    pick(app, "openai");
    app.connect();
    if (saving) {
      await last().reply(200, { ok: true, models: ["m1"] });
      app.useModel();
      await last().reply(200, { ok: true, ms: 9 });
    }
    const older = last();
    pick(app, "deepseek");
    assert.equal(app.busy, false, "the page still waits for the provider that was left");
    app.connect();
    await older.reply(status, answer);
    assert.deepEqual([app.models.length, app.error, app.busy], [0, "", true], "the other provider's answer ended this one's");
  }
  await last().reply(200, { ok: true, models: ["d1", "d2"] });
  app.useModel();
  await last().reply(200, { ok: true, ms: 9 });
  app.pickModel("m:d2");
  await last().reply(200, { ready: true });
  assert.deepEqual([app.activeLabel(), app.model, app.tested], ["deepseek · d1", "d2", false], "a model never asked is called ready");
  app.useModel();
  await last().reply(200, { ok: true, ms: 9 });
  pick(app, "openai"); // while it is being saved
  app.apiKey = KEY;
  await last().reply(200, { ready: true });
  assert.deepEqual([app.activeLabel(), app.tested, app.apiKey], ["deepseek · d2", false, KEY], "a provider never asked is called ready");
});

test("a key typed for a cloud provider never goes to a server of this network", async () => {
  const { app, last, lastSent } = await guide("en");
  app.choose("local");
  app.useLocal("ollama");
  app.choose("cloud");
  app.connect();
  assert.deepEqual(lastSent(), ["/api/setup/models", "POST", { provider: "openai", api_key: KEY }]);
  app.choose("local");
  app.lanAddress = "192.168.1.20:8000";
  app.useLan();
  const found = last();
  app.choose("cloud");
  await found.reply(200, { ok: true, provider: "server-192-168-1-20-8000" });
  assert.deepEqual([last(), app.provider], [found, "openai"], "the server found late is used under the cloud's list");
});
