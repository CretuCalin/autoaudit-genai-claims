#!/usr/bin/env python3
"""Phase 1 - Step 1.5: live smoke tests for the Bedrock models used in Phases 2-5.

Executes one minimal call per check against real Phase 0 data:
    1. Nova 2 Lite (vision, Converse API): describe ``eval_000.jpg`` in one sentence.
    2. Nova 2 Lite (Converse API): structured JSON policy check.
    3. Nova Pro (Converse API): one-sentence policy citation.
    4. Nova Multimodal Embeddings: text + resized S3 JPEG -> 1024-d vectors,
       with non-zero cosine similarity.
    5. Cohere Rerank 3.5 (bedrock-agent-runtime.rerank): rank three policy
       snippets and assert ``Art. 6.4.c`` is ranked first.

Environment variables:
    AWS_REGION                 Primary region for Bedrock Runtime (default: eu-central-1).
    BEDROCK_EMBEDDING_REGION   Region for Nova Multimodal Embeddings (default: AWS_REGION).
    S3_ARTIFACTS_BUCKET        Bucket containing Phase 0 artifacts (from Terraform output).

Usage:
    uv run --env-file .env python scripts/test_bedrock_models.py
"""

from __future__ import annotations

import base64
import io
import json
import os
import sys
import time
from typing import Any

import boto3
from botocore.exceptions import ClientError, NoCredentialsError, PartialCredentialsError
from PIL import Image

DEFAULT_REGION = "eu-central-1"
NOVA_LITE_MODEL_ID = "eu.amazon.nova-2-lite-v1:0"
NOVA_PRO_MODEL_ID = "eu.amazon.nova-pro-v1:0"
EMBEDDING_MODEL_ID = "amazon.nova-2-multimodal-embeddings-v1:0"
RERANK_MODEL_ID = "cohere.rerank-v3-5:0"
EMBEDDING_DIMENSION = 1024

VISION_IMAGE_KEY = "images/damaged/eval_000.jpg"
EMBEDDING_IMAGE_KEY = "images/damaged/eval_010.jpg"
EMBEDDING_QUERY = "damaged rear bumper crack"

POLICY_SNIPPET = (
    "Art. 6.4.c - Engine hydrolock and water ingress from driving into flooded roads: "
    "No indemnity is payable for engine hydrolock, hydrostatic lock, bent connecting "
    "rods, water-contaminated electrical or electronic systems, water ingress into the "
    "passenger compartment, damaged interior trim or any other consequential damage "
    "caused by or resulting from driving the insured vehicle into standing water or "
    "through a flooded road, or allowing the vehicle to be submerged."
)
RERANK_QUERY = "engine hydrolock driving through flooded road"
RERANK_SNIPPETS: tuple[tuple[str, str], ...] = (
    (
        "Art. 6.4.c",
        "No indemnity is payable for engine hydrolock, hydrostatic lock, bent "
        "connecting rods, water-contaminated electrical systems or water ingress "
        "caused by driving the insured vehicle into standing water or through a "
        "flooded road.",
    ),
    (
        "Art. 3.1.a",
        "Hail, storm wind and falling objects: covers damage caused by hail, storm "
        "wind or a falling object in connection with the use of the insured vehicle.",
    ),
    (
        "Art. 6.4.e",
        "Tyre damage without an insured peril (puncture, wear, kerb damage alone) "
        "is excluded.",
    ),
)

GREEN = "\033[32m"
RED = "\033[31m"
BOLD = "\033[1m"
RESET = "\033[0m"


def _color(code: str, text: str) -> str:
    return f"{code}{text}{RESET}"


def _converse_text(response: dict[str, Any]) -> str:
    blocks = response.get("output", {}).get("message", {}).get("content", [])
    parts = [
        block["text"]
        for block in blocks
        if isinstance(block, dict) and block.get("text")
    ]
    return "\n".join(parts).strip()


def _usage_summary(response: dict[str, Any]) -> str:
    usage = response.get("usage")
    if not usage:
        return "tokens=n/a"
    return (
        f"tokens=in:{usage.get('inputTokens', '?')} "
        f"out:{usage.get('outputTokens', '?')} "
        f"total:{usage.get('totalTokens', '?')}"
    )


def _latency_ms(started: float, response: dict[str, Any]) -> int:
    metrics = response.get("metrics") or {}
    if metrics.get("latencyMs") is not None:
        return int(metrics["latencyMs"])
    return int((time.perf_counter() - started) * 1000)


def _get_s3_bytes(s3: Any, bucket: str, key: str) -> bytes:
    response = s3.get_object(Bucket=bucket, Key=key)
    return response["Body"].read()


def _resized_jpeg(data: bytes, max_side: int = 512) -> bytes:
    with Image.open(io.BytesIO(data)) as image:
        image = image.convert("RGB")
        image.thumbnail((max_side, max_side))
        output = io.BytesIO()
        image.save(output, format="JPEG", quality=85)
        return output.getvalue()


def _embed(
    client: Any,
    purpose: str,
    content: dict[str, Any],
) -> list[float]:
    body = {
        "taskType": "SINGLE_EMBEDDING",
        "singleEmbeddingParams": {
            "embeddingPurpose": purpose,
            "embeddingDimension": EMBEDDING_DIMENSION,
            **content,
        },
    }
    response = client.invoke_model(
        modelId=EMBEDDING_MODEL_ID,
        body=json.dumps(body),
        contentType="application/json",
        accept="application/json",
    )
    payload = json.loads(response["body"].read())
    return payload["embeddings"][0]["embedding"]


def _cosine_similarity(left: list[float], right: list[float]) -> float:
    dot = sum(a * b for a, b in zip(left, right, strict=True))
    left_norm = sum(a * a for a in left) ** 0.5
    right_norm = sum(b * b for b in right) ** 0.5
    if left_norm == 0 or right_norm == 0:
        return 0.0
    return dot / (left_norm * right_norm)


def _parse_json_object(text: str) -> dict[str, Any]:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        lines = cleaned.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        cleaned = "\n".join(lines).strip()
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start != -1 and end > start:
        cleaned = cleaned[start : end + 1]
    return json.loads(cleaned)


def _report_converse(
    name: str,
    model_id: str,
    response: dict[str, Any],
    started: float,
) -> str:
    text = _converse_text(response)
    print(
        f"- {name} ({model_id}): latency={_latency_ms(started, response)} ms, "
        f"{_usage_summary(response)}"
    )
    print(f"  output: {text}")
    return text


def main() -> int:
    primary_region = (os.getenv("AWS_REGION") or DEFAULT_REGION).strip()
    embedding_region = (
        os.getenv("BEDROCK_EMBEDDING_REGION") or primary_region
    ).strip()
    bucket = (os.getenv("S3_ARTIFACTS_BUCKET") or "").strip()

    if not bucket:
        print(
            _color(
                RED,
                "S3_ARTIFACTS_BUCKET must be set in .env (value from `terraform output`).",
            ),
            file=sys.stderr,
        )
        return 1

    runtime = boto3.client("bedrock-runtime", region_name=primary_region)
    embedding_runtime = boto3.client(
        "bedrock-runtime", region_name=embedding_region
    )
    agent_runtime = boto3.client("bedrock-agent-runtime", region_name=primary_region)
    s3 = boto3.client("s3", region_name=primary_region)

    print(
        _color(
            BOLD,
            f"Testing Bedrock models in {primary_region} "
            f"(embeddings: {embedding_region})",
        )
    )

    failures: list[str] = []
    try:
        # 1. Nova 2 Lite vision description.
        vision_image = _get_s3_bytes(s3, bucket, VISION_IMAGE_KEY)
        started = time.perf_counter()
        nova_response = runtime.converse(
            modelId=NOVA_LITE_MODEL_ID,
            messages=[
                {
                    "role": "user",
                    "content": [
                        {
                            "image": {
                                "format": "jpeg",
                                "source": {"bytes": vision_image},
                            }
                        },
                        {
                            "text": (
                                "Describe the visible vehicle damage in this photo "
                                "in one sentence."
                            )
                        },
                    ],
                }
            ],
        )
        nova_text = _report_converse(
            "Nova 2 Lite", NOVA_LITE_MODEL_ID, nova_response, started
        )
        if not nova_text:
            failures.append("Nova 2 Lite returned no text description")

        # 2. Nova 2 Lite structured JSON check.
        nova_json_prompt = (
            "Using the policy snippet below, return ONLY a valid JSON object with "
            'exactly two keys: "clause" (string article number) and "covered" '
            "(boolean).\n\n"
            f"Policy snippet: {POLICY_SNIPPET}\n\n"
            "Question: Is engine hydrolock from driving through a flooded road covered?"
        )
        started = time.perf_counter()
        nova_json_response = runtime.converse(
            modelId=NOVA_LITE_MODEL_ID,
            messages=[
                {
                    "role": "user",
                    "content": [{"text": nova_json_prompt}],
                }
            ],
        )
        nova_json_text = _report_converse(
            "Nova 2 Lite (structured JSON)",
            NOVA_LITE_MODEL_ID,
            nova_json_response,
            started,
        )
        try:
            nova_json = _parse_json_object(nova_json_text)
            print(f"  parsed JSON: {json.dumps(nova_json, sort_keys=True)}")
            if not isinstance(nova_json, dict):
                failures.append("Nova 2 Lite response was not a JSON object")
            else:
                if "6.4.c" not in str(nova_json.get("clause", "")):
                    failures.append(
                        "Nova 2 Lite JSON missing expected clause 6.4.c"
                    )
                if nova_json.get("covered") is not False:
                    failures.append(
                        "Nova 2 Lite JSON expected covered=false"
                    )
        except (TypeError, ValueError) as exc:
            failures.append(f"Nova 2 Lite returned invalid JSON: {exc}")

        # 3. Nova Pro one-sentence policy citation.
        nova_pro_prompt = (
            "Using only the policy snippet below, answer in one sentence and cite the "
            "exact article number.\n\n"
            f"Policy snippet: {POLICY_SNIPPET}\n\n"
            "Question: Which article excludes engine hydrolock caused by driving "
            "through a flooded road?"
        )
        started = time.perf_counter()
        nova_pro_response = runtime.converse(
            modelId=NOVA_PRO_MODEL_ID,
            messages=[
                {
                    "role": "user",
                    "content": [{"text": nova_pro_prompt}],
                }
            ],
        )
        nova_pro_text = _report_converse(
            "Nova Pro", NOVA_PRO_MODEL_ID, nova_pro_response, started
        )
        if "6.4.c" not in nova_pro_text:
            failures.append("Nova Pro response did not cite Art. 6.4.c")

        # 4. Nova Multimodal Embeddings: text chunk + resized S3 JPEG.
        image_bytes = _get_s3_bytes(s3, bucket, EMBEDDING_IMAGE_KEY)
        resized_image = _resized_jpeg(image_bytes)

        started = time.perf_counter()
        text_vector = _embed(
            embedding_runtime,
            "IMAGE_RETRIEVAL",
            {"text": {"truncationMode": "END", "value": EMBEDDING_QUERY}},
        )
        print(
            f"- Nova Multimodal Embeddings text "
            f"({EMBEDDING_MODEL_ID}, {embedding_region}): "
            f"latency={int((time.perf_counter() - started) * 1000)} ms, "
            f"tokens=n/a, dimensions={len(text_vector)}"
        )

        started = time.perf_counter()
        image_vector = _embed(
            embedding_runtime,
            "GENERIC_INDEX",
            {
                "image": {
                    "format": "jpeg",
                    "detailLevel": "STANDARD_IMAGE",
                    "source": {
                        "bytes": base64.b64encode(resized_image).decode("utf-8")
                    },
                }
            },
        )
        print(
            f"- Nova Multimodal Embeddings image "
            f"({EMBEDDING_MODEL_ID}, {embedding_region}): "
            f"latency={int((time.perf_counter() - started) * 1000)} ms, "
            f"tokens=n/a, dimensions={len(image_vector)} "
            f"(resized JPEG: {len(resized_image)} bytes)"
        )

        if len(text_vector) != EMBEDDING_DIMENSION:
            failures.append(
                f"Text embedding expected {EMBEDDING_DIMENSION} dimensions, "
                f"got {len(text_vector)}"
            )
        if len(image_vector) != EMBEDDING_DIMENSION:
            failures.append(
                f"Image embedding expected {EMBEDDING_DIMENSION} dimensions, "
                f"got {len(image_vector)}"
            )
        cosine = _cosine_similarity(text_vector, image_vector)
        print(
            f"  query={EMBEDDING_QUERY!r} cosine_similarity={cosine:.6f}"
        )
        if cosine == 0.0:
            failures.append("Embedding cosine similarity was zero")

        # 5. Cohere Rerank 3.5 over three policy snippets.
        model_arn = (
            f"arn:aws:bedrock:{primary_region}::foundation-model/{RERANK_MODEL_ID}"
        )
        sources = [
            {
                "type": "INLINE",
                "inlineDocumentSource": {
                    "type": "TEXT",
                    "textDocument": {"text": text},
                },
            }
            for _, text in RERANK_SNIPPETS
        ]
        started = time.perf_counter()
        rerank_response = agent_runtime.rerank(
            queries=[
                {
                    "type": "TEXT",
                    "textQuery": {"text": RERANK_QUERY},
                }
            ],
            sources=sources,
            rerankingConfiguration={
                "type": "BEDROCK_RERANKING_MODEL",
                "bedrockRerankingConfiguration": {
                    "numberOfResults": len(RERANK_SNIPPETS),
                    "modelConfiguration": {"modelArn": model_arn},
                },
            },
        )
        rerank_latency = int((time.perf_counter() - started) * 1000)
        results = rerank_response.get("results") or []
        ranked = [
            (item.get("index"), RERANK_SNIPPETS[item["index"]][0], item.get("relevanceScore"))
            for item in results
        ]
        ranking_text = ", ".join(
            f"{label} (index={index}, score={score:.6f})"
            for index, label, score in ranked
        )
        print(
            f"- Cohere Rerank 3.5 ({RERANK_MODEL_ID}, {primary_region}): "
            f"latency={rerank_latency} ms, tokens=n/a"
        )
        print(f"  ranking: {ranking_text}")
        if not results:
            failures.append("Cohere Rerank 3.5 returned no results")
        elif results[0].get("index") != 0 or RERANK_SNIPPETS[0][0] != "Art. 6.4.c":
            failures.append(
                "Cohere Rerank 3.5 did not rank Art. 6.4.c first "
                f"(top result index={results[0].get('index')})"
            )
    except (NoCredentialsError, PartialCredentialsError):
        print(
            _color(RED, "AWS credentials were not found. Configure .env / AWS_PROFILE."),
            file=sys.stderr,
        )
        return 1
    except ClientError as exc:
        code = exc.response.get("Error", {}).get("Code", "ClientError")
        message = exc.response.get("Error", {}).get("Message", str(exc))
        print(_color(RED, f"Bedrock smoke test failed: {code}: {message}"), file=sys.stderr)
        return 1

    print()
    if failures:
        print(_color(RED, "Bedrock model smoke tests FAILED:"), file=sys.stderr)
        for failure in failures:
            print(f"  - {failure}", file=sys.stderr)
        return 1
    print(_color(GREEN, "All Bedrock model smoke tests passed."))
    return 0


if __name__ == "__main__":
    sys.exit(main())
