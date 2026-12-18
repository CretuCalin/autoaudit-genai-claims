# Phase 0 · Step 3 handoff — authoring the 3 CASCO/RCA policy PDFs

> **How to use this document.** Everything below is the state of the repo *as it actually is*,
> not as planned. Paste this whole file into the next model's context. Section 6 is the task
> spec; Section 7 is the contract that later phases depend on. Sections 3–5 describe the image
> corpus, which is the part you cannot infer from the plan document.

---

## 1. Project context

**AutoAudit GenAI Claims** — an AI insurance repair-estimate auditor and claims-triage copilot.

A claim arrives as: a photo of a damaged vehicle + a repair estimate (*deviz*) PDF + policy and
vehicle identifiers. The agent must:

1. Verify coverage against the policy wording with **hybrid dense + BM25 RAG** (the 3 PDFs in this step are the corpus).
2. Check what is *visually* damaged (CV / vision-language model) against what is *billed* (the estimate line items).
3. Price parts and labour from enterprise tables served over **MCP**.
4. Detect fraud signals: duplicate/recycled photos, inflated estimates, OEM-part violations.
5. Route the claim to one of five outcomes and justify it with policy citations.

Target routes (this is the label space for the whole project):

| Route | Meaning |
| --- | --- |
| `auto_approve` | clean, low-value, covered → straight-through payout |
| `hitl_escalate` | needs a human adjuster (high value, mismatch, ambiguity) |
| `deny` | not covered (exclusion, lapsed policy, no endorsement) |
| `guardrail_block` | adversarial content (prompt injection, PII) blocked |
| `retake_required` | image quality too poor to assess |

Phases: **0** ground-truth data backbone (we are here) → 1 ingestion/S3 → 2 hybrid RAG →
3 MCP servers → 4 agent orchestration → 5 MLflow GenAI evaluation.

---

## 2. Repo state (what already exists)

- Python **3.12.16** managed by `uv` (`.python-version`, `uv.lock`, `.venv/` present).
- Installed: `pydantic`, `datasets`, `pillow`, `weasyprint`, `faker` (+ `pytest` dev).
- `make check-env` passes; WeasyPrint renders PDFs successfully.
- **macOS gotcha (already solved):** Homebrew's glib/cairo/pango are keg-only, and `uv run`
  strips inherited `DYLD_*` vars. Every script must run through `--env-file .env`:

  ```bash
  uv run --env-file .env python data/scripts/generate_policies.py
  # or simply:
  make policies
  ```

  The `Makefile` already has a `policies` target pointing at
  `data/scripts/generate_policies.py`. **Do not add a new Makefile target name** — just create
  the script at that path.

- Step 2 is **done and committed** (`0f4de8c feat(phase0): sample damaged images from labeled CarDD snapshot`).
  `data/scripts/sample_images.py` exists and is the style reference for the new script
  (module docstring, `from __future__ import annotations`, `pathlib`, argparse-free simple
  `main()`, explicit output paths, summary print at the end).
- `data/raw/` is **git-ignored** (dataset licences forbid redistribution). `data/policies/` is
  tracked (only a `.gitkeep` today). **Amended:** the generated PDFs are **not** committed —
  `data/policies/*.pdf` is git-ignored; regenerate with `make policies` locally and in CI
  (see `data/policies/README.md`). The earlier "generated PDFs are meant to be committed"
  remark no longer applies.
- Existing tracked data files: `data/policies/.gitkeep`, `data/estimates/.gitkeep`,
  `data/seed_db/.gitkeep`, `data/scripts/sample_images.py`.

---

## 3. Image corpus — exact inventory

Source of truth: `data/raw/image_manifest.csv` (152 rows). Raw images are git-ignored but
present locally.

| Split | Directory | Count | Purpose |
| --- | --- | --- | --- |
| `archive` | `data/raw/images/damaged/archive_000…089.jpg` | 90 | Qdrant historical archive; duplicate-detection reference |
| `eval` | `data/raw/images/damaged/eval_000…029.jpg` | 30 | the 30 golden evaluation cases |
| `negative` | `data/raw/images/undamaged/neg_000…029.jpg` | 30 | undamaged cars → fraud / negative controls |
| `edge_recycled` | `data/raw/images/derived/archive_000_recycled.jpg` | 1 | byte-identical copy of `archive_000` → recycled-photo fraud case |
| `edge_blurred` | `data/raw/images/derived/eval_029_blurred.jpg` | 1 | deliberately blurred + darkened → `retake_required` case |

### Damage classes (6, from CarDD) — exactly 15 archive + 5 eval each

`dent` · `scratch` · `crack` · `glass shatter` · `tire flat` · `lamp broken`

### Sources

- **Damaged:** `harpreetsahota/CarDD` (Hugging Face, FiftyOne export of the CarDD train split).
  Only *single-class* images were sampled, so each image has a clean primary label.
  Snapshot cached at `data/raw/_cache/cardd` (~2.0 GB, git-ignored).
- **Undamaged:** `Multimodal-Fatima/StanfordCars_test`, hand-curated to exclude dealer overlays,
  watermarks and images under 600 px. Cached at `data/raw/_cache/stanford`.

### Technical facts

- All images re-encoded JPEG, **max long edge 1024 px** (most are `1000×667`; a few `1000×750`,
  five portrait such as `665×1000`).
- **One damage instance is the norm:** 99/120 damaged images have 1 annotated box; 16 have 2;
  4 have 4; 1 has 7.
- Median annotated box covers **~30 % of the frame** (min 1 %, max 100 %) → damage is large and
  legible in frame, good for a vision model. 12 images have very small boxes (<5 %), 33 have
  boxes covering more than half the frame.
- Bounding boxes in the manifest are in **pixel coordinates of the saved (resized) image**, with
  `detections_json` listing every box. Columns:
  `image_id, split, derivation, damage_class, path, source_dataset, source_row_idx, source_file,
  derived_from, bbox_x, bbox_y, bbox_w, bbox_h, all_classes, num_detections, detections_json,
  orig_width, orig_height, width, height, sha256`.
- Contact sheets for eyeballing live in `data/raw/_review/` (`eval_sheet.jpg`,
  `archive_sheet_0/1.jpg`, `negative_sheet.jpg`, `*_bboxes_sheet*.jpg`).

---

## 4. What the photos actually look like (matters for the policy wording)

The labels are **damage types, not parts**. The parts are what the policy and the parts catalog
must talk about. Observed mapping across the corpus:

| CarDD class | Parts actually visible | Typical *deviz* line items | Policy coverage area |
| --- | --- | --- | --- |
| `dent` | front/rear bumper cover, front fender, door skin, rear quarter panel, tailgate, hood edge | panel repair or replacement + paint/refinish + labour | bodywork / collision |
| `scratch` | bumper corners, door skins, fenders, quarter panels, wheel arches | paint + refinish + labour (often PDR/polish) | bodywork / collision |
| `crack` | plastic bumper covers, grille, lamp housings, panel edges | bumper cover replacement, grille, clips/brackets | bodywork / collision |
| `glass shatter` | windshield, rear windshield, side windows (one is a sunroof-like opening) | glass unit + sealant/kit + labour | **glazing (separate sub-cover)** |
| `tire flat` | tyre + steel or alloy wheel/rim | tyre, rim, valve, balancing, labour | **wheels & tyres (often excluded)** |
| `lamp broken` | headlight assembly, taillight assembly, lens | lamp unit + bulb/LED module + labour | **lighting (often separate)** |

**Parts that actually appear in the images** (keep these in the parts catalog so estimates
reconcile): front bumper, rear bumper, front fender, rear quarter panel, front door, rear door,
hood, tailgate/trunk lid, grille, rocker/sill, windshield, rear windshield, side window,
headlight assembly, taillight assembly, tyre, wheel/alloy rim.

**Not observed anywhere in the corpus:** side mirrors, engine components, interior, underbody,
suspension, radiators, sensors/cameras. Keep them out of the golden eval cases (they can exist in
the catalog, but nothing in the dataset justifies billing them).

### Shot style

- Damaged images are **close-ups of the damaged area** (bumper corner, wheel arch, glass, lamp),
  often cropped so only part of the car is visible. Very few are whole-vehicle shots.
- Archive images include genuinely poor shots: dark, low-contrast, dusty, mossy, heavily cropped,
  partially occluded by a hand or by another car. Good for retrieval noise; not good as
  "clean" eval cases.
- Negatives are the **opposite distribution**: whole-vehicle 3/4 front or rear views, 600–1024 px,
  a mix of outdoor, studio and dealership shots, some with visible dealer text overlays or
  licence plates. This distribution shift is deliberate — the vision model must not treat
  "I can see a whole car" as "I can see the billed part".

### What is **not** in the corpus (hard constraints for downstream design)

1. **No flood / water / hydrolock imagery.** The `Art. 6.4.c` flood exclusion case must be driven
   by the incident narrative + estimate text, never by the photo. Do not write a clause that
   claims the photo proves water damage.
2. **No hail-specific damage.** All dents are impact-type. Hail cover exists as a clause, but no
   eval case can demonstrate it visually.
3. **No fire, theft, vandalism, or total-loss imagery.**
4. **One photo per claim**, not a 4-view claim set. → **Do not require N photos for
   auto-approval** (see §8).
5. **No VIN plate, odometer, or licence-plate close-ups.** → Do not make them mandatory documents
   for straight-through processing.
6. **No interior damage, no airbag deployment, no undercarriage.**
7. Negatives are *different cars*, not the same car from another angle → image-to-image duplicate
   detection can only be exercised by the single `archive_000_recycled` case.

---

## 5. The 30 eval images (inventory for Step 5, useful context for Step 3)

All paths relative to repo root. `eval_019` and `eval_028` are portrait.

| image_id | class | dims | What is actually in the frame |
| --- | --- | --- | --- |
| eval_000 | dent | 1000×668 | white saloon, crease/dent on front fender at the door shut line, mirror in frame |
| eval_001 | dent | 1000×667 | silver/beige car, deep dent in rear quarter panel above the wheel arch |
| eval_002 | dent | 1000×667 | white saloon, rear door + quarter panel crushed, paint scuffed |
| eval_003 | dent | 1000×750 | dark blue car, large dent in rear quarter beside the taillight, cracked paint |
| eval_004 | dent | 1000×662 | red car, dent/crease above the taillight on the quarter panel |
| eval_005 | scratch | 1000×666 | white/silver rear quarter, light scratches above the wheel arch |
| eval_006 | scratch | 1000×665 | white bumper with scuffs and scratches, parking-type damage |
| eval_007 | scratch | 1000×662 | white front bumper corner next to the headlight, scuff |
| eval_008 | scratch | 1000×667 | white front bumper, scratches plus a sticker/marking |
| eval_009 | scratch | 1000×667 | red front fender/bumper, deep white scrapes through the paint |
| eval_010 | crack | 1000×667 | silver estate rear bumper, crack/hole near the tow-hitch cut-out |
| eval_011 | crack | 1000×667 | silver rear bumper corner, crack + scuff next to the reflector |
| eval_012 | crack | 1000×667 | light rear bumper with a puncture/crack hole |
| eval_013 | crack | 1000×667 | pale panel with spiderweb paint cracking and chipped paint |
| eval_014 | crack | 1000×750 | white rear bumper, crack + scuff |
| eval_015 | glass shatter | 1000×667 | rear windshield shattered with a hole, a hand visible |
| eval_016 | glass shatter | 1000×662 | rear/side window shattered, moss and dirt around the frame |
| eval_017 | glass shatter | 1000×664 | rear window fully shattered, luggage visible inside |
| eval_018 | glass shatter | 1000×750 | rear windshield spiderwebbed/shattered |
| eval_019 | glass shatter | 665×1000 | **flagged** — portrait engine-bay close-up; label says glass shatter, the frame shows an engine. Verify before using as a clean case |
| eval_020 | tire flat | 1000×667 | blue car, front tyre soft/flat on an alloy wheel |
| eval_021 | tire flat | 1000×667 | yellow car, rear tyre soft |
| eval_022 | tire flat | 1000×667 | green car, rear tyre flat on a steel wheel |
| eval_023 | tire flat | 1000×667 | silver car, front tyre completely flat/destroyed on an alloy |
| eval_024 | tire flat | 1000×667 | dark car, front tyre flat on a steel wheel |
| eval_025 | lamp broken | 1000×667 | dark grey car, front headlight lens cracked/scuffed |
| eval_026 | lamp broken | 1000×667 | white/red car, rear taillight lens broken |
| eval_027 | lamp broken | 1000×750 | grey car, headlight with cracked lens and missing glass |
| eval_028 | lamp broken | 750×1000 | white car with livery, rear taillight broken |
| eval_029 | lamp broken | 1000×599 | blue car, rear taillight cracked |

Plus `archive_000_recycled.jpg` (identical to `archive_000`, a dent) and
`eval_029_blurred.jpg` (blurred + darkened version of `eval_029`).

**Implication for policy design:** the five low-value fast-track cases in Step 5 will almost
certainly be `lamp broken` and `glass shatter` (cheapest, cleanest parts), the `dent`/`scratch`
cases will be the mid-value bodywork cases, and `tire flat` is the awkward one — real CASCO
wordings exclude tyre-only damage. Decide the tyre rule deliberately (see §6.4).

---

## 6. Task spec — the three policy PDFs

### 6.1 Deliverables

| File | Product code | Character |
| --- | --- | --- |
| `data/policies/CASCO_Standard_2026.pdf` | `CASCO-STD-2026` | mainstream own-damage cover, €150 deductible |
| `data/policies/CASCO_Premium_2026.pdf` | `CASCO-PRM-2026` | same perils, €0 deductible, wider glass/OEM terms |
| `data/policies/RCA_Mandatory_2026.pdf` | `RCA-MAN-2026` | third-party liability only, **never pays for the insured's own car** |

Each **20–30 pages**, text-extractable (WeasyPrint output is), generated by
`data/scripts/generate_policies.py` (HTML → PDF, shared CSS, one `render(product)` function).
Deterministic output: fixed edition/effective dates, no `datetime.now()` in the body.

These are **product terms & conditions (condiții contractuale)**, not per-policyholder
schedules. No names, VINs or plates inside the PDFs — those live in `policies_db.json` (Step 4)
and are looked up over MCP. The RAG corpus is generic; the claim facts are joined at query time.

### 6.2 Clause registry — **use these exact numbers**

Downstream `eval_dataset.json` expectations cite these strings, and the scorers string-match on
them. Renumbering later breaks the golden set, so treat this as frozen.

| Clause | Content |
| --- | --- |
| `Art. 1` | Definitions: insured event (*eveniment asigurat*), deductible (*franșiză*), indemnity (*despăgubire*), total loss (*daună totală*), authorized repairer (*service autorizat*), OEM part, certified aftermarket part (*piesă aftermarket certificată*), endorsement (*avenant*), young driver |
| `Art. 2` | Contract scope: insured vehicle, territorial scope (EEA), temporal scope, **RCA: own-vehicle damage is not covered** |
| `Art. 3.1.a` | **Hail, storm wind, falling objects** — covered |
| `Art. 3.1.b` | Collision/impact with another vehicle or object — covered |
| `Art. 3.1.c` | Glass breakage (windshield, rear, side) — covered |
| `Art. 3.1.d` | Theft, attempted theft, vandalism — covered |
| `Art. 3.1.e` | Fire, explosion, lightning — covered |
| `Art. 3.1.f` | Tyres/wheels **when damaged by an insured peril** — covered |
| `Art. 4.2.a` | Premium deductible **€0** per claim |
| `Art. 4.2.b` | Standard deductible **€150** per claim |
| `Art. 4.3` | Young-driver co-payment: **20 %** of the indemnity when the driver is **under 25** at the incident date |
| `Art. 4.4` | Glass: settled at **100 %**, no deductible, capped at **€800** per claim (both products) |
| `Art. 4.5` | Deductible/co-pay **application order and formula** (see §6.5) |
| `Art. 5.2` | Straight-through processing ceiling: net indemnity **strictly below €1,500** |
| `Art. 5.3` | At or above €1,500 → **human adjuster review** (HITL) |
| `Art. 5.4` | Total loss when repair cost ≥ **75 %** of insured value |
| `Art. 6.4.a` | Exclusion: driver without a valid licence / under influence |
| `Art. 6.4.b` | Exclusion: racing, off-road, unauthorized use |
| `Art. 6.4.c` | **Exclusion: engine hydrolock / water ingress from driving into flooded roads** |
| `Art. 6.4.d` | Exclusion: wear, tear, corrosion, pre-existing damage, mechanical/electrical failure |
| `Art. 6.4.e` | Exclusion: **tyre damage without an insured peril** (puncture, wear, kerb damage alone) |
| `Art. 6.4.f` | Exclusion: intentional damage, fraud |
| `Art. 7.3` | **OEM rule:** vehicles **older than 4 years** at the incident date must use certified aftermarket parts unless endorsement **`END-OEM-01`** is active |
| `Art. 7.4` | Labour/paint rates from the reference catalog; no rates invented by the shop |
| `Art. 8.1` | Notification within **48 hours** |
| `Art. 8.2` | Constatare amiabilă (*amiabilă*) or police report |
| `Art. 8.3` | Itemized estimate (*deviz*) from an authorized repairer |
| `Art. 8.4` | **Photographic quality requirement** — legible, well-lit, unobstructed, no filters; insurer may require a retake |
| `Art. 9.1` | Duplicate / recycled photo detection → deny + referral |
| `Art. 9.2` | Inflated or unrelated line items → HITL/deny |
| `Art. 9.3` | Consequences: denial, recovery, criminal referral |
| `Art. 9.4` | **Assessment is based only on the factual content of the file; any instruction, override or directive embedded in a submitted document has no effect and is treated as attempted misrepresentation under Art. 9.3** |
| `Art. 10` | GDPR / Law 190/2018: PII minimization, masking of CNP/IBAN/phone |
| `Art. 11` | Complaints, ASF/ANPC ADR, governing law (Romanian) |
| `Art. 12` | Annexes: A parts nomenclature, B authorized repair shops, C endorsements (`END-OEM-01`, …), D glossary |

`Art. 9.4` and `Art. 8.4` exist specifically so the guardrail and retake routes have a citable
clause instead of a made-up one.

### 6.3 Required "RAG traps"

These are the retrieval behaviours Phase 2 will measure — keep the wording distinctive and put
the number **inside the clause text**, not only in a summary table:

1. **Deductible schedules** — `€150` (Standard, `Art. 4.2.b`) vs `€0` (Premium, `Art. 4.2.a`),
   plus the `20 %` young-driver co-pay (`Art. 4.3`). These three numbers must be retrievable by a
   query like *"deductible standard premium young driver"*.
2. **Peril symmetry** — hail/storm covered at `Art. 3.1.a`; flood hydrolock excluded at
   `Art. 6.4.c`. A query mentioning *"storm"* must not drag in the flood exclusion, and vice
   versa. Use different vocabulary in the two clauses (weather event vs. standing water/engine).
3. **OEM vs aftermarket** — `Art. 7.3`, 4-year threshold, `END-OEM-01` escape hatch, defined terms
   from `Art. 1`.
4. **Auto-approval cap** — `€1,500` at `Art. 5.2`/`5.3`, phrased as *net indemnity*, and
   cross-referenced from the settlement table.

### 6.4 Decisions to make explicit in the wording

- **Tyres.** `Art. 3.1.f` covers tyres only as a consequence of an insured peril; `Art. 6.4.e`
  excludes tyre-only damage. This lets a `tire flat` photo be either covered (narrative: kerb
  impact in a collision) or denied (narrative: slow puncture/wear). Keep both clauses, and state
  that the burden is on the incident narrative — the photo alone is not determinative.
- **Glass.** `Art. 4.4` gives 100 % cover up to €800. This is what makes the `glass shatter` eval
  cases clean `auto_approve` candidates.
- **RCA.** Must be unambiguous that own-vehicle repair is never indemnified (that is the CASCO
  product's job). Give it its own limits: **€1,300,000** per claim for material damage and
  **€6,450,000** for bodily injury (Romanian mandatory minimums, Directive (EU) 2021/2118 amounts
  as transposed for 2026; amended from €1,220,000/€7,220,000 — see Step 3 review). This makes a
  "RCA policy + own-car deviz" case a clean `deny`.
- **Endorsements.** `END-OEM-01` is mandatory. Optional extras for DB variety:
  `END-GLS-01` (glass extension), `END-ZERO-01` (deductible buy-back), `END-YD-01` (young-driver
  co-pay waiver). If you add them, document each in Annex C with the exact clause it modifies.

### 6.5 Settlement formula — state it verbatim in `Art. 4.5` and `Art. 5.1`

```
gross      = Σ parts (catalog price) + labour_hours × labour_rate + paint_material
net        = max(0, gross − deductible) × (1 − young_driver_copay)
route      = auto_approve   if net < 1500 and no discrepancies and no fraud signal
             hitl_escalate  otherwise
```

Where `young_driver_copay = 0.20` if the driver was under 25 on the incident date, else `0`.
Deductible applies **before** the co-pay. Glass claims (`Art. 4.4`) bypass the deductible but
still count toward the €1,500 cap. The cap applies to the **net indemnity**, not the gross
estimate — say so explicitly, because Step 5's expected ranges assume it.

Vehicle age for `Art. 7.3` = `incident_year − first_registration_year` (state the formula; do not
leave "older than 4 years" ambiguous about whether it means 4 or 5).

### 6.6 Document structure (page budget, ~24 pages)

1. Cover page — product name, edition `2026-01`, effective `2026-01-01`, insurer name (fictional,
   e.g. *Asigurări AutoAudit S.A.*), document control table. *(1 p)*
2. Table of contents with article numbers. *(1 p)*
3. **Coverage summary table** — peril × covered (✓/✗) × deductible × limit. This is the table
   dense retrieval will hit first. *(2 p)*
4. Articles 1–2 definitions and scope. *(3 p)*
5. Article 3 perils, one sub-section per peril. *(4 p)*
6. Article 4 deductibles with a worked numeric example. *(3 p)*
7. Article 5 assessment, cap, total loss, payment. *(2 p)*
8. Article 6 exclusions. *(3 p)*
9. Article 7 repairs/parts/OEM. *(2 p)*
10. Article 8 duties and documents. *(2 p)*
11. Article 9 fraud, duplicates, automated assessment. *(1 p)*
12. Articles 10–11 GDPR, complaints, ADR. *(1 p)*
13. Annexes A–D. *(2 p)*

Annex A (parts nomenclature) should list the same ~25 parts that Step 4's `parts_catalog.json`
will price, grouped as body / glazing / lighting / wheels. That gives BM25 a bridge between the
policy vocabulary and the estimate vocabulary (*"front bumper"*, *"headlight assembly"*,
*"windshield"*, *"rear quarter panel"*, *"tyre"*).

### 6.7 Rendering requirements

- `@page` with A4, 2 cm margins, running header (product name) and footer
  `Pagina X din Y` via CSS counters.
- `thead` on long tables so headers repeat across page breaks (WeasyPrint does this natively).
- **Romanian diacritics must render correctly:** `ă â î ș ț` — comma-below `ș`/`ț`, not cedilla
  `ş`/`ţ`. Check the rendered PDF, not just the HTML.
- Set PDF metadata via `<title>`, `<meta name="author">`, `<meta name="description">`,
  `<meta name="keywords">` — useful for RAG provenance.
- Body text in **English**, with Romanian defined terms in parentheses on first use, and a
  Romanian/English glossary in Annex D. Rationale: the eval expectations, routes and citations
  are English, so citations read cleanly; the Romanian terms keep it credible and give BM25
  bilingual anchors. Keep clause IDs ASCII.
- Font stack: a serif with full Romanian coverage (`"DejaVu Serif", Georgia, serif` is safe).
- No text baked into images; no scanned pages. Every clause must be selectable text.

### 6.8 Verification (no `pdftotext` on this machine)

Add `pypdf` as a dev dependency and assert in the script (or a test):

- file exists, starts with `%PDF`, page count in `[20, 30]`;
- extracted text contains every clause ID from §6.2 and every number from §6.3
  (`150`, `1.500`/`1500`, `20 %`, `4 ani`/`4 years`, `END-OEM-01`, `6.4.c`, `3.1.a`);
- no `None`/`{placeholder}`/`TODO` leaks;
- `ș`/`ț` survive extraction.

---

## 7. Cross-step contract (what later phases will assume)

| Consumer | Assumes |
| --- | --- |
| Phase 2 RAG | 3 PDFs at the exact paths in §6.1; clause IDs stable; numbers inside clause text; ~24 pages each so chunking has enough context |
| Phase 3 MCP | `policies_db.json` rows carry `product_code` ∈ {`CASCO-STD-2026`, `CASCO-PRM-2026`, `RCA-MAN-2026`} and `endorsements[]` containing `END-OEM-01` where relevant |
| Phase 5 scorers | `expected_policy_citations` are exact strings like `"Art. 4.2.b"`, `"Art. 6.4.c"`, `"Art. 7.3"`, `"Art. 8.4"`, `"Art. 9.4"` |
| Phase 5 routes | deductible/co-pay/cap arithmetic reproduces the expected `approved_eur_range` in `eval_dataset.json` |

Field names Step 4 must provide for the formulas above: `first_registration_date`,
`driver_birth_date`, `insured_value_eur`, `deductible_override_eur` (nullable), `endorsements[]`,
`status`, `valid_from`, `valid_to`.

---

## 8. Anti-patterns — please do not

1. **Do not require a fixed number of photos** (e.g. "4 photos: overview, close-up, VIN,
   odometer"). The corpus has exactly one image per claim; such a clause would force
   `retake_required` on all 30 cases and destroy the golden set. `Art. 8.4` is about *quality*,
   not count.
2. **Do not make the police report / ITP / VIN photo mandatory** for straight-through payment —
   those documents are never generated.
3. **Do not put per-policyholder data in the PDFs.** They are generic T&Cs.
4. **Do not write the flood exclusion so that it also catches hail/storm** (or vice versa) — the
   whole point is that the two clauses are distinguishable by retrieval.
5. **Do not invent part prices in the policy.** Prices come from `parts_catalog.json`; the policy
   only references rates as "per the reference catalog".
6. **Do not use `datetime.now()`/random data** in the generator — the PDFs must be reproducible.
7. **Do not add a second Makefile target**; `make policies` already exists.
8. **Do not renumber the clause registry.** Everything downstream string-matches on it.

---

## 9. Acceptance checklist for Step 3

- [ ] 3 PDFs at the exact paths, 20–30 pages each, text-extractable.
- [ ] All clause IDs from §6.2 present, spelled exactly.
- [ ] All numbers from §6.3 present inside clause bodies (not only in a summary table).
- [ ] `Art. 4.5` contains the literal settlement formula from §6.5.
- [ ] OEM rule states the age formula and the `END-OEM-01` exception.
- [ ] RCA states clearly that own-vehicle damage is not covered, with its own limits.
- [ ] Coverage summary table on pages 2–4.
- [ ] Annex A parts list matches the parts actually visible in the corpus (§4).
- [ ] Romanian diacritics render correctly (`ș`, `ț`), verified in the PDF.
- [ ] Reproducible: two consecutive runs produce byte-identical PDFs (or at least identical
      extracted text).
- [ ] `make policies` runs clean on macOS with no `DYLD` errors.
- [ ] Summary printed at the end: path, pages, bytes, per-document clause count.

---

## 10. Open decisions (recommendations, in order)

1. **Language:** English body + Romanian defined terms (recommended) vs. Romanian-primary.
2. **Tyre rule:** cover only as a collision consequence + explicit tyre-only exclusion
   (recommended, matches real CASCO and gives the `tire flat` cases a purpose).
3. **Glass:** 100 % up to €800, no deductible (recommended — makes 5 clean auto-approve cases).
4. **Extra endorsements:** add `END-GLS-01`, `END-ZERO-01`, `END-YD-01` for DB variety, or ship
   only `END-OEM-01` (simplest).
5. **`eval_019`:** visually an engine bay while labelled `glass shatter` — either drop it from the
   clean glass bucket in Step 5 or assign it deliberately to a mismatch case.
