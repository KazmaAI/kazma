from __future__ import annotations

import pytest
from docx import Document

from kazma_core.documents import renderer_worker as worker


@pytest.mark.parametrize("text", ["Local file", "ملف محلي"])
def test_source_has_no_generated_brand(tmp_path, text):
    source = tmp_path / "mine.md"
    source.write_text(text, encoding="utf8")
    output = tmp_path / "out.docx"
    worker._render(dict(operation="convert:markdown:docx", payload={}, source_path=str(source),
                        source_sha256=worker._sha256(source)), output)
    section = Document(output).sections[0]
    for brand in ("Kazma", "كاظمه"):
        assert brand not in section.header.paragraphs[0].text + section.footer.paragraphs[0].text
        assert brand not in worker._markdown_html(text).replace('KazmaDocEmbedded', '')
    model, _ = worker._build_model_and_profile({"footer": "Studio", "sections": [{"body": text}]})
    assert model.footer == "Studio"
