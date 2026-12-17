#!/usr/bin/env python3
"""Phase 0 - Step 2: download & stratify the image corpus.

Source of damaged images
------------------------
Hugging Face mirror ``gigwegbe/damaged-car-dataset-annotated`` (CarDD-style,
6 classes: dent, scratch, crack, glass shatter, tire flat, lamp broken).
Each row carries one ``bbox`` [x, y, w, h] and a ``category_id``.
Rows are fetched through the datasets-server HTTP API so only the ~360
candidate images we actually consider are downloaded (no 1.3 GB parquet pull).

Source of undamaged images
--------------------------
``Multimodal-Fatima/StanfordCars_test`` (clean exterior car photos, no damage).
An explicit exclusion set skips frames that carry large dealer watermarks /
"SOLD" overlays so the negatives look like believable claim photos.

Outputs
-------
data/raw/images/damaged/archive_000.jpg .. archive_089.jpg  (15 per class)
data/raw/images/damaged/eval_000.jpg    .. eval_029.jpg     ( 5 per class)
data/raw/images/undamaged/neg_000.jpg   .. neg_029.jpg
data/raw/images/derived/archive_000_recycled.jpg  (byte-identical to archive_000)
data/raw/images/derived/eval_029_blurred.jpg      (quality-gate edge case)
data/raw/image_manifest.csv
data/raw/_review/*_sheet.jpg                       (contact sheets for eyeballing)

All images are re-encoded as JPEG with max long edge 1024 px.
Bounding boxes in the manifest are expressed in the pixel coordinates of the
*saved* (resized) image.  The manifest also records sha256 and orig dims.

Downloaded raw bytes are cached under data/raw/_cache/ so the script can be
re-run offline / idempotently.  data/raw/ is git-ignored (licensing).

Usage
-----
    set -a; source .env; set +a
    uv run python data/scripts/sample_images.py
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import random
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

from PIL import Image, ImageDraw, ImageEnhance, ImageFilter

ROOT = Path(__file__).resolve().parents[2]
RAW = ROOT / "data" / "raw"
CACHE = RAW / "_cache"
IMG_ROOT = RAW / "images"
ARCHIVE_DIR = IMG_ROOT / "damaged"
EVAL_DIR = IMG_ROOT / "damaged"
NEG_DIR = IMG_ROOT / "undamaged"
DERIVED_DIR = IMG_ROOT / "derived"
REVIEW_DIR = RAW / "_review"
MANIFEST = RAW / "image_manifest.csv"

SEED = 42
MAX_EDGE = 1024
JPEG_QUALITY = 90

# CarDD class order (fixed so image ids are stable across runs).
CLASSES = ["dent", "scratch", "crack", "glass shatter", "tire flat", "lamp broken"]
ARCHIVE_PER_CLASS = 15
EVAL_PER_CLASS = 5
N_NEGATIVES = 30

DS_SERVER = "https://datasets-server.huggingface.co"
DAMAGED_DS = "gigwegbe/damaged-car-dataset-annotated"
UNDAMAGED_DS = "Multimodal-Fatima/StanfordCars_test"

# StanfordCars_test windows pulled through datasets-server, and a hand-curated
# pick list.  Every pick below is a high-resolution (long edge >= 600 px),
# genuinely undamaged exterior photo with no overlaid dealer/SOLD watermark.
# (Rows in these windows that were rejected: 104, 109, 126, 128, 133, 136,
#  145, 148, 157, 2001, 2002, 2009, 2013, 2022, 2035 - overlays / low-res.)
STANFORD_WINDOWS = [(100, 60), (2000, 40)]
STANFORD_PICK = [
    100, 102, 106, 107, 108, 112, 114, 115, 117, 118,
    120, 121, 122, 124, 127, 129, 132, 134, 135, 138,
    142, 147, 151, 153, 155, 158, 159, 2000, 2003, 2010,
]

# Which eval image gets the blur/darken quality-gate treatment, and which
# archive image is recycled into the duplicate-fraud edge case.
BLUR_SOURCE_IDX = 29   # last eval image (lamp broken bucket)
RECYCLE_SOURCE_IDX = 0  # first archive image (dent bucket)

UA = {"User-Agent": "autoaudit-genai-claims/0.1 (Phase 0 image sampling)"}


# --------------------------------------------------------------------------- #
# HTTP helpers (cached, retried)
# --------------------------------------------------------------------------- #
def http_get(url: str, dst: Path | None = None, *, timeout: int = 90, retries: int = 5) -> bytes:
    """GET url with cache-on-disk. If dst exists and is non-empty, reuse it."""
    if dst is not None and dst.exists() and dst.stat().st_size > 0:
        return dst.read_bytes()
    last_err: Exception | None = None
    for attempt in range(1, retries + 1):
        try:
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = resp.read()
            if not data:
                raise RuntimeError("empty response")
            if dst is not None:
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst.write_bytes(data)
            return data
        except Exception as exc:  # noqa: BLE001
            last_err = exc
            wait = min(2 ** attempt, 20)
            print(f"  [retry {attempt}/{retries}] {exc} -> sleeping {wait}s", file=sys.stderr)
            time.sleep(wait)
    raise RuntimeError(f"GET failed for {url}: {last_err}")


def cached_json(url: str, dst: Path) -> dict:
    if dst.exists() and dst.stat().st_size > 0:
        return json.loads(dst.read_text())
    data = http_get(url, dst)
    return json.loads(data)


def filter_rows(category: str) -> list[dict]:
    """Return all dataset rows (up to server cap) for one damage class."""
    slug = category.replace(" ", "_")
    cache_file = CACHE / "gigwegbe" / f"rows_{slug}.json"
    if cache_file.exists():
        d = json.loads(cache_file.read_text())
        if d.get("rows"):
            return d["rows"]
    where = urllib.parse.quote(f'"category_id"=\'{category}\'')
    url = (
        f"{DS_SERVER}/filter?dataset={urllib.parse.quote(DAMAGED_DS, safe='')}"
        f"&config=default&split=train&where={where}&limit=100"
    )
    d = cached_json(url, cache_file)
    if "error" in d:
        raise RuntimeError(f"datasets-server error for {category}: {d}")
    return d["rows"]


# --------------------------------------------------------------------------- #
# Image helpers
# --------------------------------------------------------------------------- #
def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def load_rgb(data: bytes) -> Image.Image:
    im = Image.open(io.BytesIO(data))
    if im.mode != "RGB":
        im = im.convert("RGB")
    return im


def resize_to_edge(im: Image.Image, max_edge: int = MAX_EDGE) -> Image.Image:
    w, h = im.size
    scale = max_edge / max(w, h)
    if scale >= 1.0:
        return im.copy()
    new_size = (max(1, round(w * scale)), max(1, round(h * scale)))
    return im.resize(new_size, Image.Resampling.LANCZOS)


def save_jpeg(im: Image.Image, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    im.save(dst, format="JPEG", quality=JPEG_QUALITY, optimize=True, progressive=True)


def contact_sheet(items: list[tuple[str, Path, str]], dst: Path, cols: int = 6) -> None:
    """items: (label, path, sublabel). Writes a grid JPEG for quick eyeballing."""
    if not items:
        return
    tw, th = 300, 230
    rows = (len(items) + cols - 1) // cols
    sheet = Image.new("RGB", (tw * cols, th * rows), "white")
    draw = ImageDraw.Draw(sheet)
    for i, (label, path, sublabel) in enumerate(items):
        x, y = (i % cols) * tw, (i // cols) * th
        try:
            im = Image.open(path).convert("RGB")
            im.thumbnail((tw - 6, th - 34))
            sheet.paste(im, (x + 3, y + 3))
        except Exception as exc:  # noqa: BLE001
            draw.text((x + 5, y + 5), f"ERR {exc}", fill="red")
        draw.text((x + 4, y + th - 30), label, fill="black")
        draw.text((x + 4, y + th - 17), sublabel, fill="dimgray")
    dst.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(dst, format="JPEG", quality=82)


# --------------------------------------------------------------------------- #
# Sampling
# --------------------------------------------------------------------------- #
def collect_damaged() -> list[dict]:
    """Stratified sampling: 20 unique images per class (15 archive + 5 eval).

    Prioritises scarce classes first so they are not starved by cross-class
    duplicate hashes (a handful of CarDD images appear under two classes).
    """
    rng = random.Random(SEED)
    # scarcity order based on dataset counts: tire flat 62 < glass 135 < lamp 141 < crack 177 < dent 501 < scratch 728
    scarcity_order = ["tire flat", "glass shatter", "lamp broken", "crack", "dent", "scratch"]

    rows_by_class: dict[str, list[dict]] = {}
    for cls in scarcity_order:
        rows = filter_rows(cls)
        rows = sorted(rows, key=lambda r: r["row_idx"])
        rng.shuffle(rows)
        rows_by_class[cls] = rows
        print(f"[gigwegbe] {cls}: {len(rows)} candidate rows fetched")

    seen_hashes: set[str] = set()
    per_class: dict[str, list[dict]] = {c: [] for c in CLASSES}

    for cls in scarcity_order:
        need = ARCHIVE_PER_CLASS + EVAL_PER_CLASS
        for r in rows_by_class[cls]:
            if len(per_class[cls]) >= need:
                break
            row_idx = r["row_idx"]
            img_meta = r["row"]["image"]
            src_url = img_meta["src"]
            slug = cls.replace(" ", "_")
            raw_path = CACHE / "gigwegbe" / f"img_{slug}_{row_idx}.bin"
            try:
                data = http_get(src_url, raw_path)
            except Exception as exc:  # noqa: BLE001
                print(f"  skip row {row_idx} ({cls}): {exc}", file=sys.stderr)
                continue
            digest = sha256_bytes(data)
            if digest in seen_hashes:
                continue
            try:
                im = load_rgb(data)
            except Exception as exc:  # noqa: BLE001
                print(f"  unreadable row {row_idx} ({cls}): {exc}", file=sys.stderr)
                continue
            seen_hashes.add(digest)
            served_w = img_meta.get("width") or im.width
            served_h = img_meta.get("height") or im.height
            bbox = r["row"].get("bbox") or [None, None, None, None]
            per_class[cls].append(
                {
                    "source_row_idx": row_idx,
                    "class": cls,
                    "data": data,
                    "im": im,
                    "sha256_orig": digest,
                    "served_w": served_w,
                    "served_h": served_h,
                    "bbox_served": [float(bbox[0]), float(bbox[1]), float(bbox[2]), float(bbox[3])],
                }
            )
        got = len(per_class[cls])
        print(f"[gigwegbe] {cls}: accepted {got}/{need} unique images")
        if got < need:
            raise RuntimeError(f"not enough unique images for class {cls}: {got} < {need}")

    # Assign split deterministically per class (in canonical CLASSES order).
    records: list[dict] = []
    archive_i = 0
    eval_i = 0
    for cls in CLASSES:
        pool = per_class[cls]
        rng.shuffle(pool)
        archive_pool = pool[:ARCHIVE_PER_CLASS]
        eval_pool = pool[ARCHIVE_PER_CLASS:ARCHIVE_PER_CLASS + EVAL_PER_CLASS]

        for item in archive_pool:
            image_id = f"archive_{archive_i:03d}"
            path = ARCHIVE_DIR / f"{image_id}.jpg"
            rec = write_image(item, image_id, "archive", path)
            records.append(rec)
            archive_i += 1
        for item in eval_pool:
            image_id = f"eval_{eval_i:03d}"
            path = EVAL_DIR / f"{image_id}.jpg"
            rec = write_image(item, image_id, "eval", path)
            records.append(rec)
            eval_i += 1

    return records


def write_image(item: dict, image_id: str, split: str, path: Path) -> dict:
    im: Image.Image = item["im"]
    saved = resize_to_edge(im)
    save_jpeg(saved, path)

    # bbox in served coords -> actual raw dims -> saved dims
    sx = saved.width / item["served_w"]
    sy = saved.height / item["served_h"]
    bx, by, bw, bh = item["bbox_served"]
    # clamp to image bounds before scaling
    bx = max(0.0, min(bx, item["served_w"]))
    by = max(0.0, min(by, item["served_h"]))
    bw = max(0.0, min(bw, item["served_w"] - bx))
    bh = max(0.0, min(bh, item["served_h"] - by))

    return {
        "image_id": image_id,
        "split": split,
        "derivation": "source",
        "damage_class": item["class"],
        "path": path.relative_to(ROOT).as_posix(),
        "source_dataset": DAMAGED_DS,
        "source_row_idx": item["source_row_idx"],
        "derived_from": "",
        "bbox_x": round(bx * sx, 2),
        "bbox_y": round(by * sy, 2),
        "bbox_w": round(bw * sx, 2),
        "bbox_h": round(bh * sy, 2),
        "orig_width": im.width,
        "orig_height": im.height,
        "width": saved.width,
        "height": saved.height,
        "sha256": sha256_bytes(path.read_bytes()),
    }


def collect_negatives() -> list[dict]:
    rows_by_idx: dict[int, dict] = {}
    for offset, length in STANFORD_WINDOWS:
        url = (
            f"{DS_SERVER}/rows?dataset={urllib.parse.quote(UNDAMAGED_DS, safe='')}"
            f"&config=default&split=test&offset={offset}&length={length}"
        )
        d = cached_json(url, CACHE / "stanford" / f"rows_{offset}_{length}.json")
        got = d.get("rows", [])
        if not got:
            raise RuntimeError(f"no Stanford Cars rows returned for offset {offset}")
        for r in got:
            rows_by_idx[r["row_idx"]] = r
        print(f"[stanford] fetched {len(got)} rows from offset {offset}")

    if len(STANFORD_PICK) != N_NEGATIVES:
        raise RuntimeError(f"STANFORD_PICK must contain {N_NEGATIVES} rows")

    seen: set[str] = set()
    records: list[dict] = []
    for row_idx in STANFORD_PICK:
        r = rows_by_idx.get(row_idx)
        if r is None:
            raise RuntimeError(f"Stanford row {row_idx} not found in fetched windows")
        raw_path = CACHE / "stanford" / f"img_{row_idx}.bin"
        data = http_get(r["row"]["image"]["src"], raw_path)
        digest = sha256_bytes(data)
        if digest in seen:
            raise RuntimeError(f"duplicate Stanford image at row {row_idx}")
        seen.add(digest)
        im = load_rgb(data)
        if max(im.size) < 600:
            raise RuntimeError(f"Stanford row {row_idx} is too small: {im.size}")
        saved = resize_to_edge(im)
        image_id = f"neg_{len(records):03d}"
        path = NEG_DIR / f"{image_id}.jpg"
        save_jpeg(saved, path)
        records.append(
            {
                "image_id": image_id,
                "split": "negative",
                "derivation": "source",
                "damage_class": "none",
                "path": path.relative_to(ROOT).as_posix(),
                "source_dataset": UNDAMAGED_DS,
                "source_row_idx": row_idx,
                "derived_from": "",
                "bbox_x": "",
                "bbox_y": "",
                "bbox_w": "",
                "bbox_h": "",
                "orig_width": im.width,
                "orig_height": im.height,
                "width": saved.width,
                "height": saved.height,
                "sha256": sha256_bytes(path.read_bytes()),
            }
        )
    print(f"[stanford] accepted {len(records)}/{N_NEGATIVES} clean negative images")
    return records


def make_derived(records: list[dict]) -> list[dict]:
    """Create the recycled-photo and blurred/darkened quality-gate edge cases."""
    by_id = {r["image_id"]: r for r in records}
    out: list[dict] = []

    # 1) recycled photo: byte-identical copy of an archive image
    src = by_id[f"archive_{RECYCLE_SOURCE_IDX:03d}"]
    src_path = ROOT / src["path"]
    dst = DERIVED_DIR / f"archive_{RECYCLE_SOURCE_IDX:03d}_recycled.jpg"
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_bytes(src_path.read_bytes())
    out.append(
        {
            **src,
            "image_id": f"archive_{RECYCLE_SOURCE_IDX:03d}_recycled",
            "split": "edge_recycled",
            "derivation": "recycled",
            "path": dst.relative_to(ROOT).as_posix(),
            "source_row_idx": "",
            "derived_from": src["image_id"],
            "bbox_x": "", "bbox_y": "", "bbox_w": "", "bbox_h": "",
        }
    )

    # 2) blurred + darkened copy of an eval image (CV quality gate)
    src = by_id[f"eval_{BLUR_SOURCE_IDX:03d}"]
    src_path = ROOT / src["path"]
    im = Image.open(src_path).convert("RGB")
    soft = im.filter(ImageFilter.GaussianBlur(radius=9))
    dark = ImageEnhance.Brightness(soft).enhance(0.35)
    dst = DERIVED_DIR / f"eval_{BLUR_SOURCE_IDX:03d}_blurred.jpg"
    save_jpeg(dark, dst)
    out.append(
        {
            **src,
            "image_id": f"eval_{BLUR_SOURCE_IDX:03d}_blurred",
            "split": "edge_blurred",
            "derivation": "blurred_darkened",
            "path": dst.relative_to(ROOT).as_posix(),
            "source_row_idx": "",
            "derived_from": src["image_id"],
            "bbox_x": "", "bbox_y": "", "bbox_w": "", "bbox_h": "",
            "width": dark.width,
            "height": dark.height,
            "sha256": sha256_bytes(dst.read_bytes()),
        }
    )
    return out


# --------------------------------------------------------------------------- #
# Manifest + review sheets
# --------------------------------------------------------------------------- #
FIELDS = [
    "image_id", "split", "derivation", "damage_class", "path",
    "source_dataset", "source_row_idx", "derived_from",
    "bbox_x", "bbox_y", "bbox_w", "bbox_h",
    "orig_width", "orig_height", "width", "height", "sha256",
]


def write_manifest(records: list[dict]) -> None:
    records = sorted(records, key=lambda r: r["image_id"])
    MANIFEST.parent.mkdir(parents=True, exist_ok=True)
    with MANIFEST.open("w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=FIELDS)
        w.writeheader()
        for r in records:
            w.writerow({k: r.get(k, "") for k in FIELDS})


def write_review_sheets(records: list[dict]) -> None:
    def label(r: dict) -> str:
        return f"{r['image_id']} | {r['damage_class']}"

    evals = [r for r in records if r["split"] == "eval" and r["derivation"] == "source"]
    negs = [r for r in records if r["split"] == "negative"]
    arch = [r for r in records if r["split"] == "archive" and r["derivation"] == "source"]
    derived = [r for r in records if r["derivation"] in ("recycled", "blurred_darkened")]

    contact_sheet([(label(r), ROOT / r["path"], f"{r['width']}x{r['height']}") for r in evals],
                  REVIEW_DIR / "eval_sheet.jpg")
    contact_sheet([(label(r), ROOT / r["path"], f"{r['width']}x{r['height']}") for r in negs],
                  REVIEW_DIR / "negative_sheet.jpg")
    contact_sheet([(label(r), ROOT / r["path"], f"{r['width']}x{r['height']}") for r in derived],
                  REVIEW_DIR / "derived_sheet.jpg", cols=2)
    # Archive sheet is 90 thumbs; make two sheets of 45 for visual spot checks.
    contact_sheet([(label(r), ROOT / r["path"], "") for r in arch[:45]],
                  REVIEW_DIR / "archive_sheet_0.jpg")
    contact_sheet([(label(r), ROOT / r["path"], "") for r in arch[45:]],
                  REVIEW_DIR / "archive_sheet_1.jpg")


def main() -> int:
    print(f"Repo root: {ROOT}")
    for d in (ARCHIVE_DIR, EVAL_DIR, NEG_DIR, DERIVED_DIR, REVIEW_DIR):
        d.mkdir(parents=True, exist_ok=True)

    damaged = collect_damaged()
    negatives = collect_negatives()
    all_records = damaged + negatives
    derived = make_derived(all_records)
    all_records += derived

    write_manifest(all_records)
    write_review_sheets(all_records)

    # ---- summary ----
    from collections import Counter

    print("\n=== SUMMARY ===")
    c_split = Counter(r["split"] for r in all_records)
    for k in sorted(c_split):
        print(f"  {k:15s} {c_split[k]}")
    print("  per-class (archive/eval):")
    for cls in CLASSES:
        a = sum(1 for r in all_records if r["split"] == "archive" and r["damage_class"] == cls)
        e = sum(1 for r in all_records if r["split"] == "eval" and r["damage_class"] == cls)
        print(f"    {cls:15s} archive={a:2d} eval={e:2d}")
    print(f"  manifest: {MANIFEST.relative_to(ROOT)}")
    print(f"  review sheets: {REVIEW_DIR.relative_to(ROOT)}/")
    print("  NOTE: derived/recycled sha256 == archive_000 sha256:",
          next(r["sha256"] for r in all_records if r["image_id"].endswith("_recycled"))
          == next(r["sha256"] for r in all_records if r["image_id"] == "archive_000"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
