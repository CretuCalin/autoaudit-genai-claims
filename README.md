# AutoAudit GenAI Claims

> AI-powered insurance repair-estimate auditor & claims triage copilot.
> A cloud-native agent that verifies CASCO/RCA policy coverage via hybrid RAG,
> cross-checks visual vehicle damage against billed repair line items using CV +
> Vision-Language models, and queries enterprise pricing/policy backends over MCP.
> Auto-approves clean low-value claims and pauses high-value or mismatched claims
> for human adjuster sign-off (HITL).

This repo is under active development. See
[`AutoAudit AI — Comprehensive Implementation Plan.md`](./AutoAudit%20AI%20—%20Comprehensive%20Implementation%20Plan.md)
for the full architecture and phased roadmap, and [`Phase_0.md`](./Phase_0.md)
for the data-curation phase we are building first.

## Environment (Phase 0)

- **Python**: 3.12 (pinned via `uv`, see `.python-version`).
- **Package manager**: [`uv`](https://docs.astral.sh/uv/).
- **Phase 0 packages**: `pydantic`, `datasets` (Hugging Face), `pillow`,
  `weasyprint`, `faker`.

### Setup

```bash
# 1. Install uv (if you don't have it)
curl -LsSf https://astral.sh/uv/install.sh | sh
#    (uv installs to ~/.local/bin — add it to your PATH)

# 2. Sync the environment (creates .venv, installs deps, writes uv.lock)
uv sync

# 3. macOS only: WeasyPrint needs Homebrew's keg-only system libs
brew install weasyprint          # pulls glib, cairo, pango, gdk-pixbuf, ...
cp .env.example .env             # sets DYLD_LIBRARY_PATH for the cffi loader
```

### ⚠️ macOS WeasyPrint + `uv run` gotcha (read this once)

On Apple Silicon, Homebrew's `glib`/`cairo`/`pango` are **keg-only**: their
dylibs live in `/opt/homebrew/lib`, which is **not** on the default dynamic
linker search path. WeasyPrint's `cffi` loader therefore can't find
`libgobject`/`libpango` and raises:

```
OSError: cannot load library 'libgobject-2.0-0'
```

Two compounding facts make this tricky under `uv`:

1. `uv run` **strips inherited `DYLD_*` variables** from its child process
   (for reproducibility), so simply exporting `DYLD_LIBRARY_PATH` in your shell
   does **not** reach the script.
2. The fix is to put the variable in a project `.env` and let `uv` inject it
   **after** its own stripping, via `--env-file`:

   ```bash
   uv run --env-file .env python data/scripts/generate_policies.py
   ```

   The `.env` already contains `DYLD_LIBRARY_PATH=/opt/homebrew/lib`.
   (On Linux/Windows this variable is not needed — those platforms ship the
   system libs or use a different PDF backend.)

For your convenience, every Phase 0 script is wrapped by a `Makefile` target
that always passes `--env-file .env`:

```bash
make check-env      # verify all 5 packages import + WeasyPrint renders
make weasyprint     # render a tiny smoke-test PDF
make policies       # data/scripts/generate_policies.py   (Phase 0 Step 3)
make claims         # data/scripts/generate_claims.py     (Phase 0 Step 5)
make validate       # data/scripts/validate_dataset.py    (Phase 0 Step 6)
make sample-images  # data/scripts/sample_images.py       (Phase 0 Step 2)
make test           # run the pytest smoke tests (dev dependency)
```

## Data layout

See `Phase_0.md`. Raw images under `data/raw/` are **git-ignored** (the CarDD /
VehiDE datasets are licensed for non-commercial / research use only and must not
be redistributed in a public repo). The repo ships the *sampling scripts*
instead; raw photos are downloaded locally and later uploaded to S3 in Phase 1.
