/**
 * mergeParts against the shared fixture (Python reads the same file:
 * tests/test_late_stretch_merge.py), and the live end of a turn. Live
 * 2026-12-16: the answer was drawn twice, and Stop left the turn "thinking".
 */
"use strict";

const fs = require("fs");
const path = require("path");
const vm = require("vm");

const sandbox = { console, globalThis: {} };
sandbox.globalThis = sandbox;
for (const name of ["turn_document.js", "turn_presentation.js"]) {
  vm.runInNewContext(fs.readFileSync(path.join(
    __dirname, "..", "..", "kazma-ui", "kazma_ui", "static", "js", "modules", name,
  ), "utf8"), sandbox);
}
const TD = sandbox.KazmaTurnDocument;
const TP = sandbox.KazmaTurnPresentation;

const fixture = JSON.parse(fs.readFileSync(path.join(
  __dirname, "..", "fixtures", "unified_turn", "merge", "late_stretch_merge.json",
), "utf8"));

let fail = 0;
function ok(name, cond, detail) {
  if (cond) { console.log("OK " + name); return; }
  fail += 1;
  console.log("FAIL " + name + "  " + String(detail || "").slice(0, 400));
}
const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);
const texts = (parts) => parts.filter((p) => p.type === "text").map((p) => String(p.text).trim());

ok("fixture has cases", fixture.cases.length >= 5);
for (const c of fixture.cases) {
  let parts = [];
  for (const write of c.writes) parts = TD.mergeParts(parts, write);
  ok(c.name, same(texts(parts), c.texts) && same(parts.map((p) => p.type), c.order), JSON.stringify(parts));
  // Reload between writes, then receive the complete row twice. The
  // answer column can stay identical while the steps catch up.
  if (c.reloadBetweenWrites) {
    let saved = [];
    const rows = c.writes.map((write, i) => {
      saved = TD.mergeParts(saved, write);
      return { type: "hydrate", role: "assistant", turn_id: "late", rev: i + 1,
        parts: saved, content: TD.textOf(saved) };
    });
    const final = rows[rows.length - 1];
    for (const row of rows) {
      const loaded = TD.fromMessage(row);
      const replay = TD.applyEvent(TD.applyEvent(loaded, final), final);
      ok("reload at revision " + row.rev, same(texts(replay.parts), c.texts)
        && same(replay.parts.map((p) => p.type), c.order), JSON.stringify(replay.parts));
    }
  }
}

// The live end: the stream after a tool starts with a blank line, and the
// terminal frame carries the same answer plus its file receipt.
let seq = 1;
let doc = TD.empty("t1");
const go = (ev) => { doc = TD.applyEvent(doc, Object.assign({ turn_id: "t1", seq: seq++ }, ev)); };
go({ type: "token", content: "Looking." });
go({ type: "tool_start", tool_call_id: "a", tool_name: "file_list" });
go({ type: "tool_call", tool_call_id: "a", tool_name: "file_list" });
go({ type: "token", content: "\n\nThe note is written." });
go({ type: "done", content: "The note is written.\n\nFiles written this turn: note.md." });
ok("the answer and its receipt are drawn once",
  same(texts(doc.parts), ["Looking.", "The note is written.\n\nFiles written this turn: note.md."]),
  JSON.stringify(doc.parts));

// Stop: asked, then answered by the server -- never claimed before it.
const phase = (d) => TP.header(d, {}).phase;
seq = 1;
doc = TD.empty("t2");
const at = (ev) => { doc = TD.applyEvent(doc, Object.assign({ turn_id: "t2" }, ev)); };
at({ type: "token", content: "Half an ans", seq: seq++ });
at({ type: "hitl", interrupt_id: "g1", tool: "file_write", state: "pending", seq: seq++ });
at({ type: "stop_requested" });
ok("asked to stop", phase(doc) === "stopping", phase(doc));
at({ type: "stopped" });
ok("the server says it took", phase(doc) === "cancelled" && doc.status === "done", phase(doc));
ok("none of its approvals is asking",
  doc.parts.every((p) => p.type !== "hitl" || p.state !== "pending"), JSON.stringify(doc.parts));
ok("what it had said stays", same(texts(doc.parts), ["Half an ans"]));

doc = TD.empty("t3");
doc = TD.applyEvent(doc, { type: "token", content: "Half", turn_id: "t3", seq: 1 });
doc = TD.applyEvent(doc, { type: "stop_requested", turn_id: "t3" });
doc = TD.applyEvent(doc, { type: "stop_refused", turn_id: "t3" });
ok("a refused stop leaves the turn as it was", phase(doc) === "working", phase(doc));

const row = { role: "assistant", turn_id: "t4", content: "Half", rev: 3, parts: [{ type: "text", text: "Half", stretch: 0 }] };
ok("a stored stopped turn reads stopped", phase(TD.fromMessage(Object.assign({ stopped: true }, row))) === "cancelled");
ok("control: without the mark it read completed", phase(TD.fromMessage(row)) === "completed");


for (const stopped of [false, true]) {
  const closed = TD.fromMessage({ role: "assistant", turn_id: "late", rev: 1, stopped, content: "Done." });
  const late = TD.applyEvent(closed, { type: "hydrate", rev: 2, open: true, content: "Done." });
  ok("open snapshot cannot reopen " + (stopped ? "stopped" : "completed"), late.status === "done", late.status);
  const continued = TD.applyEvent(closed, { type: "token", seq: 8, content: "More." });
  ok("continue takes new output", continued.status === "streaming");
}
const waiting = TD.fromMessage({ role: "assistant", open: true, rev: 1,
  parts: [{ type: "hitl", tool: "file_write", interrupt_id: "g", state: "pending" }] });
const resumed = TD.applyEvent(waiting, { type: "hydrate", rev: 2, open: true,
  parts: [{ type: "hitl", tool: "file_write", interrupt_id: "g", state: "approved" }] });
ok("approval resumes a paused turn", waiting.status === "paused" && resumed.status === "streaming");

for (const draft of ["All finished.\n\nI checked everything.", "One file remains. All done."]) {
  const tool = { type: "tool", name: "file_list", call_id: "a", state: "done" };
  const answer = { type: "text", stretch: 0, text: "One file remains.", settled: true };
  const live = TD.fromMessage({ role: "assistant", open: true, parts: [tool,
    { type: "text", stretch: 0, text: draft }] });
  const ended = TD.applyEvent(live, { type: "done", content: answer.text });
  ok("done replaces " + draft, same(texts(ended.parts), [answer.text]), texts(ended.parts));
  const read = TD.applyEvent(ended, { type: "hydrate", rev: 2, parts: [tool, answer], content: answer.text });
  ok("read after correction", same(texts(read.parts), [answer.text]), texts(read.parts));
}

for (const tool of [true, false]) {
  const words = "Still working. ".repeat(41).trim();
  const steps = tool ? [{type:"tool", name:"file_list", call_id:"a"}] : [];
  const parts = steps.concat({type:"text", stretch:0, text:words});
  const saved = {role:"assistant", content:"Failed", rev:3,
    parts:parts.concat({type:"text", stretch:1, text:"Failed", notice:true})};
  let live = TD.fromMessage({role:"assistant", open:true, parts});
  for (const type of ["error","done","turn_complete"]) {
    live = TD.applyEvent(live, {type, content:"Failed", notice:"Failed"});
    ok(type+" keeps partial", same(texts(live.parts), [words,"Failed"]));
  }
  for (const doc of [TD.applyEvent(live,{...saved,type:"hydrate"}), TD.fromMessage(saved)])
    ok("cut read", same(texts(doc.parts), [words,"Failed"]));
}
const gate = TD.fromMessage({role:"assistant",open:true,parts:[{type:"hitl",interrupt_id:"g",state:"denied"},
  {type:"text",text:"Draft",stretch:0}]});
ok("gate alone steps", TD.applyEvent(gate,{type:"done",content:"Answer"}).parts.every(p=>p.type!=="reasoning"));
process.exit(fail ? 1 : 0);
