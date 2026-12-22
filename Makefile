# AutoAudit — convenience targets.
#
# WeasyPrint needs Homebrew's keg-only system libs (glib/cairo/pango) on the
# dyld search path, and `uv run` strips inherited DYLD_* variables, so we always
# run Python through `uv run --env-file .env`. See .env / .env.example.

SHELL := /bin/bash
UV := uv
RUN := $(UV) run --env-file .env python
CHECK := $(UV) run --env-file .env python

.DEFAULT_GOAL := help

.PHONY: help
help:
	@echo "AutoAudit targets:"
	@echo "  make sync            Install/upgrade deps into .venv (uv sync)"
	@echo "  make check-env       Verify all Phase 0 packages import"
	@echo "  make weasyprint      Render a tiny test PDF to confirm WeasyPrint works"
	@echo "  make sample-images   Run data/scripts/sample_images.py (Phase 0 Step 2)"
	@echo "  make policies        Run data/scripts/generate_policies.py (Step 3)"
	@echo "  make seed-db         Run data/scripts/generate_seed_data.py (Step 4)"
	@echo "  make claims          Run data/scripts/generate_claims.py (Step 5)"
	@echo "  make validate        Run data/scripts/validate_dataset.py (Step 6)"
	@echo "  make test            Run pytest"
	@echo "  make tf-init         Initialize Terraform"
	@echo "  make tf-plan         Plan Terraform changes"
	@echo "  make tf-apply        Apply Terraform changes"
	@echo "  make tf-destroy      Destroy Terraform resources"
	@echo "  make phase1-upload   Upload Phase 0 artifacts to S3"
	@echo "  make phase1-verify   Run all Phase 1 live verification scripts"
	@echo "  make compose-up      Start local Qdrant + stub services"
	@echo "  make compose-down    Stop local services"

.PHONY: sync
sync:
	$(UV) sync

.PHONY: check-env
check-env:
	@$(CHECK) -c "import importlib,sys;[importlib.import_module(m) for m in ['pydantic','datasets','PIL','weasyprint','faker']];print('all Phase 0 packages import OK (python', sys.version.split()[0]+')')"

.PHONY: weasyprint
weasyprint:
	@$(RUN) -c "import os,weasyprint;weasyprint.HTML(string='<h1>WeasyPrint OK</h1>').write_pdf('/tmp/_wp_smoke.pdf');print('rendered bytes:',os.path.getsize('/tmp/_wp_smoke.pdf'))"

.PHONY: sample-images
sample-images:
	$(RUN) data/scripts/sample_images.py

.PHONY: policies
policies:
	$(RUN) data/scripts/generate_policies.py

.PHONY: seed-db
seed-db:
	$(RUN) data/scripts/generate_seed_data.py

.PHONY: claims
claims:
	$(RUN) data/scripts/generate_claims.py

.PHONY: validate
validate:
	$(RUN) data/scripts/validate_dataset.py

.PHONY: test
test:
	$(RUN) -m pytest

# ---------------------------------------------------------------------------
# Phase 1 — Terraform, AWS verification and local Docker Compose
# ---------------------------------------------------------------------------

TF_DIR := infra/terraform

.PHONY: tf-init
tf-init:
	terraform -chdir=$(TF_DIR) init

.PHONY: tf-plan
tf-plan:
	terraform -chdir=$(TF_DIR) plan

.PHONY: tf-apply
tf-apply:
	terraform -chdir=$(TF_DIR) apply -auto-approve

.PHONY: tf-destroy
tf-destroy:
	terraform -chdir=$(TF_DIR) destroy -auto-approve

.PHONY: phase1-upload
phase1-upload:
	$(RUN) scripts/upload_phase0_to_s3.py

.PHONY: phase1-verify
phase1-verify:
	$(RUN) scripts/aws_preflight.py
	$(RUN) scripts/upload_phase0_to_s3.py --verify
	$(RUN) scripts/test_guardrail.py
	$(RUN) scripts/test_bedrock_models.py
	$(RUN) scripts/test_dynamodb_saver.py

.PHONY: compose-up
compose-up:
	docker compose up -d --build

.PHONY: compose-down
compose-down:
	docker compose down
