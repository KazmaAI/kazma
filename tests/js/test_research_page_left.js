'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { test } = require('node:test');
const vm = require('node:vm');
const source = fs.readFileSync(path.join(__dirname, '../../kazma-ui/kazma_ui/static/js/research.js'), 'utf8');

for (const mode of ['missing lists', 'removed', 'revisited', 'open']) {
  test('research responses when the page is ' + mode, async () => {
    const boxes = new Map();
    function box(id) {
      if (!boxes.has(id)) boxes.set(id, {
        style: {}, innerHTML: '', value: id, options: [],
        appendChild(option) { this.options.push(option); }, scrollIntoView() {},
      });
      return boxes.get(id);
    }
    const pending = [];
    const notices = [];
    const window = { KazmaStream: { toast: message => notices.push(message) } };
    const document = {
      readyState: 'loading', addEventListener() {}, getElementById: box, createElement: () => ({}),
    };
    vm.runInNewContext(source, {
      window, document, KazmaStream: window.KazmaStream,
      fetch: url => new Promise(resolve => pending.push(() => {
        const task = { id: 'one', prompt: 'Test run', aggregated_output: 'Answer' };
        const data = url.endsWith('/compare') ? { error: 'Comparison unavailable' }
          : { tasks: [task], sessions: [], papers: [], task };
        resolve({ ok: true, json: async () => data });
      })),
    });
    const page = window.KazmaResearch;
    page.load();
    page.loadArchived();
    if (mode === 'missing lists') {
      assert.equal(pending.length, 6);
      document.getElementById = () => null;
      pending.forEach(reply => reply());
      await new Promise(resolve => setImmediate(resolve));
      page.search({ target: { value: '' } });
      page.searchArchived({ target: { value: '' } });
      return;
    }
    page.viewDetail('one');
    page.compare();
    assert.equal(pending.length, 8);
    const output = box('research-detail-output');
    const loading = output.textContent;
    if (mode !== 'open') {
      page.destroy();
      boxes.clear();
      if (mode === 'removed') document.getElementById = () => null;
    }
    pending.forEach(reply => reply());
    await new Promise(resolve => setImmediate(resolve));
    assert.deepEqual(notices, []);
    if (mode === 'open') {
      assert.match(box('research-list').innerHTML, /Test run/);
      assert.match(box('research-archived-list').innerHTML, /Test run/);
      assert.equal(box('research-cmp-a').options[0].value, 'one');
      assert.match(box('research-cmp-result').innerHTML, /Comparison unavailable/);
      assert.equal(output.textContent, 'Answer');
    } else {
      assert.equal(output.textContent, loading);
      assert.equal(box('research-list').innerHTML, '');
      assert.equal(box('research-archived-list').innerHTML, '');
      assert.equal(box('research-cmp-a').options.length, 0);
      assert.equal(box('research-cmp-result').innerHTML, '');
      assert.equal(box('research-detail-output').textContent, undefined);
    }
  });
}

test('a failed action is said after the page was left, and nothing is loaded or drawn', async () => {
  const notices = [];
  const asked = [];
  const window = { KazmaStream: { toast: message => notices.push(message) } };
  vm.runInNewContext(source, {
    window, KazmaStream: window.KazmaStream,
    document: { readyState: 'loading', addEventListener() {}, getElementById: () => null, createElement: () => ({}) },
    fetch: url => { asked.push(url); return Promise.resolve({ ok: true, json: async () => ({ error: 'No room left' }) }); },
  });
  const page = window.KazmaResearch;
  for (const act of ['archive', 'restore', 'resumeSession']) {
    page[act]('one');
    page.destroy();
    await new Promise(resolve => setImmediate(resolve));
  }
  assert.equal(asked.length, 3);
  assert.equal(notices.length, 3);
  for (const said of notices) assert.match(said, /No room left/);
});
