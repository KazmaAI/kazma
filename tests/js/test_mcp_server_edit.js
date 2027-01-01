"use strict";
const assert = require("node:assert/strict"), vm = require("node:vm"), fs = require("node:fs");
const errors = [];
const page = { URLSearchParams, showToast(message, type) { if (type === "error") errors.push(message); } };
page.window = page;
for (const script of ["mcp", "settings_integrations"]) {
    vm.runInNewContext(fs.readFileSync("kazma-ui/kazma_ui/static/js/" + script + ".js", "utf8"), page);
}
(async () => {
    const settings = page.KazmaSettingsMixins.integrations();
    settings.mcpServers = [{ name: "a", transport: "stdio", command: ["runner", "--api-key=****"],
        auth: { type: "env" }, trust: "trusted", working_dir: "D:\\work" }];

    // The change dialog keeps every argument whole, and a wrong box saves nothing.
    const saved = [];
    const command = ["C:\\my tools\\new\\", 'say "hi"', "one\n\ttwo\\\\three", "--api-key=****"];
    page.kazmaSave = async (url, options) => { saved.push(JSON.parse(options.body)); return {}; };
    settings._fetch = () => {};
    settings._loadList = async (list, request, done) => done(true);
    settings.openAddMcpServer();
    settings.newMcpServer = { name: "a", command: "runner", env: "{wrong" };
    await settings.saveMcpServer();
    assert.equal(saved.length, 0);
    assert.match(errors.pop(), /Invalid JSON/);
    settings.showMcpModal = false;
    settings.mcpServers[0].template = command;
    settings.$root = { dataset: { xQuery: "tab=mcp&edit=a" } };
    await settings.loadMcpServers();
    assert.equal(settings.showMcpModal, true);
    settings.newMcpServer.env = "{wrong";
    await settings.saveMcpServer();
    assert.equal(saved.length, 0);
    assert.match(errors[0], /Invalid JSON/);
    assert.equal(settings.showMcpModal, true);
    settings.newMcpServer.env = '{"A_KEY": "x"}';
    await settings.saveMcpServer();
    assert.deepEqual(saved[0], { name: "a", transport: "stdio", command, env: { A_KEY: "x" },
        auth: { type: "env" }, trust: "trusted", working_dir: "D:\\work" });
    assert.equal(settings.showMcpModal, false);
    page.kazmaSave = async () => ({name: "a", error: "did not start"});
    await settings.saveMcpServer();
    assert.equal(errors.pop(), "did not start");
    settings.openAddMcpServer();
    assert.equal(settings.editingMcp, false);

    // A path typed as Windows writes it is saved as typed, and a number is an argument too.
    assert.equal(page.parseCommand('C:\\new\\run.exe "D:\\my files\\x" a\\ b').join("|"), "C:\\new\\run.exe|D:\\my files\\x|a b");
    settings.mcpServers[0].template = ["runner", 8080];
    settings.changeMcpServer("a");
    assert.equal(settings.newMcpServer.command, '"runner" "8080"');

    const templates = "kazma-ui/kazma_ui/templates/";
    const settingsPage = fs.readFileSync(templates + "settings.html", "utf8");
    for (const part of [`x-show="s.transport === 'stdio'" x-cloak @click="changeMcpServer(s.name)"`, "/static/js/mcp.js?",
        '<textarea id="f-new-mcp-server-command"', ':readonly="editingMcp"', '@click="newMcpServer.auth = {}"']) assert.ok(settingsPage.includes(part), part);
    assert.ok(fs.readFileSync(templates + "mcp.html", "utf8").includes(
        "/settings?tab=mcp&amp;edit={{ server.name|urlencode }}"));
})().catch(error => { console.error(error); process.exitCode = 1; });
