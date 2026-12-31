/**
 * X auto-reply fixed_rules empty-line handling (static/js/settings_integrations.js).
 * Run: node tests/js/test_x_fixed_rules.js
 */
"use strict";

const fs = require("fs");
const path = require("path");
const vm = require("vm");

const jsDir = path.join(__dirname, "..", "..", "kazma-ui", "kazma_ui", "static", "js");
const SOURCE = fs.readFileSync(path.join(jsDir, "settings_integrations.js"), "utf8");

let fail = 0;
function ok(name, cond, detail) {
  if (!cond) {
    fail++;
    console.error("FAIL", name, detail === undefined ? "" : detail);
  } else {
    console.log("ok  ", name);
  }
}

function makeApp(source, saved, current) {
  const sb = {
    console,
    showToast() {},
    t: (key) => (key === "settings.xt.fixed_word_error"
      ? "Word on line {line} is invalid"
      : "Site on line {line} is invalid"),
  };
  sb.window = sb;
  vm.runInNewContext(source, sb, { filename: "settings_integrations.js" });
  const mixin = sb.KazmaSettingsMixins.integrations();
  const app = {};
  Object.defineProperties(app, Object.getOwnPropertyDescriptors(mixin));
  app.xReplySavedSignature = JSON.stringify(saved);
  app.xReply = current;
  app.xReplySettingsSnapshot = () => "snap";
  return app;
}

const saved = {
  values: { fixed_rules: { words: ["good"], allowed_sites: ["example.com"] } },
  subjects: [{ id: "card1", fixed_rules: { words: ["good"], allowed_sites: ["example.com"] } }],
};

// Trailing empty lines are dropped before sending; unchanged saved rules are omitted.
const trailingOnly = {
  fixed_rules: { words: ["good", "   ", ""], allowed_sites: ["example.com", ""] },
  subjects: [{ id: "card1", fixed_rules: { words: ["good", ""], allowed_sites: ["example.com", "  "] } }],
};
const app1 = makeApp(SOURCE, saved, trailingOnly);
const diff1 = app1.xFixedChanges(trailingOnly.subjects);
ok("trailing empty lines drop from card diff", !("fixed_rules" in diff1.subjects[0]), diff1.subjects[0]);
ok("trailing empty lines drop from top-level diff", !("fixed_rules" in diff1), diff1);
ok("input card array is not mutated", trailingOnly.subjects[0].fixed_rules.words.length === 2);

// Middle empty lines stay so server line numbers still point to the box's line.
const middleAndTrailing = {
  fixed_rules: { words: ["good", "", "two words", ""] },
  subjects: [{ id: "card1", fixed_rules: { words: ["good", "", "two words", ""] } }],
};
const app2 = makeApp(SOURCE, saved, middleAndTrailing);
const diff2 = app2.xFixedChanges(middleAndTrailing.subjects);
ok("middle empty line kept, trailing dropped on card",
  JSON.stringify(diff2.subjects[0].fixed_rules.words) === JSON.stringify(["good", "", "two words"]),
  diff2.subjects[0].fixed_rules);
ok("middle empty line kept, trailing dropped on top-level",
  JSON.stringify(diff2.fixed_rules.words) === JSON.stringify(["good", "", "two words"]),
  diff2.fixed_rules);
ok("refusal shows the box line number (3)",
  app2.xFixedRefusal({ card: 0, field: "words", line: 3 }, "snap")
    && middleAndTrailing.subjects[0]._fixedError.message === "Word on line 3 is invalid",
  middleAndTrailing.subjects[0]._fixedError);

// A rule that is switched on with nothing in it is sent as it is, and the server refuses it at line 1.
const nothing = { fixed_rules: {}, subjects: [{ id: "card1", fixed_rules: { words: [""], allowed_sites: ["", " "] } }] };
const diff3 = makeApp(SOURCE, saved, nothing).xFixedChanges(nothing.subjects);
ok("only empty lines never become an empty list",
  JSON.stringify(diff3.subjects[0].fixed_rules) === JSON.stringify({ words: [""], allowed_sites: [""] }),
  diff3.subjects[0].fixed_rules);

// Negative control: without trimming trailing empties, the old code sends the blank line.
const old = SOURCE.replace(
  "while (list.length > 1 && typeof list[list.length - 1] === 'string' && !list[list.length - 1].trim()) list.pop();",
  "",
);
ok("control: replacement applies", old !== SOURCE);
const appOld = makeApp(old, saved, trailingOnly);
const diffOld = appOld.xFixedChanges(trailingOnly.subjects);
ok("control: without trimming, trailing empty line is sent",
  diffOld.subjects[0].fixed_rules && diffOld.subjects[0].fixed_rules.words.length === 2,
  diffOld.subjects[0].fixed_rules);

if (fail) process.exit(1);
