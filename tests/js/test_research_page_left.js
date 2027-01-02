'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { test } = require('node:test');
const vm = require('node:vm');
const source = ['search_fold.js', 'research.js'].map(file =>
  fs.readFileSync(path.join(__dirname, '../../kazma-ui/kazma_ui/static/js', file), 'utf8')).join('\n');

for (const mode of ['missing lists', 'removed', 'revisited', 'open']) {
  test('research responses when the page is ' + mode, async () => {
    const { page, box, document, requests, notices, clear } = visit();
    const task = { id: 'one', prompt: 'Test run', aggregated_output: 'Answer' };
    const answer = () => Promise.all(requests.map(r => r.reply(r.url.endsWith('/compare')
      ? { error: 'Comparison unavailable' } : { tasks: [task], sessions: [], papers: [], task })));
    page.load();
    page.loadArchived();
    if (mode === 'missing lists') {
      assert.equal(requests.length, 6);
      document.getElementById = () => null;
      await answer();
      page.search({ target: { value: '' } });
      page.searchArchived({ target: { value: '' } });
      return;
    }
    page.viewDetail('one');
    page.compare();
    assert.equal(requests.length, 8);
    const output = box('research-detail-output');
    const loading = output.textContent;
    if (mode !== 'open') {
      page.destroy();
      clear();
      if (mode === 'removed') document.getElementById = () => null;
    }
    await answer();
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
  const { page, requests, notices, document } = visit();
  document.getElementById = () => null;
  for (const act of ['archive', 'restore', 'resumeSession']) {
    page[act]('one');
    page.destroy();
    await requests.at(-1).reply({ error: 'No room left' });
  }
  assert.equal(requests.length, 3);
  assert.equal(notices.length, 3);
  for (const said of notices) assert.match(said, /No room left/);
});

const flush = () => new Promise(resolve => setImmediate(resolve));
const task = name => ({ task: { prompt: name, aggregated_output: name } });
const running = id => ({ session: { id, topic: id, status: 'running' } });

function visit(lang = 'en') {
  let boxes = {};
  const requests = [], notices = [], streams = [], questions = [];
  const box = id => boxes[id] ??= {
    style: {}, innerHTML: '', value: id, options: [], scrollIntoView() {},
    appendChild(option) { this.options.push(option); },
  };
  const document = { readyState: 'loading', createElement: () => ({}), addEventListener() {}, getElementById: box,
    querySelectorAll: () => [], querySelector: () => ({ classList: { add: () => notices.push('tab') } }) };
  const window = { KAZMA_LANG: lang, KAZMA_I18N: {}, KazmaStream: { toast: msg => notices.push(msg) },
    kazmaConfirm: o => new Promise(resolve => questions.push({ name: o.item, resolve })) };
  for (const key of ['archived_msg', 'restored_msg', 'start_running', 'cancelled', 'start_done']) {
    window.KAZMA_I18N['research.' + key] = { en: 'en.' + key, ar: 'ar.' + key };
  }
  class EventSource {
    constructor() { streams.push(this); }
    addEventListener(name, fn) { this[name] = fn; }
    close() { this.closed = true; }
  }
  function enter() {
    vm.runInNewContext(source, { window, document, EventSource, KazmaStream: window.KazmaStream,
      fetch: (url, options) => new Promise((resolve, reject) => requests.push({ url, options, reject, reply(data) {
        resolve({ ok: true, json: async () => data, text: async () => data });
        return flush();
      } })) });
    return window.KazmaResearch;
  }
  return { page: enter(), enter, document, clear() { boxes = {}; }, box, notices, streams, requests, questions };
}

for (const next of ['B', 'Back', 'A', 'job']) {
  test('late A after ' + next, async () => {
    const { page, requests, box } = visit();
    page.viewDetail('A');
    if (next === 'job') page.viewAcquisitionJob('job');
    else page.backToList();
    if (next !== 'Back' && next !== 'job') {
      page.viewDetail(next);
      await requests[1].reply(task('new'));
    }
    const title = box('research-detail-title').textContent;
    await requests[0].reply(task('old'));
    assert.equal(box('research-detail-title').textContent, title);
    assert.notEqual(box('research-detail-output').textContent, 'old');
  });
}

for (const failed of [false, true]) for (const kind of ['job', 'session', 'report', 'paper', 'task']) {
  test('late ' + kind + ' leaves B alone, failed=' + failed, async () => {
    const { page, requests, box, streams } = visit();
    if (kind === 'job') page.viewAcquisitionJob('job');
    else if (kind === 'task') page.viewDetail('A');
    else if (kind === 'paper') {
      page.load();
      await Promise.all(requests.map(r => r.reply({ tasks: [], sessions: [], papers: [{ id: 'A', report_path: 'a' }] })));
      page.viewDetail('paper:A');
      assert.equal(box('research-detail-actions').style.display, 'flex');
    } else {
      page.viewDetail('session:A');
      if (kind === 'report') await requests[0].reply({ session: { id: 'A', report_path: 'a' } });
    }
    const old = requests.at(-1);
    page.viewDetail('B');
    await requests.at(-1).reply(task('B'));
    if (failed) {
      old.reject(new Error('offline'));
      await flush();
    }
    else await old.reply(kind === 'task' ? task('A') : kind === 'session' ? running('A') : kind === 'job' ? { text: 'old' } : 'old');
    assert.equal(box('research-detail-output').textContent, 'B');
    assert.equal(streams.length, 0);
  });
}

test('actions wait for the title and confirmation binds the named run', async () => {
  const { page, requests, questions } = visit();
  page.viewDetail('A');
  await requests[0].reply(task('first'));
  const deleting = page.delAndBack();
  assert.equal(questions[0].name, 'first');
  page.viewDetail('B');
  questions[0].resolve(true);
  await deleting;
  assert.equal(requests[2].url, '/api/research/tasks/A');
  assert.equal(requests[2].options.method, 'DELETE');
  await requests[1].reply(task('second'));
  await requests[2].reply({});
  page.exportCurrent('pdf');
  assert.equal(requests.at(-1).url, '/api/research/B/export');
});

for (const action of ['delAndBack', 'archiveCurrent', 'restoreCurrent', 'del', 'delArchived', 'archive', 'restore']) {
  for (const revisit of [true, false]) test(action + ' keeps reopened details, revisit=' + revisit, async () => {
    const { page, enter, requests, questions, box } = visit();
    page.viewDetail('A');
    await requests[0].reply(task('A'));
    const result = page[action]('A');
    if (questions.length) questions[0].resolve(true);
    await result;
    if (revisit) page.destroy();
    (revisit ? enter() : page).viewDetail('A');
    await requests[2].reply(task('new'));
    await requests[1].reply({});
    assert.equal(box('research-detail').style.display, 'block');
    const archived = action === 'delArchived' || action === 'restore';
    assert.equal(requests.length, archived ? 5 : action === 'archive' ? 9 : 7);
  });
}

for (const lang of ['en', 'ar']) {
  for (const [action, key] of Object.entries({ archive: 'archived_msg', restore: 'restored_msg',
    archiveCurrent: 'archived_msg', restoreCurrent: 'restored_msg', startDeep: 'start_running',
    cancelDeep: 'cancelled', resumeSession: null })) {
    for (const status of action === 'cancelDeep' ? ['done', 'cancelled'] : ['running']) {
      test(lang + ' late ' + action + ' ' + status, async () => {
        const { page, notices, streams, requests } = visit(lang);
        page.viewDetail('session:A');
        await requests[0].reply(running('A'));
        page[action]('A');
        page.destroy();
        await requests[1].reply({ session: { id: 'A', status } });
        assert.equal(streams.length, 1);
        assert.equal(streams[0].closed, true);
        assert.equal(requests.length, 2);
        if (key) assert.deepEqual(notices, [lang + '.' + (status === 'done' ? 'start_done' : key)]);
      });
    }
  }
}

test('departed controls ignore clicks until the next script loads', () => {
  const { page, notices, requests } = visit();
  page.destroy();
  page.startDeep();
  page.switchTab('archived');
  page.load();
  page.loadArchived();
  assert.deepEqual(notices, []);
  assert.equal(requests.length, 0);
});

test('a replaced stream cannot close or repaint the current stream', async () => {
  const { page, streams, requests, box } = visit();
  for (const id of ['A', 'B']) {
    page.viewDetail('session:' + id);
    await requests.at(-1).reply(running(id));
  }
  streams[0].done({ data: JSON.stringify({ type: 'done', session: { id: 'A', status: 'done' } }) });
  assert.equal(box('research-live-status').textContent, 'running');
  assert.equal(streams[1].closed, undefined);
});

test('pending details have no action target', async () => {
  const { page, requests, questions } = visit();
  page.viewDetail('A');
  await requests[0].reply(task('first'));
  page.viewDetail('B');
  page.archiveCurrent();
  page.restoreCurrent();
  page.exportCurrent('pdf');
  page.delAndBack();
  assert.equal(requests.length, 2);
  assert.equal(questions.length, 0);
});

for (const event of ['cancel', 'refresh']) test('late live ' + event + ' cannot replace B', async () => {
  const { page, requests, box, streams } = visit();
  page.viewDetail('session:A');
  await requests[0].reply(running('A'));
  if (event === 'cancel') page.cancelDeep();
  else streams[0].done({ data: '{"type":"done"}' });
  page.viewDetail('session:B');
  await requests.at(-1).reply(running('B'));
  await requests[1].reply({ session: { id: 'A', status: 'cancelled' } });
  assert.equal(box('research-live-status').textContent, 'running');
  assert.equal(streams[1].closed, undefined);
});

for (const action of ['startDeep', 'resumeSession']) test('late ' + action + ' respects a newer stream', async () => {
  const { page, streams, requests } = visit();
  page[action]('A');
  page.viewDetail('session:B');
  await requests[1].reply(running('B'));
  await requests[0].reply(running('A'));
  assert.equal(streams.length, 1);
  assert.equal(streams[0].closed, undefined);
});

for (const next of ['resume', 'row', 'start', 'other']) test('resume A followed by ' + next, async () => {
  const { page, requests, box, streams } = visit();
  if (next === 'start') {
    page.viewDetail('session:A');
    await requests.shift().reply({ session: { id: 'A', status: 'interrupted' } });
  }
  page.resumeSession('A');
  if (next === 'resume') page.resumeSession('A');
  else if (next === 'start') page.startDeep();
  else {
    const id = next === 'row' ? 'A' : 'B';
    page.viewDetail('session:' + id);
    await requests[1].reply({ session: { id, status: 'interrupted' } });
  }
  await requests[0].reply(running('A'));
  if (next === 'resume') await requests[1].reply({ error: 'Already running' });
  if (next === 'start' || next === 'other') return assert.equal(streams.length, 0);
  assert.equal(streams.length, 1);
  assert.equal(box('research-live').style.display, 'block');
  assert.equal(box('research-cancel-btn').style.display, '');
});
