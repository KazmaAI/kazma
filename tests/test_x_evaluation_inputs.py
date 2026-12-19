from __future__ import annotations

from dataclasses import replace

from kazma_core.x_api import governance
from kazma_core.x_api.qualification import pipeline_fingerprint

from tests.test_x_owner_override import _no_override_left, auto, x  # noqa: F401


def test_changes(auto, monkeypatch):  # noqa: F811
    cfg = auto.cfg
    initial = pipeline_fingerprint(cfg)
    for key, value in dict(max_replies_per_day=17, max_replies_per_target_per_day=3,
                           cooldown_per_thread_s=1200, poll_interval_s=90, post_length="short",
                           drafting_references=("other",)).items():
        assert pipeline_fingerprint(replace(cfg, **{key: value})) == initial, key
    for key, value in dict(reply_style={"language":"ar"}, subjects=(), stance_check=False,
                           knowledge_library="other", trigger="ask").items():
        assert pipeline_fingerprint(replace(cfg, **{key: value})) != initial, key
    monkeypatch.setattr(governance, "load_policy", governance.Policy)
    assert pipeline_fingerprint(cfg) != initial
