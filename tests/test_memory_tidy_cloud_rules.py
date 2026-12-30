"""Each rule for what a cloud model reviews, one at a time."""
from __future__ import annotations

import json

import pytest
from kazma_core.memory import tidy_store
from kazma_core.memory.forget import TURN_SHA, TURN_UID, question_sha
from kazma_core.memory.tidy_graph import read_space
from kazma_core.memory.tidy_propose import _cloud_graph

from tests.test_memory_local_model import models  # noqa: F401
from tests.test_memory_queue_retries import mem  # noqa: F401
from tests.test_memory_tidy import StubModel, _review

FIRST = 1780317000
DAY = 86400
SAID = "The lily is white"


def _turn(mem, n, *, local=None, uid="u2", said=SAID, tier="episodic"):
    mem.db.execute("INSERT INTO episodes(id,session_id,turn_number,created_at,user_text,local_model,tier,metadata_json) "
                   "VALUES (?,'garden',?,?,?,?,?,?)",
                   (f"{n}{local}{uid}{said}", n, FIRST + n, said, local, tier, json.dumps({TURN_UID: uid})))


def _fact(mem, name="lily", *, n=2, at=FIRST, fact="fact", uid="u2", said=SAID):
    meta = {} if n is None else {TURN_UID: uid, TURN_SHA: question_sha(said)}
    mem.db.execute("INSERT INTO beliefs(id,subject,predicate,object,source_session,source_turn,valid_from,ingested_at,"
                   "predicate_type,metadata_json) VALUES (?,?,'colour','white','garden',?,1,?,'set',?)",
                   (fact, name, n, at, json.dumps(meta)))


@pytest.fixture
def garden(mem):
    mem.db.execute("INSERT INTO entities(id,type,name,aliases_json) VALUES ('lily','concept','Lily','[\"plant 7\"]')")
    _turn(mem, 1, local="home:alpha", uid="u1")
    return mem


def _facts(mem):
    mem.db.commit()
    return set(_cloud_graph(read_space("default")[1]).facts)


@pytest.mark.parametrize("turns, shown", [
    ([{}], True),
    ([{"uid": "other"}], False),
    ([{"said": "The rose is red"}], False),
    ([{"tier": "forgotten"}], False),
    ([{}, {"uid": "other"}], False),
    ([{"uid": "other"}, {}], False),
    ([{}, {"local": "home:alpha"}], False),
], ids=["its turn", "another id", "another question", "a forgotten turn", "two turns", "two turns the other way round",
        "one of two is local"])
def test_a_fact_is_shown_for_the_one_turn_that_told_it(garden, turns, shown):
    for turn in turns:
        _turn(garden, 2, **turn)
    _fact(garden)
    assert _facts(garden) == ({"fact"} if shown else set())


@pytest.mark.parametrize("early, shown", [(DAY + 60, True), (DAY - 60, False), (0, False)])
def test_a_fact_without_a_turn_is_a_day_older_than_the_first_local_turn(garden, early, shown):
    _fact(garden, n=None, at=FIRST + 1 - early)
    assert _facts(garden) == ({"fact"} if shown else set())


def test_a_fact_that_changed_since_the_graph_was_read_is_left_out(garden):
    _turn(garden, 2)
    _fact(garden)
    garden.db.commit()
    g = read_space("default")[1]
    garden.db.execute("UPDATE beliefs SET object='red'")
    garden.db.commit()
    assert not _cloud_graph(g).facts


def test_a_thing_is_named_as_the_fact_names_it(garden):
    _turn(garden, 2)
    _fact(garden)
    _fact(garden, "plant 7", fact="other name")
    garden.db.commit()
    lily = _cloud_graph(read_space("default")[1]).entities["lily"]
    assert (lily.name, lily.aliases) == ("lily", ())
    garden.db.execute("DELETE FROM beliefs WHERE id='fact'")
    garden.db.commit()
    assert not _cloud_graph(read_space("default")[1]).entities


@pytest.mark.parametrize("hidden, said", [(False, ""), (True, "local_only")])
def test_the_page_says_so_only_when_something_was_left_out(garden, models, hidden, said):
    _turn(garden, 2)
    _fact(garden)
    if hidden:
        _fact(garden, n=1, fact="local fact", uid="u1")
    garden.db.commit()
    stub = StubModel({})
    stub.config.base_url = models[0].config.base_url
    assert _review(stub)["stop_reason"] == said


@pytest.mark.parametrize("eid, name, shown", [("lily", "Lily", True), ("وردة_بيضاء", "وردة بيضاء", True),
                                              ("lily", "plant 7", False)])
def test_a_thing_is_shown_by_the_name_its_fact_uses_or_the_page_says_so(garden, models, eid, name, shown):
    garden.db.execute("UPDATE entities SET id=?", (eid,))
    _turn(garden, 2)
    _fact(garden, name)
    garden.db.commit()
    stub = StubModel({})
    stub.config.base_url = models[0].config.base_url
    assert _review(stub)["stop_reason"] == ("" if shown else "local_only")
    assert any(f'name="{name}"' in prompt for prompt in stub.prompts) == shown


def test_a_proposal_lists_what_the_cloud_model_was_not_shown(garden, models):
    _turn(garden, 2)
    _fact(garden)
    _fact(garden, n=1, fact="local fact", uid="u1")
    garden.db.commit()
    stub = StubModel({"junk": [("lily", "retire", "It is not a thing.")]})
    stub.config.base_url = models[0].config.base_url
    assert _review(stub)["stop_reason"] == "local_only"
    (proposal,) = tidy_store.list_proposals("default")
    assert sorted(proposal["fact_ids"]) == ["fact", "local fact"]
