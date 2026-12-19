from __future__ import annotations

import pytest
from kazma_core.stores.knowledge_index import KnowledgeHit, _judge


@pytest.mark.parametrize(("query", "passage", "unrelated"), [
    ("الذاكرة تفهم المعنى والكلمات المفتاحية وتتذكر كل جولة",
     "ذاكرة كاظمه تتذكر المعنى وتبحث عن الكلمات المفتاحية", "متى تتغير أسعار تذاكر القطار؟"),
    ("Memory understands meaning and keywords and remembers every turn",
     "Kazma memory remembers the meaning and searches for keywords", "When do train ticket prices change?"),
])
def test_flat_dense_neighborhood(query, passage, unrelated):
    hit = KnowledgeHit("a", passage, 0, "site", "", "", "", 0, False)
    dense = [0.62] * 15
    assert _judge(query, [hit], {"a": 0.62}, dense) == [hit]
    assert _judge(unrelated, [hit], {"a": 0.62}, dense) == []
