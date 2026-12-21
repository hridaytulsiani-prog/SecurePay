"""Smoke-test for label_sequel_check on Python 3.13 (which lacks the 3.14-only
compiled internal-segment module).

Stubs pdf_internal_segments_loader with deterministic stand-ins, then runs
the checker's REAL main(): real extraction (pypdf + raw bytes), real gates,
real HTML/JSON writing. Outputs go to the OS temp dir as
sequel_smoke_test.html/.json -- NOT the official output/sequel_label_report.*
files, which only a full Python 3.14 run may produce.

What this proves: no syntax/import/KeyError/HTML bugs in the checker's own
code, and which gates fire on the fake from the checker's own signals.
What it does NOT prove: loader-derived signals (object-serialization
profile, barcode decode) -- those use stub values here.
"""
import os
import sys
import tempfile
import types

SECUREPAY = r"C:\Users\kunal\Music\Secure-Pay\SecurePay"
SP = SECUREPAY + r"\.venv\Lib\site-packages"
sys.path.insert(0, SP)
sys.path.insert(0, SECUREPAY)
os.chdir(SECUREPAY)

stub = types.ModuleType("pdf_internal_segments_loader")


class _FakeReport:
    def __init__(self, path):
        self._path = str(path)

    def to_dict(self):
        return {
            "stats": {
                "barcode_checker_available": False,
                "barcode_count": 0,
                "barcode_values": [],
                "barcode_formats": [],
                "barcode_values_missing_from_text": [],
                "barcode_contribution": "decoder unavailable (smoke stub)",
            },
            "path": self._path,
        }


def _analyze(path, grammar_baseline=None, barcode_baseline=None, writer_baseline=None):
    return _FakeReport(path)


stub.analyze_pdf = _analyze
stub._build_content_grammar_baseline = lambda files: {}
stub._build_barcode_baseline = lambda files: {}
stub._build_writer_behavior_baseline = lambda files: {}
stub._label_name_summary = lambda stats, carrier: "smoke-label"
stub._barcode_text_summary = lambda stats: "smoke-stub"
stub._barcode_values_summary = lambda stats: "smoke-stub"
stub._object_serialization_detail = lambda stats: "stub-serialization"
sys.modules["pdf_internal_segments_loader"] = stub

import label_checker.label_sequel_check as chk

tmp = tempfile.gettempdir()
html_out = os.path.join(tmp, "sequel_smoke_test.html")
json_out = os.path.join(tmp, "sequel_smoke_test.json")
sys.argv = ["label_sequel_check.py", "--html-out", html_out, "--json-out", json_out]
rc = chk.main()
print("main() rc =", rc)

import json
payload = json.load(open(json_out, encoding="utf-8"))
for row in payload["real"] + payload["candidates"]:
    print(row["path"].split("\\")[-1], "=>", row["verdict"], row["score"],
          "failed_gates =", row.get("failed_gate_count"))
    for b in row.get("score_breakdown", []):
        if b.get("gate") and not b.get("passed"):
            print("   FAIL:", b["check"], "-", b["detail"][:120])
html = open(html_out, encoding="utf-8").read()
for col in ["Font embedding", "programs=", "Page size", "Printed docket",
            "Image assets", "Visual layer", "Text grammar", "Object serialization"]:
    print(("OK  " if col in html else "MISS") + " column: " + col)
