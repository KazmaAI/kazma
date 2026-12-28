/**
 * The Skills page's buttons: switch, uninstall, install, search, check.
 *
 * What goes wrong for the owner: a refused switch shows a skill off while its
 * tools still run; Uninstall does not name what it deletes; Enter twice installs
 * twice; a slow answer puts other skills under the words now in the search box.
 * The answers are the routes' own (skills_ui.py, rate_limit.py).
 */
"use strict";
const assert = require("node:assert/strict");
const { test } = require("node:test");
const { openPage, settle } = require("./_page_script.js");

const SKILL = "agent-skill:tide-table";
const LOCKED = "قاعدة الإعدادات مقفلة: database is locked";
const skills = (lang) => {
  const page = openPage(["skills.js"], { lang });
  return Object.assign(page, { app: page.window.skillsApp() });
};

for (const lang of ["en", "ar"]) {
  test(`${lang}: a refused switch goes back and says why`, async () => {
    const page = skills(lang);
    const box = {};
    const click = (on) => { box.checked = on; page.app.toggleSkill(SKILL, box); };
    for (const [status, body, key, vars] of [
      [500, { status: "error", error: LOCKED }, "toggle_failed_error", { error: LOCKED }], [0, null, "toggle_failed"]]) {
      click(false);
      assert.deepEqual(page.lastSent(), ["/api/skills/toggle", "POST", { skill_id: SKILL, enabled: false }]);
      assert.equal(box.disabled, true, "a second click must wait for the first answer");
      await page.last().reply(status, body);
      assert.deepEqual([box.checked, box.disabled], [true, false], "the skill still runs: its switch must say so");
      assert.deepEqual(page.toasts.pop(), ["error", page.say(`skills.ui.${key}`, vars)]);
    }
    click(false);
    await page.last().reply(200, { status: "ok", enabled: "False" });
    assert.deepEqual([box.checked, box.disabled], [false, false]);
    assert.deepEqual(page.toasts.pop(), ["success", page.say("skills.ui.disabled")]);
  });

  test(`${lang}: uninstall names the skill, asks first, and says what the server did`, async () => {
    const page = skills(lang);
    const uninstall = () => { page.app.uninstallSkill(SKILL, "جدول المد tide-table"); return settle(); };
    page.confirms = false;
    await uninstall();
    assert.equal(page.asked[0].item, "جدول المد tide-table", "the question must name what is deleted");
    assert.equal(page.sent.length, 0, "a declined uninstall must send nothing");
    page.confirms = true;
    for (const [status, body, key, vars] of [
      [500, { status: "error", error: LOCKED }, "uninstall_failed_error", { error: LOCKED }],
      [200, { status: "not_found" }, "nothing_uninstalled", { reason: page.say("skills.ui.reason_not_found") }],
      [0, null, "uninstall_failed"]]) {
      await uninstall();
      assert.deepEqual(page.lastSent(), ["/api/skills/uninstall", "POST", { skill_id: SKILL }]);
      await page.last().reply(status, body);
      assert.deepEqual(page.toasts.pop(), ["error", page.say(`skills.ui.${key}`, vars)]);
    }
    assert.equal(page.reloads, 0, "nothing was removed, so the page stays");
    await uninstall();
    await page.last().reply(200, { status: "ok" });
    assert.deepEqual([page.toasts.pop(), page.reloads], [["success", page.say("skills.ui.uninstalled")], 1]);
  });

  test(`${lang}: an install runs once and a refusal is said`, async () => {
    const page = skills(lang);
    const from = "someone/agent-skills";
    page.app.agentSkillSource = ` ${from} `;
    page.app.installAgentSkill();
    page.app.installAgentSkill(); // Enter again: the box is not the disabled button
    page.app.installFromMarket("other/skills");
    page.app.installSkill("kazma-hub://a/b@1");
    assert.equal(page.sent.length, 1, "a second install started while the first was running");
    assert.deepEqual(page.lastSent(), ["/api/skills/install", "POST", { skill_id: from }]);
    const error = "Rate limit reached for skills_install (5/min). Please retry shortly.";
    await page.last().reply(429, { detail: error });
    assert.deepEqual(page.toasts.pop(), ["error", page.say("skills.ui.install_failed_error", { error })]);
    assert.deepEqual([page.app.agentSkillSource.trim(), page.reloads], [from, 0], "a refusal loses what was typed");
    page.app.installFromMarket(from);
    await page.last().lose();
    assert.deepEqual(page.toasts.pop(), ["error", page.say("skills.ui.install_failed")]);
    page.app.installAgentSkill();
    await page.last().reply(200, { status: "ok", path: "x", message: "Installed 1 skill", installed: "1" });
    assert.deepEqual([page.toasts.pop(), page.reloads], [["success", "Installed 1 skill"], 1]);
  });

  test(`${lang}: Validate shows the verdict, and a refusal in words`, async () => {
    const page = skills(lang);
    page.app.validatePath = "tide-table";
    for (const [status, body, why] of [
      [404, { ok: false, error: "not_found" }, page.say("skills.validate_refused.not_found")],
      [200, { ok: true, passed: true, state: "unsigned", name: "tide-table", errors: [] }, undefined],
      [0, null, page.say("skills.validate_refused.failed")]]) {
      page.app.validateSkill();
      assert.deepEqual(page.lastSent(), ["/api/skills/validate", "POST", { path: "tide-table" }]);
      await page.last().reply(status, body);
      assert.deepEqual([page.app.validateResult.passed, page.app.validateResult.errors[0]], [!why, why]);
    }
  });
}

for (const [search, box, list] of [["searchHub", "hubQuery", "hubResults"],
  ["searchMarketplace", "marketQuery", "marketResults"]]) {
  for (const lang of ["en", "ar"]) {
    test(`${lang}: ${search} reports only the current failure`, async () => {
      const page = skills(lang);
      const app = page.app;
      const error = box === "marketQuery" ? "marketError" : "hubError";
      app[box] = "tide";
      app[search]();
      const late = page.last();
      app[search]();
      await page.last().reply(502, { error: "failed" });
      assert.ok(app[error]);
      assert.equal(app[error], page.say("skills.search_failed"));
      if (error === "marketError") {
        app[search]();
        await page.last().reply(429, { error: "rate_limited" });
        assert.equal(app.marketError, page.say("skills.search_limit"));
        app[search]();
        await page.last().reply(429, { error: "rate_limited", retry_after: 25 });
        assert.equal(app.marketError, page.say("skills.search_wait", { seconds: 25 }));
        assert.equal(app.marketResultsLoaded, false);
      }
      app[search]();
      assert.equal(app[error], "");
      await page.last().reply(200, []);
      await late.reply(500, {});
      assert.equal(app[error], "");
      if (error === "marketError") assert.equal(app.marketResultsLoaded, true);
    });
  }
  test(`${search}: the results are those of the words in the box`, async () => {
    const page = skills("en");
    const type = (words) => { page.app[box] = words; page.app[search](); };
    ["مد", "مد وجزر"].forEach(type);
    assert.ok(page.last().url.endsWith("/search?q=" + encodeURIComponent("مد وجزر")), page.last().url);
    await page.sent[1].reply(200, [{ id: "new" }]);
    await page.sent[0].reply(200, [{ id: "old" }]);
    assert.equal(page.app[list].map((s) => s.id).join(), "new", "an older answer replaced the newer one");
    ["tide", ""].forEach(type);
    await page.last().reply(200, [{ id: "late" }]);
    assert.deepEqual([page.app[list].length, page.app.marketSearching], [0, false], "a late answer filled the list of an emptied box");
    const found = [[200, [{ id: "found" }]], 1];
    // Refused, then lost: neither leaves the older results.
    for (const [answer, shown] of [found, [[500, { error: "internal_error", detail: "x" }], 0], found, [[0], 0]]) {
      type("tide");
      await page.last().reply(...answer);
      assert.equal(page.app[list].length, shown, "a refusal was drawn as skills, or left the older ones under new words");
    }
  });
}
