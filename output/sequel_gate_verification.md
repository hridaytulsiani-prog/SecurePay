# Sequel gate verification (independent, Python 3.13 + pypdf)

Method: every gate signal of label_sequel_check.py that needs only pypdf + raw
bytes was recomputed directly from the two PDFs. Barcode-decoder and
compiled-loader signals (object-serialization profile, barcode agreement /
count) need Python 3.14 and are marked NOT VERIFIABLE HERE.

REAL: 1004138718-0714053395-1.pdf  FAKE: 0714053395_4copy.pdf

| Gate | Real | Fake | Verdict |
|---|---|---|---|
| Writer chain | Qt 4.8.7 | ReportLab PDF Library - (opensource) | FAIL |
| Creator | wkhtmltopdf 0.12.3 | anonymous | FAIL |
| PDF header | %PDF-1.4 | %PDF-1.3 | FAIL |
| Font families | ['NimbusSans-Bold', 'NimbusSans-BoldItalic', 'NimbusSans-Regular'] | ['Helvetica', 'Helvetica-Bold', 'Helvetica-BoldOblique'] | FAIL |
| Object count | 47 | 13 | FAIL |
| Flate count (tol 1) | 7 | 4 | FAIL |
| Text grammar (tol 2) | 14448 | 906 | FAIL |
| Text positioning Td (tol 2) | 6988 | 0 | FAIL |
| Graphics state | gs=1810, J=501, d=501 | absent | FAIL |
| Font embedding | ['NimbusSans-Bold', 'NimbusSans-BoldItalic', 'NimbusSans-Regular'] | ['Helvetica', 'Helvetica-Bold', 'Helvetica-BoldOblique'] | FAIL |
| Embedded font programs | 3 | 0 | FAIL |
| Page size | 394x637 | 394x637 | PASS |
| Printed docket in text | ('0714053395', True) | ('INVOICE', True) | PASS |

NOT VERIFIABLE HERE (need Python 3.14 + barcode decoder): Object serialization,
Printed-docket barcode agreement, Barcode values/count, content-grammar baselines.

Supporting signals (real -> fake):
- Title: 'Sequel Client' -> 'untitled'
- ModDate: - -> D:20261201132111+05'00'
- /Prev: 3 -> 0
- ReportLab markers/comment: 0/False -> 3/True
- Image asset hashes: ['5152387e59253915'] -> ['5152387e59253915']
- Extracted text chars: 7460 -> 7229

GATE FAILS on fake: 11/13 => expected checker verdict: SEQUEL SUSPICIOUS