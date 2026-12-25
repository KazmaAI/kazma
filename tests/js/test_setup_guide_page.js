/**
 * The setup guide: the first provider, its key and its model.
 *
 * What goes wrong for the owner: the key they typed for one company is saved
 * under another, which then receives it; a model that did not answer is
 * saved all the same; or the guide says Kazma is ready when the save was
 * refused. The answers are the routes' own (setup_api.py).
 * Run: node --test tests/js/test_setup_guide_page.js
 */
"use strict";

const assert = require("node:assert/strict");
const { test } = require("node:test");
const { openPage } = require("./_page_script.js");

const KEY = "typed for the first provider";
const PRESETS = ["openai", "deepseek"].map((id) => ({ id, guided: true, default_model: "" }));
const CHECK = ["/api/setup/check", "POST", { provider: "openai", api_key: KEY, model: "m2" }];
const SAVE = ["/api/setup/bootstrap", ...CHECK.slice(1)];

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
  test(`${lang}: nothing is saved until the model answered, nor called ready until it was saved`, async () => {
    const page = await guide(lang);
    const { app } = page;
    const failed = (lead, words) => {
      assert.deepEqual([app.errorLead, app.error], [lead && page.say(lead), page.say(words)]);
      assert.deepEqual([app.tested, app.ready, app.busy, app.apiKey], [false, false, false, KEY]);
    };
    app.useModel();
    assert.deepEqual(page.lastSent(), CHECK);
    await page.last().reply(200, { ok: false, error: "key_refused", detail: "401" });
    assert.deepEqual(page.lastSent(), CHECK, "a model that did not answer was saved");
    failed("setup.check_failed", "setup.err.key_refused");
    app.useModel();
    await page.last().reply(200, { ok: true, ms: 9 });
    assert.deepEqual(page.lastSent(), SAVE);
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

test("the key goes to the provider it was typed for", async () => {
  const page = await guide("en");
  const { app } = page;
  app.useModel();
  app.provider = "deepseek"; // the list of providers is not closed while the check runs
  app.providerChanged();
  await page.last().reply(200, { ok: true, ms: 9 });
  assert.deepEqual(page.lastSent(), SAVE, "the key of one company was saved under another");
  await page.last().reply(200, { ready: true });
  assert.equal(app.activeLabel(), "openai · m2");
});

test("the models listed are those of the provider that is picked", async () => {
  const page = await guide("en");
  const { app } = page;
  app.connect();
  app.provider = "deepseek";
  app.providerChanged();
  await page.last().reply(200, { ok: true, models: ["m1"] });
  assert.deepEqual([app.models.length, app.model, app.busy], [0, "", false], "another provider's models are offered");
  app.connect();
  app.provider = "openai";
  app.providerChanged();
  await page.last().reply(200, { ok: false, error: "http_401", detail: "" });
  assert.deepEqual([app.error, app.busy], ["", false], "another provider's refusal is shown for this one");
});
