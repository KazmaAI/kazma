// Exercise the template changes against one store shared between two tabs.
"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const read = file => fs.readFileSync(path.join(__dirname, "../../kazma-ui/kazma_ui", file), "utf8");
const tabHtml = read("templates/settings.html").split("tab === 'voice'")[1].split("<!-- Backup tab")[0];
const writes = [];
let saved, reads = 0, mode = "offline";
function tab() {
    const messages = [];
    const page = { console, AbortController, addEventListener() {}, document: { getElementById: () => null },
        setTimeout(abort, ms) { if (mode === "timeout" && ms === 8000) abort(); },
        showToast: (msg, kind) => messages.push([msg, kind]), kazmaErrorText: body => body.error,
        async fetch(url, opts = {}) {
            if (url !== "/api/settings/voice") return { ok: url.startsWith("/api/voice/"), json: async () => [] };
            if (opts.method === "PUT") {
                const patch = JSON.parse(opts.body);
                writes.push(patch);
                if (mode === "refused") return { ok: true, json: async () => ({ ok: false, error: "مرفوض" }) };
                Object.assign(saved, patch);
                if (["lost", "gone"].includes(mode)) throw new TypeError("lost");
            } else {
                reads++;
                if (["offline", "gone"].includes(mode)) return { ok: false, status: 503 };
                if (opts.signal?.aborted) throw new Error("AbortError");
                if (mode === "partial") return { ok: true, json: async () => ({ enabled: true }) };
            }
            return { ok: true, json: async () => ({ ...saved }) };
        } };
    page.window = page;
    vm.createContext(page);
    for (const file of ["auth-guard", "settings_core", "settings_hub", "settings_integrations", "settings"])
        vm.runInContext(read("static/js/" + file + ".js"), page);
    const app = page.settingsApp();
    const run = code => vm.runInNewContext("with (app) { " + code + " }", { app });
    function change(model, value) {
        run(model + " = " + JSON.stringify(value));
        return run(tabHtml.split('x-model="' + model + '"')[1].match(/@(?:change|click)="([^"]+)"/)[1]);
    }
    const group = () => tabHtml.match(/<fieldset[^>]*>/)[0];
    return { app, messages, change, retry: () => run(tabHtml.match(/@click="([^"]+)"/)[1]),
        state: () => ["x-show", ":disabled"].map(attr => run(group().split(attr + '="')[1].split('"')[0])) };
}

(async () => {
    const a = tab(), b = tab();
    saved = { ...a.app.voiceForm, stt_provider: "faster-whisper", stt_model: "small", stt_language: "ar" };
    await a.app._loadSecondarySettings();
    await a.change("voiceForm.enabled", true);
    assert.equal(writes.length, 0, "an unread form saved defaults");
    assert.match(tabHtml, /settings.voice_load_failed/);
    for (mode of ["timeout", "partial"]) {
        await a.retry();
        assert.deepEqual(a.state(), [false, true]);
    }
    mode = "ok";
    await Promise.all([a.retry(), b.app._loadSecondarySettings()]);
    assert.deepEqual(a.state(), [true, false]);
    assert.equal(a.app.voiceForm.stt_provider, "faster-whisper");
    assert.equal(a.app.sttLanguageType, "ar");
    await a.change("voiceForm.stt_provider", "groq");
    await b.change("voiceForm.cloud_when_local_unavailable", true);
    assert.deepEqual(writes, [{ stt_provider: "groq" }, { cloud_when_local_unavailable: true }]);
    assert.equal(b.app.voiceForm.stt_provider, "groq");
    b.app.voiceForm.stt_base_url = "https://half";
    const pending = b.change("voiceForm.enabled", true);
    b.app.voiceForm.stt_model = "half";
    await pending;
    assert.deepEqual(writes.at(-1), { enabled: true });
    assert.equal(b.app.voiceForm.stt_base_url, "https://half");
    assert.equal(b.app.voiceForm.stt_model, "half");
    mode = "refused";
    await b.change("sttLanguageType", "en");
    assert.equal(b.app.sttLanguageType, "ar");
    assert.match(b.messages.at(-1)[0], /مرفوض/);
    mode = "lost";
    const before = reads;
    await b.change("voiceForm.enabled", false);
    assert.equal(reads, before + 1);
    assert.equal(b.app.voiceForm.enabled, false);
    assert.equal(b.app.voiceForm.stt_model, "half");
    assert.match(b.messages.at(-1)[0], /unknown|whether/i);
    mode = "gone";
    await Promise.all([b.change("voiceForm.tts_reply", false), b.change("voiceForm.cloud_when_local_unavailable", false)]);
    mode = "ok";
    await b.retry();
    assert.equal(b.app.voiceForm.cloud_when_local_unavailable, true, "a change that was never sent looks saved");
    const typing = b.change("voiceForm.stt_model", "small-1");
    b.app.voiceForm.stt_model = "small-12";
    await typing;
    assert.deepEqual(writes.at(-1), { stt_model: "small-1" });
    assert.equal(b.app.voiceForm.stt_model, "small-12");
    const count = writes.length;
    await b.change("voiceForm.enabled", false);
    assert.equal(writes.length, count);
})();
