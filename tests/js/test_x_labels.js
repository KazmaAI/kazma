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
