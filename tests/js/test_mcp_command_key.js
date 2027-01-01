"use strict";
const assert = require("node:assert/strict"), vm = require("node:vm"), fs = require("node:fs");
const calls = [], dialog = [];
const page = {
    URLSearchParams, location: { reload() {} }, showToast() {},
    async fetch(url, options) {
        calls.push([url, options.body]);
        return { json: async () => options.body ? { status: "ok" } : { command_key: "shape" } };
    },
    async kazmaConfirm(options) { dialog.push(options); return dialog.length > 1; },
};
page.window = page;
for (const script of ["mcp", "settings_integrations"]) {
    vm.runInNewContext(fs.readFileSync("kazma-ui/kazma_ui/static/js/" + script + ".js", "utf8"), page);
}
(async () => {
    const settings = page.KazmaSettingsMixins.integrations();
    settings.mcpServers = [{ name: "a", transport: "stdio", command: ["runner", "--api-key=****"] }];
    await settings.testMcpServer("a");
    assert.equal(settings.showMcpModal, true);
    assert.equal(calls.length, 1);
    await settings.testMcpServer("a");
    await page.mcpApp().startServer("a");
    assert.equal(dialog.length, 3);
    for (const index of [2, 4]) {
        assert.deepEqual(calls[index], ["/api/mcp/servers/a/start", '{"command_key":"shape"}']);
    }
})().catch(error => { console.error(error); process.exitCode = 1; });
