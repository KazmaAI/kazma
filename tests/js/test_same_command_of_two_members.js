/**
 * A chat opened again shows the same command of two members twice, and a
 * retried one of the same member once. Runs the loading code of chat.js.
 *
 * Run: node tests/js/test_same_command_of_two_members.js
 */
"use strict";

const fs = require("fs");
const path = require("path");

const chat = fs.readFileSync(path.join(
  __dirname, "..", "..", "kazma-ui", "kazma_ui", "static", "js", "chat.js"), "utf8").replace(/\r\n/g, "\n");
const start = chat.indexOf("        var prevAssistantContent = null;\n        var prevUserContent");
const end = chat.indexOf("          // If the last assistant message is marked pending", start);
if (start < 0 || end < start) { console.log("FAIL chat.js holds the loading code"); process.exit(1); }

// eslint-disable-next-line no-new-func
const load = new Function("messages", "var _hydratingSession, shown = [];" +
  "var _coalesceAssistantRuns = function (m) { return m; }, _plainFromMarkdown = String;\n" +
  chat.slice(start, end) + "shown.push((msg.author || '') + ':' + content); }); } finally {} return shown;");

let fail = 0;
function check(name, rows, want) {
  const got = load(rows.map(([author, content]) => ({ role: author === "" ? "assistant" : "user",
    content, author: author === "-" ? undefined : author })));
  const ok = JSON.stringify(got) === JSON.stringify(want);
  if (!ok) fail += 1;
  console.log((ok ? "OK " : "FAIL ") + name + (ok ? "" : "  " + JSON.stringify(got)));
}

["/runs", "/plan status", "/لخص هذا"].forEach((command) => {
  check("two members: " + command, [["reem", command], ["", "None."], ["omar", command], ["", "None."]],
    ["reem:" + command, ":None.", "omar:" + command, ":None."]);
  check("a retry of one member: " + command, [["reem", command], ["reem", command], ["", "None."]],
    ["reem:" + command, ":None."]);
  check("a chat of one person: " + command, [["-", command], ["-", command], ["", "None."]],
    [":" + command, ":None."]);
});
check("ordinary words", [["reem", "hello"], ["reem", "hello"]], ["reem:hello", "reem:hello"]);

process.exit(fail ? 1 : 0);
