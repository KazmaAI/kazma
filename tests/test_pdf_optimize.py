from __future__ import annotations

import random

import pymupdf as fitz
import pytest
from kazma_core.documents.service import DocumentService

from tests.test_document_generation_phase7 import _config


def worksheet(path, pages=2):
    with fitz.open() as doc:
        for index in range(pages):
            page = doc.new_page(width=450, height=620)
            page.insert_text((20, 30), f"Question {index+1}")
            page.insert_htmlbox(fitz.Rect(20, 40, 420, 90), "سؤال")
            pix = fitz.Pixmap(fitz.csRGB, 800, 600, random.Random(index).randbytes(800*600*3), False)
            page.insert_image(fitz.Rect(10, 100, 200, 245), pixmap=pix)
        doc.save(path)


async def test_print_pdf_round_trip(tmp_path):
    source = tmp_path / "exam.pdf"
    worksheet(source)
    result = await DocumentService(config=_config(tmp_path, max_pages=3)).pdf_optimize(
        source, approved_path=source, tenant_id="tenant", workspace_id="workspace", actor_id="actor",
        export_dir=tmp_path / "exports")
    assert result.ok, result.message
    output = result.data.export_path
    assert output.stat().st_size < source.stat().st_size
    with fitz.open(source) as before, fitz.open(output) as after:
        assert len(after) == len(before) == 2
        for p, q in zip(before, after, strict=True):
            assert p.get_text() == q.get_text() and p.get_text().strip()
            assert len(q.get_image_info()) == 1
            assert q.get_image_info()[0]["bbox"][0] > 17
            assert all(row[1] != "n/a" for row in q.get_fonts())


@pytest.mark.parametrize("loss", ["page", "text", "image", "render"])
def test_verification_rejects_damage(tmp_path, loss):
    from kazma_core.documents.mutation_worker import WorkerError, _embed_print_fonts, _verify_print

    source = tmp_path / "exam.pdf"
    worksheet(source)
    with fitz.open(source) as before, fitz.open(source) as damaged:
        with pytest.raises(WorkerError, match="not embedded"):
            _verify_print(before, damaged, 0)
        _embed_print_fonts(damaged)
        _verify_print(before, damaged, 0)
        if loss == "page":
            damaged.delete_page(1)
        elif loss == "text":
            damaged[0].insert_text((25, 50), "changed")
            _embed_print_fonts(damaged)
        elif loss == "image":
            damaged[0].delete_image(damaged[0].get_images()[0][0])
        else:
            damaged[0].draw_rect(fitz.Rect(30, 100, 180, 220), fill=(0, 0, 0))
        with pytest.raises(WorkerError):
            _verify_print(before, damaged, 0)
