/**
 * Settings, Voice: the box of the speech key shows the key of the service
 * that is chosen, and a typed key is never sent again with the next one.
 * Run: node --test tests/js/test_speech_key_belongs_to_one_service.js
 */
"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const WEB = path.join(__dirname, "..", "..", "kazma-ui", "kazma_ui");
const MASK = "********";

/** The page's Voice form over a server that keeps a key for each service. */
function page() {
  const server = { keys: {}, sent: [], models: [], hold: null, refuse: false };
  const sb = { console, setTimeout, addEventListener() {}, document: { getElementById: () => null }, showToast() {}, fetch: async (url, asked) => {
    if (url !== "/api/settings/voice") return { ok: true, json: async () => ({ models: [] }) };
    const form = JSON.parse(asked.body);
    if (form.stt_key_for) {
      assert.equal(form.stt_provider, undefined);
      form.stt_provider = form.stt_key_for[0];
    }
    server.sent.push([form.stt_provider, form.stt_api_key]);
    if (form.stt_api_key && form.stt_api_key !== MASK && form.stt_provider !== server.keyless) server.keys[form.stt_provider] = form.stt_api_key;
    const shown = server.keys[form.stt_provider] ? MASK : "";
    if (server.hold) await server.hold;
    if (server.refuse) return { ok: false, status: 503, json: async () => ({ error: "not saved" }) };
    return { ok: true, status: 200, json: async () => ({ ...initial, status: "ok", stt_provider: form.stt_provider, stt_api_key: shown }) };
  } };
  sb.window = sb;
  sb.kazmaErrorText = (body, other) => other;
  sb.kazmaT = (key, words) => words;
  vm.createContext(sb);
  for (const file of ["auth-guard.js", "settings_core.js", "settings_integrations.js", "settings.js"])
    vm.runInContext(fs.readFileSync(path.join(WEB, "static", "js", file), "utf8"), sb);
  const form = sb.settingsApp();
  const initial = form.voiceSaved = { ...form.voiceForm };
  form.loadSttModels = async () => { server.models.push(form.voiceForm.stt_provider); };
  const settle = () => new Promise((done) => setTimeout(done, 0));
  return { form, server, settle };
}

test("the select of the service uses the page's own handler", () => {
  const html = fs.readFileSync(path.join(WEB, "templates", "settings.html"), "utf8");
  assert.match(html, /id="f-voice-form-stt-provider"[^>]*@change="onSttProviderChange\(\)"/);
});

test("a typed key is saved once, for the service it was typed for", async () => {
  const { form, server, settle } = page();
  form.voiceForm.stt_api_key = "typed-for-openai";
  await form.saveVoiceSettings("stt_api_key");
  assert.equal(form.voiceForm.stt_api_key, MASK);
  form.voiceForm.stt_provider = "groq";
  form.onSttProviderChange();
  await settle();
  assert.equal(form.voiceForm.stt_api_key, "", "Groq has no key of its own");
  form.voiceForm.stt_provider = "openai";
  form.onSttProviderChange();
  await settle();
  assert.equal(form.voiceForm.stt_api_key, MASK, "OpenAI's key is there again");
  assert.deepEqual(server.sent, [["openai", "typed-for-openai"], ["groq", undefined], ["openai", undefined]]);
  assert.deepEqual(server.keys, { openai: "typed-for-openai" });
  assert.deepEqual(server.models, ["groq", "openai"], "the models of the service chosen now");
});

test("a key typed for a service that takes none does not stay in the box", async () => {
  const { form, server } = page();
  server.keyless = "faster-whisper";
  form.voiceSaved.stt_provider = form.voiceForm.stt_provider = "faster-whisper";
  form.voiceForm.stt_api_key = "typed-here";
  await form.saveVoiceSettings("stt_api_key");
  assert.equal(form.voiceForm.stt_api_key, "");
});

test("a key typed while the service is being saved is not wiped", async () => {
  const { form, server, settle } = page();
  let answer;
  server.hold = new Promise((done) => { answer = done; });
  form.voiceForm.stt_provider = "groq";
  form.onSttProviderChange();
  form.voiceForm.stt_api_key = "typed-for-gr";
  answer();
  await settle();
  assert.equal(form.voiceForm.stt_api_key, "typed-for-gr");
});

test("the answer for the last service does not fill the box of the next one", async () => {
  const { form, server, settle } = page();
  server.keys.groq = "saved-for-groq";
  let answer;
  server.hold = new Promise((done) => { answer = done; });
  form.voiceForm.stt_provider = "groq";
  form.onSttProviderChange();
  form.voiceForm.stt_provider = "cohere";
  form.onSttProviderChange();
  server.hold = null;
  answer();
  await settle();
  assert.equal(form.voiceForm.stt_api_key, "", "Cohere has no key");
});

test("a refused save restores the stored key mask and does not resubmit the typed key", async () => {
  const { form, server } = page();
  server.refuse = true;
  form.voiceSaved.stt_api_key = MASK;
  form.voiceForm.stt_api_key = "typed-for-openai";
  await form.saveVoiceSettings("stt_api_key");
  assert.equal(form.voiceForm.stt_api_key, MASK);
  assert.deepEqual(server.sent, [["openai", "typed-for-openai"]]);
});
