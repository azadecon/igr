# Karnataka IGR Guidance Value — Project Notes

## What this is
242 PDFs from the Karnataka IGR (Inspector General of Registration) website.
Each PDF is a gazette notification for one Sub-Registrar Office (SRO) giving
official guidance (circle) values for land/property in that jurisdiction.

Filenames: `{dist_id}_{sro_id}_gazette.pdf`
Mapping to English names: `gv_links.csv` (already has district_name, sro_name)

---

## PDF internal structure

Page counts vary by PDF (51–198 pages). The 3-section structure is consistent
but **column counts vary across PDFs** (see schema variants below).

| Pages | Table type | Columns | Content |
|---|---|---|---|
| 1–2 | Free text | — | Introductory / legal text — ignore |
| ~3–14 | Regulatory tables | 2–3 cols | Duty rate slabs, % rules — ignore |
| 15–24 | **Stamp duty slab** | 7 (two 3-col panels) | sno / property value / duty rate — ignore |
| ~26–161 | **Sub-area survey map** | 4 or 6 cols | sno / area name / survey numbers / rate per sqft |
| ~162–end | **Urban guidance values** | 8, 9, or 10 cols | sno / area name / rates (see schema variants) |

### Urban section schema variants (confirmed)

| Col count | Format | Rate columns |
|---|---|---|
| **8-col** | Standard (most PDFs) | residential / commercial / industrial / apartment / agri irrigated / agri unirrigated |
| **9-col** | Challaekere-style | block+street / PID / residential (layout) / residential (approved) / ... |
| **10-col** | Extended Challaekere | as above + extra cols |

Survey of all 242 PDFs for exact distribution: **not yet complete** (next session).

### Sub-area section structure (confirmed, 6-col example)

| Col index | Content | Extraction |
|---|---|---|
| 0 | sno | pdfplumber (clean) |
| 1 | area name | OCR (cid-encoded) |
| 2–3 | empty / merged | skip |
| 4 | survey numbers | pdfplumber (clean ASCII) |
| 5 | rate per sqft | pdfplumber (clean) |

For 4-col PDFs: col[-2] = survey numbers, col[-1] = rate (handles both variants).

### Special rows in all tables
- **Column-number headers**: rows like `['1','2','3','4','5','6','7','8']` — skip
- **Hobli sub-headings**: sno empty, name filled, all rates empty — OCR name, propagate to subsequent rows as `hobli` field

---

## Font encoding — SOLVED via OCR

Two legacy Kannada encodings in PDFs:
1. Sub-area pages: `(cid:XXXX)` codes — no ToUnicode map
2. Urban pages: `ªÀÄ`-style — CDAC Nudi/ISFOC stored as Latin-1 bytes

**Solution:** Render page to image with pymupdf (2× zoom), crop to cell bbox from
pdfplumber, run Tesseract OCR with `lang=kan+eng`, `--psm 6 --oem 3`.

Observed OCR confidence: 74–96% on well-formed rows.

---

## Environment — fully set up ✅

| Tool | Location |
|---|---|
| Python 3.13 | `C:\Users\azad\AppData\Local\Programs\Python\Python313\python.exe` |
| Tesseract 5.4 | `C:\Program Files\Tesseract-OCR\tesseract.exe` |
| Kannada pack | `C:\Program Files\Tesseract-OCR\tessdata\kan.traineddata` |

Python packages installed: `pdfplumber`, `pymupdf`, `pytesseract`, `pillow`, `tqdm`, `pandas`

---

## Pipeline — `extract.py` ✅ (written, dry-run tested)

```
igr/
├── pdfs/                        # 242 PDFs
├── data/                        # per-PDF CSVs + merged outputs
│   ├── {dist}_{sro}_urban.csv   # urban guidance values
│   ├── {dist}_{sro}_subarea.csv # sub-area survey rates
│   ├── all_urban.csv            # merged
│   ├── all_subarea.csv          # merged
│   └── warnings.csv             # OCR confidence + parse issues
├── docs/
│   ├── images/                  # page JPEGs (guidance-value pages only)
│   ├── index.html               # DataTables viewer (to build)
│   └── data.json                # all urban rows for web viewer
├── extract.py                   # main pipeline ← run this
└── gv_links.csv
```

### Running the pipeline

```bash
# Dry run (5 PDFs, verify output):
python extract.py --dry-run --workers 2

# Full run (all 242 PDFs):
python extract.py --workers 10

# Urban only (skip sub-area, faster):
python extract.py --workers 10 --no-subarea

# Skip images (faster, smaller disk footprint):
python extract.py --workers 10 --no-images

# After extraction, rebuild merged CSVs/JSON only:
python extract.py --merge-only
```

Checkpointing: already-done PDFs are skipped automatically on re-run.

### Dry run results (5 PDFs, 2026-12-12)
- 394 urban rows, 819 sub-area rows extracted
- OCR confidence 74–96% on well-formed rows
- Hobli detection, rate parsing, sno gap detection all working

### Known issue — schema variants not yet handled
`extract.py` currently only detects and extracts **8-col** urban tables.
PDFs with 9-col or 10-col urban sections log `no_urban_section` warning.

**Next session:** run schema survey, map all variants, update `extract_urban()`.

---

## Next steps

1. **Schema survey**: run fast sampling script to count 8/9/10-col PDFs across all 242
2. **Update `extract.py`**: handle 9-col and 10-col urban schemas in `find_sections()` and `extract_urban()`
3. **Full run**: `python extract.py --workers 10` (estimated 2.5–4 hours)
4. **Build `docs/index.html`**: DataTables searchable viewer + page image viewer
5. **GitHub Pages**: enable on `/docs`

---

## Key files
| File | Purpose |
|---|---|
| `gv_links.csv` | district_name, sro_name, dist_id, sro_id, gazette_url |
| `keys.csv` | English SRO names lookup |
| `extract.py` | main extraction pipeline (Python) |
| `download_gv.R` | original PDF download script |
