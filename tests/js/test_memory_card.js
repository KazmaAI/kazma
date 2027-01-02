// Two copies of Settings, with the real template bindings and one saved configuration.
"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const ui = path.join(__dirname, "../../kazma-ui/kazma_ui");
const html = fs.readFileSync(path.join(ui, "templates/settings.html"), "utf8");
const card = html.split('id="memory-kb-merge-section"')[1].split('id="memory-backends-section"')[0];
const endpoint = "/api/settings/memory/merge-kb";
const saved = { merge_knowledge_into_chat: true, smart_search: false, explain_recall: true,
    share_local_and_cloud: false, max_pages: 50, page_ceiling: 10000 };
const writes = [];
let reads = 0, offline = false, refuse = false, unreadable = false, lost = false;

function tab(lang = "en") {
    const toasts = [];
    const page = { console, URLSearchParams, location: { search: "" }, addEventListener() {},
        document: { documentElement: { lang }, getElementById: () => null },
        showToast: (msg, type) => toasts.push(type),
        async fetch(url, options = {}) {
            if (url !== endpoint) return { ok: false };
            if (options.method === "PUT") {
                const patch = JSON.parse(options.body);
                writes.push(patch);
                if (refuse) return { ok: true, json: async () => ({ ok: false }) };
                Object.assign(saved, patch);
                if (lost) throw new TypeError("Failed to fetch");
                if (unreadable) return { ok: false, status: 503, json: async () => ({ ok: false, saved: true }) };
            } else {
                reads++;
                if (offline) return { ok: false, status: 503 };
            }
            return { ok: true, json: async () => ({ ok: true, ...saved }) };
        } };
    page.window = page;
    vm.createContext(page);
    for (const file of ["auth-guard.js", "settings_core.js", "settings_agent.js", "settings.js"]) {
        vm.runInContext(fs.readFileSync(path.join(ui, "static/js", file), "utf8"), page, { filename: file });
    }
    const app = page.settingsApp();
    app.onTabChange = app._loadSecondarySettings = async () => {};
    const run = (expression, $event) => vm.runInNewContext("with (app) { " + expression + " }", { app, $event });
    const model = id => card.match(new RegExp('id="' + id + '"[^>]*x-model(?:\\.number)?="([^"]+)"'))[1];
    function change(id, value) {
        run(model(id) + " = " + JSON.stringify(value));
        const action = id === "knowledge-max-pages" ? card.match(/@submit\.prevent="([^"]+)"/)
            : card.match(new RegExp('id="' + id + '"[^>]*@change="([^"]+)"'));
        return run(action[1]);
    }
    return { app, change, run, value: id => run(model(id)), toasts };
}

(async () => {
    const a = tab(), b = tab();
    await Promise.all([a.app.init(), b.app.init()]);
    await a.change("mem-merge-kb", false);
    await b.change("mem-explain-recall", false);
    assert.equal(saved.merge_knowledge_into_chat, false, "the older tab re-enabled Knowledge");
    assert.deepEqual(writes, [{ merge_knowledge_into_chat: false }, { explain_recall: false }]);
    assert.equal(b.value("mem-merge-kb"), false, "refresh the other switches from the reply");
    await b.change("mem-smart-search", true);
    assert.deepEqual(writes.at(-1), { smart_search: true });
    await b.change("knowledge-max-pages", 23);
    assert.deepEqual(writes.at(-1), { max_pages: 23 });
    await a.change("knowledge-max-pages", 50);
    assert.equal(writes.length, 4, "an unchanged limit in a stale tab must not be submitted");

    for (const value of [true, false]) {
        await b.change("mem-share-local-cloud", value);
        assert.deepEqual(writes.at(-1), { share_local_and_cloud: value });
        assert.equal(b.toasts.at(-1), "success");
        for (const lang of ["en", "ar"]) {
            const reload = tab(lang);
            await reload.app.init();
            assert.equal(reload.value("mem-share-local-cloud"), value);
        }
    }
    refuse = true;
    await b.change("mem-share-local-cloud", true);
    assert.equal(b.value("mem-share-local-cloud"), false);
    assert.equal(b.toasts.at(-1), "error");
    await b.change("mem-smart-search", false);
    assert.equal(b.value("mem-smart-search"), true);
    await b.change("knowledge-max-pages", 17);
    assert.equal(b.value("knowledge-max-pages"), 23);
    assert.deepEqual(b.toasts.slice(-2), ["error", "error"]);
    refuse = false;

    offline = true;
    const c = tab();
    await c.app.init();
    const group = card.match(/<fieldset[^>]*>/)[0];
    const visible = () => c.run(group.match(/x-show="([^"]+)"/)[1]);
    const disabled = () => c.run(group.match(/:disabled="([^"]+)"/)[1]);
    assert.equal(visible(), false);
    assert.equal(disabled(), true);
    assert.match(card, /settings.memory_kb_load_failed/);
    const before = writes.length;
    await c.change("mem-merge-kb", true);
    await c.change("knowledge-max-pages", 7);
    assert.equal(writes.length, before);
    offline = false;
    const previous = reads;
    await c.run(card.match(/@click="([^"]+)"/)[1]);
    assert.equal(reads, previous + 1);
    assert.equal(visible(), true);
    assert.equal(disabled(), false);
    assert.equal(c.value("mem-merge-kb"), false);
    assert.equal(c.value("knowledge-max-pages"), 23);
    await c.change("mem-explain-recall", true);
    assert.deepEqual(writes.at(-1), { explain_recall: true });
    assert.equal(c.toasts.at(-1), "success");
    c.app.memoryKb.max_pages = 77;
    const pending = c.change("mem-smart-search", false);
    let stopped = 0;
    const click = () => c.run(group.match(/@click\.capture="([^"]+)"/)[1], { preventDefault: () => stopped++ });
    click();
    assert.deepEqual([stopped, disabled()], [1, false], "a click waits, and the keyboard keeps its place");
    await pending;
    click();
    assert.equal(stopped, 1);
    assert.deepEqual(writes.at(-1), { smart_search: false });
    assert.equal(c.value("knowledge-max-pages"), 77);
    assert.equal(saved.max_pages, 23);
    const typing = c.change("knowledge-max-pages", 7);
    c.app.memoryKb.max_pages = 75;
    await typing;
    assert.deepEqual([saved.max_pages, c.value("knowledge-max-pages")], [7, 75], "typed on during the save");
    lost = true;
    await c.change("mem-merge-kb", true);
    assert.equal(visible(), false, "with no answer, the old value is not shown as the saved one");
    assert.equal(c.toasts.at(-1), "error");
    lost = false;
    await c.app.loadMemoryKbMerge();
    assert.equal(c.value("mem-merge-kb"), true);
    unreadable = true;
    await c.change("mem-smart-search", true);
    assert.equal(visible(), false, "a committed write with no readback requires a fresh load");
    assert.equal(c.toasts.at(-1), "success", "it was saved, and says so");
    c.app._fetch = async () => ({ merge_knowledge_into_chat: true });
    await c.app.loadMemoryKbMerge();
    assert.equal(visible(), false, "a partial answer cannot authorize a save");
})();
