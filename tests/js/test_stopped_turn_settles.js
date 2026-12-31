"use strict";
// A person pressed Stop and the page said "Stopping…" until a reload (CI, 2026-12-25, three times). The server had
// stopped the turn and said so; the page threw the answer away when a frame came just before it, for it had not kept the
// turn's name. These run chat.js's own functions, the socket store and the projector in each order a stop can meet.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const { test } = require("node:test");

const JS = path.join(__dirname, "../../kazma-ui/kazma_ui/static/js");
const read = (name) => fs.readFileSync(path.join(JS, name), "utf8").replace(/\r\n/g, "\n");
const chat = read("chat.js");
const settled = () => new Promise((done) => setImmediate(done));

/** One function of chat.js, by name. */
function declared(source, name) {
  const at = source.indexOf("  function " + name + "(");
  assert.ok(at > 0, name + " was not found");
  return source.slice(at, source.indexOf("\n  }\n", at) + 5);
}
const REAL = ["_isRetiredTurn", "_isOlderTurn", "_retireLiveTurn", "_resetTurnState", "_messageIsThisTurn",
  "_resyncDelivery", "_paintStop", "abortGeneration", "_paintToolCall", "_paintToolResult", "_paintHeartbeat", "_paintMemory",
  "applyJournalFrame", "logProgress", "_bubbleForTurn", "renderTurn", "_retagDoc", "_turnOfGate", "_turnEnded", "applyTurnEvent"];

/** The chat page: its bubbles, what the server answers, and its Stop. */
function page(source = chat) {
  const bubbles = [];
  const server = { status: { generating: true }, rows: [], stops: [] };
  const context = {
    console: { log() {}, warn() {}, error() {}, debug() {} }, setTimeout: () => 0, clearTimeout() {}, bubbles,
    document: { addEventListener() {} }, location: { protocol: "http:", host: "localhost" },
    fetch: (url) => (url === "/api/chat/stop"
      ? new Promise((yes, no) => server.stops.push({ answer: (body) => yes({ ok: true, json: async () => body }), lose: no }))
      : Promise.resolve({ ok: true, json: async () => (url.endsWith("/status") ? server.status : server.rows) })),
  };
  let store;
  context.Alpine = { store: (_name, value) => { if (value) store = value; return store; } };
  context.window = context.globalThis = context;
  vm.createContext(context);
  for (const file of ["modules/turn_document.js", "modules/turn_presentation.js", "modules/turn_view.js",
    "stores/agentStore.js"]) vm.runInContext(read(file), context);
  vm.runInContext(`
    var KS = {}, messagesEl = { querySelectorAll: () => [] }, currentMsgEl = null, activeStream = null, chatSessionId = 'chat', openBubble = null;
    var _docs = {}, _liveTurnId = '', _retiredTurnIds = [], _RETIRED_CAP = 8, _supersededLive = false, _sseEpoch = 0;
    var _turnNo = 0, _olderTurns = [], _isGenerating = false, _awaitingApproval = false, _awaitingReply = false, _stopRequested = false;
    var _stopUnanswered = false, _serverGenerating = false, _serverPaused = false, _serverGateViews = [];
    var _turnPainted, _progressEl, _progressStepCount, _progressToolCount, _planItems, _planParsedFromText;
    var _lastTurnStats, _liveRenderEl, inspectedHeader = null, _reopenSseRef = null, _turnRenderers = {};
    var ti = (key, words) => words, escapeHtml = String, view = KazmaTurnView.create({});
    view.render = (el, doc) => { el.doc = doc;
      el.phase = KazmaTurnPresentation.phaseOf(doc, { serverGenerating: _isGenerating || _serverGenerating }); };
    function _turnView() { return view; }
    function _turnPrefs() { return null; }
    function _assistantBubbleForOpenTurn() { return openBubble; }
    function createAssistantMessage() { openBubble = { setAttribute() {}, querySelector: () => null }; bubbles.push(openBubble); return openBubble; }
    function _answerFromDoc(TD, doc) { return TD.textOf(doc.parts); }
    function _docHasBubbleContent(doc) { return doc.parts.length > 0; }
    function _ingestStatus(said) { _serverGenerating = !!said.generating; }
    function forceEndTurn() { endTurn(); }
    function endTurn() { _isGenerating = false; currentMsgEl = null; }
    function _paintTurnEnd(id, paint) { paint(); }
    function beginTurn() { _isGenerating = true; }
    function isPlanOnlyMessage() { return false; }
    function _toolDetailWithGist(gist, raw) { return raw || ''; }
    function _chatUnwritten() { return false; }
    var quiet = () => false, _toolArgSummary = quiet, _toolResultSummary = quiet, _setCotPhase = quiet, _streamIsLive = quiet;
    var _statusHasLiveHitl = quiet, hasLiveGate = quiet, _reconcileHitlCardsWithGates = quiet, _rerenderHitlDocs = quiet;
    var _forcePaintDoneContent = quiet, _setStatusStrip = quiet, _clearStatusStrip = quiet, noteTurnActivity = quiet;
    var updateLatest = quiet, _paintMetaTail = quiet, scrollToBottom = quiet, _clearHitlOverlay = quiet;
    function _hitlInterruptIdOf() { return ''; }
    ${REAL.map((name) => declared(source, name)).join("\n")}
    window.KazmaChat = { applyTurnEvent, logProgress, applyJournalFrame, endTurn, hasLiveGate, noteTurnActivity,
      isRetiredTurn: _isRetiredTurn, isOlderTurn: _isOlderTurn, hasRetiredTurns: () => _retiredTurnIds.length > 0 || _supersededLive };
    function send() { // as beginTurn opens a turn for a new message
      openBubble = null; _isGenerating = true; _resetTurnState();
      logProgress({ kind: 'status', title: 'Kazma is thinking', state: 'running' });
    }`, context);
  let seq = 0;
  return {
    server, bubbles, send: context.send, quick: () => context._resetTurnState(true), stop: () => { context.abortGeneration({ silent: true }); return server.stops.at(-1); },
    resync: () => { context._resyncDelivery("reconcile"); return settled(); },
    frame(type, turn, data) {
      seq += 1;
      store.handleSocketMessage({ type, seq, data: { ...data, ...(turn ? { turn_id: turn } : {}), seq } });
    },
    running: () => context._isGenerating, phases: () => bubbles.map((b) => b.phase),
    tools: (at) => Array.from(bubbles[at].doc.parts).filter((p) => p.type === "tool").map((p) => p.name),
  };
}
const LOOK = { tool_name: "file_list", tool_call_id: "c1" };
const FOUND = { ...LOOK, result: "note.md", state: "done" };

test("the abort reply shows the history warning and the memory notice", async () => {
  for (const ok of [true, false]) {
    const shown = [], noop = () => {};
    const body = { ok, warning: "history warning", memory_notice: "replay.memory_failed" };
    const context = {
      inputEl: { value: "/abort", style: {} }, pendingText: "", pendingUploads: [], chatSessionId: "chat",
      _memoryChoiceHolds: noop, sendLiveYolo: noop, hideSlashMenu: noop, syncSendButtonForDraft: noop,
      _appendSent: noop, _paintStop: () => noop, _releaseHitlComposer: noop, activeStream: null,
      forceEndTurn: noop, ti: String, showToast: (text, kind) => shown.push([text, kind]),
      kazmaT: (key, fallback) => key === body.memory_notice ? "memory warning" : fallback,
      fetch: async () => ({ ok: true, json: async () => body }),
    };
    context.window = context;
    vm.runInNewContext(["_cmdHead", "isAbortCommand", "sendMessage"].map(name => declared(chat, name)).join("\n")
      + "\nsendMessage();", context);
    await settled();
    assert.deepEqual(shown.slice(1), [["history warning", "warning"], ["memory warning", "warning"]]);
  }
});

/** CI's order: the tool's result reaches the page after Stop, before its answer. */
async function resultAfterStop(source) {
  const p = page(source);
  p.send();
  p.frame("tool_call", "t1", LOOK);
  const stop = p.stop();
  assert.deepEqual(p.phases(), ["stopping"]);
  p.frame("tool_result", "t1", FOUND);
  p.frame("done", "t1", { content: "", duration_ms: 250 });
  stop.answer({ cancelled: true, stopped: true, turn_id: "t1" });
  await settled();
  return p;
}

test("a stop settles when a frame of the turn comes before its answer", async () => {
  const p = await resultAfterStop();
  assert.deepEqual(p.phases(), ["cancelled"]);
  assert.deepEqual(p.tools(0), ["file_list"], "what the turn did is kept");
});

test("control: with the frame's name dropped and the document compared, it said Stopping for ever", async () => {
  const old = chat.replace("turn_id: step.turn_id || _liveTurnId", "turn_id: _liveTurnId")
    .replace("(id !== 'live' || open)", "(id !== 'live' || _docs[id] === held)");
  assert.deepEqual((await resultAfterStop(old)).phases(), ["stopping"]);
});

test("a stop pressed before the turn's first frame settles", async () => {
  const stopped = { cancelled: true, stopped: true, turn_id: "t1" };
  for (const [turn, answer, phase] of [["t1", stopped, "cancelled"], ["", stopped, "cancelled"],
    ["t1", { cancelled: false }, "working"]]) {
    const p = page();
    p.send();
    const stop = p.stop();
    p.frame("tool_call", turn, LOOK); // names the turn, or is a step nobody named
    stop.answer(answer);
    await settled();
    assert.deepEqual(p.phases(), [phase], turn);
  }
});

test("a stopped turn's late step does not go into the next message", async () => {
  for (const [first, late] of [["tool_call", "tool_result"], ["tool_start", "tool_completed"]]) {
    const p = page();
    p.send();
    p.frame(first, "t1", LOOK);
    p.stop().answer({ cancelled: true, stopped: true, turn_id: "t1" });
    await settled();
    p.send();
    p.frame(late, "t1", FOUND);
    assert.deepEqual([p.tools(0), p.tools(1)], [["file_list"], []], first);
  }
});

test("the next message, sent before the answer, leaves the stopped turn stopped", async () => {
  const p = page();
  p.send();
  const stop = p.stop();
  p.send();
  stop.answer({ cancelled: true, stopped: true, turn_id: "t1" });
  await settled();
  p.frame("tool_call", "t2", LOOK);
  assert.deepEqual(p.phases(), ["cancelled", "working"]);
  assert.deepEqual([p.tools(0), p.tools(1)], [[], ["file_list"]]);
});

test("a stop whose answer is lost is read from the stored turn", async () => {
  const p = page();
  const row = { role: "assistant", content: "", turn_id: "t1", rev: 2 };
  p.send();
  p.frame("tool_call", "t1", LOOK);
  p.server.rows = [{ ...row, open: true }];
  await p.resync(); // the page's own read, while the turn ran
  const stop = p.stop();
  Object.assign(p.server, { status: {}, rows: [{ ...row, stopped: true, rev: 3 }] });
  stop.lose(new Error("offline"));
  await settled();
  await settled();
  assert.deepEqual(p.phases(), ["cancelled"]);
});

// A tool's frame, and a word: each names the turn, so the page stopped listening to it.
const SPOKE = [["tool_call", LOOK], ["token", { content: "Done." }]];

test("a stop that comes after the turn ended shows its answer", async () => {
  for (const [type, data] of SPOKE) {
    const p = page();
    const row = { role: "assistant", content: "Done.", turn_id: "t1", rev: 3 };
    p.send();
    p.frame(type, "t1", data);
    p.server.rows = [{ ...row, open: true }];
    await p.resync(); // its last words, read just before it closed
    const stop = p.stop();
    Object.assign(p.server, { status: {}, rows: [row] });
    stop.answer({ cancelled: false });
    await settled();
    await settled();
    assert.deepEqual(p.phases(), ["completed"], type);
  }
});

test("a turn somebody else owns goes on, and its end is shown", async () => {
  for (const [type, data] of SPOKE) {
    const p = page();
    p.send();
    p.frame(type, "t1", data);
    p.stop().answer({ cancelled: false, refused: true });
    await settled();
    assert.deepEqual(p.phases(), ["working"], type);
    p.frame("done", "t1", { content: "Done." });
    assert.deepEqual(p.phases(), ["completed"], type);
  }
});

test("a turn that ends as the next message replaces it says so, and ends nothing else", async () => {
  const p = page();
  p.send();
  p.frame("token", "t1", { content: "Do" });
  p.stop().answer({ cancelled: false }); // its run is over, its last words are being saved
  await settled();
  p.send();
  p.frame("tool_call", "t2", LOOK);
  p.frame("status", "t1", { status: "idle" });
  p.frame("done", "t1", { content: "Done." });
  assert.deepEqual(p.phases(), ["completed", "working"]);
  assert.equal(p.running(), true, "the new turn keeps its Stop");
});

test("a quick command (/yolo) while a turn runs leaves it its end and its Stop", async () => {
  const p = page();
  p.send();
  p.frame("tool_call", "t1", LOOK);
  p.quick();
  p.frame("done", "t1", { content: "Done." });
  assert.deepEqual([p.phases(), p.running()], [["completed"], false]);
});

test("a second stop does not undo the first", async () => {
  for (const order of [[0, 1], [1, 0]]) {
    const p = page();
    p.send();
    p.frame("tool_call", "t1", LOOK);
    const answers = [p.stop(), p.stop()];
    const bodies = [{ cancelled: true, stopped: true, turn_id: "t1" }, { cancelled: false }];
    for (const at of order) { answers[at].answer(bodies[at]); await settled(); }
    assert.deepEqual(p.phases(), ["cancelled"], String(order));
  }
});

test("the last turn's late end does not take the new turn's place", async () => {
  const p = page();
  p.send();
  p.frame("done", "t1", { content: "Kuwait City." });
  p.send();
  p.frame("turn_complete", "t1", { content: "Kuwait City." });
  const stop = p.stop();
  assert.deepEqual(p.phases(), ["completed", "stopping"]);
  p.frame("tool_call", "t2", LOOK);
  stop.answer({ cancelled: true, stopped: true, turn_id: "t2" });
  await settled();
  assert.deepEqual(p.phases(), ["completed", "cancelled"]);
  assert.deepEqual([p.tools(0), p.tools(1)], [[], ["file_list"]]);
});
