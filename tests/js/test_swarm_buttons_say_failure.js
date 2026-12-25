/**
 * The Swarm page's "Reap idle" and "Clear routing" buttons say what happened.
 * Run: node tests/js/test_swarm_buttons_say_failure.js
 *
 * Both took any answer for success: "Reaped 0" while the idle workers went on, and "cleared" while every result
 * still went to the chat the owner had just taken out. The two functions are the real swarm.js.
 */
"use strict";

const vm = require("vm");
const src = require("fs").readFileSync(
  require("path").join(__dirname, "..", "..", "kazma-ui", "kazma_ui", "static", "js", "swarm.js"), "utf8").replace(/\r\n/g, "\n");

async function press(name, status, body) {
  const start = src.indexOf("  function " + name + "(");
  const code = src.slice(start, src.indexOf("\n  }\n", start) + 4);
  const field = { checked: true, value: "-1001" };
  const said = [];
  const showToast = (text, good) => said.push((good === true || good === "success" ? "done: " : "failed: ") + text);
  const t = (key) => key;
  vm.runInNewContext(code + "\n" + name + "();", {
    t, showToast, window: { t, showToast }, showError: (text) => said.push("failed: " + text),
    $: () => field, loadTemplates: () => {},
    fetch: async () => ({ ok: status < 400, status, json: async () => body }),
  });
  await new Promise((done) => { setImmediate(done); });
  return { said: said.join(" | "), field };
}
const CASES = [
  ["reapIdle", 200, { status: "ok", reaped: 2 }, "done: swarm.reaped 2"],
  ["reapIdle", 503, { status: "error", message: "AutoScaler not available" }, "failed: swarm.ui.reap_failed"],
  ["reapIdle", 403, { error: "Admin role required." }, "failed: swarm.ui.reap_failed"],
  ["clearOutputTarget", 200, { status: "ok" }, "done: swarm.routing_cleared"],
  ["clearOutputTarget", 503, { status: "error", message: "Config store unavailable" }, "failed: Config store unavailable"],
  ["clearOutputTarget", 403, { error: "Admin role required." }, "failed: swarm.routing_save_failed"],
];

(async () => {
  for (const [name, status, body, want] of CASES) {
    const { said, field } = await press(name, status, body);
    const right = said === want && (name === "reapIdle" || field.checked === (status >= 400));
    console.log(right ? "ok  " : "FAIL", name, status, "said", said, "and the form is", JSON.stringify(field));
    if (!right) process.exitCode = 1;
  }
})();
