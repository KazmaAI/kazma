"""YOLO is a session control even while an answer is streaming."""

from __future__ import annotations

import asyncio
import subprocess
from pathlib import Path
from unittest.mock import AsyncMock, Mock

from tests._js_source import js_function_body


def test_yolo_does_not_finish_another_tabs_turn(monkeypatch):
    from kazma_ui import active_turns
    from kazma_ui.sse_chat import _capacity as cap

    journal = AsyncMock(return_value="journal")
    persist = Mock()
    monkeypatch.setattr(cap, "_journal_fast_path", journal)
    monkeypatch.setattr(cap, "_persist_instant_turn", persist)
    monkeypatch.setattr(cap, "_yolo_confirmation", Mock(return_value="ack"))
    monkeypatch.setattr(active_turns, "get_active_turn", lambda _: Mock(done=lambda: False))

    async def read(response):
        return [line async for line in response.body_iterator]

    for command in ("/YOLO", "/yolo off", "/yolo on", "/yolo status"):
        response, _ = cap.intercept_capacity_fast_path(
            session=None, thread_id="live", session_id="tab", raw_msg=command
        )
        frames = asyncio.run(read(response))
        journal.assert_not_awaited()
        persist.assert_not_called()
        assert "ack" in frames[-1]


    # The pump finished between Enter and the server reading the request.
    monkeypatch.setattr(active_turns, "get_active_turn", lambda _: None)
    args = dict(session=None, thread_id="live", session_id="tab", raw_msg="/yolo")
    response, _ = cap.intercept_capacity_fast_path(**args, live_yolo=True)
    assert "event: done" in asyncio.run(read(response))[-1]
    journal.assert_not_awaited()
    persist.assert_not_called()

    # An ordinary idle command still owns an instant turn.
    response, _ = cap.intercept_capacity_fast_path(**args)
    asyncio.run(read(response))
    assert [call.args[1] for call in journal.await_args_list] == ["capacity", "done"]
    persist.assert_called_once()


def test_live_composer():
    source = (Path(__file__).resolve().parents[1] / "kazma-ui/kazma_ui/static/js/chat.js").read_text("utf-8")
    script = "\n".join(js_function_body(source, name) for name in (
        "onInputKeydown", "sendMessage", "bindCapacityBar", "_turnMayBeUndelivered",
        "sendLiveYolo", "isYoloCommand", "_isInstantCapacitySlash", "refreshCapacity",
    ))
    script += """
const assert = require('node:assert/strict');
let _isGenerating=true, inputEl={}, pendingText=null, pendingUploads=[], chatSessionId='one';
let yoloPending=new Set(), capacityChannel;
let stops=0, requests=[], refreshes=0, click;
const bar={getAttribute(){},setAttribute(){},addEventListener(k,f){click=f}};
let pressed='true',capacityVersion=0,contextVersion=0,_contextRead;
const status={isConnected:true}, KS={toast(){}};
const document={getElementById:k=>k==='capacity-status'?status:bar};
const window={kazmaGetJson(){
  refreshes++;
  return Promise.resolve({ok:true,yolo_active:requests.at(-1).message==='/yolo'});
}};
const btn={getAttribute:k=>k==='data-cap'?'/yolo':pressed,dataset:{offCommand:'/yolo off'},
  classList:{toggle(){}},setAttribute(k,v){if(k==='aria-pressed') pressed=v}};
bar.querySelectorAll=()=>[btn];
function showCapacityFailure(s,f){assert.equal(f,false)}
function updateContextBadge(){}
function paintActiveModes(){}
function ti(k){return k}
function isSteerOrAbortCommand(){return false}
function hideSlashMenu(){}
function _memoryChoiceHolds(){return false}
function abortThenSend(){stops++}
function _clearComposer(){inputEl.value=''}

function fetch(url,opts){requests.push(JSON.parse(opts.body));return Promise.resolve({ok:true,text:()=> 'event: done'})}
function enter(value){
  inputEl.value=value;
  onInputKeydown({key:'Enter',preventDefault(){}});
}
enter('  /YOLO off ');
assert.equal(stops,0,'YOLO stopped the answer');
assert.equal(requests[0].message,'/YOLO off');
assert.equal(requests[0].live_yolo,true);
for(const value of ['hello','/yolo later','/yolo  off','١/yolo','/yoloَ']) enter(value);
assert.equal(stops,5);
_isGenerating=false;
setImmediate(()=>{
  assert.equal(refreshes,1);
  _isGenerating=true;
  bindCapacityBar();
  assert.equal(pressed,'false');
  const event={target:{closest:k=>k==='[data-cap]'?btn:null}};
  click(event);
  click(event);
  assert.equal(requests.length,2);
  assert.equal(requests[1].message,'/yolo');
  assert.equal(inputEl.value,'/yoloَ');
  setImmediate(()=>{
    assert.equal(pressed,'true');
    click({...event,detail:2});
    assert.equal(requests.length,2);
    click(event);
    assert.equal(requests[2].message,'/yolo off');
  });
});
"""
    subprocess.run(["node", "-"], input=script, encoding="utf-8", check=True, timeout=10)
