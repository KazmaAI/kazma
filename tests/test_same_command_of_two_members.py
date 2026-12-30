"""Two members send the same command in a shared chat: each command stays its sender's."""

from __future__ import annotations

import pytest

from tests._chat_move_world import world  # noqa: F401 -- the shared fixture


@pytest.mark.parametrize("command", ["/yolo status", "/plan status", "/runs"])
def test_each_member_keeps_their_command(world, command):  # noqa: F811
    space = world.ids["family"]
    session, _ = world.chat("reem", space)

    def stored():
        names = {world.ids[who]: who for who in ("reem", "omar")}
        return [(m["role"], names.get(m.get("author"), "")) for m in world.row(space, "reem", session).messages[2:]]

    def send(who):
        answer = world.call(who, "POST", "/api/chat/stream", space=space, json={"message": command, "session_id": session})
        assert answer.status_code == 200, answer.text

    reem, omar = (("user", "reem"), ("assistant", "")), (("user", "omar"), ("assistant", ""))
    send("reem")
    send("reem")  # the same request again, as a phone retries it
    assert stored() == [*reem]
    send("omar")
    send("omar")
    assert stored() == [*reem, *omar], "Omar's command was counted as Reem's"


@pytest.mark.parametrize("text", ["/runs", "/مهام"])
def test_a_command_after_an_unanswered_one_of_another_member(world, text):  # noqa: F811
    from kazma_core.spaces.scope import bind_scope
    from kazma_ui import reply_sink, session_manager

    space = world.ids["family"]
    session, thread = world.chat("reem", space)
    with bind_scope(space, world.ids["reem"]), session_manager.get_session_manager().transact(session) as chat:
        chat.messages.append(reply_sink.authored({"role": "user", "content": text}))
    for who in ("omar", "omar"):
        with bind_scope(space, world.ids[who]):
            reply_sink.record_instant_turn(session, thread, text, "None.")
    rows = world.row(space, "reem", session).messages[2:]
    assert [(m["role"], m.get("author", "")) for m in rows] == [
        ("user", world.ids["reem"]), ("user", world.ids["omar"]), ("assistant", "")]
