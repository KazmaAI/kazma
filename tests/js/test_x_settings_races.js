/* A delayed save/test must not overwrite newer edits or show stale compatibility. */
'use strict';
const assert = require('assert');
const path = require('path');
global.window = globalThis;
global.t = key => key;
global.showToast = () => {};
require(path.join(__dirname, '../../kazma-ui/kazma_ui/static/js/settings_integrations.js'));
(async () => {
  for (const legacy of [true, false]) {
    const field = 'max_replies_per_target_per_day';
    const form = Object.assign({ xReplyLoaded:true, xReply:{subjects:[], ai:{}, settings_revision:0,
      max_replies_per_day:24, [field]:10, limited_values:legacy ? {[field]:{effective:10,saved:30}} : {}} },
      KazmaSettingsMixins.integrations());
    form.xReply.live_reason_code = 'live';
    form.xReply.readiness = {mode:'auto', automatic:false, stops:[{key:'settings.xt.hold.daily'}]};
    assert.strictEqual(form.xReplyLiveReason(), 'settings.xt.hold.daily');
    form.xReplySavedSignature = form.xReplySettingsSnapshot();
    const calls = [];
    global.fetch = async (_, options) => {
      const data = JSON.parse(options.body);
      calls.push(data);
      return {ok:true, json:async () => ({ok:true, ...data, settings_revision:calls.length,
        limited_values:{}, [field]:calls.length === 1 ? 12 : 10})};
    };
    for (const n of [12,10,11]) {
      form.xReply[field] = n;
      await form.xSaveLimits();
      assert.strictEqual(calls.at(-1)[field], n);
      assert.strictEqual(form.xReplyHasChanges(), n === 11);
    }
    assert(form.xReplyProblems.length && form.xReply.settings_revision === 2);
  }
  const page = Object.assign({ xReply: { subjects: [], trigger: 'first', reply_style: { slang: 'none' },
    ai: { selection: 'global' } }, xReplySummonersText: '', xReplyOpen: null },
    global.KazmaSettingsMixins.integrations());
  page.xReplySavedSignature = page.xReplySettingsSnapshot();
  let resolve;
  global.fetch = () => new Promise(done => { resolve = done; });
  const saving = page.saveXReply();
  page.xReply.trigger = 'newer edit';
  resolve({ ok: true, json: async () => ({ ok: true, settings_revision: 1, trigger: 'first', subjects: [], summoners: [] }) });
  await saving;
  assert.strictEqual(page.xReply.trigger, 'newer edit');
  assert.strictEqual(page.xReply.settings_revision, 1);
  assert(page.xReplyHasChanges());
  const testing = page.testXReplyModel();
  page.xReply.reply_style.slang = 'natural';
  resolve({ ok: true, json: async () => ({ ok: true, draft: 'stale draft' }) });
  await testing;
  assert.strictEqual(page.xReplyModelResult.ok, false);
  assert(!page.xReplyModelResult.draft);
  page.xReplyLoaded = true;
  page.xReply.can_edit_subjects = true;
  page.xReplySavedSignature = page.xReplySettingsSnapshot();
  const original = page.xReply.trigger;
  page.xReply.trigger = 'not part of this save';
  page.xReplyAddSubject();
  page.xReplySetTarget(page.xReply.subjects[0], 'الميناء');
  let pending;
  global.fetch = (path, request) => new Promise(done => {
    assert.strictEqual(path, '/api/x/reply/subjects');
    pending = JSON.parse(request.body);
    assert.deepStrictEqual(Object.keys(pending).sort(), ['expected_revision', 'subjects']);
    resolve = done;
  });
  const partial = page.saveXSubjectsOnly();
  page.xReplySetTarget(page.xReply.subjects[0], 'a subsequent edit');
  resolve({ ok: true, json: async () => ({ ok: true, settings_revision: 2, subjects: pending.subjects }) });
  await partial;
  assert.strictEqual(page.xReply.settings_revision, 2);
  assert.strictEqual(page.xReply.subjects[0].target, 'a subsequent edit');
  assert.strictEqual(page.xReplyPolicyBaseline[0].target, 'الميناء');
  assert.strictEqual(JSON.parse(page.xReplySavedSignature).values.trigger, original);
  assert.strictEqual(page.xReply.trigger, 'not part of this save');
  assert(page.xReplyHasChanges());
  page.xReply.can_edit_subjects = false;
  let calls = 0;
  global.fetch = () => { calls++; throw new Error('read-only user cannot save subjects'); };
  const saved = page.xReply.settings_revision;
  await page.saveXSubjectsOnly();
  assert.strictEqual(page.xReply.settings_revision, saved);
  assert.strictEqual(calls, 0);
  console.log('Delayed X settings saves preserve edits and model tests discard stale results.');
})().catch(error => { console.error(error); process.exitCode = 1; });
