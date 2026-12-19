from __future__ import annotations

from dataclasses import replace

from kazma_core.x_api import verification
from kazma_core.x_api.stance import objective_subject

from tests._x_world import at, poll
from tests.test_x_owner_override import _no_override_left, _turn, as_it_was, auto, x  # noqa: F401


async def test_only_the_implicit_opinion_limit_is_waived(as_it_was, monkeypatch):  # noqa: F811
    async def check(draft, subject, **kwargs):
        claim = {"kind": "fact", "status": "unknown", "source_ids": [], "text": draft}
        return tuple(verification.CheckResult(name, "fail" if name == "evidence" else "pass", "Fact", draft,
                                               (), (claim,) if name == "evidence" else ())
                     for name in verification.CHECK_NAMES)

    monkeypatch.setattr(verification, "verify_candidate", check)
    _turn(True)
    assert objective_subject().evidence_policy == "opinion_only"
    as_it_was.cfg = replace(as_it_was.cfg, subjects=(replace(as_it_was.cfg.subjects[0], evidence_policy="opinion_only"),))
    first = as_it_was.say(at(10), "@KazmaAI really?")
    second = as_it_was.say(at(11), "@KazmaAI Harbor?", author="303")
    await poll(as_it_was)
    assert as_it_was.store.get(first).status == "posted"
    assert as_it_was.store.get(second).status == "awaiting_approval"
