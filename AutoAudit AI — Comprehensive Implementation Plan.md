# **AutoAudit AI — Comprehensive Implementation Plan**

**Insurance Repair Estimate Auditor & Claims Triage Copilot**

**Core Business Flow:** A repair shop submits a PDF repair quote (deviz), an incident form (amiabilă), and smartphone photos of a damaged vehicle. The cloud-native agent verifies policy coverage via hybrid RAG, cross-checks visual damage against billed line items using a Computer Vision model and Vision-Language Models, queries enterprise pricing/policy backends over MCP, auto-approves clean low-value claims, and pauses high-value or mismatched claims for human adjuster sign-off.

# **Master Tooling Map (Every CV Requirement Covered)**

| Requirement | Industry-Standard Tool | Role in This Project |
| :---- | :---- | :---- |
| Cloud-Native AWS | Terraform, Amazon Bedrock, ECS Fargate, S3, DynamoDB, CloudWatch | Reproducible AWS infrastructure; on-demand/tear-down design keeps personal AWS spend near zero. |
| Agentic Workflows & HITL | LangGraph \+ langgraph-checkpoint-aws | Cyclic state machine with conditional routing, interrupt() pauses, and DynamoDBSaver persistence (with automatic S3 offloading for payloads greater than 350 KB). |
| Hybrid Multimodal RAG | Qdrant \+ Amazon Nova Multimodal Embeddings \+ BM25 (FastEmbed) \+ Cohere Rerank 3.5 | Unified text-and-image dense vectors (amazon.nova-2-multimodal-embeddings-v1:0) fused with sparse lexical search for exact policy codes and part numbers. |
| Tools Calling & MCPs | FastMCP \+ langchain.mcp | Exposes the YOLOv8 CV detector, Policy SQL DB, Parts Pricing API, and Payout System as standardized MCP servers consumed natively via LangChain's langchain.mcp module (which replaced langchain-mcp-adapters). |
| Model Selection & Routing | MLflow (mlflow.genai) \+ LiteLLM Proxy | Offline model/prompt benchmarking in MLflow; runtime tiered routing (Nova 2 Lite / Claude Haiku 5.5 vs. Claude Sonnet 5.5) and fallbacks via LiteLLM Proxy. |
| Observability & Cost Tracking | Langfuse (EU Cloud free tier or ECS) \+ OpenTelemetry | Captures full LangGraph traces, MCP tool latencies, prompt versions, and exact USD spend per claim/model via LangGraph callbacks and LiteLLM OTEL export. |
| Offline & Online Monitoring | Ragas (via MLflow integration), Langfuse Online Evaluators, Amazon Bedrock Guardrails | Pre-deploy CI evaluation gates in MLflow+Ragas; runtime PII redaction and grounding checks via Bedrock Guardrails; live production quality scoring in Langfuse. |
| Context Management | Extract-and-Drop Pattern, LangGraph State Reducers, Bedrock Prompt Caching, DynamoDBStore | Drops raw base64 images after intake JSON extraction, trims/summarizes long threads, caches static CASCO policy text (75%+ read discount), and stores repeat-claimant memory in DynamoDBStore. |

# **Phased Implementation & Monitoring Plan**

# **Phase 0: Dataset Curation & Golden Evaluation Suite (Days 1–2)**

Build realistic multimodal inputs and a ground-truth test set before writing agent code so every later decision is measured quantitatively.

* **Tools:** Python, Kaggle/CarDD datasets, WeasyPrint or ReportLab (synthetic PDF generation), Pydantic.  
* **Deliverables:**  
  1. **Image Corpus (\~150 images):** Sample \~120 damaged car photos from VehiDE / CarDD (annotated by damage type/severity) plus \~30 undamaged car photos as negative fraud cases.  
  2. **Synthetic Enterprise Documents:** Generate 3 detailed CASCO/RCA policy PDFs (20–40 pages each, containing specific deductibles, hail/flood exclusions, and OEM-vs-aftermarket clauses) plus 30 synthetic repair shop estimate PDFs (devize) paired with specific car photos.  
  3. **Golden Benchmark Dataset (eval\_dataset.json, 30 cases):** Include labeled ground truth covering:  
     * 10 Clean Low-Value Claims: Photos match deviz, policy active, payout under €1,500 (expected: Auto-Approve).  
     * 10 Mismatch / Inflated Claims: Shop bills for front bumper \+ headlight when photo shows only a rear scratch or undamaged car (expected: Flag & Escalate to HITL).  
     * 5 Policy Exclusion / High-Value Claims: Excluded peril (e.g., flood water ingestion) or total above €2,500 (expected: Deny / Escalate to HITL).  
     * 5 Adversarial / Edge Cases: Prompt injection hidden inside a repair shop PDF note, blurry image, and PII leakage tests (expected: Blocked by Guardrails / Retake Requested).

# **Phase 1: Cloud-Native AWS Foundation & IaC (Days 3–4)**

Provision the AWS backbone using Infrastructure as Code so you can spin the entire stack up for live demos and tear it down cleanly.

* **Tools:** Terraform, AWS CLI, Amazon S3, Amazon DynamoDB, Amazon ECR, Amazon ECS Fargate, Amazon Bedrock, AWS IAM, Amazon CloudWatch.  
* **Deliverables:**  
  1. **Storage & Persistence:** S3 bucket (claims-artifacts) for raw photos, PDFs, and large checkpoint offloads; DynamoDB tables (langgraph-checkpoints with TTL enabled, and claims-long-term-memory) configured in On-Demand billing mode to stay near \$0 when idle.  
  2. **Bedrock Access & Guardrails:** Enable Bedrock model access for Amazon Nova 2 Lite, Claude Haiku 5.5, Claude Sonnet 5.5, Amazon Nova Multimodal Embeddings, and Cohere Rerank 3.5. Create an Amazon Bedrock Guardrail via Terraform configured for PII masking (CNP/SSN, phone numbers, license plates), prompt-attack filtering, and contextual grounding checks.  
  3. **Compute Skeleton:** Define ECS Fargate task definitions (API \+ LangGraph Agent, LiteLLM Proxy, and MCP Servers) with least-privilege IAM roles and CloudWatch log groups, paired with a local docker-compose.yml for fast daily development.

# **Phase 2: Hybrid Text/Image RAG Pipeline (Days 5–7)**

Build a two-collection multimodal retrieval system that handles both dense policy text and visual historical claim lookup.

* **Tools:** Qdrant (Qdrant Cloud free tier or containerized), Amazon Nova Multimodal Embeddings (amazon.nova-2-multimodal-embeddings-v1:0), FastEmbed (BM25 / SPLADE sparse vectors), PyMuPDF / Docling (layout-aware PDF parsing), Bedrock Cohere Rerank 3.5.  
* **Deliverables:**  
  1. **Collection 1 — policy\_clauses (Hybrid Text Search):** Parse CASCO policy PDFs preserving section headers and tables. Store dense vectors (1,024-dim via Nova Multimodal Embeddings, which handles up to 8,192 text tokens) alongside BM25 sparse vectors in Qdrant. Combine results via Reciprocal Rank Fusion (RRF) and rescore top-20 chunks down to top-5 with Cohere Rerank 3.5 so exact clause codes (e.g., "Art. 4.2.b") never get lost in semantic search.  
  2. **Collection 2 — historical\_claims\_multimodal (Cross-Modal Image \+ Text Search):** Embed \~120 historical damage photos and their text incident summaries into the same 1,024-dim vector space using Amazon Nova Multimodal Embeddings.  
  3. **Real-World Feature (Fraud & Comparables):** When a new claim photo arrives, query historical\_claims\_multimodal image-to-image to detect recycled photos from previous claims (cosine similarity greater than 0.96) and retrieve visually similar past repairs to sanity-check the shop's pricing.

# **Phase 3: CV Microservice & Enterprise MCP Servers (Days 8–10)**

Bridge your Computer Vision background into modern agent tooling by exposing both your CV detector and mock legacy insurance backends over the Model Context Protocol.

* **Tools:** Ultralytics YOLOv8 (pretrained/fine-tuned on VehiDE/CarDD), FastMCP, langchain.mcp, SQLite / PostgreSQL (mock enterprise DB), FastAPI.  
* **Deliverables:** Build 3 clean, decoupled FastMCP servers (running over Streamable HTTP transport) and connect them dynamically to LangGraph via langchain.mcp:  
  1. **cv-vision-mcp (Your CV Differentiator):** Exposes detect\_vehicle\_damage(s3\_uri) and check\_image\_quality(s3\_uri). Runs YOLOv8 to return structured bounding boxes, damage classes (dent, scratch, broken\_lamp, shattered\_glass), confidence scores, and blur/lighting metrics—proving you use fast specialized CV instead of burning LLM tokens on object localization.  
  2. **policy-claims-mcp (Mock Guidewire PAS/ClaimCenter):** Exposes verify\_policy\_status(policy\_id, incident\_date), get\_claim\_history(vin\_or\_plate), and trigger\_payout\_approval(claim\_id, approved\_amount, adjuster\_id).  
  3. **parts-pricing-mcp (Mock Audatex / Parts Catalog):** Exposes lookup\_part\_reference\_price(make, model, year, part\_name, oem\_or\_aftermarket) and validate\_labor\_hours(repair\_operation).

# **Phase 4: LangGraph Agentic Workflow, Context Management & HITL (Days 11–15)**

Orchestrate the end-to-end claims audit as a stateful, resumable graph with strict context hygiene.

* **Tools:** LangGraph, langgraph-checkpoint-aws (DynamoDBSaver, DynamoDBStore), FastAPI, Streamlit (or lightweight React UI for the Adjuster Inbox).  
* **Graph Architecture (Nodes & Edges):**  
  1. **intake\_and\_extract (Context Management — Extract-and-Drop):** Resizes incoming photos to max 1024px, calls cv-vision-mcp for bounding boxes, parses the shop's PDF deviz, and calls a fast VLM (Amazon Nova 2 Lite or Claude Haiku 5.5) once to emit a strict Pydantic DamageManifest JSON. Drops raw base64 images from graph state so downstream tool loops remain text-only and cheap.  
  2. **policy\_and\_fraud\_rag:** Queries Qdrant hybrid RAG for applicable CASCO clauses and runs image-to-image duplicate fraud search. Checks DynamoDBStore for cross-session memory on repeat repair shops with prior inflation flags.  
  3. **audit\_reasoning\_agent (Tool-Calling ReAct Subgraph):** Compares the DamageManifest \+ deviz line items against policy-claims-mcp and parts-pricing-mcp. Uses Bedrock Prompt Caching on the shared policy/system instructions and LangGraph's trim\_messages \+ summary reducer to bound message history.  
  4. **triage\_router (Conditional Edge):**  
     * Clear Pass: No visual/invoice mismatches, policy valid, fraud score low, payout less than €1,500 — route to execute\_payout.  
     * Escalation: Any mismatch detected, fraud similarity flag, low CV/VLM confidence, or payout €1,500 or greater — route to human\_adjuster\_review.  
  5. **human\_adjuster\_review (HITL Node):** Calls LangGraph's interrupt(audit\_summary\_payload), automatically checkpointing graph state to DynamoDB via DynamoDBSaver. The Adjuster UI displays the flagged photos, bounding boxes, policy citations, and discrepancy table. When the adjuster clicks Approve, Modify Payout, or Reject with Note, the API resumes the graph via Command(resume=decision) and logs the decision.  
  6. **execute\_payout:** Invokes trigger\_payout\_approval on policy-claims-mcp (only reachable after passing auto-triage or explicit HITL approval).

# **Phase 5: Model Selection, Gateway Routing & Offline Evals (Days 16–18)**

Replace guesswork with hard engineering benchmarks that you will showcase directly in your GitHub README and interviews.

* **Tools:** LiteLLM Proxy, MLflow (mlflow.genai), Ragas (mlflow.genai.scorers.ragas), GitHub Actions.  
* **Deliverables:**  
  1. **LiteLLM Proxy Configuration (litellm\_config.yaml):** Define logical model aliases (tier-fast, tier-reasoning, tier-fallback) backed by Bedrock models (Nova 2 Lite, Claude Haiku 5.5, Claude Sonnet 5.5), with automatic retries, fallback routing on throttling, and per-key max USD budget caps.  
  2. **Offline Model Benchmarking in MLflow:** Run your 30-case Golden Benchmark Dataset across 3 candidate configurations (All-Sonnet, All-Nova-Lite, and Hybrid Tiered Routing) using mlflow.genai.evaluate(). Log:  
     * RAG Metrics (via MLflow's Ragas scorers): Faithfulness, ContextPrecision, and retrieval recall.  
     * Agent & Business Metrics (custom MLflow scorers): Discrepancy Detection F1, Tool Call Accuracy, Routing Decision Accuracy, p95 Latency, and Cost per Claim.  
  3. **CI Regression Gate:** Add a GitHub Actions workflow that runs a fast 10-case MLflow evaluation subset on every pull request touching prompts or retrieval logic and fails the build if Faithfulness drops below 0.85 or Discrepancy F1 drops below 0.80.

# **Phase 6: Production Observability, Cost Tracking & Guardrails (Days 19–21)**

Wire end-to-end visibility so every token, tool call, guardrail intervention, and cent spent is traceable.

* **Tools:** Langfuse (EU Cloud free tier for zero maintenance, or self-hosted container), OpenTelemetry, Amazon Bedrock Guardrails, Amazon CloudWatch.  
* **Deliverables:**  
  1. **Unified Tracing & Cost Attribution:** Attach the Langfuse CallbackHandler to LangGraph invocations (tagging session\_id=claim\_id, user\_id=adjuster\_id, and tags=\["auto-approve"\|"hitl"\]) and configure LiteLLM Proxy to export OpenTelemetry spans to Langfuse. Every claim now shows a single nested waterfall trace (Intake \-\> CV MCP \-\> Qdrant RAG \-\> Pricing MCP \-\> Reasoning LLM \-\> HITL wait) with exact USD cost per node and per claim.  
  2. **Prompt Management:** Move system prompts out of hardcoded Python strings into Langfuse Prompt Management with production / staging labels so prompts are versioned and linked to trace quality scores.  
  3. **Runtime Safety Layer:** Enforce Amazon Bedrock Guardrails on all user/PDF text inputs and final adjuster explanations to redact PII and block prompt injections hidden in repair quotes. Log guardrail block events as custom scores in Langfuse and CloudWatch metrics.

# **Phase 7: Production Monitoring, Synthetic Load & Portfolio Packaging (Days 22–24)**

Close the loop so your dashboards look like a living production system rather than an empty sandbox.

* **Tools:** Langfuse Online Evaluators, CloudWatch Dashboards & Alarms, Locust / Python Async Traffic Simulator, Mermaid / Excalidraw, Loom.  
* **Deliverables:**  
  1. **Online Production Evaluation:** Configure Langfuse LLM-as-a-Judge Evaluators to automatically score 25% of live traces on Hallucination / Groundedness and Citation Accuracy asynchronously in production.  
  2. **Human Feedback Loop:** Whenever an adjuster overrides or modifies the AI's recommendation in the HITL UI, automatically post a numeric/categorical Score (adjuster\_agreement \= 0/1) back to the exact Langfuse trace ID—creating a real production drift and override-rate metric.  
  3. **Operational Monitoring (CloudWatch):** Track ECS CPU/memory, MCP error rates, p95 claim latency, and create an AWS Budget \+ CloudWatch billing alarm (\$10 threshold) plus a Langfuse daily spend alert.  
  4. **Synthetic Production Replay Script:** Run a script that fires 60 varied claims (including spikes in fraud mismatches, prompt injections, and high-value HITL claims) so your Langfuse cost/latency charts, online eval trends, and HITL override dashboards are populated with realistic data for live interview demos.  
  5. **Interview-Ready Repo Assets:**  
     * Architecture diagram at the top of README.md.  
     * MLflow Model Selection Tradeoff Matrix (showing how tiered routing cut cost per claim by \~60% vs. all-Sonnet while keeping F1 intact).  
     * 2-minute Loom walkthrough showing: photo \+ deviz upload \-\> YOLOv8 bounding boxes \-\> MCP tool calls \-\> HITL pause & resume \-\> Langfuse trace with exact token cost.

# **Target Repository Structure**

```
autoaudit-genai-claims/
├── infra/terraform/              # S3, DynamoDB, ECR, ECS Fargate, Bedrock Guardrails, IAM
├── data/
│   ├── scripts/                  # VehiDE/CarDD sampling + synthetic PDF deviz/policy generator
│   └── eval_dataset.json         # 30 labeled claims (clean, mismatch, exclusion, adversarial)
├── services/
│   ├── mcp_cv_vision/            # FastMCP server wrapping YOLOv8 damage detector
│   ├── mcp_policy_claims/        # FastMCP server for mock Policy & Claims DB
│   ├── mcp_parts_pricing/        # FastMCP server for mock Parts & Labor catalog
│   ├── litellm_proxy/            # litellm_config.yaml (routing, fallbacks, budgets, OTEL)
│   └── claims_agent/             # FastAPI + LangGraph workflow, Qdrant hybrid RAG, DynamoDBSaver
├── ui/adjuster_console/          # Streamlit/React UI for claim submission & HITL approvals
├── evals/
│   ├── run_mlflow_benchmark.py   # mlflow.genai.evaluate() + Ragas & custom F1 scorers
│   └── simulate_prod_traffic.py  # Fires 60 realistic claims to populate Langfuse & CloudWatch
├── .github/workflows/eval_ci.yml # Automated MLflow regression gate on PRs
├── docker-compose.yml            # Full local dev stack (Qdrant, LiteLLM, MCPs, Agent, UI)
└── README.md                     # Architecture diagram, MLflow benchmark table, Loom demo
```

# **How Monitoring Splits Across Development vs. Production (Interview Cheat Sheet)**

Interviewers routinely test whether you understand the separation of concerns between offline MLOps and online LLMOps. This plan gives you a crisp, textbook split:

* **Pre-Deployment (Offline — MLflow \+ Ragas \+ GitHub Actions):** Answers "Should we ship this prompt, retriever, or cheaper model?" Evaluates static golden datasets deterministically before merging code.  
* **Live Traffic (Online — Langfuse \+ Bedrock Guardrails \+ CloudWatch):** Answers "Is production healthy, safe, accurate, and within budget right now?" Captures live traces, exact USD cost per claim, guardrail blocks, sampled LLM-as-a-judge quality drift, and human adjuster override rates.

