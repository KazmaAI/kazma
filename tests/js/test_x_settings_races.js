/* A delayed save/test must not overwrite newer edits or show stale compatibility. */
'use strict';
const assert = require('assert');
const path = require('path');
global.window = globalThis;
global.t = key => key.endsWith('_error') ? key + ' {line}' : key;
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
  const card = {id:'harbor', fixed_rules:{no_prices:true}};
  const rules = Object.assign({xReplyLoaded:true, xReply:{subjects:[card], ai:{}, settings_revision:4,
    fixed_rules:{no_contacts:true}, can_edit_subjects:true}}, KazmaSettingsMixins.integrations());
  const all = rules.xReply;
  rules.xReplySavedSignature = rules.xReplySettingsSnapshot();
  for (const [row, field, first] of [[all, 'words', 'سعر'], [card, 'allowed_sites', 'example.org']]) {
    rules.xFixedSet(row, field, first + '\n\n' + first + '\n  \n');
    const changes = rules.xFixedChanges([card]);
    const sent = row === all ? changes : changes.subjects[0];
    assert.deepStrictEqual(sent.fixed_rules[field], [first, '', first]);
    assert(rules.xFixedText(row, field).endsWith('\n'), 'Enter must still start the next line');
    delete row.fixed_rules[field];
  }
  let payload;
  global.fetch = async (_, request) => {
    payload = JSON.parse(request.body);
    return {ok:false, status:422, json:async () => ({fixed_error:{field:'words', line:2, card:null}})};
  };
  rules.xFixedSet(all, 'words', 'offer\ntwo words');
  assert(rules.xSectionDirty('limits'));
  await rules.saveXReply();
  assert.deepStrictEqual(payload.fixed_rules, {no_contacts:true, words:['offer','two words']});
  assert(!('fixed_rules' in payload.subjects[0]));
  assert.strictEqual(payload.expected_revision, 4);
  assert.strictEqual(rules.xFixedText(all, 'words'), 'offer\ntwo words');
  assert(all._fixedError.message.includes('2') && rules.xReplyHasChanges());
  rules.xFixedSet(all, 'words', false);
  assert(!rules.xSectionDirty('limits'));
  all.fixed_rules = {allowed_sites:['wrong/site']};
  rules.xReplySavedSignature = rules.xReplySettingsSnapshot();
  all.invalid_rules = [null];
  assert(rules.xFixedInvalid(all));
  rules.xFixedSet(card, 'no_links', true);
  await rules.saveXReply();
  assert(!('fixed_rules' in payload));
  assert.deepStrictEqual(payload.subjects[0].fixed_rules, {no_prices:true, no_links:true});
  assert(rules.xSectionDirty('subjects'));
  rules.xFixedSet(card, 'allowed_sites', 'example.org\nwrong/site');
  rules.xFixedSet(card, 'no_links', false);
  assert(!rules.xSectionDirty('subjects'));
  rules.xFixedSet(card, 'no_links', true);
  assert.strictEqual(rules.xFixedText(card, 'allowed_sites'), 'example.org\nwrong/site');
  rules.xFixedSet(all);
  assert(!rules.xFixedInvalid(all));
  rules.xFixedSet(all, 'no_links', true);
  rules.xFixedSet(all, 'no_links', false);
  assert.strictEqual(JSON.stringify(rules.xFixedChanges([]).fixed_rules), "{}");
  all.fixed_rules = {no_prices:true, words:['offer'], no_contacts:true};
  rules.xReplySavedSignature = rules.xReplySettingsSnapshot();
  for (const key of ['no_prices', 'words']) {
    rules.xFixedSet(all, key, false);
    rules.xFixedSet(all, key, true);
    assert(!rules.xSectionDirty('limits'));
  }
  for (const row of [all, card]) {
    row.fixed_rules = {no_links:true, allowed_sites:['before.example.org']};
    rules.xReplySavedSignature = rules.xReplySettingsSnapshot();
    rules.xFixedSet(row, 'allowed_sites', '');
    rules.xFixedSet(row, 'no_links', false);
    rules.xFixedSet(row, 'no_links', true);
    assert.strictEqual(rules.xFixedText(row, 'allowed_sites'), '');
    assert(rules.xSectionDirty(row === all ? 'limits' : 'subjects'));
  }
  for (const explicit of [false, true]) for (const saved of [null, {no_prices:true}]) {
    all.subjects = [{id:'harbor', fixed_rules:saved}];
    rules.xReplySavedSignature = rules.xReplySettingsSnapshot();
    const subjects = [{id:'Harbor', ...(explicit ? {fixed_rules:{}} : {})}, {id:'other'}];
    global.fetch = async (_, request) => {
      assert(JSON.parse(request.body).editor_ids.includes('harbor'));
      return {ok:true, json:async () => ({ok:true, subjects, matches:['harbor', null]})};
    };
    const file = {text:async () => JSON.stringify({subjects})};
    await rules.xReplyImportPolicy({target:{files:[file]}});
    assert.strictEqual(all.subjects[0].id, 'harbor');
    assert.deepStrictEqual(all.subjects[0].fixed_rules, explicit ? {} : saved);
    assert.deepStrictEqual(all.subjects[1].fixed_rules || {}, {});
    const staged = rules.xFixedChanges(all.subjects).subjects;
    assert.strictEqual(Object.hasOwn(staged[0], 'fixed_rules'), explicit);
    assert(!Object.hasOwn(staged[1], 'fixed_rules'));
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
