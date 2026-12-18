# AGENTS.md — AutoAudit GenAI Claims

AI-powered insurance repair-estimate auditor and claims-triage copilot. A claim arrives as
damaged-vehicle photo(s) + a repair-shop estimate (*deviz*) PDF + policy/vehicle identifiers.
The agent verifies CASCO/RCA coverage via hybrid RAG, cross-checks visible damage against billed
line items, prices parts/labour over MCP, detects fraud signals, and routes the claim to
`auto_approve`, `hitl_escalate`, `deny`, `guardrail_block`, or `retake_required`.

## Working style (strict)

- **Do only what was asked.** No unrequested tests, docs, comments, refactors, formatting, cleanup,
  helper scripts, dependencies, or config changes. Keep the diff minimal.
- **Plan before acting.** Before editing files or running side-effecting commands, state a short
  plan: what you will do, which files, and every extra you think is needed. If anything goes beyond
  the literal request (tests, docs, fixes you noticed), stop and wait for approval. If the request
  specifies the exact change and you propose nothing extra, a one-line plan is enough.
- **Report findings; don't fix them.** Mention bugs, missing tests, or doc gaps as optional
  follow-ups and leave them untouched unless approved. If scope grows mid-task, stop and confirm.
- **Read-only exploration is allowed** to understand the task and form the plan.
- **Git and dependencies only on request.** Never commit, push, open PRs, install packages, or edit
  `uv.lock` unless asked.
- **Be terse.** No preamble, no restating the request, no narrating internal reasoning, no long
  recap. Final report: a few bullets on what changed and how it was verified; no code dumps unless
  asked.
- **Tests:** run existing tests to verify when relevant; writing or updating tests requires
  explicit approval.

## Commands

Python 3.12 is managed by `uv`. `.env` is local (copy `.env.example`); the Makefile passes
`--env-file .env` because `uv run` strips inherited `DYLD_*` vars, which WeasyPrint needs on macOS.

```bash
uv sync                  # create/update .venv + uv.lock (or: make sync)
cp .env.example .env     # once per clone; adjust if needed
make policies            # regenerate git-ignored policy PDFs (needed before pytest tests/test_policies.py)
make test                # run pytest (uv run --env-file .env -m pytest)
```

| Target | Purpose |
| --- | --- |
| `make check-env` | Verify Phase 0 packages import and WeasyPrint renders |
| `make sample-images` | Download/stratify the CarDD corpus into git-ignored `data/raw/` (network) |
| `make policies` | Regenerate the 3 policy PDFs (git-ignored) |
| `make seed-db` | Regenerate committed `data/seed_db/*.json` (needs `data/raw/image_manifest.csv`) |
| `make test` | Run pytest |
| `make claims` / `make validate` | Reserved for Step 5/6; scripts do not exist yet |

**Use Make targets, not bare `uv run python ...`** — targets pass `--env-file .env`; a bare
`uv run` strips `DYLD_*` on macOS and WeasyPrint cannot load glib/pango. On a fresh clone without
`data/raw/`, committed seed JSON is already current and manifest-dependent tests skip. Run
`make policies` before `make test` because policy PDFs are git-ignored.

## Repo map

| Path | What lives there |
| --- | --- |
| `data/scripts/` | Deterministic generators: `sample_images.py`, `generate_policies.py`, `generate_seed_data.py`; Step 5/6 scripts land here |
| `data/seed_db/` | Committed synthetic enterprise tables — shared truth for Phase 2/3 (`policies_db.json`, `parts_catalog.json`, `repair_shops.json`, `historical_claims.json`) |
| `data/policies/` | Generated policy PDFs (git-ignored; only README + `.gitkeep` tracked) |
| `data/raw/` | Git-ignored CarDD images + `image_manifest.csv` (licensed, never commit) |
| `data/estimates/` | Planned Step 5 devize output (currently `.gitkeep` only) |
| `tests/` | Pytest contracts for environment, policy PDFs, and seed tables |
| `docs/` | Phase specs/handoffs; some planning docs are local-only and untracked |

Planned layout for later phases (do not create until the phase starts): `infra/terraform/`,
`services/` (`mcp_cv_vision`, `mcp_policy_claims`, `mcp_parts_pricing`, `litellm_proxy`,
`claims_agent`), `ui/adjuster_console/`, `evals/`, `.github/workflows/`.
   handoff and the code/JSON/PDFs disagree, the artifacts and tests win.