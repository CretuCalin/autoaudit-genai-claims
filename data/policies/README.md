# Policy PDF corpus (generated — not committed)

This directory holds the three generic product terms & conditions PDFs that form the
Phase 2 hybrid dense + BM25 RAG corpus. They are **generated artifacts** and are
git-ignored (`data/policies/*.pdf`); only this README and `.gitkeep` are tracked.

## Regenerate

```bash
make policies
# or:
uv run --env-file .env python data/scripts/generate_policies.py
```

On macOS the `--env-file .env` wrapper supplies the DYLD paths WeasyPrint needs
(see `.env.example` and `make check-env`).

Output (written by `data/scripts/generate_policies.py`):

| File | Product code |
| --- | --- |
| `CASCO_Standard_2026.pdf` | `CASCO-STD-2026` |
| `CASCO_Premium_2026.pdf` | `CASCO-PRM-2026` |
| `RCA_Mandatory_2026.pdf` | `RCA-MAN-2026` |

- **CI / fresh clones:** run `make policies` before `pytest tests/test_policies.py`
  and before Phase 2 ingestion — the tests and the RAG pipeline expect the PDFs
  to exist at the paths above.
- **Reproducibility:** the generator is deterministic (fixed edition `2026-01`,
  effective `2026-01-01`, no clock or RNG); consecutive runs produce byte-identical
  files. Regenerate after any change to the generator and verify with the tests.
- **Do not hand-edit the PDFs.** Edit `data/scripts/generate_policies.py` instead;
  its `verify_pdf` step asserts the frozen clause registry, key numbers, the verbatim
  settlement formula, Romanian diacritics and the Step 3 review regression guards.

Spec: `docs/phase0-step3-handoff.md` (§2 note: the PDFs are generated, not committed —
this supersedes the earlier "meant to be committed" remark).
