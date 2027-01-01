// A failed fetch keeps its own error while the guard checks the sign-in gate.
"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const dir = path.join(__dirname, "../../kazma-ui/kazma_ui/static/js");
const source = fs.readFileSync(path.join(dir, "auth-guard.js"), "utf8");
const tick = () => new Promise(resolve => setImmediate(resolve));

async function check(lang) {
    const location = new URL("https://kazma.test/chat");
    const probes = [], notices = [];
    let now = 0, failure, answer;
    const window = {
        location,
        KazmaSpaceScope: require(path.join(dir, "space_scope.js")),
        t: key => lang + "/" + key,
        showToast: (...args) => notices.push(args),
        fetch(input, init) {
            if (input === "/api/auth/status") {
                probes.push(init);
                return answer();
            }
            return failure ? Promise.reject(failure) : Promise.resolve({status: 200});
        },
    };
    vm.runInNewContext(source, {window, location, URL, TypeError, Date: {now: () => now}});
    const guarded = window.fetch;
    window.fetch = () => { throw Error("probe re-entered the wrapper"); };
    const local = "/api/items";
    assert.equal((await guarded(local)).status, 200);
    async function rejected(input, error = new TypeError("Failed to fetch")) {
        failure = error;
        let caught;
        guarded(input).catch(e => { caught = e; });
        await tick(); // Even with the probe pending, the caller has its own error.
        assert.equal(caught, error);
    }
    await rejected(local, Object.assign(new Error(), {name: "AbortError"}));
    await rejected(local, new Error("other"));
    await rejected("//other.test/api/items");
    await rejected(new URL("https://kazma.test:8443/api/items"));
    await rejected({url: "https://other.test/"});
    assert.equal(probes.length, 0);

    answer = () => Promise.resolve({type: "basic", status: 200});
    await rejected(local);
    assert.equal(probes.length, 1, "same-origin TypeError must check status");
    assert.equal(probes[0].redirect, "manual");
    now = 29999;
    await rejected(local);
    assert.equal(probes.length, 1);
    now = 30000;
    answer = () => Promise.reject(new TypeError("offline"));
    await rejected(new URL(local, location));
    assert.equal(probes.length, 2);
    assert.deepEqual(notices, []);

    now += 30000;
    let finish;
    answer = () => new Promise(resolve => { finish = resolve; });
    await rejected({url: location.href});
    await rejected(local);
    assert.equal(probes.length, 3);
    assert.deepEqual(notices, []);
    finish({type: "opaqueredirect"});
    await tick();
    now += 30000;
    answer = () => Promise.resolve({type: "opaqueredirect"});
    await rejected(local);
    assert.deepEqual(notices, [[lang + "/auth.gate_expired", "warning", 0]]);
    assert.equal(location.href, "https://kazma.test/chat");
}

Promise.all(["en", "ar"].map(check)).catch(error => {
    console.error(error);
    process.exitCode = 1;
});
