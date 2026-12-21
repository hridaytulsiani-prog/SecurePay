from __future__ import annotations

import argparse
import json
import re
from collections import Counter
from pathlib import Path
from typing import Any

from pypdf import PdfReader
from pypdf.generic import DictionaryObject, IndirectObject

from label_checker.pdf_internal_segments_loader import (
    analyze_pdf as analyze_internal_pdf,
    _barcode_text_summary,
    _barcode_values_summary,
    _build_barcode_baseline,
    _build_content_grammar_baseline,
    _build_writer_behavior_baseline,
    _label_name_summary,
    _object_serialization_detail,
)


PDF_OPERATOR_RE = re.compile(r"(?<!/)(?:\b([A-Za-z][A-Za-z0-9\*'\"]{0,2})\b|(['\"]))")


def main() -> int:
    parser = argparse.ArgumentParser(description="Run a Sequel-specific PDF structural check.")
    parser.add_argument("--real-dir", default="test_labels/sequel/original")
    parser.add_argument("--candidate-dir", default="test_labels/sequel/Fake")
    parser.add_argument("--html-out", default="output/sequel_label_report.html")
    parser.add_argument("--json-out", default="output/sequel_label_report.json")
    args = parser.parse_args()

    real_files = _pdfs_in(args.real_dir)
    candidate_files = _pdfs_in(args.candidate_dir)
    if not real_files:
        raise SystemExit("No PDF files found in Sequel --real-dir.")
    if not candidate_files:
        raise SystemExit("No PDF files found in Sequel --candidate-dir.")

    grammar_baseline = _build_content_grammar_baseline(real_files)
    barcode_baseline = _build_barcode_baseline(real_files)
    writer_baseline = _build_writer_behavior_baseline(real_files)

    real_rows = [_analyze_sequel(path, "real", grammar_baseline, barcode_baseline, writer_baseline) for path in real_files]
    baseline = _build_sequel_baseline(real_rows)
    for row in real_rows:
        row["score"] = 100
        row["verdict"] = "BASELINE REAL SAMPLE"
        row["score_breakdown"] = []
        row["notes"] = []

    candidate_rows = [
        _score_candidate(_analyze_sequel(path, "candidate", grammar_baseline, barcode_baseline, writer_baseline), baseline)
        for path in candidate_files
    ]

    payload = {
        "carrier": "sequel",
        "scoring": "Rule-based gate check. SEQUEL PASSED only when Writer chain, Creator, PDF header, Font families, Object count, Page stream compression, Text grammar, Text positioning, Object serialization, Graphics state, Font embedding, Embedded font programs, Page size, Printed docket, ModDate-absent, and Incremental saves all match a real Sequel sample. Any one mismatch makes the candidate SEQUEL SUSPICIOUS.",
        "baseline_note": (
            "Only one genuine Sequel sample is currently available, so every gate is an exact match "
            "against it. Add two or more real samples covering each generator family before relying "
            "on the verdict for new shipments."
        ),
        "real": real_rows,
        "candidates": candidate_rows,
    }
    _write_json(args.json_out, payload)
    _write_html(args.html_out, payload)
    _print_summary(real_rows, candidate_rows)
    return 0


def _pdfs_in(path: str) -> list[Path]:
    root = Path(path)
    return sorted(file for file in root.rglob("*.pdf") if file.is_file())


def check_sequel_pdf(candidate_path: str | Path, real_dir: str | Path = "test_labels/sequel/original") -> dict[str, Any]:
    real_files = _pdfs_in(str(real_dir))
    if not real_files:
        raise RuntimeError("No PDF files found in Sequel real baseline directory.")

    grammar_baseline = _build_content_grammar_baseline(real_files)
    barcode_baseline = _build_barcode_baseline(real_files)
    writer_baseline = _build_writer_behavior_baseline(real_files)
    real_rows = [_analyze_sequel(path, "real", grammar_baseline, barcode_baseline, writer_baseline) for path in real_files]
    baseline = _build_sequel_baseline(real_rows)
    return _score_candidate(_analyze_sequel(Path(candidate_path), "candidate", grammar_baseline, barcode_baseline, writer_baseline), baseline)


def _analyze_sequel(
    path: Path,
    kind: str,
    grammar_baseline: dict[str, Any],
    barcode_baseline: dict[str, Any],
    writer_baseline: dict[str, Any],
) -> dict[str, Any]:
    internal = analyze_internal_pdf(
        path,
        grammar_baseline=grammar_baseline,
        barcode_baseline=barcode_baseline,
        writer_baseline=writer_baseline,
    ).to_dict()
    stats = internal.setdefault("stats", {})
    stats["kind"] = kind
    stats["object_serialization"] = _object_serialization_detail(stats)
    stats.update(_extract_sequel_stats(path))
    internal["path"] = str(path)
    return internal


def _extract_sequel_stats(path: Path) -> dict[str, Any]:
    data = path.read_bytes()
    reader = PdfReader(str(path), strict=False)
    metadata = reader.metadata or {}
    title = str(metadata.get("/Title", "") or "").replace("\x00", "")
    producer = str(metadata.get("/Producer", "") or "").replace("\x00", "")
    creator = str(metadata.get("/Creator", "") or "").replace("\x00", "")
    page_resource = _page_resource_stats(reader)
    content = _content_stats(reader)
    fonts = _font_stats(reader)
    text = "\n".join((page.extract_text() or "") for page in reader.pages)
    barcode_values = _safe_list_from_internal(path)
    geometry = _page_geometry(reader)
    images = _image_assets(reader)
    visual = _visual_layer(path)
    stream_texts = _page_stream_texts(reader)
    prominent_docket, prominent_size = _prominent_number(stream_texts)
    fields = _required_fields(
        text, barcode_values,
        sized_docket=prominent_docket,
        visual_docket=visual.get("visual_docket") or "",
    )
    fields["prominent_docket"] = prominent_docket or "-"
    fields["prominent_docket_size"] = prominent_size

    stats: dict[str, Any] = {
        "producer": producer,
        "creator": creator,
        "title": title,
        "title_marker": "sequel" if "sequel" in title.lower() else "-",
        "metadata_keys": sorted(str(key) for key in metadata.keys()),
        "metadata_default_keys": sorted(key for key in ("author", "subject", "keywords", "trapped") if f"/{key.title()}" in metadata),
        "creation_date": str(metadata.get("/CreationDate", "") or ""),
        "mod_date": str(metadata.get("/ModDate", "") or ""),
        "has_mod_date": bool(str(metadata.get("/ModDate", "") or "")),
        "file_size": len(data),
        "pdf_header": _pdf_header(data),
        "header_offset": _header_offset(data),
        "xref_entry_count": len(re.findall(rb"(?m)^\s*\d{10}\s+\d{5}\s+[nf]\s*$", data)),
        "object_count": len(re.findall(rb"\d+ \d+ obj\b", data)),
        "eof_count": len(re.findall(rb"%%EOF", data)),
        "prev_count": len(re.findall(rb"/Prev\b", data)),
        "startxref_count": len(re.findall(rb"startxref", data)),
        "reportlab_marker_count": len(re.findall(rb"ReportLab", data)),
        "has_reportlab_comment": bool(re.search(rb"ReportLab generated PDF document", data)),
        "annot_count": len(re.findall(rb"/Annots", data)),
        "rotate_count": len(re.findall(rb"/Rotate", data)),
        "flate_count": len(re.findall(rb"FlateDecode", data)),
        "embedded_program_count": len(re.findall(rb"/FontFile", data)),
        "page_count": len(reader.pages),
        **page_resource,
        **content,
        **fonts,
        **geometry,
        **images,
        **fields,
        **visual,
    }
    stats["barcode_payload_summary"] = _barcode_payload_summary(text, barcode_values)
    return stats


def _safe_list_from_internal(path: Path) -> list[str]:
    try:
        report = analyze_internal_pdf(path).to_dict()
        return [str(item) for item in (report.get("stats") or {}).get("barcode_values") or []]
    except Exception:
        return []


def _pdf_header(data: bytes) -> str:
    match = re.search(rb"%PDF-\d\.\d", data[:64])
    return match.group(0).decode("ascii", errors="ignore") if match else "-"


def _header_offset(data: bytes) -> int:
    idx = data.find(b"%PDF-")
    return idx if idx >= 0 else -1


def _page_resource_stats(reader: PdfReader) -> dict[str, Any]:
    has_xobject = False
    has_extgstate = False
    has_pattern = False
    xobject_count = 0
    image_xobjects = 0
    form_xobjects = 0
    for page in reader.pages:
        resources = _resolve(page.get("/Resources"))
        if not isinstance(resources, DictionaryObject):
            continue
        xobjects = _resolve(resources.get("/XObject"))
        extgstate = _resolve(resources.get("/ExtGState"))
        pattern = _resolve(resources.get("/Pattern"))
        has_xobject = has_xobject or isinstance(xobjects, DictionaryObject)
        has_extgstate = has_extgstate or isinstance(extgstate, DictionaryObject)
        has_pattern = has_pattern or isinstance(pattern, DictionaryObject)
        if isinstance(xobjects, DictionaryObject):
            xobject_count += len(xobjects)
            for obj in xobjects.values():
                resolved = _resolve(obj)
                if not isinstance(resolved, DictionaryObject):
                    continue
                subtype = str(resolved.get("/Subtype") or "")
                if subtype == "/Image":
                    image_xobjects += 1
                elif subtype == "/Form":
                    form_xobjects += 1
    parts = []
    if has_xobject:
        parts.append("/XObject")
    if has_extgstate:
        parts.append("/ExtGState")
    if has_pattern:
        parts.append("/Pattern")
    return {
        "page_resources_summary": ", ".join(parts) if parts else "none",
        "has_xobject_resource": has_xobject,
        "xobject_count": xobject_count,
        "image_xobject_count": image_xobjects,
        "form_xobject_count": form_xobjects,
    }


def _page_stream_texts(reader: PdfReader) -> list[str]:
    """Decompressed page content streams as text (one entry per page)."""
    out: list[str] = []
    for page in reader.pages:
        try:
            contents = page.get_contents()
            raw = contents.get_data() if contents is not None else b""
        except Exception:
            raw = b""
        out.append(raw.decode("latin-1", errors="ignore"))
    return out


def _prominent_number(pages_text: list[str]) -> tuple[str, float]:
    """The biggest-printed digit token, from Tf font-size operators.

    The docket/AWB is the largest number on a courier label. This walks the
    content stream in order, remembers the most recent `/F.. <size> Tf`, and
    attributes every shown string — `(...) Tj` or `[...] TJ` — to that size.
    Needs no renderer and no barcode decoder; a re-typed number keeps its
    size rank only if the forger re-lays-out the whole label.
    """
    token_size: dict[str, float] = {}
    token_re = re.compile(r"/\S+\s+(?P<size>[\d.]+)\s+Tf|(?P<str>\((?:\\.|[^\\()])*\))")
    word_re = re.compile(r"[A-Za-z0-9-]*\d[A-Za-z0-9-]*")
    for text in pages_text:
        current = 0.0
        for match in token_re.finditer(text):
            size = match.group("size")
            if size is not None:
                try:
                    current = float(size)
                except ValueError:
                    pass
                continue
            inner = (match.group("str") or "")[1:-1].replace("\\", "")
            for tok in word_re.findall(inner):
                tok = tok.strip("-")
                if len(tok) >= 6:
                    token_size[tok] = max(token_size.get(tok, 0.0), current)
    if not token_size:
        return "", 0.0
    best = sorted(token_size.items(), key=lambda item: (item[1], len(item[0])), reverse=True)[0]
    return best[0], round(best[1], 1)


def _content_stats(reader: PdfReader) -> dict[str, Any]:
    ops: dict[str, int] = {}
    stream_sizes: list[int] = []
    for text in _page_stream_texts(reader):
        stream_sizes.append(len(text))
        for match in PDF_OPERATOR_RE.finditer(text):
            op = match.group(1) or match.group(2) or ""
            ops[op] = ops.get(op, 0) + 1
    f_count = ops.get("f", 0) + ops.get("F", 0)
    return {
        "content_stream_size": sum(stream_sizes),
        "operation_count": sum(ops.values()),
        "tj_count": ops.get("Tj", 0),
        "tj_array_count": ops.get("TJ", 0),
        "td_count": ops.get("Td", 0),
        "tf_count": ops.get("Tf", 0),
        "tl_count": ops.get("TL", 0),
        "t_star_count": ops.get("T*", 0),
        "td_tf_tj_total": ops.get("Td", 0) + ops.get("TD", 0) + ops.get("Tf", 0) + ops.get("Tj", 0) + ops.get("TJ", 0),
        "fill_f_count": f_count,
        "fill_f_star_count": ops.get("f*", 0),
        "rect_count": ops.get("re", 0),
        "line_count": ops.get("l", 0),
        "image_draw_ops": ops.get("Do", 0),
        "inline_image_ops": ops.get("BI", 0),
        "graphics_state_summary": _graphics_state_summary(ops),
    }


def _graphics_state_summary(ops: dict[str, int]) -> str:
    gs = ops.get("gs", 0)
    j_op = ops.get("J", 0)
    d_op = ops.get("d", 0)
    if gs == 0 and j_op == 0 and d_op == 0:
        return "absent"
    return f"gs={gs}, J={j_op}, d={d_op}"


def _font_stats(reader: PdfReader) -> dict[str, Any]:
    fonts: list[str] = []
    raw_fonts: list[str] = []
    embedded: list[str] = []
    nonembedded: list[str] = []
    for page in reader.pages:
        resources = _resolve(page.get("/Resources"))
        if not isinstance(resources, DictionaryObject):
            continue
        font_dict = _resolve(resources.get("/Font"))
        if not isinstance(font_dict, DictionaryObject):
            continue
        for key, value in font_dict.items():
            font = _resolve(value)
            if not isinstance(font, DictionaryObject):
                continue
            raw = str(font.get("/BaseFont") or key).lstrip("/")
            raw_fonts.append(raw)
            base = raw.split("+", 1)[1] if "+" in raw else raw
            fonts.append(base)
            descriptor = _resolve(font.get("/FontDescriptor"))
            is_embedded = isinstance(descriptor, DictionaryObject) and any(
                descriptor.get(name) is not None for name in ("/FontFile", "/FontFile2", "/FontFile3")
            )
            (embedded if is_embedded else nonembedded).append(base)
    return {
        "font_families": sorted(set(fonts)),
        "raw_font_names": sorted(set(raw_fonts)),
        "legacy_font_set": ", ".join(sorted(set(fonts))) or "-",
        "embedded_fonts": sorted(set(embedded)),
        "nonembedded_fonts": sorted(set(nonembedded)),
    }


def _image_assets(reader: PdfReader) -> dict[str, Any]:
    """Raster images embedded in the label: dimensions plus a content hash.

    A script rebuild (ReportLab default flow) re-renders or re-compresses
    artwork, so its bytes — and therefore these hashes — never match the
    genuine pipeline's assets even when the picture looks the same.
    """
    import hashlib

    hashes: list[str] = []
    details: list[str] = []
    for page in reader.pages:
        resources = _resolve(page.get("/Resources"))
        if not isinstance(resources, DictionaryObject):
            continue
        xobjects = _resolve(resources.get("/XObject"))
        if not isinstance(xobjects, DictionaryObject):
            continue
        for obj in xobjects.values():
            resolved = _resolve(obj)
            if not isinstance(resolved, DictionaryObject):
                continue
            if str(resolved.get("/Subtype") or "") != "/Image":
                continue
            try:
                raw = resolved.get_data()
            except Exception:
                continue
            digest = hashlib.sha256(raw).hexdigest()[:16]
            hashes.append(digest)
            width = resolved.get("/Width", "?")
            height = resolved.get("/Height", "?")
            details.append(f"{width}x{height}:{digest}")
    return {
        "image_asset_count": len(hashes),
        "image_asset_hashes": sorted(set(hashes)),
        "image_asset_summary": ", ".join(sorted(set(details))) or "none",
    }


def _page_geometry(reader: PdfReader) -> dict[str, Any]:
    sizes: list[str] = []
    for page in reader.pages:
        try:
            box = page.mediabox
            sizes.append(f"{int(float(box.width))}x{int(float(box.height))}")
        except Exception:
            continue
    sizes = sorted(set(sizes))
    return {"page_sizes": sizes, "page_size_summary": ", ".join(sizes) or "-"}


def _visual_layer(path: Path) -> dict[str, Any]:
    """Second layer: how the label RENDERS, not what its bytes say.

    A script can copy bytes but rarely reproduces the exact rendered mix:
    text colour palette and vector barcode bars. Runs only when PyMuPDF is
    available; otherwise reports itself as unchecked (never fails).
    """
    try:
        import pymupdf as fitz
    except Exception:
        return {
            "visual_text_colours": "not checked; PyMuPDF unavailable",
            "visual_barcode_bars": "not checked; PyMuPDF unavailable",
            "visual_docket": "",
            "visual_docket_size": 0,
        }
    try:
        doc = fitz.open(str(path))
    except Exception:
        return {
            "visual_text_colours": "not checked; open failed",
            "visual_barcode_bars": "not checked; open failed",
            "visual_docket": "",
            "visual_docket_size": 0,
        }
    colours: dict[str, int] = {}
    bars = 0
    prominent: dict[str, float] = {}
    for page in doc:
        for block in page.get_text("dict").get("blocks", []):
            for line in block.get("lines", []):
                for span in line.get("spans", []):
                    key = f"#{int(span.get('color', 0)):06x}"
                    colours[key] = colours.get(key, 0) + 1
                    size = float(span.get("size", 0) or 0)
                    for tok in re.findall(r"[A-Za-z0-9-]*\d[A-Za-z0-9-]*", span.get("text", "")):
                        tok = tok.strip("-")
                        if len(tok) >= 6:
                            prominent[tok] = max(prominent.get(tok, 0.0), size)
        for drawing in page.get_drawings():
            rect = drawing.get("rect")
            try:
                w, h = float(rect.width), float(rect.height)
            except Exception:
                continue
            if h > 20 and 0 < w <= 3:
                bars += 1
    top = sorted(colours.items(), key=lambda item: item[1], reverse=True)[:4]
    # The docket/AWB is the biggest number printed on a courier label — a
    # forger re-typing it cannot change its size rank without re-laying-out
    # the whole label.
    best = sorted(prominent.items(), key=lambda item: (item[1], len(item[0])), reverse=True)
    return {
        "visual_text_colours": ", ".join(f"{c}:{n}" for c, n in top) or "-",
        "visual_barcode_bars": f"vector bars={bars}" if bars >= 20 else "no vector barcode bars",
        "visual_docket": best[0][0] if best else "",
        "visual_docket_size": round(best[0][1], 1) if best else 0,
    }


def _required_fields(text: str, barcode_values: list[str], sized_docket: str = "", visual_docket: str = "") -> dict[str, Any]:
    """Every commercial field a genuine Sequel label must print.

    The docket/AWB is the anchor: it must be printed in the text AND match a
    decoded barcode payload. A copy-paste fake edits the visible number while
    the barcode keeps the old value, which is exactly what this catches.

    Resolution order: explicit keyword label ("AWB:"/"Consignment No:") first,
    then the longest barcode payload, then the biggest-printed number from the
    content-stream font sizes, then the rendered prominent number, and only
    last the most frequent bare number. A heading word such as INVOICE can
    never win because the keyword capture requires a digit.
    """
    docket = ""
    source = "none"
    for pattern in (
        r"AWB\s*(?:No\.?|Number|#)?\s*:?\s*((?=[A-Za-z0-9-]*\d)[A-Za-z0-9][A-Za-z0-9-]{5,})",
        r"(?:Docket|Tracking|Waybill|Consignment)\s*(?:No\.?|Number)?\s*#?\s*:?\s*((?=[A-Za-z0-9-]*\d)[A-Za-z0-9][A-Za-z0-9-]{5,})",
    ):
        match = re.search(pattern, text, re.IGNORECASE)
        if match:
            docket = match.group(1).strip()
            source = "keyword"
            break
    if not docket:
        codes = [v for v in barcode_values if re.fullmatch(r"[A-Za-z0-9-]+", v or "")]
        codes.sort(key=len, reverse=True)
        if codes:
            docket = codes[0]
            source = "barcode"
    if not docket and sized_docket and sized_docket in text:
        docket = sized_docket
        source = "prominent"
    if not docket and visual_docket and visual_docket in text:
        docket = visual_docket
        source = "visual"
    if not docket:
        # Bare printed number with no label at all: the most frequent
        # digit-containing token. Last resort — the source column says so.
        toks = [t.strip("-") for t in re.findall(r"[A-Za-z0-9-]*\d[A-Za-z0-9-]*", text)]
        toks = [t for t in toks if len(t) >= 6]
        if toks:
            docket = Counter(toks).most_common(1)[0][0]
            source = "frequency"
    norm_text = re.sub(r"[\s\-_/.]", "", text).upper()
    barcode_hit = bool(docket) and any(
        re.sub(r"[\s\-_/.]", "", v or "").upper() == re.sub(r"[\s\-_/.]", "", docket).upper()
        for v in barcode_values
    )
    return {
        "printed_docket": docket or "-",
        "docket_source": source,
        "docket_in_text": bool(docket) and re.sub(r"[\s\-_/.]", "", docket).upper() in norm_text,
        "docket_barcode_agreement": barcode_hit,
        "has_barcode_values": bool(barcode_values),
    }


def _resolve(value: Any) -> Any:
    while isinstance(value, IndirectObject):
        value = value.get_object()
    return value


def _barcode_payload_summary(text: str, barcode_values: list[str]) -> str:
    awb = _extract_awb(text, barcode_values)
    if not barcode_values:
        return f"no decoded barcode; printed_awb={awb or '-'}"
    matches = [value for value in barcode_values if awb and _norm(value) == _norm(awb)]
    if matches:
        return f"decoded matches printed AWB {awb}"
    return f"decoded={', '.join(barcode_values[:4])}; printed_awb={awb or '-'}"


def _extract_awb(text: str, barcode_values: list[str]) -> str:
    for pattern in (r"AWB\s*#?\s*:?\s*([A-Za-z0-9]+)", r"(?:Tracking|Waybill)\s*(?:No\.?|Number)?\s*#?\s*:?\s*([A-Za-z0-9]+)"):
        match = re.search(pattern, text, re.IGNORECASE)
        if match:
            return match.group(1)
    values = [value for value in barcode_values if re.fullmatch(r"[A-Za-z0-9]+", value or "")]
    return max(values, key=len) if values else ""


def _norm(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9]", "", value or "").upper()


def _build_sequel_baseline(real_rows: list[dict[str, Any]]) -> dict[str, Any]:
    stats_rows = [row.get("stats") or {} for row in real_rows]
    return {
        "samples": len(stats_rows),
        "allowed": {
            key: sorted({_stable_value(stats.get(key)) for stats in stats_rows})
            for key in (
                "producer",
                "creator",
                "pdf_header",
                "title_marker",
                "page_resources_summary",
                "graphics_state_summary",
                "object_serialization",
                "page_size_summary",
            )
        },
        "sets": {
            "font_families": sorted({item for stats in stats_rows for item in stats.get("font_families") or []}),
            "raw_font_names": sorted({item for stats in stats_rows for item in stats.get("raw_font_names") or []}),
            "nonembedded_fonts": sorted({item for stats in stats_rows for item in stats.get("nonembedded_fonts") or []}),
            "image_asset_hashes": sorted({item for stats in stats_rows for item in stats.get("image_asset_hashes") or []}),
        },
        "ranges": {
            key: _range(stats_rows, key)
            for key in (
                "object_count",
                "xref_entry_count",
                "flate_count",
                "eof_count",
                "startxref_count",
                "page_count",
                "xobject_count",
                "image_xobject_count",
                "td_tf_tj_total",
                "tf_count",
                "tj_count",
                "tj_array_count",
                "td_count",
                "fill_f_count",
                "fill_f_star_count",
                "rect_count",
                "image_draw_ops",
                "embedded_program_count",
                "barcode_count",
            )
        },
    }


def _range(rows: list[dict[str, Any]], key: str) -> dict[str, int]:
    values = [int(row.get(key, 0) or 0) for row in rows]
    return {"min": min(values) if values else 0, "max": max(values) if values else 0}


def _score_candidate(row: dict[str, Any], baseline: dict[str, Any]) -> dict[str, Any]:
    breakdown: list[dict[str, Any]] = []
    notes: list[str] = []
    stats = row.get("stats") or {}

    def add(penalty: int, check: str, detail: str, gate: bool = False) -> None:
        failed = bool(gate and penalty)
        breakdown.append({"check": check, "gate": gate, "passed": not failed, "delta": -1 if failed else 0, "detail": detail})
        if detail:
            notes.append(detail)

    _score_allowed(add, baseline, stats, "Writer chain", "producer", 1, gate=True)
    _score_allowed(add, baseline, stats, "Creator", "creator", 1, gate=True)
    _score_allowed(add, baseline, stats, "PDF header", "pdf_header", 1, gate=True)
    _score_font_set(add, baseline, stats, gate=True)
    _score_range(add, baseline, stats, "Object count", "object_count", 1, tolerance=0, gate=True)
    _score_range(add, baseline, stats, "Page stream compression", "flate_count", 1, tolerance=1, gate=True)
    _score_range(add, baseline, stats, "Text grammar", "td_tf_tj_total", 1, tolerance=2, gate=True)
    _score_range(add, baseline, stats, "Text positioning", "td_count", 1, tolerance=2, gate=True)
    _score_allowed(add, baseline, stats, "Object serialization", "object_serialization", 1, gate=True)
    _score_allowed(add, baseline, stats, "Graphics state", "graphics_state_summary", 1, gate=True)
    _score_embedded_fonts(add, baseline, stats, gate=True)
    _score_range(add, baseline, stats, "Embedded font programs", "embedded_program_count", 1, tolerance=0, gate=True)
    _score_page_size(add, baseline, stats, gate=True)
    _score_docket(add, stats, gate=True)
    _score_image_overlap(add, baseline, stats)
    _score_range(add, baseline, stats, "Tf operators", "tf_count", 4, tolerance=2)
    _score_range(add, baseline, stats, "Tj operators", "tj_count", 4, tolerance=2)
    _score_range(add, baseline, stats, "TJ operators", "tj_array_count", 4, tolerance=2)
    _score_range(add, baseline, stats, "Fill operators", "fill_f_count", 4, tolerance=2)
    _score_range(add, baseline, stats, "Rect operators", "rect_count", 4, tolerance=2)
    _score_range(add, baseline, stats, "Image draw ops", "image_draw_ops", 4, tolerance=1)
    _score_allowed(add, baseline, stats, "Title marker", "title_marker", 6)
    _score_moddate(add, stats, gate=True)
    _score_prev(add, stats, gate=True)
    _score_reportlab_marker(add, stats)
    _score_metadata_defaults(add, stats)
    add(0, "Annotations", f"Annots={int(stats.get('annot_count', 0) or 0)}, /Rotate={int(stats.get('rotate_count', 0) or 0)} (informational).")
    _score_barcode_textmatch(add, stats)
    _score_barcode_count(add, stats, baseline)
    _score_barcode_contribution(add, stats)

    failed_gate_count = sum(1 for item in breakdown if item.get("gate") and not item.get("passed"))
    passed = failed_gate_count == 0
    row["score"] = 100 if passed else 0
    row["verdict"] = "SEQUEL PASSED" if passed else "SEQUEL SUSPICIOUS"
    row["failed_gate_count"] = failed_gate_count
    row["score_breakdown"] = breakdown
    row["notes"] = notes
    return row


def _score_allowed(add, baseline: dict[str, Any], stats: dict[str, Any], label: str, key: str, penalty: int, gate: bool = False) -> None:
    value = _stable_value(stats.get(key))
    allowed = set(baseline["allowed"].get(key) or [])
    if value in allowed:
        add(0, label, f"{label} matches real profile: {value}.", gate=gate)
    else:
        add(penalty, label, f"{label} differs from real profile: got {value}, real {', '.join(sorted(allowed)) or '-'}.", gate=gate)


def _score_embedded_fonts(add, baseline: dict[str, Any], stats: dict[str, Any], gate: bool = False) -> None:
    """The bare font-reference set must match the genuine pipeline exactly.

    The real labels reference NimbusSans (Type0, programs embedded one level
    down, no top-level descriptor); script rebuilds reference resident
    Helvetica with no font programs anywhere. Any deviation in either
    direction — swapped families or newly embedded/unembedded fonts — fails.
    """
    values = set(stats.get("nonembedded_fonts") or [])
    real = set(baseline["sets"].get("nonembedded_fonts") or [])
    if values == real:
        add(0, "Font embedding", f"Non-embedded font set matches real set: {', '.join(sorted(values)) or 'none — all fonts embedded'}.", gate=gate)
    else:
        add(1, "Font embedding", f"Non-embedded fonts differ from real set: got {', '.join(sorted(values)) or 'none'}, real {', '.join(sorted(real)) or 'none'} — un-embedded text fonts mean editor-added text.", gate=gate)


def _score_page_size(add, baseline: dict[str, Any], stats: dict[str, Any], gate: bool = False) -> None:
    value = _stable_value(stats.get("page_size_summary"))
    allowed = set(baseline["allowed"].get("page_size_summary") or [])
    if value in allowed:
        add(0, "Page size", f"Page size matches real profile: {value}.", gate=gate)
    else:
        add(1, "Page size", f"Page size differs from real profile: got {value}, real {', '.join(sorted(allowed)) or '-'}.", gate=gate)


def _score_docket(add, stats: dict[str, Any], gate: bool = False) -> None:
    docket = str(stats.get("printed_docket") or "")
    if not docket or docket == "-":
        add(1, "Printed docket", "No docket/AWB number found in the label text — every genuine Sequel label prints one.", gate=gate)
    elif not stats.get("docket_in_text"):
        add(1, "Printed docket", f"Docket '{docket}' is not present verbatim in the extracted text.", gate=gate)
    elif stats.get("has_barcode_values") and not stats.get("docket_barcode_agreement"):
        add(1, "Printed docket", f"Printed docket '{docket}' matches no decoded barcode payload — the visible number was changed while the barcode kept the old value.", gate=gate)
    elif stats.get("has_barcode_values"):
        add(0, "Printed docket", f"Docket '{docket}' is printed and agrees with the barcode.", gate=gate)
    else:
        add(0, "Printed docket", f"Docket '{docket}' is printed in the text; no decoded barcode available to cross-check.", gate=gate)


def _score_image_overlap(add, baseline: dict[str, Any], stats: dict[str, Any]) -> None:
    values = set(stats.get("image_asset_hashes") or [])
    real = set(baseline["sets"].get("image_asset_hashes") or [])
    if not values and real:
        add(8, "Image assets", "No raster image assets found while real Sequel labels embed artwork.")
    elif values & real:
        shared = sorted(values & real)
        add(0, "Image assets", f"Shares {len(shared)} artwork asset(s) with the real samples: {', '.join(shared[:3])}.")
    elif values:
        add(8, "Image assets", "No artwork asset matches the real samples — every image was re-rendered or re-compressed, as a script rebuild does.")
    else:
        add(0, "Image assets", "No image assets on either side.")


def _score_font_set(add, baseline: dict[str, Any], stats: dict[str, Any], gate: bool = False) -> None:
    values = set(stats.get("font_families") or [])
    real = set(baseline["sets"].get("font_families") or [])
    if values and values == real:
        add(0, "Font families", f"Font families match real set: {', '.join(sorted(values))}.", gate=gate)
    else:
        add(1, "Font families", f"Font families differ from real set: got {', '.join(sorted(values)) or '-'}, real {', '.join(sorted(real)) or '-'}.", gate=gate)


def _score_range(add, baseline: dict[str, Any], stats: dict[str, Any], label: str, key: str, penalty: int, tolerance: int = 0, gate: bool = False) -> None:
    value = int(stats.get(key, 0) or 0)
    bounds = baseline["ranges"].get(key) or {"min": 0, "max": 0}
    low = int(bounds["min"])
    high = int(bounds["max"])
    if low - tolerance <= value <= high + tolerance:
        add(0, label, f"{label} is within real range: got {value}, real {low}..{high}.", gate=gate)
    else:
        add(penalty, label, f"{label} is outside real range: got {value}, real {low}..{high}.", gate=gate)


def _score_moddate(add, stats: dict[str, Any], gate: bool = False) -> None:
    # Genuine Sequel labels carry no ModDate; a re-saved or regenerated file
    # always stamps one. A present ModDate fails the candidate outright.
    if stats.get("has_mod_date"):
        add(1, "ModDate", f"ModDate is present ({stats.get('mod_date') or '-'}); the real Sequel sample carries no ModDate.", gate=gate)
    else:
        add(0, "ModDate", "No ModDate, like the real Sequel sample.", gate=gate)


def _score_prev(add, stats: dict[str, Any], gate: bool = False) -> None:
    # The genuine pipeline leaves incremental-save sections behind; a flat
    # script rebuild has none. Missing /Prev fails the candidate outright.
    prev = int(stats.get("prev_count", 0) or 0)
    if prev:
        add(0, "Incremental saves", f"/Prev entries present ({prev}); consistent with the multi-pass Sequel pipeline.", gate=gate)
    else:
        add(1, "Incremental saves", "No /Prev entries while the real Sequel sample carries incremental-save sections.", gate=gate)


def _score_reportlab_marker(add, stats: dict[str, Any]) -> None:
    count = int(stats.get("reportlab_marker_count", 0) or 0)
    if stats.get("has_reportlab_comment") or count:
        add(12, "ReportLab fingerprint", f"ReportLab generator markers found ({count} hit(s), comment={bool(stats.get('has_reportlab_comment'))}); the real Sequel pipeline never emits these.")
    else:
        add(0, "ReportLab fingerprint", "No ReportLab generator markers, like the real Sequel sample.")


def _score_metadata_defaults(add, stats: dict[str, Any]) -> None:
    keys = stats.get("metadata_default_keys") or []
    if keys:
        add(6, "Metadata defaults", f"ReportLab-style default metadata fields present: {', '.join(keys)}.")
    else:
        add(0, "Metadata defaults", "No ReportLab-style default metadata fields found.")


def _score_barcode_textmatch(add, stats: dict[str, Any]) -> None:
    if not stats.get("barcode_checker_available"):
        add(0, "Barcode text matches", "Barcode decoder was unavailable.")
        return
    if int(stats.get("barcode_count", 0) or 0) == 0:
        add(0, "Barcode text matches", "No decoded barcode was available for text matching.")
        return
    missing = stats.get("barcode_values_missing_from_text") or []
    if missing:
        add(0, "Barcode text matches", f"{len(missing)} decoded barcode value(s) are missing from extracted text.")
    else:
        add(0, "Barcode text matches", "All decoded barcode values are present in extracted text.")


def _score_barcode_count(add, stats: dict[str, Any], baseline: dict[str, Any]) -> None:
    count = int(stats.get("barcode_count", 0) or 0)
    bounds = baseline["ranges"].get("barcode_count") or {"min": 0, "max": 0}
    formats = stats.get("barcode_formats") or []
    if int(bounds["min"]) <= count <= int(bounds["max"]):
        add(0, "Barcode values", f"Barcode count is within real range: count={count}, formats={', '.join(formats) or '-'}.")
    elif count == 0:
        add(8, "Barcode values", "No decoded barcode was found, while real Sequel samples contain decoded barcodes.")
    else:
        add(8, "Barcode values", f"Barcode count differs from real range: got count={count}, formats={', '.join(formats) or '-'}; real {bounds['min']}..{bounds['max']}.")


def _score_barcode_contribution(add, stats: dict[str, Any]) -> None:
    contribution = str(stats.get("barcode_contribution") or "")
    if "barcode/text mismatch" in contribution:
        add(12, "Barcode contributions", "Barcode/text mismatch.")
    elif "profile mismatch" in contribution:
        add(8, "Barcode contributions", "Barcode profile differs from real baseline.")
    elif "no decoded barcode" in contribution:
        add(12, "Barcode contributions", "Barcode contribution reports no decoded barcode.")
    elif "decoder unavailable" in contribution or "not checked" in contribution:
        add(4, "Barcode contributions", "Barcode contribution was not checked.")
    else:
        add(0, "Barcode contributions", contribution or "Barcode contribution has no penalty.")


def _write_json(path: str, payload: dict[str, Any]) -> None:
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, indent=2), encoding="utf-8")


def _write_html(path: str, payload: dict[str, Any]) -> None:
    rows = []
    for row in payload["real"]:
        rows.append(_row_html(row, "BASELINE REAL SAMPLE", "100"))
    for row in payload["candidates"]:
        rows.append(_row_html(row, row["verdict"], str(row["score"])))

    html = f"""<!doctype html>
<html>
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Sequel PDF Label Report</title>
<style>
body {{ font-family: Segoe UI, Arial, sans-serif; margin: 24px; color: #1f2937; background: #f8fafc; }}
.card {{ background: white; border: 1px solid #dbe2ea; border-radius: 8px; padding: 16px 18px; margin-bottom: 18px; }}
.table-wrap {{ overflow-x: auto; border: 1px solid #dbe2ea; background: white; }}
table {{ min-width: 3000px; width: 100%; border-collapse: collapse; background: white; }}
th, td {{ border: 1px solid #dbe2ea; padding: 8px; vertical-align: top; text-align: left; font-size: 12px; line-height: 1.35; }}
th {{ background: #eef2f7; position: sticky; top: 0; }}
code {{ font-family: Consolas, monospace; font-size: 11px; word-break: break-all; }}
.verdict {{ font-weight: 700; white-space: nowrap; }}
.match {{ color: #166534; }}
.partial {{ color: #a16207; }}
.suspicious {{ color: #b91c1c; }}
.finding {{ display: block; margin-bottom: 4px; }}
.sev-high {{ color: #b91c1c; font-weight: 700; }}
.sev-medium {{ color: #a16207; font-weight: 700; }}
.sev-low {{ color: #166534; font-weight: 700; }}
</style>
</head>
<body>
<div class="card">
<b>Sequel hidden-structure label report.</b> Rule gates: Writer chain, Creator, PDF header,
Font families, Object count, Page stream compression, Text grammar (Td/Tf/Tj/TJ), Text positioning,
Object serialization, Graphics state, Font embedding, Embedded font programs, Page size, Printed
docket, ModDate-absent, and Incremental saves must each match a real Sequel sample.
Any failed gate makes the candidate SEQUEL SUSPICIOUS. Only one real sample is baselined so far;
add more genuine samples before relying on this for new shipments.
</div>
<div class="card table-wrap">
<table>
<thead>
<tr>
<th>File</th>
<th>Label name</th>
<th>Verdict</th>
<th>Score</th>
<th>Writer chain</th>
<th>Creator</th>
<th>Header</th>
<th>Fonts</th>
<th>Objects</th>
<th>Compression</th>
<th>Text grammar</th>
<th>Text positioning</th>
<th>Object serialization</th>
<th>Graphics state</th>
<th>Font embedding</th>
<th>Page size</th>
<th>Printed docket</th>
<th>Image assets</th>
<th>Visual layer</th>
<th>Title</th>
<th>ModDate</th>
<th>/Prev</th>
<th>ReportLab fingerprint</th>
<th>Barcode text matches</th>
<th>Barcode values</th>
<th>Barcode contributions</th>
<th>Findings</th>
</tr>
</thead>
<tbody>
{''.join(rows)}
</tbody>
</table>
</div>
</body>
</html>
"""
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(html, encoding="utf-8")


def _row_html(row: dict[str, Any], verdict: str, score: str) -> str:
    stats = row.get("stats") or {}
    return (
        "<tr>"
        f"<td>{_esc(Path(row['path']).name)}</td>"
        f"<td>{_esc(_label_name_summary(stats, 'sequel'))}</td>"
        f"<td class=\"verdict {_verdict_class(verdict)}\">{_esc(verdict)}</td>"
        f"<td>{_esc(score)}</td>"
        f"<td>{_esc(stats.get('producer') or '-')}<br>{_esc(_breakdown_detail(row, 'Writer chain'))}</td>"
        f"<td>{_esc(stats.get('creator') or '-')}<br>{_esc(_breakdown_detail(row, 'Creator'))}</td>"
        f"<td>{_esc(stats.get('pdf_header') or '-')}<br>offset={_esc(stats.get('header_offset', '-'))}<br>{_esc(_breakdown_detail(row, 'PDF header'))}</td>"
        f"<td>{_esc(stats.get('legacy_font_set') or '-')}<br>{_esc(_breakdown_detail(row, 'Font families'))}</td>"
        f"<td>objects={_esc(stats.get('object_count', 0))}<br>xref={_esc(stats.get('xref_entry_count', 0))}<br>{_esc(_breakdown_detail(row, 'Object count'))}</td>"
        f"<td>flate={_esc(stats.get('flate_count', 0))}<br>{_esc(_breakdown_detail(row, 'Page stream compression'))}</td>"
        f"<td>Td/Tf/Tj/TJ={_esc(stats.get('td_tf_tj_total', 0))} (Tf={_esc(stats.get('tf_count', 0))} Tj={_esc(stats.get('tj_count', 0))} TJ={_esc(stats.get('tj_array_count', 0))})<br>{_esc(_breakdown_detail(row, 'Text grammar'))}</td>"
        f"<td>Td={_esc(stats.get('td_count', 0))} fills={_esc(stats.get('fill_f_count', 0))} rects={_esc(stats.get('rect_count', 0))} imgs={_esc(stats.get('image_draw_ops', 0))}<br>{_esc(_breakdown_detail(row, 'Text positioning'))}</td>"
        f"<td>{_esc(stats.get('object_serialization') or '-')}<br>{_esc(_breakdown_detail(row, 'Object serialization'))}</td>"
        f"<td>{_esc(stats.get('graphics_state_summary') or '-')}<br>{_esc(_breakdown_detail(row, 'Graphics state'))}</td>"
        f"<td>non-embedded: {', '.join(stats.get('nonembedded_fonts') or []) or 'none'}<br>programs={_esc(stats.get('embedded_program_count', 0))}<br>{_esc(_breakdown_detail(row, 'Font embedding'))}<br>{_esc(_breakdown_detail(row, 'Embedded font programs'))}</td>"
        f"<td>{_esc(stats.get('page_size_summary') or '-')}<br>{_esc(_breakdown_detail(row, 'Page size'))}</td>"
        f"<td>docket={_esc(stats.get('printed_docket') or '-')}<br>src={_esc(stats.get('docket_source') or '-')}<br>barcode_agree={_esc('yes' if stats.get('docket_barcode_agreement') else 'no')}<br>{_esc(_breakdown_detail(row, 'Printed docket'))}</td>"
        f"<td>{_esc(stats.get('image_asset_summary') or '-')}<br>{_esc(_breakdown_detail(row, 'Image assets'))}</td>"
        f"<td>colours={_esc(stats.get('visual_text_colours') or '-')}<br>{_esc(stats.get('visual_barcode_bars') or '-')}</td>"
        f"<td>{_esc(str(stats.get('title') or '-')[:60])}<br>{_esc(_breakdown_detail(row, 'Title marker'))}</td>"
        f"<td>{_esc(stats.get('mod_date') or '-')}<br>{_esc(_breakdown_detail(row, 'ModDate'))}</td>"
        f"<td>{_esc(stats.get('prev_count', 0))}<br>{_esc(_breakdown_detail(row, 'Incremental saves'))}</td>"
        f"<td>markers={_esc(stats.get('reportlab_marker_count', 0))}<br>{_esc(_breakdown_detail(row, 'ReportLab fingerprint'))}</td>"
        f"<td>{_esc(_barcode_text_summary(stats))}<br>{_esc(_breakdown_detail(row, 'Barcode text matches'))}</td>"
        f"<td>{_esc(_barcode_values_summary(stats))}<br>{_esc(_breakdown_detail(row, 'Barcode values'))}</td>"
        f"<td>{_esc(stats.get('barcode_contribution') or 'not checked')}<br>{_esc(_breakdown_detail(row, 'Barcode contributions'))}</td>"
        f"<td>{_findings_html(row)}</td>"
        "</tr>"
    )


def _breakdown_detail(row: dict[str, Any], check: str) -> str:
    details = []
    for item in row.get("score_breakdown") or []:
        if item.get("check") == check:
            detail = item.get("detail") or "-"
            if item.get("gate"):
                status = "PASS" if item.get("passed") else "FAIL"
                details.append(f"{status}; {detail}")
            else:
                details.append(f"INFO; {detail}")
    return " | ".join(details) if details else "-"


def _findings_html(row: dict[str, Any]) -> str:
    failures = [
        item
        for item in row.get("score_breakdown") or []
        if item.get("gate") and item.get("passed") is False
    ]
    if not failures:
        return '<span class="finding">No gate mismatches found.</span>'
    parts = []
    for item in failures:
        parts.append(
            f"<span class=\"finding\"><span class=\"sev-high\">FAIL</span> "
            f"{_esc(item.get('check') or '-')}: {_esc(item.get('detail') or '-')}</span>"
        )
    return "".join(parts)


def _print_summary(real_rows: list[dict[str, Any]], candidate_rows: list[dict[str, Any]]) -> None:
    print("SEQUEL REAL BASELINE")
    print(f"samples={len(real_rows)}")
    print("scoring=rule gates; Writer chain, Creator, PDF header, Font families, Object count, Page stream compression, Text grammar, Text positioning, Object serialization, Graphics state, Font embedding, Embedded font programs, Page size, Printed docket, ModDate-absent, or Incremental saves mismatch makes candidate SEQUEL SUSPICIOUS")
    print("")
    print("REAL SAMPLES")
    for row in real_rows:
        stats = row.get("stats") or {}
        print(
            f"{Path(row['path']).name}: score=100 "
            f"producer={stats.get('producer') or '-'} "
            f"creator={stats.get('creator') or '-'} "
            f"header={stats.get('pdf_header') or '-'} "
            f"fonts={stats.get('legacy_font_set') or '-'} "
            f"objects={stats.get('object_count', 0)} "
            f"flate={stats.get('flate_count', 0)} "
            f"td_tf_tj={stats.get('td_tf_tj_total', 0)} "
            f"gfx={stats.get('graphics_state_summary') or '-'} "
            f"objser={stats.get('object_serialization') or '-'} "
            f"nonembedded={stats.get('nonembedded_fonts') or []} "
            f"docket={stats.get('printed_docket') or '-'} "
            f"imgs={stats.get('image_asset_summary') or '-'}"
        )
    print("")
    print("CANDIDATES")
    for row in candidate_rows:
        failed = int(row.get("failed_gate_count", 0) or 0)
        print(f"{Path(row['path']).name}: {row['verdict']} score={row['score']} failed_gates={failed}")
        for note in row.get("notes", [])[:12]:
            print(f"  - {note}")
        print("")


def _verdict_class(verdict: str) -> str:
    text = verdict.lower()
    if "suspicious" in text:
        return "suspicious"
    if "partial" in text:
        return "partial"
    return "match"


def _esc(value: Any) -> str:
    return (
        str(value)
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


def _stable_value(value: Any) -> str:
    if value is None or value == "":
        return "-"
    return str(value)


if __name__ == "__main__":
    raise SystemExit(main())
