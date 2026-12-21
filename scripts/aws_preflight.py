#!/usr/bin/env python3
"""Phase 1 - Step 1.1: AWS credentials and Amazon Bedrock model preflight.

Verifies the local AWS identity with STS, then resolves the exact Bedrock
foundation-model / inference-profile IDs required by Phases 2-5 in
``AWS_REGION`` (default ``eu-central-1``), falling back to ``us-east-1``
when a model is not offered in the primary region.

Environment variables:
    AWS_REGION                 Primary region (default: ``eu-central-1``).
    BEDROCK_EMBEDDING_REGION   Optional region for Nova Multimodal Embeddings.
                               Defaults to ``AWS_REGION``; set explicitly
                               (e.g. ``us-east-1``) when embeddings are
                               unavailable in the primary region.

Usage:
    uv run --env-file .env python scripts/aws_preflight.py
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass

import boto3
from botocore.exceptions import (
    ClientError,
    EndpointConnectionError,
    NoCredentialsError,
    PartialCredentialsError,
)

DEFAULT_REGION = "eu-central-1"
FALLBACK_REGION = "us-east-1"
EMBEDDING_MODEL_ID = "amazon.nova-2-multimodal-embeddings-v1:0"

# (role, candidate IDs in preference order)
MODEL_REQUIREMENTS: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "Fast VLM (Nova 2 Lite)",
        ("eu.amazon.nova-2-lite-v1:0", "us.amazon.nova-2-lite-v1:0"),
    ),
    ("Fast VLM (Claude Haiku 5.5)", ("global.anthropic.claude-haiku-5-5",)),
    ("Reasoning VLM (Claude Sonnet 5.5)", ("global.anthropic.claude-sonnet-5-5",)),
    ("Reranker (Cohere Rerank 3.5)", ("cohere.rerank-v3-5:0",)),
)
EMBEDDING_ROLE = "Embeddings (Nova Multimodal)"

GREEN = "\033[32m"
RED = "\033[31m"
YELLOW = "\033[33m"
BOLD = "\033[1m"
RESET = "\033[0m"


@dataclass
class RegionCatalog:
    region: str
    foundation_ids: set[str]
    inference_ids: set[str]
    error: str | None = None

    def contains(self, model_id: str) -> bool:
        return model_id in self.foundation_ids or model_id in self.inference_ids

    def kind(self, model_id: str) -> str:
        if model_id in self.inference_ids:
            return "inference-profile"
        return "foundation-model"


def _color(code: str, text: str) -> str:
    return f"{code}{text}{RESET}"


def _paged(client, operation: str, result_key: str) -> list[dict]:
    items: list[dict] = []
    kwargs: dict = {}
    while True:
        response = getattr(client, operation)(**kwargs)
        items.extend(response.get(result_key) or [])
        token = response.get("nextToken")
        if not token:
            return items
        kwargs["nextToken"] = token


def _catalog_region(region: str) -> RegionCatalog:
    client = boto3.client("bedrock", region_name=region)
    try:
        foundation = _paged(client, "list_foundation_models", "modelSummaries")
        profiles = _paged(client, "list_inference_profiles", "inferenceProfileSummaries")
    except ClientError as exc:
        code = exc.response.get("Error", {}).get("Code", "ClientError")
        message = exc.response.get("Error", {}).get("Message", str(exc))
        return RegionCatalog(region, set(), set(), f"{code}: {message}")
    return RegionCatalog(
        region,
        {item["modelId"] for item in foundation if item.get("modelId")},
        {
            item["inferenceProfileId"]
            for item in profiles
            if item.get("inferenceProfileId")
        },
    )


def _credential_help() -> None:
    print(
        _color(BOLD, "AWS credentials were not found.") + "\n\n"
        "Configure credentials before running the preflight, for example:\n"
        "  aws configure --profile default\n"
        "  # or export AWS_PROFILE=<profile> / AWS_ACCESS_KEY_ID + AWS_SECRET_ACCESS_KEY\n"
        "Then confirm with:\n"
        "  aws sts get-caller-identity\n"
        "and re-run:\n"
        "  uv run --env-file .env python scripts/aws_preflight.py",
        file=sys.stderr,
    )


def _model_access_help(missing: list[str], region_errors: list[str]) -> None:
    print(
        "\n" + _color(BOLD, "Required Bedrock models could not be resolved.") + "\n\n"
        "Check that:\n"
        "  1. The AWS identity has bedrock:ListFoundationModels and\n"
        "     bedrock:ListInferenceProfiles permissions.\n"
        "  2. The Bedrock console has model access enabled for every model in\n"
        "     the target region (Bedrock -> Model access -> Manage model access),\n"
        "     including any AWS Marketplace subscription prompts.\n"
        "  3. The inference profile is offered in that region; cross-region\n"
        "     profiles (eu.*, us.*, global.*) must match the listed profile ID.\n"
        "  4. AWS_REGION is set to a supported region and, for Nova Multimodal\n"
        "     Embeddings, BEDROCK_EMBEDDING_REGION is set to the region that\n"
        "     offers it (often us-east-1).",
        file=sys.stderr,
    )
    for item in missing:
        print(f"  - {item}", file=sys.stderr)
    for error in region_errors:
        print(f"  ! {error}", file=sys.stderr)


def main() -> int:
    primary_region = (os.getenv("AWS_REGION") or DEFAULT_REGION).strip()
    embedding_region_env = (os.getenv("BEDROCK_EMBEDDING_REGION") or "").strip()

    sts = boto3.client("sts", region_name=primary_region)
    try:
        identity = sts.get_caller_identity()
    except (NoCredentialsError, PartialCredentialsError):
        _credential_help()
        return 1
    except ClientError as exc:
        code = exc.response.get("Error", {}).get("Code", "ClientError")
        message = exc.response.get("Error", {}).get("Message", str(exc))
        print(
            _color(RED, f"STS get_caller_identity failed: {code}: {message}"),
            file=sys.stderr,
        )
        if code in {"ExpiredToken", "InvalidClientTokenId", "SignatureDoesNotMatch"}:
            _credential_help()
        return 1
    except EndpointConnectionError as exc:
        print(
            _color(RED, f"Could not reach AWS STS in {primary_region}: {exc}"),
            file=sys.stderr,
        )
        return 1

    print(_color(BOLD, f"AWS account: {identity.get('Account', '<unknown>')}"))
    print(f"Caller ARN:  {identity.get('Arn', '<unknown>')}")
    print(f"AWS region:  {primary_region}")

    regions: list[str] = [primary_region]
    if FALLBACK_REGION != primary_region:
        regions.append(FALLBACK_REGION)
    if embedding_region_env and embedding_region_env not in regions:
        regions.append(embedding_region_env)

    catalogs = {region: _catalog_region(region) for region in regions}
    region_errors = [
        f"{region}: {catalog.error}"
        for region, catalog in catalogs.items()
        if catalog.error
    ]

    rows: list[tuple[str, str, str, str]] = []
    missing: list[str] = []

    requirements = list(MODEL_REQUIREMENTS)
    requirements.append((EMBEDDING_ROLE, (EMBEDDING_MODEL_ID,)))

    embedding_regions = (
        [embedding_region_env]
        if embedding_region_env
        else [r for r in (primary_region, FALLBACK_REGION) if r in catalogs]
    )
    embedding_region_resolved: str | None = None

    for role, candidates in requirements:
        is_embedding = role == EMBEDDING_ROLE
        search_regions = embedding_regions if is_embedding else regions
        resolved: tuple[str, str, str] | None = None
        for region in search_regions:
            catalog = catalogs.get(region)
            if catalog is None or catalog.error:
                continue
            for candidate in candidates:
                if catalog.contains(candidate):
                    resolved = (candidate, catalog.kind(candidate), region)
                    break
            if resolved:
                break
        if resolved is None:
            missing.append(
                f"{role}: expected one of {', '.join(candidates)} "
                f"in {', '.join(search_regions)}"
            )
            continue
        model_id, kind, region = resolved
        if is_embedding:
            embedding_region_resolved = region
        rows.append((role, model_id, kind, region))

    for region, catalog in catalogs.items():
        if catalog.error:
            print(
                _color(
                    YELLOW,
                    f"warning: Bedrock listing failed in {region}: {catalog.error}",
                ),
                file=sys.stderr,
            )

    if rows:
        role_width = max(len("Role"), *(len(row[0]) for row in rows))
        id_width = max(len("Resolved ID"), *(len(row[1]) for row in rows))
        kind_width = max(len("Type"), *(len(row[2]) for row in rows))
        header = (
            f"{'Role':<{role_width}}  {'Resolved ID':<{id_width}}  "
            f"{'Type':<{kind_width}}  {'Region':<12}  Status"
        )
        print()
        print(_color(BOLD, header))
        print("-" * len(header))
        for role, model_id, kind, region in rows:
            print(
                f"{role:<{role_width}}  {model_id:<{id_width}}  "
                f"{kind:<{kind_width}}  {region:<12}  {_color(GREEN, 'OK')}"
            )

    if (
        embedding_region_resolved
        and not embedding_region_env
        and embedding_region_resolved != primary_region
    ):
        print()
        print(
            _color(
                YELLOW,
                f"note: Nova Multimodal Embeddings was not found in {primary_region}; "
                f"resolved in {embedding_region_resolved}. "
                f"Set BEDROCK_EMBEDDING_REGION={embedding_region_resolved} in .env.",
            )
        )

    if missing:
        _model_access_help(missing, region_errors)
        return 1

    print()
    print(_color(GREEN, "Preflight OK: all required Bedrock models resolved."))
    if embedding_region_resolved:
        print(f"Resolved BEDROCK_EMBEDDING_REGION={embedding_region_resolved}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
