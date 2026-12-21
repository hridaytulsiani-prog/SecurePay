from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

try:
    import pdf_internal_segments_check as pdf_internal_segments_check
except ModuleNotFoundError:
    # The source of this module is lost; only compiled code exists. It is kept as a .pyc.bin file next to this one because the
    # deploy (rsync) skips every __pycache__ folder and *.pyc file. The __pycache__ copy is only a fallback on a developer PC.
    from importlib.machinery import SourcelessFileLoader

    _here = Path(__file__).parent
    _candidates = [
        _here / "pdf_internal_segments_check.pyc.bin",
        _here / "__pycache__" / f"pdf_internal_segments_check.cpython-{sys.version_info.major}{sys.version_info.minor}.pyc",
    ]
    pyc_path = next((path for path in _candidates if path.exists()), _candidates[0])
    loader = SourcelessFileLoader("pdf_internal_segments_check", str(pyc_path))
    spec = importlib.util.spec_from_loader("pdf_internal_segments_check", loader)
    pdf_internal_segments_check = importlib.util.module_from_spec(spec)
    sys.modules["pdf_internal_segments_check"] = pdf_internal_segments_check
    loader.exec_module(pdf_internal_segments_check)

analyze_pdf = pdf_internal_segments_check.analyze_pdf
_barcode_text_summary = pdf_internal_segments_check._barcode_text_summary
_barcode_values_summary = pdf_internal_segments_check._barcode_values_summary
_build_barcode_baseline = pdf_internal_segments_check._build_barcode_baseline
_build_content_grammar_baseline = pdf_internal_segments_check._build_content_grammar_baseline
_build_writer_behavior_baseline = pdf_internal_segments_check._build_writer_behavior_baseline
_document_id_detail = pdf_internal_segments_check._document_id_detail
_label_name_summary = pdf_internal_segments_check._label_name_summary
_object_serialization_detail = pdf_internal_segments_check._object_serialization_detail

if hasattr(pdf_internal_segments_check, "_build_delhivery_specific_baseline"):
    _build_delhivery_specific_baseline = pdf_internal_segments_check._build_delhivery_specific_baseline
