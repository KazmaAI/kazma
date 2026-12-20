'use strict';
const assert = require('assert');
global.window = globalThis;
global.t = key => key;
global.kazmaCount = (key,n) => n + ':' + key;
require('../../kazma-ui/kazma_ui/static/js/settings_integrations.js');
const card = {id:'one', target:'One', allow_auto:true, allow_draft:true};
const vm = Object.assign({xReplyLoaded:true, xReply:{subjects:[card], readiness:{automatic:true,subjects:[]},
    max_replies_per_day:30}}, KazmaSettingsMixins.integrations());
assert(vm.xSectionSummary('limits').startsWith('30:settings.xt.replies_day'));
assert(vm.xSubjectAutomatic(card));
vm.xReply.readiness.subjects.push({subject:'One'});
assert(!vm.xSubjectAutomatic(card));
vm.xReply.readiness = {automatic:false,subjects:[]};
assert(!vm.xSubjectAutomatic(card));
// A used-up limit only delays: the subject still replies by itself when the
// next slot opens. A pause or a missing confirmation makes it wait for a person.
{
    const stop = code => ({ key: 'settings.xt.hold.' + code, url: '#', subject: '' });
    const own = { id: 'harbor', target: 'Harbor', allow_draft: true, allow_auto: false };
    for (const [codes, itself] of [[['daily'], true], [['posts', 'monthly', 'reads', 'models', 'tokens'], true],
        [['daily', 'auto'], false], [['all'], false], [['permission_missing'], false], [['mode'], false]]) {
        vm.xReply = { auto_owner_override: true, readiness: { mode: codes.includes('mode') ? 'draft' : 'auto', automatic: false, stops: codes.map(stop), subjects: [] } };
        assert.strictEqual(vm.xSubjectAutomatic(own), itself, codes.join());
    }
}
