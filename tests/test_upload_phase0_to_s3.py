"""Offline tests for the Phase 1 Step 1.3 Phase 0 -> S3 uploader."""

from __future__ import annotations

import csv
import hashlib
import json
import sys
from pathlib import Path

import boto3
import pytest
from moto import mock_aws

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import upload_phase0_to_s3 as up  # noqa: E402

BUCKET = "autoaudit-artifacts-test"


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _write(path: Path, data: bytes) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


@pytest.fixture
def fake_repo(tmp_path: Path) -> Path:
    data = tmp_path / "data"
    images = {
        "archive_000": ("damaged", "data/raw/images/damaged/archive_000.jpg", b"img-0"),
        "edge_000": ("derived", "data/raw/images/derived/archive_000_recycled.jpg", b"img-derived"),
        "neg_000": ("undamaged", "data/raw/images/undamaged/neg_000.jpg", b"img-neg"),
    }
    rows = []
    for image_id, (_, rel_path, payload) in images.items():
        _write(tmp_path / rel_path, payload)
        rows.append({"image_id": image_id, "path": rel_path, "sha256": _sha256(payload)})
    manifest = data / "raw" / "image_manifest.csv"
    manifest.parent.mkdir(parents=True, exist_ok=True)
    with manifest.open("w", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=["image_id", "path", "sha256"])
        writer.writeheader()
        writer.writerows(rows)

    for filename in up.POLICY_FILES.values():
        _write(data / "policies" / filename, f"pdf:{filename}".encode())

    records = []
    for claim_id in ("CLM-2026-0001", "CLM-2026-0002"):
        rel = f"data/estimates/{claim_id}_deviz.pdf"
        _write(tmp_path / rel, f"pdf:{claim_id}".encode())
        records.append({"inputs": {"claim_id": claim_id, "estimate_pdf_path": rel}})
    _write(data / "eval_dataset.json", json.dumps(records).encode())

    for filename in up.SEED_FILES:
        _write(data / "seed_db" / filename, f"{{'file': '{filename}'}}".encode())
    _write(data / "seed_db" / "repair_shops.json", b"{}")
    _write(data / "seed_db" / "README.md", b"ignored")
    return tmp_path


@pytest.fixture
def s3_client(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.setenv("AWS_SESSION_TOKEN", "testing")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    with mock_aws():
        client = boto3.client("s3", region_name="us-east-1")
        client.create_bucket(Bucket=BUCKET)
        yield client


def test_inventory_and_manifest_map_all_phase0_artifacts(fake_repo: Path) -> None:
    artifacts = up.build_inventory(fake_repo)
    assert len(artifacts) == 12

    manifest = up.build_manifest(BUCKET, artifacts)
    assert manifest["counts"] == {
        "images": 3,
        "policies": 3,
        "estimates": 2,
        "seed_db": 3,
        "eval": 1,
    }

    image = manifest["images"]["archive_000"]
    assert image["s3_uri"] == f"s3://{BUCKET}/images/damaged/archive_000.jpg"
    assert image["sha256"] == _sha256(b"img-0")
    assert image["local_path"] == "data/raw/images/damaged/archive_000.jpg"

    assert manifest["images"]["edge_000"]["s3_uri"] == (
        f"s3://{BUCKET}/images/derived/archive_000_recycled.jpg"
    )
    assert manifest["policies"]["CASCO-STD-2026"]["s3_uri"] == (
        f"s3://{BUCKET}/policies/CASCO_Standard_2026.pdf"
    )
    assert manifest["estimates"]["CLM-2026-0001"]["s3_uri"] == (
        f"s3://{BUCKET}/estimates/CLM-2026-0001_deviz.pdf"
    )
    assert set(manifest["seed_db"]) == set(up.SEED_FILES)
    assert manifest["eval"]["eval_dataset"]["s3_uri"] == (
        f"s3://{BUCKET}/eval/eval_dataset.json"
    )


def test_upload_writes_objects_and_manifest_then_skips_unchanged(
    fake_repo: Path, s3_client, tmp_path: Path
) -> None:
    artifacts = up.build_inventory(fake_repo)
    first = up.upload_artifacts(s3_client, BUCKET, artifacts)
    assert len(first.uploaded) == len(artifacts)
    assert first.skipped == []

    manifest_path = tmp_path / "data" / "raw" / "s3_manifest.json"
    up.write_manifest(manifest_path, BUCKET, artifacts)
    assert json.loads(manifest_path.read_text())["bucket"] == BUCKET

    head = s3_client.head_object(
        Bucket=BUCKET, Key="policies/CASCO_Premium_2026.pdf"
    )
    assert head["Metadata"]["sha256"] == _sha256(b"pdf:CASCO_Premium_2026.pdf")
    assert head["ContentLength"] > 0
    keys = {
        item["Key"]
        for item in s3_client.list_objects_v2(Bucket=BUCKET)["Contents"]
    }
    assert "seed_db/repair_shops.json" not in keys
    assert "seed_db/README.md" not in keys

    second = up.upload_artifacts(s3_client, BUCKET, artifacts)
    assert second.uploaded == []
    assert len(second.skipped) == len(artifacts)

    changed = fake_repo / "data" / "seed_db" / "parts_catalog.json"
    changed.write_bytes(b"changed")
    updated_artifacts = up.build_inventory(fake_repo)
    third = up.upload_artifacts(s3_client, BUCKET, updated_artifacts)
    assert [a.s3_key for a in third.uploaded] == ["seed_db/parts_catalog.json"]
    assert len(third.skipped) == len(updated_artifacts) - 1


def test_main_upload_and_verify_cli(
    fake_repo: Path, s3_client, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    monkeypatch.setattr(up, "ROOT", fake_repo)
    monkeypatch.setattr(up, "S3_MANIFEST_PATH", fake_repo / "data" / "raw" / "s3_manifest.json")
    monkeypatch.setenv("S3_ARTIFACTS_BUCKET", BUCKET)

    assert up.main([]) == 0
    assert (fake_repo / "data" / "raw" / "s3_manifest.json").is_file()
    assert up.main(["--verify"]) == 0
    assert "images=3" in capsys.readouterr().out


def test_verify_passes_after_upload_and_reports_missing_or_empty(
    fake_repo: Path, s3_client
) -> None:
    artifacts = up.build_inventory(fake_repo)
    up.upload_artifacts(s3_client, BUCKET, artifacts)
    assert up.verify_artifacts(s3_client, BUCKET, artifacts) == []

    s3_client.delete_object(Bucket=BUCKET, Key="estimates/CLM-2026-0002_deviz.pdf")
    s3_client.put_object(Bucket=BUCKET, Key="policies/RCA_Mandatory_2026.pdf", Body=b"")
    issues = up.verify_artifacts(s3_client, BUCKET, artifacts)

    assert any("missing" in issue and "CLM-2026-0002_deviz.pdf" in issue for issue in issues)
    assert any("size" in issue and "RCA_Mandatory_2026.pdf" in issue for issue in issues)
    assert any("count mismatch" in issue and "estimates/" in issue for issue in issues)
