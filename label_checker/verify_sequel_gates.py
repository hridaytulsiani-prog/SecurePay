"""Independent gate verification for the Sequel checker (runs on Python 3.13).

This is NOT the checker itself (label_sequel_check.py needs Python 3.14 for
its compiled internal-segment module). It recomputes every gate signal that
needs only pypdf + raw bytes, directly from the two PDFs, and shows whether
each of the checker's gates would PASS or FAIL for the real vs fake sample.

Signals that need the barcode decoder or the compiled loader module
(object-serialization profile, barcode agreement/count) are reported as
NOT VERIFIABLE HERE instead of guessed.
"""
import hashlib
import re
import sys
from pathlib import Path

sys.path.insert(0, r"C:\Users\kunal\Music\Secure-Pay\SecurePay\.venv\Lib\site-packages")

from pypdf import PdfReader
from pypdf.generic import DictionaryObject, IndirectObject

REAL = Path(r"C:\Users\kunal\Music\Secure-Pay\SecurePay\test_labels\sequel\original\1004138718-0714053395-1.pdf")
FAKE = Path(r"C:\Users\kunal\Music\Secure-Pay\SecurePay\test_labels\sequel\Fake\0714053395_4copy.pdf")
OP_RE = re.compile(r"(?<!/)(?:\b([A-Za-z][A-Za-z0-9\*'\"\"]{0,2})\b|(['\"]))")


def resolve(v):
    while isinstance(v, IndirectObject):
        v = v.get_object()
    return v


def stats(path):
    data = path.read_bytes()
    r = PdfReader(str(path), strict=False)
    meta = r.metadata or {}
    title = str(meta.get("/Title", "") or "").replace("\x00", "")
    text = "\n".join((p.extract_text() or "") for p in r.pages)
    ops = {}
    for p in r.pages:
        try:
            raw = p.get_contents().get_data()
        except Exception:
            raw = b""
        for m in OP_RE.finditer(raw.decode("latin-1", errors="ignore")):
            op = m.group(1) or m.group(2) or ""
            ops[op] = ops.get(op, 0) + 1
    fonts, nonemb = set(), set()
    for p in r.pages:
        res = resolve(p.get("/Resources"))
        if not isinstance(res, DictionaryObject):
            continue
        fd = resolve(res.get("/Font"))
        if not isinstance(fd, DictionaryObject):
            continue
        for k, v in fd.items():
            f = resolve(v)
            if not isinstance(f, DictionaryObject):
                continue
            raw = str(f.get("/BaseFont") or k).lstrip("/")
            base = raw.split("+", 1)[1] if "+" in raw else raw
            fonts.add(base)
            desc = resolve(f.get("/FontDescriptor"))
            emb = isinstance(desc, DictionaryObject) and any(
                desc.get(n) is not None for n in ("/FontFile", "/FontFile2", "/FontFile3"))
            if not emb:
                nonemb.add(base)
    hashes = []
    for p in r.pages:
        res = resolve(p.get("/Resources"))
        if not isinstance(res, DictionaryObject):
            continue
        xo = resolve(res.get("/XObject"))
        if not isinstance(xo, DictionaryObject):
            continue
        for o in xo.values():
            ro = resolve(o)
            if isinstance(ro, DictionaryObject) and str(ro.get("/Subtype") or "") == "/Image":
                try:
                    hashes.append(hashlib.sha256(ro.get_data()).hexdigest()[:16])
                except Exception:
                    pass
    sizes = set()
    for p in r.pages:
        try:
            b = p.mediabox
            sizes.add(f"{int(float(b.width))}x{int(float(b.height))}")
        except Exception:
            pass
    gs = (ops.get("gs", 0), ops.get("J", 0), ops.get("d", 0))
    docket = ""
    for pat in (r"AWB\s*#?\s*:?\s*([A-Za-z0-9-]{6,})",
                r"(?:Docket|Tracking|Waybill|Consignment)\s*(?:No\.?|Number)?\s*#?\s*:?\s*([A-Za-z0-9-]{6,})"):
        m = re.search(pat, text, re.I)
        if m:
            docket = m.group(1).strip()
            break
    norm = lambda s: re.sub(r"[\s\-_/.]", "", s or "").upper()
    return {
        "producer": str(meta.get("/Producer", "") or "").replace("\x00", ""),
        "creator": str(meta.get("/Creator", "") or "").replace("\x00", ""),
        "header": (re.search(rb"%PDF-\d\.\d", data[:64]).group(0).decode() if re.search(rb"%PDF-\d\.\d", data[:64]) else "-"),
        "fonts": fonts, "nonemb": nonemb,
        "objects": len(re.findall(rb"\d+ \d+ obj\b", data)),
        "flate": len(re.findall(rb"FlateDecode", data)),
        "td_tf_tj": ops.get("Td", 0) + ops.get("TD", 0) + ops.get("Tf", 0) + ops.get("Tj", 0) + ops.get("TJ", 0),
        "td": ops.get("Td", 0), "tf": ops.get("Tf", 0), "tj": ops.get("Tj", 0), "tja": ops.get("TJ", 0),
        "fills": ops.get("f", 0) + ops.get("F", 0), "rects": ops.get("re", 0), "imgs": ops.get("Do", 0),
        "gfx": "absent" if gs == (0, 0, 0) else f"gs={gs[0]}, J={gs[1]}, d={gs[2]}",
        "fontprog": len(re.findall(rb"/FontFile", data)),
        "pagesize": ", ".join(sorted(sizes)),
        "docket": docket or "-",
        "docket_in_text": bool(docket) and norm(docket) in norm(text),
        "title": title[:60],
        "moddate": str(meta.get("/ModDate", "") or ""),
        "prev": len(re.findall(rb"/Prev\b", data)),
        "reportlab": len(re.findall(rb"ReportLab", data)),
        "rl_comment": bool(re.search(rb"ReportLab generated PDF document", data)),
        "imghash": sorted(set(hashes)),
        "textlen": len(text),
    }


def main():
    R, F = stats(REAL), stats(FAKE)
    gates = [
        ("Writer chain", R["producer"], F["producer"], lambda: F["producer"] == R["producer"]),
        ("Creator", R["creator"], F["creator"], lambda: F["creator"] == R["creator"]),
        ("PDF header", R["header"], F["header"], lambda: F["header"] == R["header"]),
        ("Font families", sorted(R["fonts"]), sorted(F["fonts"]), lambda: F["fonts"] == R["fonts"]),
        ("Object count", R["objects"], F["objects"], lambda: F["objects"] == R["objects"]),
        ("Flate count (tol 1)", R["flate"], F["flate"], lambda: abs(F["flate"] - R["flate"]) <= 1),
        ("Text grammar (tol 2)", R["td_tf_tj"], F["td_tf_tj"], lambda: abs(F["td_tf_tj"] - R["td_tf_tj"]) <= 2),
        ("Text positioning Td (tol 2)", R["td"], F["td"], lambda: abs(F["td"] - R["td"]) <= 2),
        ("Graphics state", R["gfx"], F["gfx"], lambda: F["gfx"] == R["gfx"]),
        ("Font embedding", sorted(R["nonemb"]) or "none", sorted(F["nonemb"]) or "none", lambda: F["nonemb"] == R["nonemb"]),
        ("Embedded font programs", R["fontprog"], F["fontprog"], lambda: F["fontprog"] == R["fontprog"]),
        ("Page size", R["pagesize"], F["pagesize"], lambda: F["pagesize"] == R["pagesize"]),
        ("Printed docket in text", (R["docket"], R["docket_in_text"]), (F["docket"], F["docket_in_text"]),
         lambda: bool(F["docket"] != "-") and F["docket_in_text"]),
    ]
    lines = ["# Sequel gate verification (independent, Python 3.13 + pypdf)",
             "",
             "Method: every gate signal of label_sequel_check.py that needs only pypdf + raw",
             "bytes was recomputed directly from the two PDFs. Barcode-decoder and",
             "compiled-loader signals (object-serialization profile, barcode agreement /",
             "count) need Python 3.14 and are marked NOT VERIFIABLE HERE.",
             "",
             f"REAL: {REAL.name}  FAKE: {FAKE.name}", "",
             "| Gate | Real | Fake | Verdict |",
             "|---|---|---|---|"]
    fails = 0
    for name, rv, fv, fn in gates:
        ok = fn()
        fails += (not ok)
        lines.append(f"| {name} | {rv} | {fv} | {'PASS' if ok else 'FAIL'} |")
    lines += ["",
              "NOT VERIFIABLE HERE (need Python 3.14 + barcode decoder): Object serialization,",
              "Printed-docket barcode agreement, Barcode values/count, content-grammar baselines.",
              "",
              "Supporting signals (real -> fake):",
              f"- Title: {R['title']!r} -> {F['title']!r}",
              f"- ModDate: {R['moddate'] or '-'} -> {F['moddate'] or '-'}",
              f"- /Prev: {R['prev']} -> {F['prev']}",
              f"- ReportLab markers/comment: {R['reportlab']}/{R['rl_comment']} -> {F['reportlab']}/{F['rl_comment']}",
              f"- Image asset hashes: {R['imghash'] or 'none'} -> {F['imghash'] or 'none'}",
              f"- Extracted text chars: {R['textlen']} -> {F['textlen']}",
              "",
              f"GATE FAILS on fake: {fails}/{len(gates)} => expected checker verdict: "
              + ("SEQUEL SUSPICIOUS" if fails else "SEQUEL PASSED")]
    report = "\n".join(lines)
    print(report)
    out = Path(r"C:\Users\kunal\Music\Secure-Pay\SecurePay\output\sequel_gate_verification.md")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(report, encoding="utf-8")
    print(f"\nwritten: {out}")


if __name__ == "__main__":
    main()
