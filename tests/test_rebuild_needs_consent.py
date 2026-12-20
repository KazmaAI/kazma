from __future__ import annotations

import pytest

from kazma_core.safety.card_notes import note_lines
from tests.test_approval_card_says_why import _cards, _graph, _registry, _Script, _turn, gate_on  # noqa: F401


@pytest.mark.asyncio
@pytest.mark.parametrize("lang,request_text,loss", [
    ("en", "Reduce the size", "numbering"),
    ("ar", "صغّري حجم الملف", "الترقيم"),
])
async def test_rebuilding_requires_an_informed_yes(gate_on, lang, request_text, loss):
    ran = []
    registry = _registry(ran, outside=False)

    async def make(**kwargs):
        ran.append("rebuilt")
        return "done"

    registry.register_function("generate_pdf", make, description="make pdf")
    script = _Script([[("generate_pdf", {"content": "replacement"})]])
    snap = await _turn(_graph(script, registry), script, request_text + "\n[Attached: exam.pdf]")
    card, = _cards(snap)
    assert not ran
    assert card["always_ask"]
    assert loss in " ".join(note_lines(card["card_notes"], lang))
