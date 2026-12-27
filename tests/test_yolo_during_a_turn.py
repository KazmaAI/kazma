"""YOLO is a session control even while an answer is streaming."""

from __future__ import annotations

import asyncio
import subprocess
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest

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
        journal.assert_awaited_once_with("live", "capacity", {"action": "yolo"})
        journal.reset_mock()
        persist.assert_not_called()
        assert "ack" in frames[-1]


    # The pump finished between Enter and the server reading the request.
    monkeypatch.setattr(active_turns, "get_active_turn", lambda _: None)
    args = dict(session=None, thread_id="live", session_id="tab", raw_msg="/yolo")
    response, _ = cap.intercept_capacity_fast_path(**args, live_yolo=True)
    assert "event: done" in asyncio.run(read(response))[-1]
    journal.assert_awaited_once_with("live", "capacity", {"action": "yolo"})
    persist.assert_called_once()
    journal.reset_mock()
    persist.reset_mock()

    # An ordinary idle command still owns an instant turn.
    response, _ = cap.intercept_capacity_fast_path(**args)
    asyncio.run(read(response))
    assert [call.args[1] for call in journal.await_args_list] == ["capacity", "done"]
    persist.assert_called_once()


@pytest.mark.parametrize("refused,running", [("", True), ("Unavailable here", True), ("", False)])
async def test_route(monkeypatch, refused, running):
    from kazma_core.spaces import features, scope
    from kazma_ui import sse_chat as chat
    from kazma_ui.sse_chat import _capacity as cap

    store = Mock()
    store.get.return_value.thread_id = "live"
    monkeypatch.setattr("kazma_ui.session_manager.get_session_manager", lambda: store)
    monkeypatch.setattr(cap, "_persist_instant_turn", Mock())
    router = chat.create_sse_chat_router(graph=None)
    endpoint = next(r.endpoint for r in router.routes if r.path == "/api/chat/stream")
    body = {"message": "/yolo", "session_id": "live", "live_yolo": not running}
    monkeypatch.setattr(chat, "read_json", AsyncMock(return_value=body))
    monkeypatch.setattr(chat, "is_turn_running", lambda _: running)
    monkeypatch.setattr(cap.active_turns, "is_turn_running", lambda _: running)
    monkeypatch.setattr(scope, "spaces_enforced", lambda: True)
    monkeypatch.setattr(scope, "bound_asker", lambda: Mock())
    monkeypatch.setattr(features, "command_refusal", lambda *_: refused)
    monkeypatch.setattr(cap, "_yolo_confirmation", Mock(return_value="enabled"))
    journal = AsyncMock(return_value="unexpected")
    monkeypatch.setattr(cap, "_journal_fast_path", journal)
    monkeypatch.setattr(chat, "_journal_fast_path", journal)
    response = await endpoint(Mock())
    frames = [line async for line in response.body_iterator]
    if refused:
        assert "event: error" in frames[-1] and refused in frames[-1]
        journal.assert_not_awaited()
        cap._yolo_confirmation.assert_not_called()
    else:
        assert "enabled" in frames[-1]
        assert cap._persist_instant_turn.called == (not running)
        journal.assert_awaited_once_with("live", "capacity", {"action": "yolo"})


def test_live_composer():
    source = (Path(__file__).resolve().parents[1] / "kazma-ui/kazma_ui/static/js/chat.js").read_text("utf-8")
    script = "\n".join(js_function_body(source, name) for name in (
        "onInputKeydown", "sendMessage", "bindCapacityBar", "postYolo",
        "sendLiveYolo", "isYoloCommand", "_isInstantCapacitySlash", "refreshCapacity",
    ))
    streaming = Path(__file__).resolve().parents[1] / "kazma-ui/kazma_ui/static/js/streaming.js"
    script += js_function_body(streaming, "createSseParser")
    script += r"""
const assert = require('node:assert/strict');
let _isGenerating=true, inputEl={}, pendingText=null, pendingUploads=[], chatSessionId='one';
let yoloPending=new Map(), _awaitingApproval=false, _serverPaused=false, _awaitingReply=true;
let stops=0, requests=[], refreshes=0, click;
const bar={getAttribute(){},setAttribute(){},addEventListener(k,f){click=f}};
let pressed='true',capacityVersion=0,contextVersion=0,_contextRead;
const notices=[], status={isConnected:true}, KS={createSseParser,toast(t){notices.push(t)}};
function _plainFromMarkdown(t){return t.replaceAll('**','')}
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

function fetch(url,opts){
  requests.push(JSON.parse(opts.body));
  const type=requests.length===1?'error':'done';
  return Promise.resolve({ok:true,text:()=> 'event: '+type+'\ndata: {"content":"**'+type+'** reason"}\n\n'});
}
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
  assert.ok(notices[0].includes('error reason'));
  assert.equal(sendLiveYolo('/yolo status'),false);
  _isGenerating=true;
  bindCapacityBar();
  assert.equal(pressed,'false');
  const event={target:{closest:k=>k==='[data-cap]'?btn:null}};
  click(event);
  click({...event,detail:2});
  assert.equal(requests.length,2);
  assert.equal(requests[1].message,'/yolo');
  assert.equal(inputEl.value,'/yoloَ');
  setImmediate(()=>{
    assert.equal(pressed,'true');
    assert.ok(notices[1].includes('done reason'));
    click({...event,detail:2});
    assert.equal(requests.length,2);
    click(event);
    enter('/yolo on');
    enter('/yolo off');
    setImmediate(()=>assert.deepEqual(requests.slice(2).map(r=>r.message),['/yolo off','/yolo off']));
  });
});
"""
    subprocess.run(["node", "-"], input=script, encoding="utf-8", check=True, timeout=10)
