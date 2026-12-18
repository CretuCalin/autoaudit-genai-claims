# Seed tables — shared mock enterprise data (Phase 0, Step 4)

Deterministic, synthetic tables that every later step reads from one place: Step 5 builds the
repair estimates from them, Step 6 validates against them, and the Phase 2 / Phase 3 services
(historical-claim retrieval and the policy, claims and parts-pricing MCP servers) serve them.

| File | Contents |
| --- | --- |
| `policies_db.json` | 20 policy schedules and vehicles, the 3 products, the settlement terms and the 4 endorsements |
| `parts_catalog.json` | The 26 Annex A part codes with reference prices, labour operations, hours, rates and paint allowances |
| `repair_shops.json` | 12 authorised repair shops and the 4 repair categories of Annex B |
| `historical_claims.json` | 90 closed claims, one per historical archive image, plus the recycled-photo reference |

Unlike the policy PDFs these files are **committed**: they are synthetic, small and used directly
by the tests. The settlement rules the tables encode are implemented by the rule
helpers in `data/scripts/generate_seed_data.py` and checked by `tests/test_seed_data.py`.

## Regenerate

```bash
make seed-db
# or:
uv run --env-file .env python data/scripts/generate_seed_data.py
```

`historical_claims.json` is derived from the local image manifest `data/raw/image_manifest.csv`,
which is git-ignored; run `make sample-images` once first. The other three files need only the
repository. On a fresh clone the committed files are already current, so regeneration is only
needed after changing `data/scripts/generate_seed_data.py` (or Annex A of `generate_policies.py`).

Every run writes byte-identical files. `tests/test_seed_data.py` regenerates into a temporary
directory and fails if a committed file differs, so run `make seed-db` after any generator change.

## Conventions

- **Schema**: every file carries `schema_version` (`1.0`). The record tables (`policies`, `parts`,
  `shops`, `claims`) are sorted by their ID; the small registries (`products`, `endorsements`,
  `operations`, `rate_card`, `repair_categories`) keep the order of the policy wording. Keys
  follow the order of the Pydantic models in the generator. Unknown fields are rejected.
- **Dates**: ISO `YYYY-MM-DD`. The portfolio snapshot is 2026-07-01: `status` is the status on
  that date, and all historical claims are dated before it.
- **Money**: whole EUR, VAT-exclusive (`vat_rate: 0.21` is stated once in
  `parts_catalog.json`). Consumers add VAT exactly once; nothing in these files includes it.
- **Labour**: hours are multiples of `0.5` and every hourly rate is an even number, so a labour
  line is always a whole-euro amount.
- **Identifiers**: `POL-CASCO-STD-101` (policy), `PH-SYN-0001` (policyholder), `BODY-01` (part),
  `OP-PANEL-REPLACE` (operation), `SHOP-BUC-07` (shop), `HCL-2026-0001` (historical claim).
  VINs are synthetic (`WMI` + `ZZZ9XZ` + serial) and names, companies and shops are invented.
- **No PII**: no CNP, IBAN, telephone or address data. Step 5's adversarial estimates carry their
  own PII samples.

## Settlement conventions

These mirror the policy wording in `data/policies/` (edition 2026-01); the PDFs govern.

- **Vehicle age (Art. 7.3)**: `incident_year − first_registration_year`. When the difference is
  greater than 4, a covered repair uses certified aftermarket parts at `aftermarket_price_eur`
  unless the policy has `END-OEM-01`; otherwise `oem_price_eur` applies. A difference of exactly 4
  is not "older than 4 years".
- **Deductible (Art. 4.2)**: the product default (`CASCO-STD-2026` €150, `CASCO-PRM-2026` €0),
  replaced by `deductible_override_eur` when it is not null. `END-ZERO-01` reduces it to €0.
- **Young-driver co-payment (Art. 4.3)**: 20 % of the indemnity that remains after the deductible
  when the driver is under 25 in completed years on the incident date, unless the policy has
  `END-YD-01`. No co-payment applies when `driver_birth_date` is null.
- **Glass (Art. 4.4)**: no deductible, capped at €800 per claim or €1,200 with `END-GLS-01`, which
  also extends the benefit to quarter/sunroof glass (`GLA-04`).
- **Ceiling and total loss (Art. 5.2–5.4)**: straight-through approval only when the net indemnity
  is strictly below €1,500; a repair cost of 75 % of `insured_value_eur` or more is a total loss.
- **Endorsements (Annex C)**: an endorsement has effect only when it is listed in the policy's
  `endorsements`. The RCA product cannot be endorsed.

The rule helpers in `data/scripts/generate_seed_data.py` implement these rules;
`tests/test_seed_data.py` verifies them with worked examples.

## Schemas

**`policies_db.json`** — `products[]` (code, wording file, default deductible and clause, glass cap,
RCA liability limits), `settlement_terms` (the wording's numbers, mirrored for convenience — the
PDFs govern), `endorsements[]` (code, clause modified, effect) and `policies[]`:

`policy_id`, `product_code`, `status`, `valid_from`, `valid_to`, `policyholder_id`,
`policyholder_type`, `policyholder_name`, `vin`, `plate`, `make`, `model`,
`first_registration_date`, `driver_birth_date` (null when no driver is identified),
`insured_value_eur` (null for RCA), `deductible_override_eur` (null unless the schedule overrides
the product default), `endorsements[]`.

**`parts_catalog.json`** — `rate_card[]` (`category`, `hourly_rate_eur`), `operations[]`
(`operation_code`, `rate_category`) and `parts[]`:

`part_code`, `category`, `name` (canonical `snake_case`), `display_name`, `name_ro`, `aliases[]`
(extra lookup keys, unique across the catalogue), `item_kind`, `oem_price_eur`,
`aftermarket_price_eur`, `flat_price_eur`, `typical_estimate_line`, `operations[]`
(`operation_code`, `hours`, `paint_material_eur`).

`item_kind` decides the pricing shape: a `part` has OEM and aftermarket prices (aftermarket is
always cheaper); a `kit` has a single `flat_price_eur` and no labour; a `service` has no price and
is billed as `hours × rate`.

**`repair_shops.json`** — `repair_categories[]` and `shops[]` (`shop_id`, `name`, `city`,
`authorised_categories[]`, `status`, `authorised_since`, `status_note`).

**`historical_claims.json`** — `damage_class_to_repair_category`, `recycled_reference` and
`claims[]` (`claim_id`, `policy_id`, `shop_id`, `incident_date`, `outcome`, `flags`,
`incident_summary`, `image`). `image` holds `image_id`, `path`, `sha256`, `width`, `height`,
`damage_class` and `bounding_boxes` (`[x, y, w, h]` in pixels of the saved image).

## Validation

`make test` checks the committed files against the Pydantic contract in the generator and enforces
the cross-file rules: unique identifiers, closed vocabularies, the 26 Annex A codes, policy periods
and status, scenario coverage for Step 5, catalogue prices and hours, and that every historical
claim resolves to a CASCO policy in force on its incident date and to a shop authorised for its
damage category. Checks that need the raw image corpus (image existence, SHA-256, agreement with
the manifest) run only when `data/raw/` is present.
