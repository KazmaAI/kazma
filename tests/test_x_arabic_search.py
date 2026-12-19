from __future__ import annotations

import pytest
from kazma_core.stores.knowledge_index import KnowledgeHit, _judge


@pytest.mark.parametrize(("word", "text", "found"), [
    ("وسائل", "سائل تنظيف", False), ("وسادة", "قهوة سادة", False), ("فستان", "قماش ستان", False),
    ("وراتب", "راتب الموظف", True),
])
def test_a_letter_is_not_enough(word, text, found):
    hit = KnowledgeHit("a", text, 0, "site", "", "", "", 0, False)
    assert bool(_judge(word, [hit], {}, [])) == found
