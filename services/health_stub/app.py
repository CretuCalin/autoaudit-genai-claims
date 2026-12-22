"""Minimal FastAPI healthcheck stub for local Compose and ECS validation."""

from __future__ import annotations

import os

from fastapi import FastAPI

SERVICE_NAME = os.getenv("SERVICE_NAME", "health-stub")

app = FastAPI(title="AutoAudit Health Stub")


def _first_env(*names: str) -> str | None:
    for name in names:
        value = os.getenv(name)
        if value:
            return value
    return None


@app.get("/health")
def health() -> dict[str, object]:
    return {
        "status": "ok",
        "service": SERVICE_NAME,
        "aws_config": {
            "region": os.getenv("AWS_REGION"),
            "s3_bucket": bool(_first_env("S3_BUCKET", "S3_ARTIFACTS_BUCKET")),
            "dynamodb_checkpoints_table": bool(
                _first_env("DYNAMODB_CHECKPOINTS_TABLE")
            ),
            "guardrail": bool(
                _first_env("GUARDRAIL_ID", "BEDROCK_GUARDRAIL_ID")
            ),
        },
    }
