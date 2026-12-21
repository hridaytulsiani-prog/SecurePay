# Sequel High-Value Order — Shipment Label Verification SOP

## 1. Purpose

Sequel consignments carry high-value orders. A forged shipping label (edited
docket number, re-generated PDF) can divert or duplicate such a shipment.
This SOP defines the mandatory two-layer label check before a high-value
Sequel order is dispatched or released.

## 2. When this applies

- Every Sequel order at or above the high-value threshold.
- Any Sequel label re-submitted by a partner after a correction.
- Any label that looks visually correct but arrived through an unusual
  channel (forwarded file, re-download, edited resend).

## 3. Inputs

| Item | Location |
|---|---|
| Genuine baseline label(s) | `test_labels/sequel/original/` |
| Label under review | `test_labels/sequel/Fake/` (candidate folder) |
| Checker (single file) | `label_sequel_check.py` |
| This run's report (HTML + JSON) | `output/sequel_label_report.html`, `output/sequel_label_report.json` |

Keep at least two genuine Sequel labels in `original/`, covering each
generator family you ship with. A single-sample baseline matches exactly
and is stricter than the live pipeline needs.

## 4. Procedure

### Step 1 — Run the checker

From the `SecurePay/` folder:

```
.\.venv\Scripts\python.exe label_sequel_check.py
```

For one file only:

```python
from label_sequel_check import check_sequel_pdf
result = check_sequel_pdf("path/to/label.pdf")
print(result["verdict"], result["score"], result["failed_gate_count"])
```

### Step 2 — Read the HTML report

Open `output/sequel_label_report.html`. Each candidate row shows one column
per check with `PASS` / `FAIL` (gates) or `INFO` (supporting signals).

**Gate columns — ALL must be PASS:**

| Gate | What it proves | Why a script rebuild fails it |
|---|---|---|
| Writer chain (Producer) | Built by Qt 4.8.7 pipeline | Rebuilds say ReportLab |
| Creator | Created by wkhtmltopdf | Rebuilds say anonymous |
| PDF header | `%PDF-1.4` at offset 0 | Rebuilds emit `%PDF-1.3` + comment |
| Font families | NimbusSans set | Rebuilds use Helvetica |
| Object count | 47 objects, full xref graph | Rebuilds have ~13 |
| Page stream compression | 7 Flate streams | Rebuilds have ~4 |
| Text grammar (Td/Tf/Tj/TJ) | Genuine operator mix | Different engine, different mix |
| Text positioning (Td) | Genuine layout ops | Re-laid-out text differs |
| Object serialization | Genuine object id profile | Rebuild re-numbers everything |
| Graphics state | Genuine gs/J/d profile | Defaults differ |
| Font embedding | NimbusSans set, no bare Helvetica refs | Rebuilds reference resident Helvetica |
| Embedded font programs | 3 `/FontFile` programs in file | Rebuilds embed zero programs |
| Page size | Genuine MediaBox | Rebuilds resize/rotate pages |
| Printed docket | Docket printed AND equal to a decoded barcode payload | Edited number breaks barcode agreement |
| ModDate absent | Genuine labels carry no ModDate at all | Any re-save or rebuild stamps one — instant fail |
| /Prev present | Genuine pipeline leaves incremental-save sections | Flat script rebuilds have none — instant fail |

**Supporting (INFO) columns:** Title marker, ReportLab fingerprint,
per-operator counts, image-asset hashes, visual render layer (text colours,
vector barcode bars), barcode text-match.

### Step 3 — Visual side-by-side (mandatory, 2 minutes)

Open the candidate next to a genuine label and confirm:

1. Logo, borders, and barcode positions are identical — not shifted,
   re-scaled, or re-drawn.
2. Barcode scans (phone scanner app) to the PRINTED docket number.
3. Fonts look identical (weight, spacing); ReportLab Helvetica renders
   visibly different from NimbusSans at large sizes.
4. No blurred / re-compressed regions around the docket or address block.

### Step 4 — Verdict and decision

| Report verdict | Meaning | Action |
|---|---|---|
| `SEQUEL PASSED`, score 100 | Every gate matched a genuine sample | Release the shipment |
| `SEQUEL SUSPICIOUS`, any failed gates | Structure differs from the genuine pipeline | HOLD — escalate per §5 |
| Passes gates but visual check looks off | Possible careful forgery or new generator family | HOLD — collect a fresh genuine sample and re-baseline before deciding |

## 5. Escalation on SUSPICIOUS

1. Do NOT dispatch. Quarantine the label file with the report HTML.
2. Note which gates failed (the Findings column lists each one).
3. Confirm the docket number directly with the Sequel booking (portal /
   API), not from the label itself.
4. If the booking confirms a new genuine generator (e.g. pipeline
   upgrade), add 2+ fresh genuine labels to `original/` and re-run —
   never whitelist a candidate by editing the baseline to fit it.

## 6. Red flags no script rebuild can fake cheaply

- NimbusSans Type0 references with embedded font programs (3× `/FontFile`) and zero Helvetica anywhere — ReportLab emits bare Helvetica with no programs at all.
- Exact image-asset hashes (re-compression changes every byte).
- 47-object graph with 3 incremental-save (`/Prev`) sections.
- Printed-docket == barcode-payload agreement after decode.

Title, ModDate, and single metadata strings are cosmetic and editable in
seconds — they are supporting signals only, never release criteria alone.

## 7. Baseline maintenance

- Review `test_labels/sequel/original/` quarterly; drop stale families.
- After any Sequel pipeline/format change, re-baseline with fresh labels
  and keep the old report JSONs for audit trail.
- Never commit a candidate PDF into `original/` without portal
  confirmation that its docket shipped genuinely.
