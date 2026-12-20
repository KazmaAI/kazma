from __future__ import annotations

import pytest
from docx import Document
from docx.oxml.ns import qn

from kazma_core.documents.engines.docx import DocxEngine
from kazma_core.documents.profile import DocProfile
from kazma_core.documents.rich_render import pdf_flowables_from_body


@pytest.mark.parametrize("word", ["Question", "السؤال"])
def test_each_question_restarts_its_child_list(word):
    text = f"1. {word}\n   1. A\n   2. B\n2. {word}\n   1. C\n## {word}\n1. D"
    doc = Document()
    DocxEngine(DocProfile.for_content(text))._write_rich_body(doc, text)
    ids = [p._p.find(".//" + qn("w:numId")).get(qn("w:val")) for p in doc.paragraphs if p.style.name == "List Number"]
    assert len(ids) == 6 and ids[0] == ids[3] and ids[1] == ids[2]
    assert len({ids[0], ids[1], ids[4], ids[5]}) == 4
    values = []
    pdf_flowables_from_body(text, styles={"body": None}, shape_arabic=False,
                            Paragraph=lambda line, style: values.append(line), Spacer=lambda *a: None)
    assert [s.replace("&nbsp;", "").split(".")[0] for s in values if "&nbsp;" in s] == ["1","1","2","2","1","1"]
