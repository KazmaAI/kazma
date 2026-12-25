/**
 * The memory model's size: Standard or Light.
 *
 * What goes wrong for the owner: a switch re-embeds every stored memory, so
 * it must say so and be agreed to, once; and "Saved" over a refusal leaves
 * them restarting Kazma for a model that was never chosen (settings.py).
 * Run: node --test tests/js/test_memory_model_page.js
 */
"use strict";

const assert = require("node:assert/strict");
const { test } = require("node:test");
const { openPage, settle } = require("./_page_script.js");

const size = (name, current) => ({ name, label: name, current, saved: false, ram_gb: 2, disk_gb: 4,
  rebuild_rows: 1200, rebuild_s: 90, downloaded: true });
const STATE = { chosen_before: { profile: "standard", model: "m", why: "setting" }, pgvector_table: "",
  suggestion: null, profiles: [size("standard", true), size("light", false)] };

for (const lang of ["en", "ar"]) {
  test(`${lang}: a switch is explained, agreed to, sent once, and said only when saved`, async () => {
    const told = [];
    const page = openPage(["memory_model.js"], { lang, globals: { kazmaCount: (key, n) => `${key} ${n}`,
      CustomEvent: class { constructor(name) { this.name = name; } }, dispatchEvent: (event) => told.push(event.name) } });
    const app = page.window.memoryModelPicker();
    app.load();
    await page.last().reply(200, STATE);
    const keep = () => { app.keep(); return settle(); };
    await keep();
    assert.equal(page.asked.length, 0, "the size in use is nothing to switch to");
    app.choice = "light";
    page.confirms = false;
    await keep();
    assert.equal(page.sent.length, 1, "a declined switch was sent");
    assert.match(page.asked[0].message, /settings\.embedder_rows_here 1200/, "how much is redone is not said");
    page.confirms = true;
    for (const [status, body, said] of [
      [200, { status: "error", error: "حجم غير معروف" }, "حجم غير معروف"],
      [500, {}, page.say("settings.agentjs.save_failed_2")],
      [0, null, page.say("settings.agentjs.save_failed") + "Failed to fetch"]]) {
      await keep();
      assert.deepEqual(page.lastSent(), ["/api/settings/embedder", "PUT", { profile: "light" }]);
      const sent = page.sent.length;
      await keep();
      assert.equal(page.sent.length, sent, "a second click sent the switch again");
      await page.last().reply(status, body);
      assert.deepEqual([page.toasts.splice(0), told], [[["error", said]], []]);
    }
    await keep();
    await page.last().reply(200, { status: "ok" });
    assert.deepEqual([page.toasts, told], [[["success", page.say("settings.embedder_switch_saved")]],
      ["kazma-memory-model-changed"]]);
  });
}
