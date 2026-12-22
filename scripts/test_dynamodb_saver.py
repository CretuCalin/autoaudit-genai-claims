#!/usr/bin/env python3
"""Phase 1 - Step 1.6: verify LangGraph DynamoDBSaver persistence and S3 offload.

Runs a tiny two-node LangGraph workflow against the Terraform-provisioned
DynamoDB checkpoints table and S3 bucket:

    Case A: a small checkpoint pauses at ``interrupt()`` and resumes with a
            fresh ``DynamoDBSaver`` + compiled graph instance, proving state
            survives a process restart.
    Case B: a synthetic ~450 KB payload is checkpointed successfully, proving
            payloads above 350 KB are offloaded to S3 instead of failing
            DynamoDB's 400 KB item-size limit.

Test threads and their S3 objects are deleted when the script finishes.

Environment variables:
    AWS_REGION                    Region for DynamoDB and S3 (default: eu-central-1).
    S3_ARTIFACTS_BUCKET           Bucket for checkpoint offloads (Terraform output).
    DYNAMODB_CHECKPOINTS_TABLE    Checkpoints table (default: langgraph_checkpoints).

Usage:
    uv run --env-file .env python scripts/test_dynamodb_saver.py
"""

from __future__ import annotations

import os
import sys
import uuid
from typing import Any, TypedDict

import boto3
from botocore.exceptions import ClientError, NoCredentialsError, PartialCredentialsError
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt
from langgraph_checkpoint_aws import DynamoDBSaver

DEFAULT_REGION = "eu-central-1"
DEFAULT_CHECKPOINTS_TABLE = "langgraph_checkpoints"
S3_KEY_PREFIX = "checkpoints"
S3_OFFLOAD_THRESHOLD_BYTES = 350 * 1024
OVERSIZED_PAYLOAD_BYTES = 450 * 1024

SMALL_CLAIM_ID = "CLM-STEP16-SMALL"
LARGE_CLAIM_ID = "CLM-STEP16-LARGE"
SMALL_PAYLOAD = "small HITL checkpoint payload"

GREEN = "\033[32m"
RED = "\033[31m"
BOLD = "\033[1m"
RESET = "\033[0m"


class ReviewState(TypedDict, total=False):
    claim_id: str
    payload: str
    summary: str
    approved: bool
    status: str


def _color(code: str, text: str) -> str:
    return f"{code}{text}{RESET}"


def _prepare_claim(state: ReviewState) -> dict[str, Any]:
    return {
        "summary": f"Claim {state['claim_id']} ready for adjuster review.",
        "status": "pending_review",
    }


def _adjuster_review(state: ReviewState) -> dict[str, Any]:
    decision = interrupt(
        {
            "claim_id": state["claim_id"],
            "summary": state.get("summary", ""),
            "question": "Approve this claim?",
        }
    )
    approved = isinstance(decision, dict) and decision.get("approved") is True
    return {
        "approved": approved,
        "status": "approved" if approved else "rejected",
    }


def build_graph(saver: DynamoDBSaver):
    """Compile the two-node workflow using the supplied checkpointer."""
    builder = StateGraph(ReviewState)
    builder.add_node("prepare_claim", _prepare_claim)
    builder.add_node("adjuster_review", _adjuster_review)
    builder.add_edge(START, "prepare_claim")
    builder.add_edge("prepare_claim", "adjuster_review")
    builder.add_edge("adjuster_review", END)
    return builder.compile(checkpointer=saver)


def make_saver(
    table_name: str,
    bucket: str,
    region: str,
) -> DynamoDBSaver:
    return DynamoDBSaver(
        table_name=table_name,
        region_name=region,
        s3_offload_config={
            "bucket_name": bucket,
            "key_prefix": S3_KEY_PREFIX,
        },
    )


def _run_small_case(
    table_name: str,
    bucket: str,
    region: str,
    thread_id: str,
) -> list[str]:
    failures: list[str] = []
    config = {"configurable": {"thread_id": thread_id}}
    initial_state = {
        "claim_id": SMALL_CLAIM_ID,
        "payload": SMALL_PAYLOAD,
    }

    first_saver = make_saver(table_name, bucket, region)
    first_graph = build_graph(first_saver)
    paused = first_graph.invoke(initial_state, config)
    if "__interrupt__" not in paused:
        failures.append("Case A: first run did not pause at interrupt()")
        return failures
    print("  paused at interrupt() with a small checkpoint")

    fresh_saver = make_saver(table_name, bucket, region)
    fresh_graph = build_graph(fresh_saver)
    fresh_graph.invoke(Command(resume={"approved": True}), config)

    state = fresh_graph.get_state(config)
    expected = {
        "claim_id": SMALL_CLAIM_ID,
        "payload": SMALL_PAYLOAD,
        "summary": f"Claim {SMALL_CLAIM_ID} ready for adjuster review.",
        "approved": True,
        "status": "approved",
    }
    if state.values != expected:
        failures.append(
            f"Case A: resumed state mismatch: expected {expected!r}, "
            f"got {state.values!r}"
        )
    else:
        print(
            "  fresh saver resumed the thread: "
            f"approved={state.values['approved']} status={state.values['status']}"
        )
    return failures


def _list_s3_objects(s3: Any, bucket: str, prefix: str) -> list[dict[str, Any]]:
    objects: list[dict[str, Any]] = []
    paginator = s3.get_paginator("list_objects_v2")
    for page in paginator.paginate(Bucket=bucket, Prefix=prefix):
        objects.extend(page.get("Contents", []))
    return objects


def _run_oversized_case(
    table_name: str,
    bucket: str,
    region: str,
    thread_id: str,
    s3: Any,
) -> list[str]:
    failures: list[str] = []
    config = {"configurable": {"thread_id": thread_id}}
    oversized_payload = "X" * OVERSIZED_PAYLOAD_BYTES

    saver = make_saver(table_name, bucket, region)
    graph = build_graph(saver)
    graph.invoke(
        {
            "claim_id": LARGE_CLAIM_ID,
            "payload": oversized_payload,
        },
        config,
    )
    print(
        f"  checkpointed {OVERSIZED_PAYLOAD_BYTES / 1024:.0f} KB payload "
        "without a DynamoDB item-size error"
    )

    state = graph.get_state(config)
    if state.values.get("payload") != oversized_payload:
        failures.append(
            "Case B: oversized checkpoint did not round-trip the payload"
        )
    else:
        print("  retrieved oversized payload back from the checkpoint")

    prefix = f"{S3_KEY_PREFIX}/{thread_id}/"
    objects = _list_s3_objects(s3, bucket, prefix)
    if not objects:
        failures.append(
            f"Case B: no offloaded object found under s3://{bucket}/{prefix}"
        )
    else:
        largest = max(objects, key=lambda item: item.get("Size", 0))
        size = largest.get("Size", 0)
        uri = f"s3://{bucket}/{largest['Key']}"
        print(f"  offloaded object: {uri} ({size / 1024:.1f} KB)")
        if size <= S3_OFFLOAD_THRESHOLD_BYTES:
            failures.append(
                f"Case B: offloaded object is only {size} bytes; expected "
                f">{S3_OFFLOAD_THRESHOLD_BYTES} bytes"
            )
    return failures


def _delete_s3_prefix(s3: Any, bucket: str, prefix: str) -> int:
    """Delete all object versions and delete markers under a prefix."""
    targets: list[dict[str, str]] = []
    paginator = s3.get_paginator("list_object_versions")
    for page in paginator.paginate(Bucket=bucket, Prefix=prefix):
        for entry in page.get("Versions", []):
            targets.append({"Key": entry["Key"], "VersionId": entry["VersionId"]})
        for entry in page.get("DeleteMarkers", []):
            targets.append({"Key": entry["Key"], "VersionId": entry["VersionId"]})

    for index in range(0, len(targets), 1000):
        batch = targets[index : index + 1000]
        s3.delete_objects(Bucket=bucket, Delete={"Objects": batch, "Quiet": True})
    return len(targets)


def _cleanup_threads(
    thread_ids: list[str],
    table_name: str,
    bucket: str,
    region: str,
    s3: Any,
) -> list[str]:
    failures: list[str] = []
    for thread_id in thread_ids:
        try:
            saver = make_saver(table_name, bucket, region)
            saver.delete_thread(thread_id)
            deleted_versions = _delete_s3_prefix(
                s3, bucket, f"{S3_KEY_PREFIX}/{thread_id}/"
            )
            print(
                f"  cleaned up thread {thread_id} "
                f"(DynamoDB items + {deleted_versions} S3 versions)"
            )
        except ClientError as exc:
            code = exc.response.get("Error", {}).get("Code", "ClientError")
            message = exc.response.get("Error", {}).get("Message", str(exc))
            failures.append(
                f"cleanup failed for {thread_id}: {code}: {message}"
            )
    return failures


def main() -> int:
    region = (os.getenv("AWS_REGION") or DEFAULT_REGION).strip()
    bucket = (os.getenv("S3_ARTIFACTS_BUCKET") or "").strip()
    table_name = (
        os.getenv("DYNAMODB_CHECKPOINTS_TABLE") or DEFAULT_CHECKPOINTS_TABLE
    ).strip()

    if not bucket:
        print(
            _color(
                RED,
                "S3_ARTIFACTS_BUCKET must be set in .env (value from `terraform output`).",
            ),
            file=sys.stderr,
        )
        return 1

    s3 = boto3.client("s3", region_name=region)
    thread_ids: list[str] = []
    failures: list[str] = []
    cleanup_failures: list[str] = []

    print(
        _color(
            BOLD,
            f"Testing DynamoDBSaver (table={table_name}, bucket={bucket}, "
            f"region={region})",
        )
    )

    try:
        small_thread = f"phase1-step16-small-{uuid.uuid4().hex}"
        thread_ids.append(small_thread)
        print(f"- Case A: small HITL pause/resume (thread={small_thread})")
        small_failures = _run_small_case(table_name, bucket, region, small_thread)
        failures.extend(small_failures)
        if not small_failures:
            print(_color(GREEN, "  Case A passed."))

        large_thread = f"phase1-step16-large-{uuid.uuid4().hex}"
        thread_ids.append(large_thread)
        print(f"- Case B: >350 KB S3 offload (thread={large_thread})")
        large_failures = _run_oversized_case(
            table_name, bucket, region, large_thread, s3
        )
        failures.extend(large_failures)
        if not large_failures:
            print(_color(GREEN, "  Case B passed."))
    except (NoCredentialsError, PartialCredentialsError):
        print(
            _color(RED, "AWS credentials were not found. Configure .env / AWS_PROFILE."),
            file=sys.stderr,
        )
        return 1
    except ClientError as exc:
        code = exc.response.get("Error", {}).get("Code", "ClientError")
        message = exc.response.get("Error", {}).get("Message", str(exc))
        print(
            _color(RED, f"DynamoDBSaver test failed: {code}: {message}"),
            file=sys.stderr,
        )
        return 1
    finally:
        print("- Cleanup")
        try:
            cleanup_failures = _cleanup_threads(
                thread_ids, table_name, bucket, region, s3
            )
        except ClientError as exc:
            code = exc.response.get("Error", {}).get("Code", "ClientError")
            message = exc.response.get("Error", {}).get("Message", str(exc))
            cleanup_failures = [f"cleanup failed: {code}: {message}"]

    failures.extend(cleanup_failures)
    print()
    if failures:
        print(_color(RED, "DynamoDBSaver persistence tests FAILED:"), file=sys.stderr)
        for failure in failures:
            print(f"  - {failure}", file=sys.stderr)
        return 1
    print(_color(GREEN, "DynamoDBSaver persistence tests passed."))
    return 0


if __name__ == "__main__":
    sys.exit(main())
