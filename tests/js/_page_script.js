/**
 * Runs a page's REAL scripts under bare node, for tests of its buttons.
 *
 * openPage(files, options) loads the shell's own save helper, then *files* from
 * static/js, with the catalog's own words in *lang*. Every request waits in
 * `sent` until the test answers it: `.reply(status, body)` as the route would,
 * `.lose()` (or status 0) when the connection is gone. So a test can click twice
 * while the first request runs, or answer an older request last.
 */
"use strict";

const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const UI = path.join(__dirname, "..", "..", "kazma-ui", "kazma_ui");

/** Every catalog entry, {key: {en, ar}}, read from i18n/catalog/*.py. */
const CATALOG = (() => {
  const text = "(?:\\s*\"(?:[^\"\\\\]|\\\\.)*\")+";
  const entry = new RegExp(`"([\\w.]+)":\\s*\\{((?:\\s*"(?:en|ar)":\\s*\\(?${text}\\s*\\)?,?)+)`, "g");
  const said = new RegExp(`"(en|ar)":\\s*\\(?(${text})`, "g");
  const words = {};
  const folder = path.join(UI, "i18n", "catalog");
  for (const name of fs.readdirSync(folder).filter((n) => n.endsWith(".py"))) {
    for (const [, key, body] of fs.readFileSync(path.join(folder, name), "utf8").matchAll(entry)) {
      words[key] = Object.fromEntries([...body.matchAll(said)].map(([, lang, parts]) => [lang,
        parts.match(/"(?:[^"\\]|\\.)*"/g).map((part) => JSON.parse(part)).join("")]));
    }
  }
  return words;
})();

/** The catalog's words for *key* in *lang*, {name} filled from *vars*. */
function word(lang, key, vars) {
  const known = CATALOG[key]?.[lang];
  if (!known) throw new Error(`the catalog has no ${lang} words for ${key}`);
  return Object.entries(vars || {}).reduce((text, [name, value]) => text.split(`{${name}}`).join(String(value)), known);
}

/** Lets every answered promise run on. */
async function settle() {
  for (let i = 0; i < 8; i += 1) await new Promise((resolve) => setImmediate(resolve));
}

function openPage(files, { lang = "en", globals = {} } = {}) {
  const page = { sent: [], toasts: [], asked: [], reloads: 0, confirms: true };
  const window = {
    console, URL, URLSearchParams, clearTimeout, clearInterval,
    setTimeout: (...args) => setTimeout(...args).unref(), // a failed test does not wait for the page's timers
    setInterval: (...args) => setInterval(...args).unref(),
    KAZMA_LANG: lang, location: { pathname: "/", search: "", href: "", reload() { page.reloads += 1; } },
    document: { documentElement: { lang }, getElementById: () => null,
      // The page of an admin (base.html's meta tag).
      querySelector: (sel) => (sel === 'meta[name="kazma-install-settings"]' ? { getAttribute: () => "1" } : null) },
    kazmaT: (key, english, vars) => (CATALOG[key] ? word(lang, key, vars) : english),
    showToast: (message, type) => { page.toasts.push([type, message]); },
    kazmaConfirm: async (options) => { page.asked.push(options); return page.confirms; },
    fetch: (url, init = {}) => new Promise((resolve, reject) => {
      page.sent.push({
        url: String(url),
        method: init.method || "GET",
        body: typeof init.body === "string" ? JSON.parse(init.body) : init.body,
        reply(status, body) {
          if (!status) return this.lose();
          resolve({ ok: status < 300, status, json: async () => JSON.parse(JSON.stringify(body)) });
          return settle();
        },
        lose() { reject(new TypeError("Failed to fetch")); return settle(); },
      });
    }),
    ...globals,
  };
  window.window = window;
  vm.createContext(window);
  for (const file of ["error_words.js", "auth-guard.js", ...files]) {
    vm.runInContext(fs.readFileSync(path.join(UI, "static", "js", file), "utf8"), window, { filename: file });
  }
  const last = () => page.sent.at(-1);
  const lastSent = () => [last().url, last().method, last().body];
  return Object.assign(page, { window, last, lastSent, say: (key, vars) => word(lang, key, vars) });
}

module.exports = { openPage, settle };
