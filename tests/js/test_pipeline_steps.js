const assert = require("node:assert/strict");
const vm = require("node:vm");
const source = require("node:fs").readFileSync(
  require("node:path").join(__dirname, "../../kazma-ui/kazma_ui/static/js/swarm.js"), "utf8");
const element = tag => ({
  tag, style: {}, dataset: {}, children: [], setAttribute() {}, addEventListener() {},
  appendChild(child) { this.children.push(child); },
  set innerHTML(value) { this.children = []; },
});
const container = element("div");
const requests = {}, panel = {style:{}}, run = {};
let oldest;
const context = {
  document: {createElement: element, createTextNode: String},
  window: {KAZMA_WORKERS: [{name:"a"}, {name:"quiet", enabled:false}, {name:"b"}]},
  $: id => ({"pipeline-steps-container":container, "pipeline-prompt":{value:"Work"},
             "pipeline-validation-status":panel, "btn-pipeline-run":run})[id],
  icon: String, t: String, workerLabel: String, esc: String, console, setInterval() {}, clearInterval() {},
  updateMetrics() {}, updateBreakerBadges() {}, updateSwarmControls() {},
  fetch(url, options) {
    if (options) requests[url] = JSON.parse(options.body);
    if (options) return new Promise(resolve => { oldest ||= resolve; });
    return Promise.resolve({ok:true, json:() => ({nodes:[{worker_name:""}, {worker_name:""}]})});
  }
};
vm.runInNewContext(source.slice(source.indexOf("  var pipelineStages"), source.indexOf("  function addPipelineTerminalLine")), context);
context.updatePipelineDiagram = () => {}; context.loadPipelineExample();
setImmediate(() => {
  context.addPipelineStage();
  const selects = container.children.map(card => card.children.find(c => c.tag === "select")); assert.equal(selects.length, 3);
  context.showError = text => { context.refusal = text; };
  context.dispatchVisualPipeline();
  assert.match(context.refusal, /swarm.pipeline_choose/);
  assert.equal(requests["/api/swarm/dispatch"], undefined);
  assert.deepEqual(requests["/api/pipelines/validate"].nodes.map(n => n.worker_name), ["", "", ""]);
  selects.forEach((select, i) => {
    const selected = select.children.find(c => c.selected) || select.children[0];
    assert.equal(selected.value, context.pipelineStages[i].worker);
    assert.equal(selected.textContent, "swarm.choose_worker");
    assert(!select.children.some(c => c.value === "quiet" && !c.disabled));
    select.value = select.children.find(c => c.value === ["b", "a", "b"][i]).value;
    select.onchange();
  });
  assert(selects.every(s => s.children[0].selected && s.children[0].value === ""));
  context.dispatchVisualPipeline();
  const shown = selects.map(s => s.value);
  assert.deepEqual(requests["/api/pipelines/validate"].nodes.map(n => n.worker_name), shown);
  assert.deepEqual(requests["/api/swarm/dispatch"].workers, shown);
  const fetch = context.fetch;
  context.fetch = (url, options) => options ? fetch(url, options) : Promise.resolve({ok:true, json:() => ({})});
  context.loadPipelineExample();
  setImmediate(() => {
    assert.deepEqual(Array.from(context.pipelineStages, s => s.worker), ["", "", ""]);
    assert.deepEqual(requests["/api/pipelines/validate"].nodes.map(n => n.worker_name), ["", "", ""]);
    oldest({ok:true, json:async () => ({valid:true})});
    setImmediate(() => assert.equal(panel.innerHTML, undefined));
    context.pipelineStages[0].worker = "a";
    context.pipelineInterval = run.disabled = true;
    assert(context.renderPipelineStages() || run.disabled, "a run is going");
    context.window.KAZMA_WORKERS = [];
    context.pipelineInterval = null;
    assert(context.renderPipelineStages() || run.disabled);
    assert.equal(context.pipelineStages[0].worker, "");
    assert.equal(panel.textContent, "swarm.pipeline_no_workers");
    vm.runInNewContext(source.slice(source.indexOf("  function refreshStatus()"), source.indexOf("  function updateSwarmControls")), context);
    context.window.kazmaGetJson = async () => ({workers:[{name:"added"}]});
    context.refreshStatus();
    const again = card => context.refreshStatus() || setImmediate(() => assert.equal(container.children[0], card));
    setImmediate(() => again(container.children[0], assert(!run.disabled && container.children[0].children[2].children[1].value === "added")));
  });
});
