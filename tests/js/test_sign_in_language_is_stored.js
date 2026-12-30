/**
 * The language switch of the pages before sign-in reads the cookies back
 * between writing them and loading the page again. A write returns before
 * the browser has stored the cookie; a read waits for it. Without the read
 * the reload could reach the server first and come back in the old language.
 *
 * Run: node tests/js/test_sign_in_language_is_stored.js
 */
'use strict';
const assert = require('assert');

function press(keeps) {
    const did = [], jar = [];
    global.window = {
        sessionStorage: { setItem() {} }, localStorage: { setItem() {} },
        location: { protocol: 'https:', reload() { did.push('reload'); } },
    };
    global.document = {
        get cookie() { did.push('read'); return jar.join('; '); },
        set cookie(text) { did.push('write'); if (keeps) jar.push(text.split(';')[0]); },
    };
    const file = require.resolve('../../kazma-ui/kazma_ui/static/js/sign_in_language.js');
    delete require.cache[file];
    require(file);
    const warn = console.warn, said = [];
    console.warn = (text) => said.push(text);
    try { global.window.kazmaSignInLanguage.switchTo('ar', {}, false); } finally { console.warn = warn; }
    return { did, said };
}

const kept = press(true);
assert.deepStrictEqual(kept.did, ['write', 'write', 'read', 'reload']);
assert.deepStrictEqual(kept.said, []);

// Cookies refused: said, and the page still loads again, once.
const refused = press(false);
assert.deepStrictEqual(refused.did, ['write', 'write', 'read', 'reload']);
assert.strictEqual(refused.said.length, 1);
console.log('ok');
