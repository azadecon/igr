#!/usr/bin/env python3
"""
Karnataka IGR Guidance Value Extraction Pipeline

Usage:
  python extract.py                   # full run, 10 workers
  python extract.py --dry-run         # first 5 PDFs only
  python extract.py --workers 6       # adjust parallelism
  python extract.py --no-subarea      # urban guidance values only
  python extract.py --no-images       # skip saving page JPEGs
  python extract.py --merge-only      # skip extraction, just rebuild CSVs/JSON
"""

import argparse
import io
import json
import sys
import traceback
from multiprocessing import Pool
from pathlib import Path

import pandas as pd
import pdfplumber
import pymupdf
import pytesseract
from PIL import Image
from tqdm import tqdm

# ── Paths ─────────────────────────────────────────────────────────────────────
TESSERACT    = r"C:\Program Files\Tesseract-OCR\tesseract.exe"
BASE         = Path(r"C:\Users\azad\pandora\rstudio\cool\igr")
PDF_DIR      = BASE / "pdfs"
DATA_DIR     = BASE / "data"
IMG_DIR      = BASE / "docs" / "images"
GV_CSV       = BASE / "gv_links.csv"
WARN_CSV     = DATA_DIR / "warnings.csv"

# ── OCR / render settings ─────────────────────────────────────────────────────
ZOOM         = 2.0       # render scale (2× = 144 dpi)
JPEG_Q       = 85
OCR_LANG     = "kan+eng"
OCR_CFG      = "--psm 6 --oem 3"
CELL_PAD     = 6         # px padding around cropped cell before OCR

# ── Validation thresholds ─────────────────────────────────────────────────────
RATE_MIN     = 100
RATE_MAX     = 100_000_000   # 10 crore
LOW_CONF     = 40            # OCR confidence % below which we log a warning
SNO_GAP      = 10            # flag if sno jumps more than this

# ── Column schemas ────────────────────────────────────────────────────────────
URBAN_COLS = [
    "sno", "hobli", "area_name", "ocr_conf",
    "residential", "commercial", "industrial",
    "apartment", "agri_irrigated", "agri_unirrigated",
    "dist_id", "sro_id", "page_no",
]
SUBAREA_COLS = [
    "sno", "hobli", "area_name", "ocr_conf",
    "survey_numbers", "rate_sqft",
    "dist_id", "sro_id", "page_no",
]


# ── Setup ─────────────────────────────────────────────────────────────────────

def setup_dirs():
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    IMG_DIR.mkdir(parents=True, exist_ok=True)


def load_metadata():
    df = pd.read_csv(GV_CSV)
    df.columns = [c.strip().lower().replace(" ", "_") for c in df.columns]
    return {(str(r["dist_id"]), str(r["sro_id"])): r.to_dict()
            for _, r in df.iterrows()}


# ── Row classifiers ───────────────────────────────────────────────────────────

def cells_text(row):
    """Return list of stripped strings from a pdfplumber Row."""
    return [str(c).strip() if c is not None else "" for c in row.extract()]


def is_header_row(texts):
    """Detect column-number header rows like ['1','2','3','4','5','6','7','8']."""
    filled = [t for t in texts if t]
    return len(filled) >= 4 and all(t.isdigit() for t in filled)


def is_hobli_row(texts):
    """Hobli sub-heading: sno empty, name present, all rate cols empty."""
    if len(texts) < 3:
        return False
    return texts[0] == "" and texts[1] != "" and all(t == "" for t in texts[2:])


def parse_sno(val):
    try:
        n = int(str(val).strip())
        return n if n > 0 else None
    except (ValueError, TypeError):
        return None


def parse_rate(val):
    if val is None or str(val).strip() == "":
        return None
    try:
        f = float(str(val).replace(",", "").strip())
        return f if RATE_MIN <= f <= RATE_MAX else None
    except (ValueError, TypeError):
        return None


# ── Image / OCR ───────────────────────────────────────────────────────────────

def render_page(doc, pg_idx):
    """Render PDF page to PIL Image at ZOOM scale."""
    page = doc[pg_idx]
    mat  = pymupdf.Matrix(ZOOM, ZOOM)
    pix  = page.get_pixmap(matrix=mat)
    return Image.open(io.BytesIO(pix.tobytes("png")))


def ocr_cell(page_img, cell_bbox):
    """
    Crop page_img to cell_bbox (PDF points, top-left origin),
    run Tesseract, return (text, mean_confidence).
    """
    if cell_bbox is None:
        return "", 0

    x0, top, x1, bot = cell_bbox
    W, H = page_img.size
    px0 = max(0, int(x0  * ZOOM) - CELL_PAD)
    py0 = max(0, int(top * ZOOM) - CELL_PAD)
    px1 = min(W, int(x1  * ZOOM) + CELL_PAD)
    py1 = min(H, int(bot * ZOOM) + CELL_PAD)

    if px1 <= px0 or py1 <= py0:
        return "", 0

    crop = page_img.crop((px0, py0, px1, py1))
    data = pytesseract.image_to_data(
        crop, lang=OCR_LANG, config=OCR_CFG,
        output_type=pytesseract.Output.DICT,
    )
    words = [data["text"][i] for i in range(len(data["text"]))
             if int(data["conf"][i]) > 0 and data["text"][i].strip()]
    confs = [int(data["conf"][i]) for i in range(len(data["conf"]))
             if int(data["conf"][i]) > 0 and data["text"][i].strip()]

    text = " ".join(words).strip()
    conf = round(sum(confs) / len(confs), 1) if confs else 0
    return text, conf


# ── Section detection ─────────────────────────────────────────────────────────

def find_sections(pdf_path):
    """
    Scan pages to find:
      subarea_start  — first page index with a 4-6 col table
      subarea_end    — last page index before urban section
      urban_start    — first page index with an 8-col table
    Skips pages < 15 (intro, regulatory, stamp-duty pages).
    """
    subarea_start = subarea_end = urban_start = None

    with pdfplumber.open(str(pdf_path)) as pdf:
        n = len(pdf.pages)
        for i in range(15, n):
            tables = pdf.pages[i].find_tables()
            if not tables or not tables[0].rows:
                continue
            ncols = len(tables[0].rows[0].cells)
            if ncols == 8 and urban_start is None:
                urban_start = i
                if subarea_start is not None:
                    subarea_end = i - 1
                break
            elif ncols in (4, 5, 6) and subarea_start is None:
                subarea_start = i

        if urban_start is not None and urban_start == subarea_start:
            subarea_start = subarea_end = None  # no sub-area section

    return subarea_start, subarea_end, urban_start


# ── Urban extraction ──────────────────────────────────────────────────────────

def extract_urban(pdf_path, urban_start, dist_id, sro_id, save_images):
    rows_out  = []
    warn_out  = []
    cur_hobli = ""
    prev_sno  = 0

    with pdfplumber.open(str(pdf_path)) as pdf:
        doc = pymupdf.open(str(pdf_path))
        total_pages = len(pdf.pages)

        for pg_idx in range(urban_start, total_pages):
            page     = pdf.pages[pg_idx]
            page_num = pg_idx + 1
            tables   = page.find_tables()
            if not tables or not tables[0].rows:
                continue

            table = tables[0]
            ncols = len(table.rows[0].cells)
            if ncols != 8:
                break  # left urban section

            page_img = render_page(doc, pg_idx)

            if save_images:
                img_path = IMG_DIR / f"{dist_id}_{sro_id}_p{page_num:03d}.jpg"
                if not img_path.exists():
                    page_img.save(str(img_path), "JPEG", quality=JPEG_Q)

            extracted = table.extract()

            for row, texts in zip(table.rows, extracted):
                t = [str(c).strip() if c is not None else "" for c in texts]

                if is_header_row(t):
                    continue

                if is_hobli_row(t):
                    ocr_text, _ = ocr_cell(page_img, row.cells[1])
                    cur_hobli = ocr_text if ocr_text else t[1]
                    continue

                sno = parse_sno(t[0])
                if sno is None:
                    continue

                if prev_sno > 0 and sno > prev_sno + SNO_GAP:
                    warn_out.append({
                        "dist_id": dist_id, "sro_id": sro_id, "page": page_num,
                        "type": "sno_gap",
                        "detail": f"{prev_sno}->{sno}",
                    })
                prev_sno = sno

                area_name, ocr_conf = ocr_cell(page_img, row.cells[1])

                if ocr_conf < LOW_CONF and area_name:
                    warn_out.append({
                        "dist_id": dist_id, "sro_id": sro_id, "page": page_num,
                        "type": "low_ocr_conf",
                        "detail": f"sno={sno} conf={ocr_conf} name={area_name!r}",
                    })

                rates = []
                for col_i in range(2, 8):
                    raw = t[col_i] if col_i < len(t) else ""
                    rate = parse_rate(raw)
                    if rate is None and raw not in ("", None):
                        warn_out.append({
                            "dist_id": dist_id, "sro_id": sro_id, "page": page_num,
                            "type": "rate_parse_fail",
                            "detail": f"sno={sno} col={col_i+1} raw={raw!r}",
                        })
                    rates.append(rate)

                rows_out.append({
                    "sno": sno, "hobli": cur_hobli,
                    "area_name": area_name, "ocr_conf": ocr_conf,
                    "residential":      rates[0],
                    "commercial":       rates[1],
                    "industrial":       rates[2],
                    "apartment":        rates[3],
                    "agri_irrigated":   rates[4],
                    "agri_unirrigated": rates[5],
                    "dist_id": dist_id, "sro_id": sro_id, "page_no": page_num,
                })

        doc.close()

    df = (pd.DataFrame(rows_out, columns=URBAN_COLS)
          if rows_out else pd.DataFrame(columns=URBAN_COLS))
    return df, warn_out


# ── Sub-area extraction ───────────────────────────────────────────────────────

def extract_subarea(pdf_path, sa_start, sa_end, dist_id, sro_id):
    rows_out  = []
    warn_out  = []
    cur_hobli = ""

    if sa_start is None or sa_end is None:
        return pd.DataFrame(columns=SUBAREA_COLS), warn_out

    with pdfplumber.open(str(pdf_path)) as pdf:
        doc = pymupdf.open(str(pdf_path))

        for pg_idx in range(sa_start, sa_end + 1):
            page     = pdf.pages[pg_idx]
            page_num = pg_idx + 1
            tables   = page.find_tables()
            if not tables or not tables[0].rows:
                continue

            table = tables[0]
            ncols = len(table.rows[0].cells)
            if ncols not in (4, 5, 6):
                continue

            page_img  = render_page(doc, pg_idx)
            extracted = table.extract()

            for row, texts in zip(table.rows, extracted):
                t = [str(c).strip() if c is not None else "" for c in texts]

                if is_header_row(t):
                    continue

                if is_hobli_row(t):
                    ocr_text, _ = ocr_cell(page_img, row.cells[1])
                    cur_hobli = ocr_text if ocr_text else t[1]
                    continue

                sno = parse_sno(t[0])
                if sno is None:
                    continue

                area_name, ocr_conf = ocr_cell(page_img, row.cells[1])

                if ocr_conf < LOW_CONF and area_name:
                    warn_out.append({
                        "dist_id": dist_id, "sro_id": sro_id, "page": page_num,
                        "type": "low_ocr_conf",
                        "detail": f"sno={sno} conf={ocr_conf} name={area_name!r}",
                    })

                # Survey numbers: second-to-last col (clean ASCII — no OCR needed)
                survey_numbers = t[-2] if len(t) >= 2 else ""
                # Rate: last col
                rate = parse_rate(t[-1]) if t else None

                rows_out.append({
                    "sno": sno, "hobli": cur_hobli,
                    "area_name": area_name, "ocr_conf": ocr_conf,
                    "survey_numbers": survey_numbers,
                    "rate_sqft": rate,
                    "dist_id": dist_id, "sro_id": sro_id, "page_no": page_num,
                })

        doc.close()

    df = (pd.DataFrame(rows_out, columns=SUBAREA_COLS)
          if rows_out else pd.DataFrame(columns=SUBAREA_COLS))
    return df, warn_out


# ── Per-PDF worker (called by Pool) ──────────────────────────────────────────

def process_pdf(args):
    pdf_file, save_images, do_subarea = args

    # Must set tesseract path in each worker process (Windows spawn)
    pytesseract.pytesseract.tesseract_cmd = TESSERACT

    stem    = pdf_file.stem                        # e.g. "10_1_gazette"
    parts   = stem.split("_")
    dist_id = parts[0]
    sro_id  = parts[1]

    out_urban   = DATA_DIR / f"{dist_id}_{sro_id}_urban.csv"
    out_subarea = DATA_DIR / f"{dist_id}_{sro_id}_subarea.csv"

    need_urban   = not out_urban.exists()
    need_subarea = do_subarea and not out_subarea.exists()

    if not need_urban and not need_subarea:
        return {"file": pdf_file.name, "status": "skipped"}

    result = {
        "file": pdf_file.name, "dist_id": dist_id, "sro_id": sro_id,
        "status": "ok", "warnings": [],
        "urban_rows": 0, "subarea_rows": 0,
    }

    try:
        sa_start, sa_end, urban_start = find_sections(pdf_file)

        if need_urban:
            if urban_start is None:
                result["warnings"].append({
                    "dist_id": dist_id, "sro_id": sro_id, "page": 0,
                    "type": "no_urban_section", "detail": "",
                })
                pd.DataFrame(columns=URBAN_COLS).to_csv(
                    out_urban, index=False, encoding="utf-8-sig")
            else:
                df_u, warns_u = extract_urban(
                    pdf_file, urban_start, dist_id, sro_id, save_images)
                df_u.to_csv(out_urban, index=False, encoding="utf-8-sig")
                result["urban_rows"] = len(df_u)
                result["warnings"].extend(warns_u)

        if need_subarea:
            df_s, warns_s = extract_subarea(
                pdf_file, sa_start, sa_end, dist_id, sro_id)
            df_s.to_csv(out_subarea, index=False, encoding="utf-8-sig")
            result["subarea_rows"] = len(df_s)
            result["warnings"].extend(warns_s)

    except Exception:
        result["status"] = "error"
        result["error"]  = traceback.format_exc()

    return result


# ── Merge & output ────────────────────────────────────────────────────────────

def merge_all():
    meta = load_metadata()

    def attach_meta(df, dist_id, sro_id):
        key = (str(dist_id), str(sro_id))
        if key in meta:
            m = meta[key]
            df["dist_name"] = m.get("district_name", "")
            df["sro_name"]  = m.get("sro_name", "")
        return df

    urban_frames   = []
    subarea_frames = []

    for f in sorted(DATA_DIR.glob("*_urban.csv")):
        try:
            df = pd.read_csv(f, encoding="utf-8-sig")
            if df.empty:
                continue
            parts = f.stem.replace("_urban", "").split("_")
            df = attach_meta(df, parts[0], parts[1])
            urban_frames.append(df)
        except Exception as e:
            print(f"  merge error {f.name}: {e}")

    for f in sorted(DATA_DIR.glob("*_subarea.csv")):
        try:
            df = pd.read_csv(f, encoding="utf-8-sig")
            if df.empty:
                continue
            parts = f.stem.replace("_subarea", "").split("_")
            df = attach_meta(df, parts[0], parts[1])
            subarea_frames.append(df)
        except Exception as e:
            print(f"  merge error {f.name}: {e}")

    if urban_frames:
        all_urban = pd.concat(urban_frames, ignore_index=True)
        all_urban.to_csv(DATA_DIR / "all_urban.csv", index=False, encoding="utf-8-sig")
        print(f"  {len(all_urban):,} urban rows -> data/all_urban.csv")

        # JSON for web viewer
        all_urban_clean = all_urban.where(pd.notnull(all_urban), None)
        records = all_urban_clean.to_dict(orient="records")
        docs_dir = BASE / "docs"
        docs_dir.mkdir(exist_ok=True)
        with open(docs_dir / "data.json", "w", encoding="utf-8") as f:
            json.dump(records, f, ensure_ascii=False, separators=(",", ":"))
        print(f"  {len(records):,} records -> docs/data.json")

    if subarea_frames:
        all_sub = pd.concat(subarea_frames, ignore_index=True)
        all_sub.to_csv(DATA_DIR / "all_subarea.csv", index=False, encoding="utf-8-sig")
        print(f"  {len(all_sub):,} sub-area rows -> data/all_subarea.csv")


def write_warnings(all_warnings):
    if not all_warnings:
        return
    pd.DataFrame(all_warnings).to_csv(WARN_CSV, index=False, encoding="utf-8-sig")
    print(f"  {len(all_warnings):,} warnings -> data/warnings.csv")


# ── Main ──────────────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(
        description="Karnataka IGR guidance value extractor")
    parser.add_argument("--workers",    type=int, default=10,
                        help="Parallel worker processes (default: 10)")
    parser.add_argument("--dry-run",    action="store_true",
                        help="Process first 5 PDFs only")
    parser.add_argument("--no-images",  action="store_true",
                        help="Skip saving page JPEGs")
    parser.add_argument("--no-subarea", action="store_true",
                        help="Skip sub-area section (urban only)")
    parser.add_argument("--merge-only", action="store_true",
                        help="Skip extraction; just rebuild merged CSVs and JSON")
    args = parser.parse_args()

    setup_dirs()

    if args.merge_only:
        print("Merging existing CSVs...")
        merge_all()
        return

    pdf_files = sorted(PDF_DIR.glob("*_gazette.pdf"))
    if args.dry_run:
        pdf_files = pdf_files[:5]
        print(f"DRY RUN — {len(pdf_files)} PDFs, {args.workers} workers")
    else:
        print(f"Full run — {len(pdf_files)} PDFs, {args.workers} workers")
        if not args.no_images:
            print(f"  images -> {IMG_DIR}")

    worker_args = [
        (f, not args.no_images, not args.no_subarea)
        for f in pdf_files
    ]

    all_warnings = []
    errors       = []
    skipped      = 0
    total_urban  = 0
    total_sub    = 0

    with Pool(processes=args.workers) as pool:
        for result in tqdm(
            pool.imap_unordered(process_pdf, worker_args),
            total=len(pdf_files), desc="Extracting", unit="pdf",
        ):
            if result["status"] == "skipped":
                skipped += 1
            elif result["status"] == "error":
                errors.append(result)
            else:
                total_urban += result.get("urban_rows", 0)
                total_sub   += result.get("subarea_rows", 0)
                all_warnings.extend(result.get("warnings", []))

    print(f"\nExtracted  {total_urban:,} urban rows  |  {total_sub:,} sub-area rows")
    print(f"Skipped (already done): {skipped}")

    write_warnings(all_warnings)

    if errors:
        print(f"\n{len(errors)} error(s):")
        for e in errors:
            print(f"  {e['file']}")
            print(f"    {e['error'].splitlines()[-1]}")

    print("\nMerging...")
    merge_all()
    print("Done.")


if __name__ == "__main__":
    main()
