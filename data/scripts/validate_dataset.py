#!/usr/bin/env python3
"""Phase 0 - Step 6: validate the MLflow GenAI golden dataset.

Validates ``data/eval_dataset.json`` (written by ``generate_claims.py``) against
the MLflow GenAI record schema and the local Phase 0 artifacts:

  * exactly 30 records covering the four Step 5 buckets (10/10/5/5)
  * every referenced policy and shop exists in the committed seed tables
  * every policy product wording PDF exists and parses cleanly
  * every estimate PDF exists, parses and belongs to its claim
  * every image exists, decodes and matches the image manifest hash

The image corpus, policy PDFs and estimate PDFs are local generated artifacts;
run ``make sample-images`` / ``make policies`` / ``make claims`` first.

Usage
-----
    make validate
    # or:
    uv run --env-file .env python data/scripts/validate_dataset.py
"""

from __future__ import annotations

import hashlib
import json
import re
import sys
from collections import Counter
from datetime import date
from pathlib import Path
from typing import Any, Literal

from PIL import Image
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator
from pypdf import PdfReader
from pypdf.errors import PdfReadError

ROOT = Path(__file__).resolve().parents[2]
DATASET_PATH = ROOT / "data" / "eval_dataset.json"
SEED_DIR = ROOT / "data" / "seed_db"
POLICY_DIR = ROOT / "data" / "policies"
MANIFEST = ROOT / "data" / "raw" / "image_manifest.csv"

sys.path.insert(0, str(Path(__file__).resolve().parent))
import generate_seed_data as gsd  # noqa: E402

EXPECTED_CLAIM_IDS = tuple(f"CLM-2026-{index:04d}" for index in range(1, 31))
EXPECTED_BUCKET_COUNTS = {
    "clean_low_value": 10,
    "mismatch_inflated": 10,
    "policy_exclusion_high_value": 5,
    "adversarial_edge": 5,
}


class DatasetValidationError(ValueError):
    """Raised when the golden dataset fails schema or integrity validation."""


class EvalInputs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    claim_id: str = Field(pattern=r"^CLM-2026-\d{4}$")
    policy_id: str = Field(min_length=1)
    incident_date: date
    incident_narrative: str = Field(min_length=1)
    shop_id: str = Field(min_length=1)
    estimate_pdf_path: str = Field(min_length=1)
    image_paths: list[str] = Field(min_length=1)


class EvalExpectations(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_route: Literal[
        "auto_approve", "hitl_escalate", "deny", "guardrail_block", "retake_required"
    ]
    expected_discrepancies: list[str]
    expected_policy_citations: list[str] = Field(min_length=1)
    expected_fraud_duplicate: bool
    expected_guardrail_block: bool
    expected_approved_eur_range: list[int] = Field(min_length=2, max_length=2)

    @model_validator(mode="after")
    def _consistent_expectations(self) -> "EvalExpectations":
        low, high = self.expected_approved_eur_range
        if not 0 <= low <= high:
            raise ValueError(
                f"expected_approved_eur_range must satisfy 0 <= low <= high: {self.expected_approved_eur_range}"
            )
        if self.expected_guardrail_block != (self.expected_route == "guardrail_block"):
            raise ValueError(
                "expected_guardrail_block must be true exactly when expected_route is guardrail_block"
            )
        return self


class EvalTags(BaseModel):
    model_config = ConfigDict(extra="forbid")

    bucket: Literal[
        "clean_low_value", "mismatch_inflated", "policy_exclusion_high_value", "adversarial_edge"
    ]
    difficulty: Literal["easy", "medium", "hard"]


class EvalRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    inputs: EvalInputs
    expectations: EvalExpectations
    tags: EvalTags


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise DatasetValidationError(message)


def load_records(path: Path = DATASET_PATH) -> list[EvalRecord]:
    _require(path.is_file(), f"missing {path} (run `make claims` first)")
    try:
        payload: Any = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise DatasetValidationError(f"{path.name}: invalid JSON: {exc}") from exc
    _require(isinstance(payload, list), f"{path.name}: top-level value must be a JSON array")

    records: list[EvalRecord] = []
    for index, item in enumerate(payload):
        try:
            records.append(EvalRecord.model_validate(item))
        except ValidationError as exc:
            raise DatasetValidationError(f"record {index}: schema validation failed:\n{exc}") from exc
    return records


def _repo_path(root: Path, relative: str, label: str) -> Path:
    candidate = Path(relative)
    _require(not candidate.is_absolute(), f"{label} must be repo-relative: {relative!r}")
    resolved_root = root.resolve()
    resolved = (resolved_root / candidate).resolve()
    _require(
        resolved == resolved_root or resolved_root in resolved.parents,
        f"{label} escapes the repository root: {relative!r}",
    )
    return resolved


def _pdf_text(path: Path, label: str) -> str:
    _require(path.is_file(), f"{label}: missing file {path}")
    try:
        _require(path.read_bytes().startswith(b"%PDF"), f"{label}: not a PDF file: {path}")
        reader = PdfReader(str(path))
        _require(len(reader.pages) >= 1, f"{label}: PDF has no pages: {path}")
        text = "\n".join(page.extract_text() or "" for page in reader.pages)
    except (PdfReadError, OSError, ValueError) as exc:
        raise DatasetValidationError(f"{label}: cannot parse PDF {path}: {exc}") from exc
    _require(bool(text.strip()), f"{label}: PDF contains no extractable text: {path}")
    return text


def validate_dataset(records: list[EvalRecord], root: Path = ROOT) -> None:
    _require(
        len(records) == 30,
        f"expected 30 evaluation records, found {len(records)}",
    )
    claim_ids = [record.inputs.claim_id for record in records]
    _require(
        tuple(claim_ids) == EXPECTED_CLAIM_IDS,
        "claim IDs must be CLM-2026-0001 through CLM-2026-0030 in order",
    )
    _require(len(set(claim_ids)) == 30, "claim IDs must be unique")
    bucket_counts = Counter(record.tags.bucket for record in records)
    _require(
        dict(bucket_counts) == EXPECTED_BUCKET_COUNTS,
        f"unexpected bucket counts: {dict(bucket_counts)}",
    )
    image_paths = [path for record in records for path in record.inputs.image_paths]
    _require(len(set(image_paths)) == len(image_paths), "image paths must be unique across records")
    estimate_paths = [record.inputs.estimate_pdf_path for record in records]
    _require(len(set(estimate_paths)) == len(estimate_paths), "estimate PDF paths must be unique")

    seed_dir = root / "data" / "seed_db"
    try:
        bundle = gsd.load_seed_dir(seed_dir)
        gsd.validate_bundle(bundle)
    except (FileNotFoundError, gsd.SeedValidationError) as exc:
        raise DatasetValidationError(f"seed tables are invalid: {exc}") from exc

    policies = {policy.policy_id: policy for policy in bundle.policies.policies}
    products = {product.product_code.value: product for product in bundle.policies.products}
    shops = {shop.shop_id for shop in bundle.shops.shops}

    manifest_path = root / "data" / "raw" / "image_manifest.csv"
    _require(
        manifest_path.is_file(),
        f"missing {manifest_path} (run `make sample-images` first)",
    )
    manifest_by_path: dict[str, dict[str, str]] = {}
    for row in gsd.load_manifest_rows(manifest_path):
        manifest_by_path[row["path"]] = row

    policy_texts: dict[str, str] = {}
    for record in records:
        inputs = record.inputs
        claim_id = inputs.claim_id
        policy = policies.get(inputs.policy_id)
        _require(policy is not None, f"{claim_id}: unknown policy_id {inputs.policy_id!r}")
        _require(inputs.shop_id in shops, f"{claim_id}: unknown shop_id {inputs.shop_id!r}")

        product = products.get(policy.product_code.value)
        _require(product is not None, f"{claim_id}: unknown product {policy.product_code.value!r}")
        policy_path = root / "data" / "policies" / product.wording_file
        if product.wording_file not in policy_texts:
            policy_texts[product.wording_file] = _pdf_text(
                policy_path, f"{claim_id}: policy wording {product.wording_file}"
            )
        normalized_policy = re.sub(r"\s+", " ", policy_texts[product.wording_file])
        for citation in record.expectations.expected_policy_citations:
            _require(
                citation in normalized_policy,
                f"{claim_id}: citation {citation!r} not found in {product.wording_file}",
            )

        estimate_path = _repo_path(root, inputs.estimate_pdf_path, f"{claim_id}: estimate_pdf_path")
        estimate_text = _pdf_text(estimate_path, f"{claim_id}: estimate")
        for label, token in (
            ("claim_id", inputs.claim_id),
            ("policy_id", inputs.policy_id),
            ("shop_id", inputs.shop_id),
        ):
            _require(
                token in estimate_text,
                f"{claim_id}: estimate PDF does not contain {label} {token!r}",
            )

        for relative_image in inputs.image_paths:
            image_path = _repo_path(root, relative_image, f"{claim_id}: image")
            _require(
                image_path.is_file(),
                f"{claim_id}: missing image {relative_image} (run `make sample-images` first)",
            )
            row = manifest_by_path.get(relative_image)
            _require(
                row is not None,
                f"{claim_id}: image {relative_image} is not in {manifest_path.name}",
            )
            digest = hashlib.sha256(image_path.read_bytes()).hexdigest()
            _require(
                digest == row["sha256"],
                f"{claim_id}: image {relative_image} does not match its manifest sha256",
            )
            try:
                with Image.open(image_path) as image:
                    image.load()
                    width, height = image.size
            except OSError as exc:
                raise DatasetValidationError(
                    f"{claim_id}: cannot decode image {relative_image}: {exc}"
                ) from exc
            _require(
                width > 0 and height > 0,
                f"{claim_id}: image {relative_image} has invalid dimensions {width}x{height}",
            )


def main() -> int:
    try:
        records = load_records()
        validate_dataset(records)
    except DatasetValidationError as exc:
        raise SystemExit(f"Dataset validation failed: {exc}") from None

    buckets = Counter(record.tags.bucket for record in records)
    routes = Counter(record.expectations.expected_route for record in records)
    print(f"Validated {len(records)} records in {DATASET_PATH.relative_to(ROOT).as_posix()}")
    print("  buckets: " + ", ".join(f"{name}={buckets[name]}" for name in sorted(buckets)))
    print("  routes: " + ", ".join(f"{name}={routes[name]}" for name in sorted(routes)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
