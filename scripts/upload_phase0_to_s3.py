#!/usr/bin/env python3
"""Phase 1 - Step 1.3: upload Phase 0 artifacts to S3 and verify them.

Uploads the policies, image corpus, synthetic estimates, seed tables and golden
dataset under predictable S3 prefixes, stores each file's SHA-256 in object
metadata for idempotent re-runs, and writes a local ``data/raw/s3_manifest.json``
linking every Phase 0 identifier to its ``s3://`` URI.

Environment variables:
    S3_ARTIFACTS_BUCKET   Target bucket (from ``terraform output s3_bucket_name``).
    AWS_REGION            Region for the S3 client (default: boto3 resolution).

Usage:
    uv run --env-file .env python scripts/upload_phase0_to_s3.py
    uv run --env-file .env python scripts/upload_phase0_to_s3.py --verify
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import sys
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

import boto3
from botocore.exceptions import ClientError

ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = ROOT / "data"
IMAGE_MANIFEST_PATH = DATA_DIR / "raw" / "image_manifest.csv"
EVAL_DATASET_PATH = DATA_DIR / "eval_dataset.json"
S3_MANIFEST_PATH = DATA_DIR / "raw" / "s3_manifest.json"

POLICY_FILES: dict[str, str] = {
    "CASCO-STD-2026": "CASCO_Standard_2026.pdf",
    "CASCO-PRM-2026": "CASCO_Premium_2026.pdf",
    "RCA-MAN-2026": "RCA_Mandatory_2026.pdf",
}
SEED_FILES: tuple[str, ...] = (
    "policies_db.json",
    "parts_catalog.json",
    "historical_claims.json",
)
CATEGORY_PREFIXES: dict[str, str] = {
    "images": "images/",
    "policies": "policies/",
    "estimates": "estimates/",
    "seed_db": "seed_db/",
    "eval": "eval/",
}
CATEGORIES = tuple(CATEGORY_PREFIXES)
MISSING_CODES = {"404", "NoSuchKey", "NotFound"}


@dataclass(frozen=True)
class Artifact:
    category: str
    identifier: str
    local_path: Path
    relative_path: str
    s3_key: str
    sha256: str
    size: int

    def s3_uri(self, bucket: str) -> str:
        return f"s3://{bucket}/{self.s3_key}"


@dataclass
class UploadSummary:
    uploaded: list[Artifact]
    skipped: list[Artifact]


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _require_file(path: Path, root: Path, hint: str = "") -> None:
    if path.is_file():
        return
    try:
        shown = path.relative_to(root).as_posix()
    except ValueError:
        shown = str(path)
    suffix = f" ({hint})" if hint else ""
    raise FileNotFoundError(f"missing required Phase 0 artifact: {shown}{suffix}")


def _artifact(
    root: Path,
    category: str,
    identifier: str,
    local_path: Path,
    s3_key: str,
    hint: str = "",
) -> Artifact:
    _require_file(local_path, root, hint)
    return Artifact(
        category=category,
        identifier=identifier,
        local_path=local_path,
        relative_path=local_path.relative_to(root).as_posix(),
        s3_key=s3_key,
        sha256=_sha256_file(local_path),
        size=local_path.stat().st_size,
    )


def build_inventory(root: Path = ROOT) -> list[Artifact]:
    """Build the deterministic list of Phase 0 artifacts to upload."""
    artifacts: list[Artifact] = []

    image_manifest = root / "data" / "raw" / "image_manifest.csv"
    eval_dataset = root / "data" / "eval_dataset.json"
    _require_file(image_manifest, root, "run `make sample-images`")
    with image_manifest.open(newline="") as handle:
        image_rows = list(csv.DictReader(handle))
    if not image_rows:
        raise ValueError(f"no images listed in {image_manifest}")
    for row in image_rows:
        image_id = row["image_id"].strip()
        local_path = root / row["path"].strip()
        try:
            s3_key = local_path.relative_to(root / "data" / "raw").as_posix()
        except ValueError as exc:
            raise ValueError(
                f"image path outside data/raw: {row['path']}"
            ) from exc
        artifact = _artifact(root, "images", image_id, local_path, s3_key,
                             "run `make sample-images`")
        recorded = (row.get("sha256") or "").strip().lower()
        if recorded and recorded != artifact.sha256:
            raise ValueError(
                f"SHA-256 mismatch for {image_id}: manifest {recorded}, "
                f"file {artifact.sha256}"
            )
        artifacts.append(artifact)

    for policy_code, filename in POLICY_FILES.items():
        artifacts.append(
            _artifact(
                root,
                "policies",
                policy_code,
                root / "data" / "policies" / filename,
                f"policies/{filename}",
                "run `make policies`",
            )
        )

    _require_file(eval_dataset, root, "run `make claims`")
    eval_records = json.loads(eval_dataset.read_text())
    if not isinstance(eval_records, list):
        raise ValueError(f"expected a list in {eval_dataset}")
    for record in eval_records:
        inputs = record["inputs"]
        claim_id = inputs["claim_id"]
        estimate_rel = inputs["estimate_pdf_path"]
        local_path = root / estimate_rel
        expected_name = f"{claim_id}_deviz.pdf"
        if local_path.name != expected_name:
            raise ValueError(
                f"{claim_id}: expected estimate filename {expected_name}, "
                f"found {local_path.name}"
            )
        artifacts.append(
            _artifact(
                root,
                "estimates",
                claim_id,
                local_path,
                f"estimates/{expected_name}",
                "run `make claims`",
            )
        )

    for filename in SEED_FILES:
        artifacts.append(
            _artifact(
                root,
                "seed_db",
                filename,
                root / "data" / "seed_db" / filename,
                f"seed_db/{filename}",
            )
        )

    artifacts.append(
        _artifact(
            root,
            "eval",
            "eval_dataset",
            eval_dataset,
            "eval/eval_dataset.json",
            "run `make claims`",
        )
    )
    return artifacts


def build_manifest(bucket: str, artifacts: list[Artifact]) -> dict:
    """Build the local manifest mapping identifiers to S3 URIs and hashes."""
    counts = Counter(artifact.category for artifact in artifacts)
    manifest: dict = {
        "bucket": bucket,
        "counts": {category: counts.get(category, 0) for category in CATEGORIES},
    }
    for category in CATEGORIES:
        manifest[category] = {}
    for artifact in artifacts:
        manifest[artifact.category][artifact.identifier] = {
            "local_path": artifact.relative_path,
            "s3_uri": artifact.s3_uri(bucket),
            "sha256": artifact.sha256,
            "size_bytes": artifact.size,
        }
    return manifest


def write_manifest(path: Path, bucket: str, artifacts: list[Artifact]) -> dict:
    manifest = build_manifest(bucket, artifacts)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(manifest, indent=2) + "\n")
    return manifest


def _remote_state(client, bucket: str, key: str) -> tuple[str | None, int] | None:
    try:
        head = client.head_object(Bucket=bucket, Key=key)
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") in MISSING_CODES:
            return None
        raise
    return (head.get("Metadata", {}).get("sha256"), int(head.get("ContentLength", 0)))


def upload_artifacts(client, bucket: str, artifacts: list[Artifact]) -> UploadSummary:
    """Upload artifacts whose local SHA-256 differs from S3 metadata."""
    uploaded: list[Artifact] = []
    skipped: list[Artifact] = []
    for artifact in artifacts:
        remote = _remote_state(client, bucket, artifact.s3_key)
        if remote == (artifact.sha256, artifact.size):
            skipped.append(artifact)
            continue
        client.put_object(
            Bucket=bucket,
            Key=artifact.s3_key,
            Body=artifact.local_path.read_bytes(),
            Metadata={"sha256": artifact.sha256},
        )
        uploaded.append(artifact)
    return UploadSummary(uploaded=uploaded, skipped=skipped)


def _remote_count(client, bucket: str, prefix: str) -> int:
    count = 0
    paginator = client.get_paginator("list_objects_v2")
    for page in paginator.paginate(Bucket=bucket, Prefix=prefix):
        count += len(page.get("Contents") or [])
    return count


def verify_artifacts(client, bucket: str, artifacts: list[Artifact]) -> list[str]:
    """Return integrity issues for every expected artifact and category count."""
    issues: list[str] = []
    for artifact in artifacts:
        uri = artifact.s3_uri(bucket)
        try:
            head = client.head_object(Bucket=bucket, Key=artifact.s3_key)
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") in MISSING_CODES:
                issues.append(f"missing: {uri}")
                continue
            raise
        remote_size = int(head.get("ContentLength", 0))
        if remote_size <= 0 or remote_size != artifact.size:
            issues.append(
                f"size mismatch: {uri} (remote {remote_size}, local {artifact.size})"
            )
        remote_sha = head.get("Metadata", {}).get("sha256")
        if remote_sha != artifact.sha256:
            issues.append(
                f"sha256 metadata mismatch: {uri} (remote {remote_sha}, "
                f"local {artifact.sha256})"
            )

    expected_counts = Counter(artifact.category for artifact in artifacts)
    for category, prefix in CATEGORY_PREFIXES.items():
        expected = expected_counts.get(category, 0)
        found = _remote_count(client, bucket, prefix)
        if found != expected:
            issues.append(
                f"count mismatch for {prefix}: expected {expected}, found {found}"
            )
    return issues


def _resolve_bucket() -> str | None:
    bucket = (os.getenv("S3_ARTIFACTS_BUCKET") or "").strip()
    return bucket or None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--verify",
        action="store_true",
        help="verify uploaded artifacts and counts in S3 without uploading",
    )
    args = parser.parse_args(argv)

    bucket = _resolve_bucket()
    if bucket is None:
        print(
            "S3_ARTIFACTS_BUCKET is not set. Populate it in .env from:\n"
            "  terraform -chdir=infra/terraform output -raw s3_bucket_name",
            file=sys.stderr,
        )
        return 2

    try:
        artifacts = build_inventory(ROOT)
    except (FileNotFoundError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    client = boto3.client("s3", region_name=os.getenv("AWS_REGION") or None)

    if args.verify:
        issues = verify_artifacts(client, bucket, artifacts)
        if issues:
            print(f"Verification failed with {len(issues)} issue(s):", file=sys.stderr)
            for issue in issues:
                print(f"  - {issue}", file=sys.stderr)
            return 1
        counts = Counter(artifact.category for artifact in artifacts)
        summary = " ".join(
            f"{category}={counts.get(category, 0)}" for category in CATEGORIES
        )
        print(f"Verified s3://{bucket}/ ({summary} total={len(artifacts)})")
        return 0

    try:
        result = upload_artifacts(client, bucket, artifacts)
    except ClientError as exc:
        code = exc.response.get("Error", {}).get("Code", "ClientError")
        message = exc.response.get("Error", {}).get("Message", str(exc))
        print(f"S3 upload failed: {code}: {message}", file=sys.stderr)
        return 1

    write_manifest(S3_MANIFEST_PATH, bucket, artifacts)
    print(
        f"Uploaded {len(result.uploaded)} file(s), "
        f"skipped {len(result.skipped)} unchanged."
    )
    for category in CATEGORIES:
        uploaded = sum(1 for a in result.uploaded if a.category == category)
        skipped = sum(1 for a in result.skipped if a.category == category)
        print(f"  {category:<10} uploaded={uploaded:<4} skipped={skipped:<4}")
    print(
        f"Wrote manifest: {S3_MANIFEST_PATH.relative_to(ROOT).as_posix()} "
        f"({len(artifacts)} artifacts)"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
