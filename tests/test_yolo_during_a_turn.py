"""YOLO is a session control even while an answer is streaming."""

from __future__ import annotations

import subprocess
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest

from tests._js_source import js_function_body


def test_terminal():
    from kazma_tui.turn import Turn
    turn = Turn("live")
    turn.apply("capacity", {"action": "yolo"})
    assert turn.state == "open"
    turn.apply("capacity", {"reply": "ok"})
    assert turn.state == "closed"


@pytest.mark.parametrize("state", ["running", "waiting", "unreadable", "finished", "idle"])
@pytest.mark.parametrize("command", ["/YOLO", "/yolo on", "/yolo off", "/yolo status", "refused"])
async def test_route(monkeypatch, caplog, state, command):
    from kazma_core.spaces import features, scope
    from kazma_ui import gate_view, sse_chat as chat
    from kazma_ui.sse_chat import _capacity as cap

    store, journal, persist = Mock(), AsyncMock(return_value="journal"), Mock()
    store.get.return_value.thread_id = "live"
    monkeypatch.setattr("kazma_ui.session_manager.get_session_manager", lambda: store)
    for module in (chat, cap):
        monkeypatch.setattr(module, "_persist_instant_turn", persist)
        monkeypatch.setattr(module, "_journal_fast_path", journal)
    endpoint = next(r.endpoint for r in chat.create_sse_chat_router().routes if r.path == "/api/chat/stream")
    refused = command == "refused"
    body = {"message": "/yolo" if refused else command, "session_id": "live", "live_yolo": state == "finished"}
    monkeypatch.setattr(chat, "read_json", AsyncMock(return_value=body))
    monkeypatch.setattr(cap.active_turns, "get_active_turn", lambda _: Mock(done=lambda: state != "running"))
    monkeypatch.setattr(gate_view, "status_rows", Mock(return_value=([1] if state == "waiting" else [], []), side_effect=OSError("diary") if state == "unreadable" else None))
    monkeypatch.setattr(scope, "spaces_enforced", lambda: True)
    monkeypatch.setattr(scope, "bound_asker", lambda: Mock())
    monkeypatch.setattr(features, "command_refusal", lambda *_: "Unavailable here" if refused else "")
    monkeypatch.setattr(cap, "_yolo_confirmation", Mock(side_effect=lambda *_: "late" if gate_view.status_rows.called else "enabled"))
    response = await endpoint(Mock())
    frames = [line async for line in response.body_iterator]
    assert persist.call_count == int(state in ("finished", "idle"))
    assert cap._yolo_confirmation.called != refused and "diary" not in caplog.text
    if state == "idle" or (refused and state == "finished"):
        assert [c.args[1] for c in journal.await_args_list] == ["token" if refused else "capacity", "done"]
    elif refused:
        assert "event: error" in frames[-1] and "Unavailable here" in frames[-1]
        journal.assert_not_awaited()
    else:
        assert "event: done" in frames[-1] and "enabled" in frames[-1]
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
const notice={set textContent(t){notices.push(t)},get textContent(){return notices.at(-1)}};
function setTimeout(){}
const document={getElementById:k=>k==='capacity-status'?status:k==='yolo-notice'?notice:bar};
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
  if(requests.length===4) return Promise.reject(new DOMException('', 'TimeoutError'));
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
    enter('/yolo status');
    setImmediate(()=>{
      assert.deepEqual(requests.slice(2).map(r=>r.message),['/yolo off','/yolo off']);
      assert.equal(notices.at(-1),'yolo_timeout');
    });
  });
});
"""
    subprocess.run(["node", "-"], input=script, encoding="utf-8", check=True, timeout=10)
