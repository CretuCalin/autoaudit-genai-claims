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
	@echo "AutoAudit Phase 0 targets:"
	@echo "  make sync            Install/upgrade deps into .venv (uv sync)"
	@echo "  make check-env       Verify all Phase 0 packages import"
	@echo "  make weasyprint      Render a tiny test PDF to confirm WeasyPrint works"
	@echo "  make sample-images   Run data/scripts/sample_images.py (Phase 0 Step 2)"
	@echo "  make policies        Run data/scripts/generate_policies.py (Step 3)"
	@echo "  make seed-db         Run data/scripts/generate_seed_data.py (Step 4)"
	@echo "  make claims          Run data/scripts/generate_claims.py (Step 5)"
	@echo "  make validate        Run data/scripts/validate_dataset.py (Step 6)"
	@echo "  make test            Run pytest"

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
