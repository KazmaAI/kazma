"""JSON-file protocol worker for bounded PDF operations and secure redaction."""

from __future__ import annotations

import hashlib
import io
import json
import os
import sys
from pathlib import Path
from typing import Any

_PROTOCOL_VERSION = 1


class WorkerError(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.safe_message = message


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def _write(path: Path, value: dict[str, Any]) -> None:
    payload = json.dumps(
        value, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    temporary = path.with_suffix(".writing")
    temporary.write_bytes(payload)
    os.replace(temporary, path)


def _load(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict) or value.get("protocol_version") != _PROTOCOL_VERSION:
        raise WorkerError("invalid_request", "Invalid PDF mutation request")
    return value


def _sources(request: dict[str, Any]) -> tuple[Path, ...]:
    values = request.get("sources")
    if not isinstance(values, list) or not values:
        raise WorkerError("invalid_request", "PDF mutation requires source files")
    if len(values) > int(request.get("max_files", 10)):
        raise WorkerError("document_limit_exceeded", "Too many PDF inputs")
    result: list[Path] = []
    aggregate = 0
    for item in values:
        if not isinstance(item, dict):
            raise WorkerError("invalid_request", "Invalid PDF source record")
        path = Path(str(item.get("path", ""))).resolve(strict=True)
        if not path.is_file() or _sha256(path) != item.get("sha256"):
            raise WorkerError("document_changed", "A PDF source changed before mutation")
        aggregate += path.stat().st_size
        if aggregate > int(request.get("max_aggregate_bytes", 50 * 1024 * 1024)):
            raise WorkerError("document_limit_exceeded", "PDF inputs exceed aggregate limit")
        result.append(path)
    return tuple(result)


def _reader(path: Path) -> Any:
    from pypdf import PdfReader

    reader = PdfReader(path, strict=True)
    if reader.is_encrypted:
        raise WorkerError("encrypted_document", "Encrypted PDFs are not supported")
    from .errors import DocumentSecurityError
    from .pdf_policy import assert_pdf_safe

    try:
        assert_pdf_safe(reader)
    except DocumentSecurityError as exc:
        raise WorkerError(exc.code, exc.safe_message) from exc
    return reader


def _merge(sources: tuple[Path, ...], output: Path, max_pages: int) -> dict[str, Any]:
    from pypdf import PdfWriter

    writer = PdfWriter()
    page_count = 0
    for source in sources:
        reader = _reader(source)
        page_count += len(reader.pages)
        if page_count > max_pages:
            writer.close()
            raise WorkerError("document_limit_exceeded", "Merged PDF exceeds page limit")
        for page in reader.pages:
            writer.add_page(page)
    writer.metadata = {}
    with output.open("wb") as handle:
        writer.write(handle)
    writer.close()
    return {"page_count": page_count, "input_count": len(sources)}


def _embed_print_fonts(doc: Any) -> None:
    import pymupdf as fitz

    seen = set()
    for page in doc:
        for xref, ext, kind, name, *_ in page.get_fonts():
            if ext != "n/a" or kind == "Type3" or xref in seen:
                continue
            seen.add(xref)
            if name not in fitz.Base14_fontnames or kind != "Type1":
                raise WorkerError("missing_font", "An exact missing PDF font is unavailable")
            font = fitz.Font(name)
            stream = doc.get_new_xref()
            doc.update_object(stream, "<</Subtype/Type1C>>")
            doc.update_stream(stream, font.buffer)
            box = " ".join(str(round(v * 1000)) for v in fitz.Rect(font.bbox))
            descriptor = doc.get_new_xref()
            flags = 4 if name in ("Symbol", "ZapfDingbats") else 32
            doc.update_object(descriptor, f"<</Type/FontDescriptor/FontName/{name}/Flags {flags}"
                              f"/FontBBox [{box}]/ItalicAngle {(-12 if font.is_italic else 0)}"
                              f"/Ascent {round(font.ascender * 1000)}/Descent {round(font.descender * 1000)}"
                              f"/CapHeight {round(font.glyph_bbox(72).y1 * 1000)}/StemV 80/FontFile3 {stream} 0 R>>")
            doc.xref_set_key(xref, "FontDescriptor", f"{descriptor} 0 R")


def _print_page(doc: Any, original: Any, index: int, margin: float) -> Any:
    import pymupdf as fitz

    page = original[index]
    rect = page.rect
    if min(rect.width, rect.height) <= margin * 2 or max(rect.width, rect.height) > 14400:
        raise WorkerError("invalid_page_range", "Unsafe PDF print dimensions")
    if page.first_widget or page.first_annot:
        raise WorkerError("unsupported_operation", "Printing would flatten annotations or interactive fields")
    target = doc.new_page(width=rect.width, height=rect.height)
    if page.get_contents():
        # show_pdf_page imports unrotated content. Let it calculate the
        # source PDF rectangle with the actual crop/media offsets intact,
        # then apply the reader's clockwise rotation exactly once.
        rotation = page.rotation
        page.set_rotation(0)
        try:
            target.show_pdf_page(fitz.Rect(margin, margin, rect.width - margin, rect.height - margin),
                                 original, index, keep_proportion=True, rotate=-rotation)
        finally:
            page.set_rotation(rotation)
    return target


def _print_navigation(original: Any, printed: Any, margin: float) -> None:
    import pymupdf as fitz

    transforms = []
    for page in original:
        w, h = page.rect.width, page.rect.height
        k = 1 - 2 * margin / min(w, h)
        transforms.append(fitz.Matrix(k, 0, 0, k, (1 - k) * w / 2, (1 - k) * h / 2))

    def destination(item: dict) -> None:
        kind = item.get("kind")
        if kind == fitz.LINK_GOTO and 0 <= item["page"] < len(transforms) and isinstance(item.get("to"), fitz.Point):
            item["to"] = item["to"] * transforms[item["page"]]
        elif kind not in (fitz.LINK_URI, fitz.LINK_NONE):
            raise WorkerError("unsupported_operation", "Cannot preserve this PDF link or bookmark destination")

    for i, page in enumerate(original):
        links = page.get_links()
        if len(links) != len(page.annot_xrefs()):
            raise WorkerError("unsupported_operation", "Cannot preserve all PDF annotations")
        for link in links:
            destination(link)
            link["from"] = link["from"] * transforms[i]
            printed[i].insert_link(link)
    toc = original.get_toc(simple=False)
    for entry in toc:
        destination(entry[3])
    if toc:
        printed.set_toc(toc, collapse=0)
    if labels := original.get_page_labels():
        printed.set_page_labels(labels)
    printed.set_metadata(original.metadata)


def _verify_picture(source: Any, page: Any, margin: float) -> None:
    """Render the untouched reader view directly, independently of PDF import."""
    import pymupdf as fitz
    from PIL import Image, ImageChops, ImageStat

    if not source.rect.is_valid or any(abs(a - b) > 0.01 for a, b in zip(source.rect, page.rect, strict=True)):
        raise WorkerError("invalid_output", "PDF page size changed")
    width, height = source.rect.width, source.rect.height
    scale = min(2, 1800 / max(width, height))
    fit = min((width - 2 * margin) / width, (height - 2 * margin) / height)
    # Preserve the fractional pixel offset when rendering small type.
    matrix = fitz.Matrix(scale * fit, 0, 0, scale * fit,
                         scale * (width - width * fit) / 2, scale * (height - height * fit) / 2)
    reference = source.get_pixmap(matrix=matrix, alpha=False)
    output = page.get_pixmap(matrix=fitz.Matrix(scale, scale), alpha=False)
    after = Image.frombytes("RGB", (output.width, output.height), output.samples)
    before = Image.new("RGB", after.size, "white")
    before.paste(Image.frombytes("RGB", (reference.width, reference.height), reference.samples),
                 (reference.x, reference.y))
    # Compare local colour averages before taking differences so that
    # resampling noise cancels, but a missing mark cannot hide in a page mean.
    diff = ImageChops.difference(before, after)
    tiles = ImageChops.difference(before.reduce(4), after.reduce(4))
    if max(ImageStat.Stat(diff).mean) > 4 or any(high > 65 for _, high in tiles.getextrema()):
        raise WorkerError("invalid_output", "Rendered PDF page changed")
    _verify_ink(source, page, fit)


def _darkest_nearby(gray: Any) -> Any:
    """The darkest pixel within two of each one: ``MinFilter(5)``, one axis at a time.

    The rank filter sorts 25 pixels for every one and was most of the time a
    long document took. White padding never wins, so the edges are the same.
    """
    from PIL import Image, ImageChops

    width, height = gray.size
    found = gray
    for across in (True, False):
        line = found
        for step in (-2, -1, 1, 2):
            moved = Image.new("L", (width, height), 255)
            moved.paste(line, (step, 0) if across else (0, step))
            found = ImageChops.darker(found, moved)
    return found


def _verify_ink(source: Any, page: Any, fit: float) -> None:
    """Look for ink lifted off the page, allowing a pixel of rasterisation drift.

    Compare with the ink that was there. Paper is 248 and above: a neighborhood
    that turned to paper while darker ink sat there is loss. So is a neighborhood
    that stayed under that line but is far lighter than the ink it covered, which
    is a black stroke painted 247 or 200. A recompressed picture in the print
    sample lightens a neighborhood by at most 16, so a gap of 64 is the loss.
    """
    import pymupdf as fitz
    from PIL import Image, ImageChops

    width, height = source.rect.width, source.rect.height
    scale = min(6, 3600 / max(width, height))

    def gray(view, factor):
        matrix = fitz.Matrix(scale * factor, 0, 0, scale * factor,
                             scale * width * (1 - factor) / 2, scale * height * (1 - factor) / 2)
        pix = view.get_pixmap(matrix=matrix, colorspace=fitz.csGRAY, alpha=False)
        return Image.frombytes("L", (pix.width, pix.height), pix.samples), (pix.x, pix.y)

    after, _ = gray(page, 1)
    ink, offset = gray(source, fit)
    before = Image.new("L", after.size, 255)
    before.paste(ink, offset)
    if before == after:
        return
    # The darkest pixel nearby. A mark that moved by a pixel is still there.
    # Texture loss inside photographs is handled by the colour comparison above.
    nearby = _darkest_nearby(after)
    blank = nearby.point([0] * 248 + [255] * 8)
    if ImageChops.subtract(blank, before).getextrema()[1] > 16:
        raise WorkerError("invalid_output", "Rendered PDF ink disappeared")
    if ImageChops.subtract(nearby, before).getextrema()[1] > 64:
        raise WorkerError("invalid_output", "Rendered PDF ink disappeared")


def _check_destination(original: Any, old: dict, new: dict, margin: float, index: int | None = None) -> None:
    """Check read-back destinations in reader coordinates, including cross-page links."""
    def check_position(page_number: int, key: str) -> None:
        box = original[page_number].rect
        inset = margin / min(box.width, box.height)
        for n, value in enumerate(old[key]):
            extent = box.height if n % 2 else box.width
            expected = value + (extent - 2 * value) * inset
            if abs(expected - new[key][n]) > 0.1:
                raise WorkerError("invalid_output", "PDF navigation position changed")

    if any(old.get(key) != new.get(key) for key in ("kind", "uri", "page")):
        raise WorkerError("invalid_output", "PDF navigation destination changed")
    if index is not None:
        check_position(index, "from")
    if "to" in old:
        if new.get("to") is None:
            raise WorkerError("invalid_output", "PDF navigation destination missing")
        check_position(old["page"], "to")


def _outline_key(entry: list) -> tuple:
    """Title and destination, not the order the file happened to store them."""
    dest = entry[3] if len(entry) > 3 and isinstance(entry[3], dict) else {}
    point = dest.get("to") or ()
    where = tuple(round(float(value), 2) for value in point) if isinstance(point, (list, tuple)) else ()
    return (str(entry[1]), int(entry[0]), dest.get("kind"), dest.get("uri") or "",
            dest.get("page", entry[2] if len(entry) > 2 else None), where)


def _outlines(doc: Any) -> list:
    return sorted(doc.get_toc(False), key=_outline_key)


def _verify_print(original: Any, printed: Any, margin: float) -> None:
    if len(original) != len(printed):
        raise WorkerError("invalid_output", "PDF page count changed")
    outlines = _outlines(original), _outlines(printed)
    if ([_outline_key(item) for item in outlines[0]] != [_outline_key(item) for item in outlines[1]]
            or original.get_page_labels() != printed.get_page_labels()
            or original.metadata.get("title") != printed.metadata.get("title")):
        raise WorkerError("invalid_output", "PDF title, bookmarks or labels changed")
    for old, new in zip(outlines[0], outlines[1], strict=True):
        _check_destination(original, old[3], new[3], margin)
    for i, page in enumerate(printed):
        source = original[i]
        if any(ext == "n/a" and kind != "Type3" for _, ext, kind, *_ in page.get_fonts()):
            raise WorkerError("missing_font", "A print font was not embedded")
        if source.get_text() != page.get_text() or len(source.get_image_info()) != len(page.get_image_info()):
            raise WorkerError("invalid_output", "PDF text or picture count changed")
        old_links, new_links = source.get_links(), page.get_links()
        if len(old_links) != len(new_links):
            raise WorkerError("invalid_output", "PDF links changed")
        # The page transform is monotone. Match equal destinations by location
        # without discarding duplicate links or depending on annotation order.
        def location(link):
            return (link.get("kind"), link.get("uri") or "", link.get("page", -1),
                    tuple(link["from"]), tuple(link.get("to") or ()))

        for old_link, new_link in zip(sorted(old_links, key=location), sorted(new_links, key=location), strict=True):
            _check_destination(original, old_link, new_link, margin, i)
        _verify_picture(source, page, margin)


def _optimize(source: Path, output: Path, max_pages: int, dpi: int, margin_mm: float) -> dict[str, Any]:
    import pymupdf as fitz

    if not 150 <= dpi <= 600 or not 0 <= margin_mm <= 25:
        raise WorkerError("invalid_request", "Use 150–600 dpi and a margin of 0–25 mm")
    if not 0 < len(_reader(source).pages) <= max_pages:
        raise WorkerError("document_limit_exceeded", "PDF exceeds the page limit")
    margin = margin_mm * 72 / 25.4
    with fitz.open(source) as doc, fitz.open() as result:
        doc.rewrite_images(dpi_threshold=dpi + 1, dpi_target=dpi, quality=88, bitonal=False)
        _embed_print_fonts(doc)
        for i in range(len(doc)):
            _print_page(result, doc, i, margin)
        _print_navigation(doc, result, margin)
        result.subset_fonts()
        result.save(output, garbage=4, deflate=True, use_objstms=1)
    with fitz.open(source) as original, fitz.open(output) as printed:
        _verify_print(original, printed, margin)
        pages = len(printed)
    before, after = source.stat().st_size, output.stat().st_size
    if after >= before:
        raise WorkerError("no_size_reduction", f"PDF did not shrink ({before} to {after} bytes)")
    return {"page_count": pages, "before_bytes": before, "after_bytes": after, "dpi": dpi, "margin_mm": margin_mm}


def _split(
    source: Path, output: Path, max_pages: int, start_page: int, end_page: int
) -> dict[str, Any]:
    from pypdf import PdfWriter

    reader = _reader(source)
    total = len(reader.pages)
    end = total if end_page == 0 else end_page
    if start_page < 1 or end < start_page or end > total:
        raise WorkerError("invalid_page_range", "Requested PDF page range is invalid")
    count = end - start_page + 1
    if count > max_pages:
        raise WorkerError("document_limit_exceeded", "Split output exceeds page limit")
    writer = PdfWriter()
    for index in range(start_page - 1, end):
        writer.add_page(reader.pages[index])
    writer.metadata = {}
    with output.open("wb") as handle:
        writer.write(handle)
    writer.close()
    return {"page_count": count, "source_page_count": total, "start_page": start_page, "end_page": end}


def _info(source: Path, max_pages: int) -> dict[str, Any]:
    reader = _reader(source)
    pages = len(reader.pages)
    if pages > max_pages:
        raise WorkerError("document_limit_exceeded", "PDF exceeds page limit")
    metadata = reader.metadata or {}
    fields = reader.get_fields() or {}
    first = reader.pages[0] if pages else None
    return {
        "page_count": pages,
        "title": str(metadata.get("/Title", "")),
        "author": str(metadata.get("/Author", "")),
        "subject": str(metadata.get("/Subject", "")),
        "creator": str(metadata.get("/Creator", "")),
        "producer": str(metadata.get("/Producer", "")),
        "field_names": sorted(str(name) for name in fields),
        "first_page": (
            {
                "width": float(first.mediabox.width),
                "height": float(first.mediabox.height),
                "rotation": int(first.get("/Rotate", 0)),
            }
            if first is not None
            else None
        ),
    }


def _fill_form(
    source: Path, output: Path, max_pages: int, fields: dict[str, str]
) -> tuple[dict[str, Any], list[str]]:
    from pypdf import PdfWriter

    reader = _reader(source)
    if len(reader.pages) > max_pages:
        raise WorkerError("document_limit_exceeded", "PDF exceeds page limit")
    root = reader.trailer.get("/Root", {})
    acroform = root.get("/AcroForm")
    if acroform is not None and "/XFA" in acroform.get_object():
        raise WorkerError("unsupported_pdf_form", "XFA forms are not supported")
    available = reader.get_fields() or {}
    unknown = sorted(set(fields) - set(available))
    if unknown:
        raise WorkerError("unknown_form_field", "One or more requested form fields do not exist")
    if not fields:
        raise WorkerError("invalid_request", "At least one form field value is required")
    writer = PdfWriter()
    writer.append(reader)
    for page in writer.pages:
        writer.update_page_form_field_values(page, fields, auto_regenerate=False)
    writer.metadata = {}
    with output.open("wb") as handle:
        writer.write(handle)
    writer.close()
    return (
        {"page_count": len(reader.pages), "fields_filled": len(fields)},
        ("Output form fields remain editable; scripts/actions were rejected",),
    )


def _term_in_bytes(payload: bytes, term: str) -> bool:
    variants = (
        term.encode("utf-8"),
        term.encode("utf-16-le"),
        term.encode("utf-16-be"),
    )
    lowered = payload.lower()
    return any(value.lower() in lowered for value in variants if value)


def _redact(
    source: Path,
    output: Path,
    max_pages: int,
    terms: list[str],
) -> dict[str, Any]:
    import fitz
    from PIL import Image, ImageDraw

    if not terms or any(not isinstance(term, str) or not term.strip() for term in terms):
        raise WorkerError("invalid_request", "Redaction requires non-empty text terms")
    if len(terms) > 100 or sum(len(term) for term in terms) > 10_000:
        raise WorkerError("document_limit_exceeded", "Redaction term limit exceeded")
    # The shared active-content policy before PyMuPDF opens the source, as
    # for every other mutation (redaction alone skipped it until 2026-10-13).
    _reader(source)
    source_doc = fitz.open(source)
    if source_doc.needs_pass:
        source_doc.close()
        raise WorkerError("encrypted_document", "Encrypted PDFs are not supported")
    if source_doc.page_count > max_pages:
        source_doc.close()
        raise WorkerError("document_limit_exceeded", "PDF exceeds page limit")
    for page_index in range(source_doc.page_count):
        page = source_doc.load_page(page_index)
        raw_blocks = page.get_text("rawdict").get("blocks", [])
        has_non_text_blocks = any(block.get("type") != 0 for block in raw_blocks)
        if has_non_text_blocks or page.get_images(full=True) or page.get_drawings():
            source_doc.close()
            raise WorkerError(
                "redaction_source_not_verifiable",
                "Secure automatic redaction requires text-only PDF pages; "
                "image or vector content requires reviewed redaction",
            )
    output_doc = fitz.open()
    counts: list[int] = []
    matched_pages: list[int] = []
    term_counts = [0 for _ in terms]
    matrix = fitz.Matrix(200 / 72, 200 / 72)
    for page_index in range(source_doc.page_count):
        page = source_doc.load_page(page_index)
        rectangles = []
        for term_index, term in enumerate(terms):
            matches = page.search_for(term, quads=False)
            term_counts[term_index] += len(matches)
            rectangles.extend(matches)
        pixmap = page.get_pixmap(matrix=matrix, alpha=False, annots=False)
        image = Image.frombytes("RGB", (pixmap.width, pixmap.height), pixmap.samples)
        draw = ImageDraw.Draw(image)
        scale_x = pixmap.width / page.rect.width
        scale_y = pixmap.height / page.rect.height
        for rect in rectangles:
            draw.rectangle(
                (
                    max(0, int(rect.x0 * scale_x) - 2),
                    max(0, int(rect.y0 * scale_y) - 2),
                    min(pixmap.width, int(rect.x1 * scale_x) + 2),
                    min(pixmap.height, int(rect.y1 * scale_y) + 2),
                ),
                fill="black",
            )
        if rectangles:
            matched_pages.append(page_index + 1)
        counts.append(len(rectangles))
        image_bytes = io.BytesIO()
        image.save(image_bytes, format="PNG", optimize=False)
        rebuilt = output_doc.new_page(width=page.rect.width, height=page.rect.height)
        rebuilt.insert_image(rebuilt.rect, stream=image_bytes.getvalue())
        image.close()
    source_doc.close()
    if any(count == 0 for count in term_counts):
        output_doc.close()
        raise WorkerError(
            "redaction_term_not_located",
            "One or more redaction terms could not be located with verifiable coordinates",
        )
    output_doc.set_metadata({})
    output_doc.save(output, garbage=4, clean=True, deflate=True, incremental=False)
    output_doc.close()

    checks = {
        "text_reextract": False,
        "raw_bytes": False,
        "structure": False,
        "rendered_pages": False,
    }
    verify = fitz.open(output)
    try:
        extracted = "\n".join(page.get_text("text") for page in verify)
        if any(term.casefold() in extracted.casefold() for term in terms):
            raise WorkerError("redaction_verification_failed", "Redacted text remains extractable")
        checks["text_reextract"] = True
        raw = output.read_bytes()
        if any(_term_in_bytes(raw, term) for term in terms):
            raise WorkerError("redaction_verification_failed", "Redacted text remains in PDF bytes")
        checks["raw_bytes"] = True
        metadata_fields = (
            "title",
            "author",
            "subject",
            "keywords",
            "creator",
            "producer",
            "creationDate",
            "modDate",
            "trapped",
        )
        if any(verify.metadata.get(key) for key in metadata_fields) or verify.embfile_count():
            raise WorkerError("redaction_verification_failed", "PDF metadata or attachments remain")
        for page in verify:
            if page.first_annot is not None or page.first_widget is not None:
                raise WorkerError("redaction_verification_failed", "PDF annotations or forms remain")
        checks["structure"] = True
        if verify.page_count != len(counts) or verify.page_count == 0:
            raise WorkerError(
                "redaction_verification_failed", "Redacted PDF page structure changed"
            )
        for page in verify:
            pixmap = page.get_pixmap(matrix=fitz.Matrix(0.25, 0.25), alpha=False)
            if pixmap.width <= 0 or pixmap.height <= 0 or not pixmap.samples:
                raise WorkerError("redaction_verification_failed", "A redacted page did not render")
        checks["rendered_pages"] = True
    finally:
        verify.close()
    return {
        "matches_removed": sum(counts),
        "pages_redacted": matched_pages,
        "page_match_counts": counts,
        "checks": checks,
    }


def _validate_output(path: Path, expected_pages: int | None = None) -> None:
    reader = _reader(path)
    if not reader.pages:
        raise WorkerError("invalid_output", "PDF output contains no pages")
    if expected_pages is not None and len(reader.pages) != expected_pages:
        raise WorkerError("invalid_output", "PDF output page count changed unexpectedly")


def execute(request_path: Path, result_path: Path) -> int:
    try:
        request = _load(request_path)
        request_path.unlink(missing_ok=True)
        operation = str(request.get("operation", ""))
        sources = _sources(request)
        max_pages = int(request.get("max_pages", 500))
        report: dict[str, Any]
        warnings: tuple[str, ...] = ()
        if operation == "pdf:info":
            report = _info(sources[0], max_pages)
            if _sha256(sources[0]) != request["sources"][0]["sha256"]:
                raise WorkerError("document_changed", "PDF source changed during inspection")
            _write(
                result_path,
                {
                    "protocol_version": _PROTOCOL_VERSION,
                    "ok": True,
                    "code": "ok",
                    "message": "PDF inspected",
                    "source_sha256": [item["sha256"] for item in request["sources"]],
                    "report": report,
                },
            )
            return 0
        output = result_path.parent / str(request.get("output_name", ""))
        if output.parent != result_path.parent or output.name != "output.pdf":
            raise WorkerError("invalid_request", "Invalid PDF worker output path")
        if operation == "pdf:merge":
            report = _merge(sources, output, max_pages)
        elif operation == "pdf:optimize":
            report = _optimize(sources[0], output, max_pages, int(request["dpi"]), float(request["margin_mm"]))
        elif operation == "pdf:split":
            report = _split(
                sources[0],
                output,
                max_pages,
                int(request.get("start_page", 1)),
                int(request.get("end_page", 0)),
            )
        elif operation == "pdf:fill-form":
            values = request.get("fields")
            if not isinstance(values, dict) or any(
                not isinstance(key, str) or not isinstance(value, str)
                for key, value in values.items()
            ):
                raise WorkerError("invalid_request", "PDF form fields must map strings to strings")
            report, warnings = _fill_form(sources[0], output, max_pages, values)
        elif operation == "pdf:redact":
            values = request.get("terms")
            if not isinstance(values, list):
                raise WorkerError("invalid_request", "Invalid redaction terms")
            report = _redact(sources[0], output, max_pages, values)
        else:
            raise WorkerError("unsupported_operation", "Unsupported PDF operation")
        for path, record in zip(sources, request["sources"], strict=True):
            if _sha256(path) != record["sha256"]:
                raise WorkerError("document_changed", "A PDF source changed during mutation")
        if output.stat().st_size > int(request.get("max_output_bytes", 256 * 1024 * 1024)):
            output.unlink(missing_ok=True)
            raise WorkerError("document_limit_exceeded", "PDF output exceeds configured limit")
        _validate_output(output, int(report["page_count"]) if "page_count" in report else None)
        _write(
            result_path,
            {
                "protocol_version": _PROTOCOL_VERSION,
                "ok": True,
                "code": "ok",
                "message": "PDF operation completed",
                "renderer": str(request.get("renderer")),
                "renderer_version": str(request.get("renderer_version", "1")),
                "source_sha256": [item["sha256"] for item in request["sources"]],
                "output_name": output.name,
                "output_extension": "pdf",
                "output_mime_type": "application/pdf",
                "output_size": output.stat().st_size,
                "output_sha256": _sha256(output),
                "warnings": list(warnings),
                "report": report,
            },
        )
        return 0
    except WorkerError as exc:
        _write(
            result_path,
            {
                "protocol_version": _PROTOCOL_VERSION,
                "ok": False,
                "code": exc.code,
                "message": exc.safe_message,
            },
        )
        return 0
    except Exception as exc:
        _write(
            result_path,
            {
                "protocol_version": _PROTOCOL_VERSION,
                "ok": False,
                "code": "mutation_worker_failure",
                "message": f"PDF operation failed safely ({type(exc).__name__})",
            },
        )
        return 1


def main() -> int:
    from .worker_process import mark

    mark()  # a worker: its own engines, never Kazma's settings
    if len(sys.argv) != 3:
        return 2
    return execute(Path(sys.argv[1]), Path(sys.argv[2]))


if __name__ == "__main__":
    raise SystemExit(main())
