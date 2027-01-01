/** Settings -> Email -> Other accounts shows the generic main IMAP/POP row. */
"use strict";
const assert = require("assert");
const fs = require("fs");
const path = require("path");

const ROOT = path.join(__dirname, "..", "..");
const js = fs.readFileSync(path.join(ROOT, "kazma-ui/kazma_ui/static/js/settings_integrations.js"), "utf8");
const html = fs.readFileSync(path.join(ROOT, "kazma-ui/kazma_ui/templates/settings.html"), "utf8");

global.window = global;
let word = "Password";
global.kazmaT = (k, en) => (k === "settings.email_account_app_password" ? word : en);
(0, eval)(js); // eslint-disable-line no-eval
const m = global.KazmaSettingsMixins.integrations();
const rows = [
  { alias: "gmail", type: "gmail", source: "main", auth: "oauth", removable: false, calendar: true },
  { alias: "microsoft", type: "microsoft", source: "main", auth: "oauth", removable: false, calendar: true },
  { alias: "imap", type: "imap", source: "main", auth: "password", removable: false, calendar: false },
  { alias: "pop", type: "pop", source: "main", auth: "password", removable: false, calendar: false },
  { alias: "work", type: "gmail", source: "settings", auth: "oauth", removable: true, calendar: true },
  { alias: "legacy", type: "imap", source: "env", auth: "password", removable: false, calendar: false },
];
assert.deepStrictEqual(m.otherEmailAccounts.call({ emailAccounts: rows }).map((r) => r.alias),
  ["imap", "pop", "work", "legacy"]);
assert.strictEqual(m.emailAccountKind("imap"), "IMAP");
assert.strictEqual(m.emailAccountKind("pop"), "POP");
assert.strictEqual(m.emailAccountAuth(rows[2]), "Password");
word = "كلمة مرور";
assert.strictEqual(m.emailAccountAuth(rows[2]), "كلمة مرور");
const card = html.slice(html.indexOf("<!-- Other accounts -->"), html.indexOf("settings.email_docs_hint"));
for (const gate of ['x-show="a.removable &&', 'x-show="a.removable"', 'x-show="a.calendar"', "x-show=\"a.source === 'env'\""]) {
  assert(card.includes(gate), gate);
}
console.log("OK test_email_accounts_list");
