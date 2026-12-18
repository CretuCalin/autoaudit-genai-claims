#!/usr/bin/env python3
"""Phase 0 - Step 2: download & stratify the image corpus.

Damaged images (primary source)
-------------------------------
``harpreetsahota/CarDD`` on the Hugging Face Hub (FiftyOne export of the
official CarDD dataset, 2,816 images = CarDD train split).

The Hugging Face ``datasets`` view exposes only an unlabelled ``image``
column, but the dataset repo ships a ``samples.json`` (FiftyOne) containing
per-image ``detections`` (label + normalized [x, y, w, h] bounding box) and
``segmentations`` (masks) for all six CarDD classes:
    dent, scratch, crack, glass shatter, tire flat, lamp broken

Download the snapshot once (public, no token):

    uv run --env-file .env hf download harpreetsahota/CarDD \
        --repo-type dataset --local-dir data/raw/_cache/cardd \
        --exclude "cardd-overview-lq.gif"

This script reads ``data/raw/_cache/cardd/samples.json`` plus the downloaded
``data/*.jpg`` files.  For clean ground truth it only samples *single-class*
images (1,732 of the 2,816), 20 per class: 15 archive + 5 eval.

Other CarDD mirrors (for reference)
-----------------------------------
* ``shawnmichael/CarDD`` - full 4,000 images (train 2,816 / val 810 /
  test 374) with COCO ``instances_*2017.json`` + YOLO labels, Apache-2.0 tag.
* ``harpreetsahota/CarDD`` covers only the 70.4% train split of CarDD.

Undamaged images (negatives)
----------------------------
``Multimodal-Fatima/StanfordCars_test`` (clean exterior car photos, no
damage), fetched through the datasets-server HTTP API.  A hand-curated pick
list excludes overlays/dealer watermarks and images under 600 px.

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
*saved* (resized) image; ``detections_json`` lists every annotated box on the
image.  The manifest also records sha256 and orig dims.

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

# Local snapshot of harpreetsahota/CarDD (see module docstring).
CARDD_DIR = CACHE / "cardd"
CARDD_SAMPLES = CARDD_DIR / "samples.json"
CARDD_NAME = "harpreetsahota/CarDD"

# Undamaged images: datasets-server windows + curated high-res, clean picks.
DS_SERVER = "https://datasets-server.huggingface.co"
UNDAMAGED_DS = "Multimodal-Fatima/StanfordCars_test"
STANFORD_WINDOWS = [(100, 60), (2000, 40)]
STANFORD_PICK = [
    100, 102, 106, 107, 108, 112, 114, 115, 117, 118,
    120, 121, 122, 124, 127, 129, 132, 134, 135, 138,
    142, 147, 151, 153, 155, 158, 159, 2000, 2003, 2010,
]

# Manual visual-QA exclusions (CarDD source filepaths).  eval_029 originally
# came from data/001388.jpg, which is annotated only "lamp broken" but also
# visibly shows a crack; swapped out during the human review pass.
CURATED_EXCLUDE = {"data/001388.jpg"}

# Derived edge cases: which eval image gets blur/darken, which archive image is
# recycled byte-for-byte.
BLUR_SOURCE_IDX = 29
RECYCLE_SOURCE_IDX = 0

UA = {"User-Agent": "autoaudit-genai-claims/0.1 (Phase 0 image sampling)"}


# --------------------------------------------------------------------------- #
# HTTP helpers (cached, retried) - only used for the Stanford negatives
# --------------------------------------------------------------------------- #
def http_get(url: str, dst: Path | None = None, *, timeout: int = 90, retries: int = 5) -> bytes:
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
    return im.resize((max(1, round(w * scale)), max(1, round(h * scale))), Image.Resampling.LANCZOS)


def save_jpeg(im: Image.Image, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    im.save(dst, format="JPEG", quality=JPEG_QUALITY, optimize=True, progressive=True)


def contact_sheet(items: list[tuple[str, Path, str]], dst: Path, cols: int = 6) -> None:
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
# Damaged images from CarDD (local snapshot)
# --------------------------------------------------------------------------- #
def _car_detections(sample: dict) -> list[dict]:
    return list((sample.get("detections") or {}).get("detections") or [])


def _scaled_detections(dets: list[dict], orig_w: int, orig_h: int, saved_w: int, saved_h: int) -> list[dict]:
    """Normalized CarDD boxes -> pixel boxes in saved-image coordinates."""
    sx, sy = saved_w / orig_w, saved_h / orig_h
    out = []
    for d in dets:
        x, y, w, h = d["bounding_box"]  # normalized [x, y, w, h], top-left origin
        out.append(
            {
                "label": d["label"],
                "bbox": [
                    round(x * saved_w, 2),
                    round(y * saved_h, 2),
                    round(w * saved_w, 2),
                    round(h * saved_h, 2),
                ],
            }
        )
    out.sort(key=lambda a: (-(a["bbox"][2] * a["bbox"][3]), a["label"]))
    return out


def collect_damaged() -> list[dict]:
    if not CARDD_SAMPLES.exists():
        raise SystemExit(
            f"Missing CarDD snapshot at {CARDD_SAMPLES}.\n"
            "Download it first:\n"
            "  uv run --env-file .env hf download harpreetsahota/CarDD "
            f"--repo-type dataset --local-dir {CARDD_DIR} "
            '--exclude "cardd-overview-lq.gif"'
        )
    samples = json.loads(CARDD_SAMPLES.read_text())["samples"]
    print(f"[cardd] loaded {len(samples)} samples from {CARDD_SAMPLES.relative_to(ROOT)}")

    # Keep single-class images only: clean ground truth for eval + archive.
    by_class: dict[str, list[dict]] = {c: [] for c in CLASSES}
    single_total = 0
    for s in samples:
        dets = _car_detections(s)
        labels = {d["label"] for d in dets}
        if len(labels) != 1:
            continue
        cls = next(iter(labels))
        if cls not in by_class or not dets:
            continue
        by_class[cls].append(s)
        single_total += 1
    print(f"[cardd] single-class images: {single_total} "
          + " ".join(f"{c}={len(by_class[c])}" for c in CLASSES))

    rng = random.Random(SEED)
    records: list[dict] = []
    archive_i = 0
    eval_i = 0
    for cls in CLASSES:
        pool = sorted(by_class[cls], key=lambda s: (s.get("coco_id") or 0, s["filepath"]))
        need = ARCHIVE_PER_CLASS + EVAL_PER_CLASS
        if len(pool) < need:
            raise RuntimeError(f"not enough single-class CarDD images for {cls}: {len(pool)} < {need}")
        rng.shuffle(pool)
        chosen = pool[:need]
        eval_pool, archive_pool = chosen[:EVAL_PER_CLASS], chosen[EVAL_PER_CLASS:]

        # Replace curated exclusions inside the eval pick with the next unused
        # same-class candidates (never reshuffling the accepted picks).
        excluded = [s for s in eval_pool if s["filepath"] in CURATED_EXCLUDE]
        if excluded:
            eval_pool = [s for s in eval_pool if s["filepath"] not in CURATED_EXCLUDE]
            extras = [s for s in pool[need:] if s["filepath"] not in CURATED_EXCLUDE]
            if len(extras) < len(excluded):
                raise RuntimeError(f"no spare CarDD candidates left for {cls} to replace curated exclusions")
            eval_pool.extend(extras[: len(excluded)])
            print(f"[cardd] {cls}: replaced {len(excluded)} curated exclusion(s): "
                  + ", ".join(s["filepath"] for s in excluded))

        for sample in archive_pool:
            image_id = f"archive_{archive_i:03d}"
            records.append(write_car_sample(sample, image_id, "archive", ARCHIVE_DIR / f"{image_id}.jpg"))
            archive_i += 1
        for sample in eval_pool:
            image_id = f"eval_{eval_i:03d}"
            records.append(write_car_sample(sample, image_id, "eval", EVAL_DIR / f"{image_id}.jpg"))
            eval_i += 1
        print(f"[cardd] {cls}: took {len(chosen)} ({len(eval_pool)} eval, {len(archive_pool)} archive)")

    return records


def write_car_sample(sample: dict, image_id: str, split: str, path: Path) -> dict:
    src_path = CARDD_DIR / sample["filepath"]
    if not src_path.exists():
        raise SystemExit(f"Missing CarDD image {src_path}; re-run the hf download command.")
    im = load_rgb(src_path.read_bytes())
    dets = _car_detections(sample)
    labels = sorted({d["label"] for d in dets})
    saved = resize_to_edge(im)
    save_jpeg(saved, path)

    scaled = _scaled_detections(dets, im.width, im.height, saved.width, saved.height)
    primary = scaled[0]  # largest-area box
    bx, by, bw, bh = primary["bbox"]
    return {
        "image_id": image_id,
        "split": split,
        "derivation": "source",
        "damage_class": labels[0],
        "path": path.relative_to(ROOT).as_posix(),
        "source_dataset": CARDD_NAME,
        "source_row_idx": sample.get("coco_id", ""),
        "source_file": sample["filepath"],
        "derived_from": "",
        "bbox_x": bx,
        "bbox_y": by,
        "bbox_w": bw,
        "bbox_h": bh,
        "all_classes": "|".join(labels),
        "num_detections": len(dets),
        "detections_json": json.dumps(scaled, separators=(",", ":")),
        "orig_width": im.width,
        "orig_height": im.height,
        "width": saved.width,
        "height": saved.height,
        "sha256": sha256_bytes(path.read_bytes()),
    }


# --------------------------------------------------------------------------- #
# Undamaged images from Stanford Cars (datasets-server)
# --------------------------------------------------------------------------- #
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
                "source_file": "",
                "derived_from": "",
                "bbox_x": "", "bbox_y": "", "bbox_w": "", "bbox_h": "",
                "all_classes": "none",
                "num_detections": 0,
                "detections_json": "",
                "orig_width": im.width,
                "orig_height": im.height,
                "width": saved.width,
                "height": saved.height,
                "sha256": sha256_bytes(path.read_bytes()),
            }
        )
    print(f"[stanford] accepted {len(records)}/{N_NEGATIVES} clean negative images")
    return records


# --------------------------------------------------------------------------- #
# Derived edge cases
# --------------------------------------------------------------------------- #
def make_derived(records: list[dict]) -> list[dict]:
    by_id = {r["image_id"]: r for r in records}
    out: list[dict] = []

    # 1) recycled photo: byte-identical copy of an archive image
    src = by_id[f"archive_{RECYCLE_SOURCE_IDX:03d}"]
    dst = DERIVED_DIR / f"archive_{RECYCLE_SOURCE_IDX:03d}_recycled.jpg"
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_bytes((ROOT / src["path"]).read_bytes())
    out.append(
        {
            **src,
            "image_id": f"archive_{RECYCLE_SOURCE_IDX:03d}_recycled",
            "split": "edge_recycled",
            "derivation": "recycled",
            "path": dst.relative_to(ROOT).as_posix(),
            "source_row_idx": "",
            "source_file": "",
            "derived_from": src["image_id"],
            "bbox_x": "", "bbox_y": "", "bbox_w": "", "bbox_h": "",
            "detections_json": "",
        }
    )

    # 2) blurred + darkened copy of an eval image (CV quality gate)
    src = by_id[f"eval_{BLUR_SOURCE_IDX:03d}"]
    im = Image.open(ROOT / src["path"]).convert("RGB")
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
            "source_file": "",
            "derived_from": src["image_id"],
            "bbox_x": "", "bbox_y": "", "bbox_w": "", "bbox_h": "",
            "detections_json": "",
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
    "source_dataset", "source_row_idx", "source_file", "derived_from",
    "bbox_x", "bbox_y", "bbox_w", "bbox_h",
    "all_classes", "num_detections", "detections_json",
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


def bbox_sheet(records: list[dict], dst: Path, cols: int = 6) -> None:
    """Contact sheet with ground-truth detection boxes drawn on each image."""
    if not records:
        return
    tw, th = 300, 230
    rows = (len(records) + cols - 1) // cols
    sheet = Image.new("RGB", (tw * cols, th * rows), "white")
    draw = ImageDraw.Draw(sheet)
    for i, r in enumerate(records):
        x, y = (i % cols) * tw, (i // cols) * th
        try:
            im = Image.open(ROOT / r["path"]).convert("RGB")
            idraw = ImageDraw.Draw(im)
            for d in json.loads(r["detections_json"]):
                bx, by, bw, bh = d["bbox"]
                idraw.rectangle([bx, by, bx + bw, by + bh], outline=(255, 0, 0), width=4)
            im.thumbnail((tw - 6, th - 34))
            sheet.paste(im, (x + 3, y + 3))
        except Exception as exc:  # noqa: BLE001
            draw.text((x + 5, y + 5), f"ERR {exc}", fill="red")
        draw.text((x + 4, y + th - 30), f"{r['image_id']} | {r['damage_class']}", fill="black")
        draw.text((x + 4, y + th - 17), f"{r['width']}x{r['height']}  {r['source_file']}", fill="dimgray")
    dst.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(dst, format="JPEG", quality=82)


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
    contact_sheet([(label(r), ROOT / r["path"], "") for r in arch[:45]],
                  REVIEW_DIR / "archive_sheet_0.jpg")
    contact_sheet([(label(r), ROOT / r["path"], "") for r in arch[45:]],
                  REVIEW_DIR / "archive_sheet_1.jpg")
    bbox_sheet(evals, REVIEW_DIR / "eval_bboxes_sheet.jpg")
    bbox_sheet(arch[:45], REVIEW_DIR / "archive_bboxes_sheet_0.jpg")
    bbox_sheet(arch[45:], REVIEW_DIR / "archive_bboxes_sheet_1.jpg")


def main() -> int:
    print(f"Repo root: {ROOT}")
    for d in (ARCHIVE_DIR, EVAL_DIR, NEG_DIR, DERIVED_DIR, REVIEW_DIR):
        d.mkdir(parents=True, exist_ok=True)

    damaged = collect_damaged()
    negatives = collect_negatives()
    all_records = damaged + negatives
    all_records += make_derived(all_records)

    write_manifest(all_records)
    write_review_sheets(all_records)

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
    print("  derived/recycled sha256 == archive_000 sha256:",
          next(r["sha256"] for r in all_records if r["image_id"].endswith("_recycled"))
          == next(r["sha256"] for r in all_records if r["image_id"] == "archive_000"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
