"""Checks for the Phase 0 Step 4 shared mock enterprise seed tables.

The committed JSON under data/seed_db/ is validated against the generator's
Pydantic contract, cross-checked against the policy wording and - where the
git-ignored image corpus is present - against data/raw/image_manifest.csv.
Checks that need the raw corpus are skipped on a fresh clone.
"""

from __future__ import annotations

import ast
import hashlib
import json
import re
import sys
from collections import Counter
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SEED_DIR = ROOT / "data" / "seed_db"
MANIFEST = ROOT / "data" / "raw" / "image_manifest.csv"
POLICY_GENERATOR = ROOT / "data" / "scripts" / "generate_policies.py"

sys.path.insert(0, str(ROOT / "data" / "scripts"))
import generate_seed_data as gsd  # noqa: E402

# Step 5 claims are dated in the second half of 2026; the policy fixtures are
# evaluated on this date.
REFERENCE_INCIDENT = date(2026, 10, 12)
CENT = Decimal("0.01")
PANEL_REPLACE_REFINISH = ["OP-PANEL-REPLACE", "OP-REFINISH"]
DOCUMENTS = {
    "policies_db.json": "policies",
    "parts_catalog.json": "parts",
    "repair_shops.json": "shops",
    "historical_claims.json": "claims",
}


@pytest.fixture(scope="module")
def bundle() -> gsd.SeedBundle:
    loaded = gsd.load_seed_dir(SEED_DIR)
    gsd.validate_bundle(loaded)
    return loaded


@pytest.fixture(scope="module")
def manifest_rows() -> list[dict[str, str]]:
    if not MANIFEST.exists():
        pytest.skip("data/raw/image_manifest.csv is git-ignored and not present on this machine")
    return gsd.load_manifest_rows()


def _age(birth: date, on: date) -> int:
    """Age in completed years, written out here independently of the generator."""
    return on.year - birth.year - ((on.month, on.day) < (birth.month, birth.day))


def _vehicle_age(policy: gsd.Policy, incident: date = REFERENCE_INCIDENT) -> int:
    """Art. 7.3: incident_year - first_registration_year."""
    return incident.year - policy.first_registration_date.year


def _is_adult(policy: gsd.Policy) -> bool:
    return policy.driver_birth_date is not None and _age(policy.driver_birth_date, REFERENCE_INCIDENT) >= 25


def _is_active(policy: gsd.Policy) -> bool:
    return policy.status is gsd.PolicyStatus.ACTIVE


def _policy(bundle: gsd.SeedBundle, policy_id: str) -> gsd.Policy:
    return next(p for p in bundle.policies.policies if p.policy_id == policy_id)


# --------------------------------------------------------------------------- #
# Schema, counts, identifiers, vocabularies
# --------------------------------------------------------------------------- #
def test_seed_files_exist_are_canonical_and_validate(bundle: gsd.SeedBundle) -> None:
    for name, attribute in DOCUMENTS.items():
        raw = (SEED_DIR / name).read_bytes()
        text = raw.decode("utf-8")
        assert text.endswith("\n") and not text.endswith("\n\n"), f"{name}: exactly one trailing newline"
        assert text == json.dumps(json.loads(text), indent=2, ensure_ascii=False) + "\n", f"{name}: not canonical JSON"
        assert text == gsd.dump_json(getattr(bundle, attribute)), f"{name}: differs from the schema-ordered dump"
    for document in (bundle.policies, bundle.parts, bundle.shops, bundle.claims):
        assert document.schema_version == "1.0"


def test_exact_record_counts(bundle: gsd.SeedBundle) -> None:
    assert len(bundle.policies.policies) == 20
    assert len(bundle.policies.products) == 3
    assert len(bundle.policies.endorsements) == 4
    assert len(bundle.parts.parts) == 26
    assert len(bundle.parts.rate_card) == 5
    assert {entry.category for entry in bundle.parts.rate_card} == set(gsd.RateCategory)
    assert len(bundle.shops.shops) == 12
    assert len(bundle.shops.repair_categories) == 4
    assert len(bundle.claims.claims) == 90


def test_identifiers_are_unique(bundle: gsd.SeedBundle) -> None:
    policies = bundle.policies.policies
    for field in ("policy_id", "vin", "plate", "policyholder_id"):
        values = [getattr(p, field) for p in policies]
        assert len(set(values)) == len(values) == 20, field
    shop_ids = [s.shop_id for s in bundle.shops.shops]
    assert len(set(shop_ids)) == len(shop_ids)
    claim_ids = [c.claim_id for c in bundle.claims.claims]
    assert len(set(claim_ids)) == len(claim_ids) == 90
    part_codes = [p.part_code for p in bundle.parts.parts]
    assert len(set(part_codes)) == len(part_codes) == 26


def test_vins_and_plates_are_well_formed_synthetic_values(bundle: gsd.SeedBundle) -> None:
    for policy in bundle.policies.policies:
        assert len(policy.vin) == 17 and not set(policy.vin) & set("IOQ")
        assert policy.vin[3:9] == gsd.VIN_FILLER, "the fixed filler keeps the VINs recognisable as synthetic"
        assert re.fullmatch(r"[A-Z]{1,2}\d{3}[A-HJ-NP-Z]{3}", policy.plate)
        assert re.fullmatch(r"PH-SYN-\d{4}", policy.policyholder_id)


def test_closed_vocabularies_are_used(bundle: gsd.SeedBundle) -> None:
    policies = bundle.policies.policies
    assert {p.product_code for p in policies} == set(gsd.ProductCode)
    assert {p.status for p in policies} == set(gsd.PolicyStatus)
    assert {e.code for e in bundle.policies.endorsements} == set(gsd.Endorsement)
    assert {e for p in policies for e in p.endorsements} == set(gsd.Endorsement)
    assert Counter(p.item_kind for p in bundle.parts.parts) == {
        gsd.ItemKind.PART: 23, gsd.ItemKind.KIT: 2, gsd.ItemKind.SERVICE: 1}
    assert {p.category for p in bundle.parts.parts} == set(gsd.PartCategory)
    assert {s.status for s in bundle.shops.shops} == set(gsd.ShopStatus)
    claims = bundle.claims.claims
    assert {c.outcome for c in claims} == set(gsd.ClaimOutcome)
    assert {f for c in claims for f in c.flags} == set(gsd.ClaimFlag)
    assert {c.image.damage_class for c in claims} == set(gsd.DamageClass)


def test_seed_tables_contain_no_pii() -> None:
    """CNP, IBAN and telephone data belong to Step 5's adversarial estimates, not here."""
    text = "".join((SEED_DIR / name).read_text(encoding="utf-8") for name in gsd.SEED_FILES)
    assert not re.search(r"(?<![\w-])\d{13}(?![\w-])", text), "13-digit CNP-like number found"
    assert not re.search(r"(?<![\w-])RO\d{2}[A-Z]{4}[A-Z0-9]{16}(?![\w-])", text), "IBAN found"
    assert not re.search(r"(?<![\w-])(?:\+40|0040|0)\d{8,9}(?![\w-])", text), "telephone number found"


# --------------------------------------------------------------------------- #
# Policies
# --------------------------------------------------------------------------- #
def test_policy_periods_and_status_are_consistent(bundle: gsd.SeedBundle) -> None:
    snapshot = bundle.policies.snapshot_date
    for policy in bundle.policies.policies:
        assert policy.valid_from <= policy.valid_to
        if policy.status is gsd.PolicyStatus.ACTIVE:
            # In force on every 2026 incident date, whatever date Step 5 picks.
            assert policy.valid_from <= date(2026, 1, 1) and policy.valid_to >= date(2026, 12, 31)
            assert gsd.is_in_force(policy, snapshot) and gsd.is_in_force(policy, REFERENCE_INCIDENT)
        else:
            assert policy.valid_to < snapshot < REFERENCE_INCIDENT
            assert not gsd.is_in_force(policy, REFERENCE_INCIDENT), "expired fixture must be expired on a 2026 H2 incident"
    expired = [p.policy_id for p in bundle.policies.policies if p.status is gsd.PolicyStatus.EXPIRED]
    assert expired == ["POL-CASCO-PRM-106", "POL-CASCO-STD-111"]


def test_rca_policy_is_the_own_vehicle_denial_fixture(bundle: gsd.SeedBundle) -> None:
    rca = [p for p in bundle.policies.policies if p.product_code is gsd.ProductCode.RCA_MAN]
    assert [p.policy_id for p in rca] == ["POL-RCA-MAN-101"]
    policy = rca[0]
    assert policy.status is gsd.PolicyStatus.ACTIVE
    assert policy.endorsements == [] and policy.deductible_override_eur is None and policy.insured_value_eur is None
    product = gsd.product_for(bundle.policies, policy)
    assert not product.covers_own_vehicle
    assert (product.material_damage_limit_eur, product.bodily_injury_limit_eur) == (1_300_000, 6_450_000)
    assert not gsd.covers_own_vehicle(bundle.policies, policy)
    assert all(c.policy_id != policy.policy_id for c in bundle.claims.claims), "RCA has no own-vehicle claims"


SCENARIOS = {
    "active standard policy with an adult driver": (
        lambda p: p.product_code is gsd.ProductCode.CASCO_STD and _is_active(p) and _is_adult(p)),
    "active premium policy with an adult driver": (
        lambda p: p.product_code is gsd.ProductCode.CASCO_PRM and _is_active(p) and _is_adult(p)),
    "vehicle aged under four (OEM allowed)": lambda p: _is_active(p) and _vehicle_age(p) < 4,
    "vehicle aged exactly four (OEM allowed)": lambda p: _is_active(p) and _vehicle_age(p) == 4,
    "vehicle aged over four": lambda p: _is_active(p) and _vehicle_age(p) > 4,
    "older vehicle without END-OEM-01 (OEM violation case)": (
        lambda p: _is_active(p) and _vehicle_age(p) > 4 and gsd.Endorsement.OEM not in p.endorsements),
    "older vehicle with END-OEM-01 (valid OEM repair)": (
        lambda p: _is_active(p) and _vehicle_age(p) > 4 and gsd.Endorsement.OEM in p.endorsements),
    "driver under 25": (
        lambda p: _is_active(p) and p.driver_birth_date is not None and _age(p.driver_birth_date, REFERENCE_INCIDENT) < 25),
    "driver whose 25th birthday falls in 2026": (
        lambda p: _is_active(p) and p.driver_birth_date is not None
        and p.driver_birth_date.replace(year=p.driver_birth_date.year + 25).year == 2026),
    "young driver with END-YD-01": (
        lambda p: _is_active(p) and p.driver_birth_date is not None
        and _age(p.driver_birth_date, REFERENCE_INCIDENT) < 25 and gsd.Endorsement.YD in p.endorsements),
    "END-ZERO-01": lambda p: gsd.Endorsement.ZERO in p.endorsements,
    "non-null deductible override": lambda p: p.deductible_override_eur is not None,
    "END-GLS-01": lambda p: gsd.Endorsement.GLS in p.endorsements,
    "expired policy before a planned incident": lambda p: p.status is gsd.PolicyStatus.EXPIRED and p.valid_to < REFERENCE_INCIDENT,
    "active RCA policy (own-vehicle denial case)": (
        lambda p: p.product_code is gsd.ProductCode.RCA_MAN and _is_active(p)),
    "no driver identified (parked vehicle)": lambda p: _is_active(p) and p.driver_birth_date is None,
    "insured value low enough for a total loss": (
        lambda p: p.insured_value_eur is not None and Decimal(p.insured_value_eur) * Decimal("0.75") <= 4000),
    "insured value above EUR 30,000": lambda p: p.insured_value_eur is not None and p.insured_value_eur > 30000,
}


@pytest.mark.parametrize("scenario", sorted(SCENARIOS))
def test_every_policy_scenario_step5_needs_is_present(bundle: gsd.SeedBundle, scenario: str) -> None:
    matches = [p.policy_id for p in bundle.policies.policies if SCENARIOS[scenario](p)]
    assert matches, f"no policy covers: {scenario}"


def test_birthday_boundary_fixture_flips_on_the_exact_date(bundle: gsd.SeedBundle) -> None:
    policy = _policy(bundle, "POL-CASCO-STD-107")
    birthday = policy.driver_birth_date.replace(year=policy.driver_birth_date.year + 25)
    assert birthday == date(2026, 9, 14)
    assert gsd.is_young_driver(policy, birthday - timedelta(days=1))
    assert not gsd.is_young_driver(policy, birthday)
    assert gsd.young_driver_copay(policy, birthday - timedelta(days=1)) == 0.2
    assert gsd.young_driver_copay(policy, birthday) == 0.0


def test_rule_helpers_reproduce_the_wording(bundle: gsd.SeedBundle) -> None:
    db = bundle.policies
    # Art. 7.3 calendar-year formula: a difference of 4 is not "older than 4 years".
    assert gsd.vehicle_age_years(date(2022, 12, 31), date(2026, 1, 1)) == 4
    assert gsd.vehicle_age_years(date(2021, 1, 1), date(2026, 12, 31)) == 5
    assert gsd.oem_parts_allowed(_policy(bundle, "POL-CASCO-STD-102"), REFERENCE_INCIDENT), "age 4 -> OEM allowed"
    assert not gsd.oem_parts_allowed(_policy(bundle, "POL-CASCO-STD-103"), REFERENCE_INCIDENT), "age 5 -> aftermarket"
    assert gsd.oem_parts_allowed(_policy(bundle, "POL-CASCO-STD-105"), REFERENCE_INCIDENT), "END-OEM-01"
    # Art. 4.3 co-payment and its waiver; no driver identified means no co-payment.
    assert gsd.young_driver_copay(_policy(bundle, "POL-CASCO-STD-106"), REFERENCE_INCIDENT) == 0.2
    assert gsd.young_driver_copay(_policy(bundle, "POL-CASCO-STD-108"), REFERENCE_INCIDENT) == 0.0
    assert gsd.young_driver_copay(_policy(bundle, "POL-CASCO-STD-112"), REFERENCE_INCIDENT) == 0.0
    assert gsd.young_driver_copay(_policy(bundle, "POL-CASCO-STD-101"), REFERENCE_INCIDENT) == 0.0
    # Art. 4.2: product default, schedule override, END-ZERO-01.
    deductibles = Counter(gsd.resolve_deductible_eur(db, p) for p in db.policies)
    assert deductibles == Counter({150: 11, 0: 8, 300: 1})
    assert gsd.resolve_deductible_eur(db, _policy(bundle, "POL-CASCO-STD-109")) == 0
    assert gsd.resolve_deductible_eur(db, _policy(bundle, "POL-CASCO-STD-110")) == 300
    # Art. 4.4 cap and END-GLS-01.
    assert gsd.resolve_glass_cap_eur(db, _policy(bundle, "POL-CASCO-STD-101")) == 800
    assert gsd.resolve_glass_cap_eur(db, _policy(bundle, "POL-CASCO-STD-113")) == 1200
    assert gsd.resolve_glass_cap_eur(db, _policy(bundle, "POL-CASCO-PRM-104")) == 1200
    assert gsd.resolve_glass_cap_eur(db, _policy(bundle, "POL-RCA-MAN-101")) is None


def test_settlement_terms_mirror_the_wording(bundle: gsd.SeedBundle) -> None:
    terms = bundle.policies.settlement_terms
    assert (terms.young_driver_age_threshold, terms.young_driver_copay) == (25, 0.2)
    assert (terms.glass_cap_eur, terms.straight_through_ceiling_eur) == (800, 1500)
    assert (terms.total_loss_threshold, terms.oem_age_threshold_years) == (0.75, 4)
    by_code = {e.code: e for e in bundle.policies.endorsements}
    assert by_code[gsd.Endorsement.GLS].glass_cap_eur == 1200
    assert by_code[gsd.Endorsement.ZERO].deductible_eur == 0
    assert by_code[gsd.Endorsement.YD].young_driver_copay == 0.0
    assert by_code[gsd.Endorsement.OEM].modifies_clause == "Art. 7.3"


# --------------------------------------------------------------------------- #
# Parts catalogue
# --------------------------------------------------------------------------- #
def test_prices_and_labour_hours_are_valid(bundle: gsd.SeedBundle) -> None:
    catalog = bundle.parts
    assert catalog.currency == "EUR" and catalog.price_basis == "vat_exclusive" and catalog.vat_rate == 0.21
    rates = {entry.category: entry.hourly_rate_eur for entry in catalog.rate_card}
    operations = {op.operation_code: op for op in catalog.operations}
    for part in catalog.parts:
        for price in (part.oem_price_eur, part.aftermarket_price_eur, part.flat_price_eur):
            assert price is None or price > 0
        if part.item_kind is gsd.ItemKind.PART:
            assert 0 < part.aftermarket_price_eur < part.oem_price_eur
        else:
            assert part.oem_price_eur is None and part.aftermarket_price_eur is None, (
                f"{part.part_code}: kits and services carry no OEM/aftermarket price")
        for line in part.operations:
            assert line.hours > 0 and line.hours * 2 == int(line.hours * 2), "hours are multiples of 0.5"
            labour = line.hours * rates[operations[line.operation_code].rate_category]
            assert labour == int(labour), f"{part.part_code}: {line.operation_code.value} labour is not whole euros"
    body_panels = [p for p in catalog.parts
                   if p.category is gsd.PartCategory.BODY and p.item_kind is gsd.ItemKind.PART]
    unpainted = [p.part_code for p in body_panels
                 if not any(line.operation_code is gsd.OperationCode.REFINISH for line in p.operations)]
    assert unpainted == ["BODY-09"], "every painted body panel is refinished; the grille is only replaced"


def test_lookup_aliases_resolve_to_one_canonical_part(bundle: gsd.SeedBundle) -> None:
    names = {p.name for p in bundle.parts.parts}
    owners: dict[str, str] = {}
    for part in bundle.parts.parts:
        for alias in part.aliases:
            assert alias not in owners and alias not in names, f"alias {alias!r} is ambiguous"
            owners[alias] = part.name
    assert owners["front_bumper"] == "front_bumper_cover"
    assert owners["tire"] == "tyre"
    assert {owners[a] for a in ("headlight", "headlamp", "far")} == {"headlight_assembly"}


def _source_literal(name: str) -> object:
    """A module-level literal of the policy generator, parsed independently of the seed generator."""
    tree = ast.parse(POLICY_GENERATOR.read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == name for t in node.targets):
            return ast.literal_eval(node.value)
    raise AssertionError(f"{name} not found in generate_policies.py")


def test_catalog_part_codes_match_the_26_annex_a_codes(bundle: gsd.SeedBundle) -> None:
    groups = {"Body": "body", "Glazing": "glazing", "Lighting": "lighting", "Wheels &amp; tyres": "wheels_tyres"}
    rows = _source_literal("ANNEX_A_ROWS")
    assert len(rows) == 26
    assert [(p.category.value, p.part_code, p.display_name, p.name_ro) for p in bundle.parts.parts] == [
        (groups[group], code, english, romanian) for group, code, english, romanian, _ in rows]
    assert [p.part_code for p in bundle.parts.parts] == (
        [f"BODY-{i:02d}" for i in range(1, 12)] + [f"GLA-{i:02d}" for i in range(1, 6)]
        + [f"LGT-{i:02d}" for i in range(1, 6)] + [f"WHL-{i:02d}" for i in range(1, 6)])


def test_products_and_endorsements_match_the_policy_generator(bundle: gsd.SeedBundle) -> None:
    wording_products = [(p["code"], p["name"], p["file"], p["deductible_clause"])
                        for p in _source_literal("PRODUCTS")]
    assert wording_products == [(p.product_code.value, p.product_name, p.wording_file, p.default_deductible_clause)
                                for p in bundle.policies.products]
    # Annex C rows read <tr><td><b>CODE</b></td><td>Name</td><td>Clause</td><td>Effect</td></tr>.
    annex_c = re.findall(r"<tr><td><b>(END-[A-Z]+-\d{2})</b></td><td>([^<]+)</td><td>([^<]+)</td><td>([^<]+)</td>",
                         POLICY_GENERATOR.read_text(encoding="utf-8"))
    assert [(code, name, clause) for code, name, clause, _ in annex_c] == [
        (e.code.value, e.name, e.modifies_clause) for e in bundle.policies.endorsements]
    effects = {code: effect for code, _, _, effect in annex_c}
    assert "quarter/sunroof glass" in effects["END-GLS-01"] and "€1,200" in effects["END-GLS-01"]
    assert "GLA-04" in bundle.policies.endorsements[1].effect


def test_glass_benefit_follows_annex_c(bundle: gsd.SeedBundle) -> None:
    """Art. 4.4 covers windshield, rear windshield and side-window glass; GLA-04 needs END-GLS-01."""
    db = bundle.policies
    plain, endorsed, rca = (_policy(bundle, pid) for pid in
                            ("POL-CASCO-STD-101", "POL-CASCO-STD-113", "POL-RCA-MAN-101"))
    for code in ("GLA-01", "GLA-02", "GLA-03", "GLA-05"):
        assert gsd.glass_benefit_applies(db, plain, code), code
    assert not gsd.glass_benefit_applies(db, plain, "GLA-04")
    assert gsd.glass_benefit_applies(db, endorsed, "GLA-04"), "END-GLS-01 extends the benefit to GLA-04"
    assert not gsd.glass_benefit_applies(db, plain, "BODY-01")
    assert not gsd.glass_benefit_applies(db, rca, "GLA-01"), "RCA has no own-vehicle glass benefit"


# --------------------------------------------------------------------------- #
# Repair shops and historical claims
# --------------------------------------------------------------------------- #
def test_repair_shops_cover_every_category_and_include_the_planning_shop(bundle: gsd.SeedBundle) -> None:
    shops = bundle.shops.shops
    assert "SHOP-BUC-07" in {s.shop_id for s in shops}
    for category in gsd.PartCategory:
        assert any(category in s.authorised_categories and s.status is gsd.ShopStatus.ACTIVE for s in shops)
    assert all(s.city for s in shops)
    assert next(s for s in shops if s.shop_id == "SHOP-BUC-07").authorised_categories == [
        gsd.PartCategory.BODY, gsd.PartCategory.LIGHTING]


def test_historical_claims_resolve_to_valid_policies_and_shops(bundle: gsd.SeedBundle) -> None:
    db, claims = bundle.policies, bundle.claims
    shops = {s.shop_id: s for s in bundle.shops.shops}
    policies = {p.policy_id: p for p in db.policies}
    tails = {
        gsd.ClaimOutcome.SETTLED: "and the claim was paid as estimated.",
        gsd.ClaimFlag.INFLATED_LABOUR_HOURS: "reduced the billed labour hours to the catalogue standard before payment.",
        gsd.ClaimFlag.UNRELATED_LINE_ITEMS: "struck line items unrelated to the visible damage and settled the claim at catalogue rates.",
        gsd.ClaimFlag.CATALOGUE_RATE_BREACH: "was denied for a repeated catalogue-rate breach and referred under Art. 9.3.",
    }
    for claim in claims.claims:
        policy = policies[claim.policy_id]
        assert policy.product_code is not gsd.ProductCode.RCA_MAN, "RCA never pays for own-vehicle damage"
        assert policy.valid_from <= claim.incident_date <= policy.valid_to
        assert claim.incident_date < claims.archive_snapshot_date
        shop = shops[claim.shop_id]
        category = claims.damage_class_to_repair_category[claim.image.damage_class]
        assert category in shop.authorised_categories
        assert shop.status is gsd.ShopStatus.ACTIVE or claim.flags
        summary = claim.incident_summary
        assert "{" not in summary and policy.model in summary
        assert summary.endswith(tails[claim.flags[0] if claim.flags else claim.outcome])


def test_historical_claims_follow_the_repeat_shop_pattern(bundle: gsd.SeedBundle) -> None:
    claims = bundle.claims.claims
    assert Counter(c.outcome for c in claims) == Counter({"settled": 72, "adjusted": 12, "denied": 6})
    assert Counter(f for c in claims for f in c.flags) == Counter(
        {"inflated_labour_hours": 6, "unrelated_line_items": 6, "catalogue_rate_breach": 6})
    assert {c.shop_id for c in claims if c.flags} == {
        "SHOP-BUC-02", "SHOP-BUC-03", "SHOP-BUC-04", "SHOP-BUC-06", "SHOP-BUC-07"}
    suspended = [c for c in claims if c.shop_id == "SHOP-BUC-06"]
    assert len(suspended) == 4 and all(c.flags for c in suspended), "the suspended shop has only flagged claims"
    for damage_class in gsd.DamageClass:
        of_class = [c for c in claims if c.image.damage_class is damage_class]
        assert len(of_class) == 15
        assert Counter(f for c in of_class for f in c.flags) == Counter(
            {"inflated_labour_hours": 1, "unrelated_line_items": 1, "catalogue_rate_breach": 1})


def test_claims_without_an_identified_driver_describe_parked_cars(bundle: gsd.SeedBundle) -> None:
    """Art. 4.3 drops the co-payment for an unidentified driver only for a stationary vehicle."""
    no_driver = {p.policy_id for p in bundle.policies.policies if p.driver_birth_date is None}
    assert no_driver == {"POL-CASCO-STD-112"}
    parked = [c for c in bundle.claims.claims if c.policy_id in no_driver]
    assert len(parked) == 4
    for claim in parked:
        assert claim.incident_summary.startswith(("Hit-and-run", "Vandalism", "Falling debris", "A falling object", "The parked"))
        assert "parked" in claim.incident_summary.lower(), claim.claim_id


def test_historical_images_are_exactly_the_archive_manifest_entries(
    bundle: gsd.SeedBundle, manifest_rows: list[dict[str, str]]
) -> None:
    archive = {row["image_id"]: row for row in manifest_rows if row["split"] == "archive"}
    assert len(archive) == 90
    assert [c.image.image_id for c in bundle.claims.claims] == sorted(archive)
    for claim in bundle.claims.claims:
        row, image = archive[claim.image.image_id], claim.image
        assert (image.path, image.sha256) == (row["path"], row["sha256"])
        assert (image.width, image.height) == (int(row["width"]), int(row["height"]))
        assert image.damage_class.value == row["damage_class"]
        detections = json.loads(row["detections_json"])
        assert [(b.label.value, b.bbox) for b in image.bounding_boxes] == [(d["label"], d["bbox"]) for d in detections]
    # Derived images (the recycled copy and the blurred eval image) are not historical claims.
    derived = {row["image_id"] for row in manifest_rows if row["derivation"] != "source"}
    assert derived == {"archive_000_recycled", "eval_029_blurred"}
    assert not derived & {c.image.image_id for c in bundle.claims.claims}


def test_recycled_photo_reference_matches_the_manifest(
    bundle: gsd.SeedBundle, manifest_rows: list[dict[str, str]]
) -> None:
    reference = bundle.claims.recycled_reference
    rows = {row["image_id"]: row for row in manifest_rows}
    assert (reference.image_id, reference.derived_image_id) == ("archive_000", "archive_000_recycled")
    assert reference.claim_id == "HCL-2026-0001"
    assert rows["archive_000_recycled"]["derived_from"] == "archive_000"
    assert reference.sha256 == rows["archive_000"]["sha256"] == rows["archive_000_recycled"]["sha256"]
    assert reference.derived_path == rows["archive_000_recycled"]["path"]
    claim = next(c for c in bundle.claims.claims if c.claim_id == reference.claim_id)
    assert (claim.image.image_id, claim.image.sha256) == ("archive_000", reference.sha256)


def test_raw_images_exist_and_match_their_hashes(bundle: gsd.SeedBundle) -> None:
    image_root = ROOT / "data" / "raw" / "images"
    if not image_root.exists():
        pytest.skip("data/raw/ is git-ignored and not present on this machine")
    for claim in bundle.claims.claims:
        path = ROOT / claim.image.path
        assert path.is_file(), path
        assert hashlib.sha256(path.read_bytes()).hexdigest() == claim.image.sha256, path
    recycled = image_root / "derived" / "archive_000_recycled.jpg"
    assert hashlib.sha256(recycled.read_bytes()).hexdigest() == bundle.claims.recycled_reference.sha256


# --------------------------------------------------------------------------- #
# Determinism and documentation
# --------------------------------------------------------------------------- #
def test_generator_is_deterministic_and_committed_files_are_in_sync(tmp_path: Path) -> None:
    rows = gsd.load_manifest_rows() if MANIFEST.exists() else None
    first, second = tmp_path / "first", tmp_path / "second"
    gsd.write_seed_files(gsd.build_seed_bundle(rows), first)
    gsd.write_seed_files(gsd.build_seed_bundle(rows), second)
    expected = sorted(gsd.SEED_FILES) if rows is not None else sorted(gsd.SEED_FILES[:3])
    assert sorted(path.name for path in first.iterdir()) == expected
    for name in expected:
        committed = (SEED_DIR / name).read_bytes()
        assert (first / name).read_bytes() == (second / name).read_bytes(), f"{name}: two runs differ"
        assert (first / name).read_bytes() == committed, f"{name}: committed file is stale, run `make seed-db`"


def test_generator_refuses_an_incomplete_or_missing_manifest() -> None:
    complete_row = {
        "image_id": "archive_000", "split": "archive", "derivation": "source", "damage_class": "dent",
        "path": "data/raw/images/damaged/archive_000.jpg", "sha256": "0" * 64, "width": "1000", "height": "667",
        "detections_json": "[]",
    }
    with pytest.raises(gsd.SeedValidationError, match="missing"):
        gsd.archive_images([complete_row])
    with pytest.raises(FileNotFoundError):
        gsd.load_manifest_rows(Path("/nonexistent/image_manifest.csv"))


def test_generator_validates_before_writing_anything(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A failing cross-file check must leave the committed files untouched."""
    if not MANIFEST.exists():
        pytest.skip("data/raw/image_manifest.csv is git-ignored and not present on this machine")
    out_dir = tmp_path / "seed_db"
    monkeypatch.setattr(gsd, "SEED_DIR", out_dir)

    def refuse(bundle: gsd.SeedBundle) -> None:
        raise gsd.SeedValidationError("cross-file check failed")

    monkeypatch.setattr(gsd, "validate_bundle", refuse)
    with pytest.raises(gsd.SeedValidationError, match="cross-file check failed"):
        gsd.main()
    assert not out_dir.exists()


def test_recycled_photo_reference_points_at_the_first_archive_claim(bundle: gsd.SeedBundle) -> None:
    reference = bundle.claims.recycled_reference
    assert (reference.image_id, reference.derived_image_id) == ("archive_000", "archive_000_recycled")
    claim = next(c for c in bundle.claims.claims if c.claim_id == reference.claim_id)
    assert (claim.claim_id, claim.image.image_id, claim.image.sha256) == (
        "HCL-2026-0001", reference.image_id, reference.sha256)


def _settle(bundle: gsd.SeedBundle, policy_id: str, lines: list[tuple[str, str, list[str]]]) -> Decimal:
    """Gross repair cost with VAT added exactly once, following the conventions in data/seed_db/README.md."""
    catalog = bundle.parts
    parts = {p.part_code: p for p in catalog.parts}
    rates = {entry.category: entry.hourly_rate_eur for entry in catalog.rate_card}
    operations = {op.operation_code: op for op in catalog.operations}
    net_of_vat = Decimal(0)
    for code, channel, operation_codes in lines:
        part = parts[code]
        net_of_vat += Decimal(part.flat_price_eur if part.item_kind is gsd.ItemKind.KIT else getattr(part, f"{channel}_price_eur"))
        for operation_code in operation_codes:
            line = next(x for x in part.operations if x.operation_code.value == operation_code)
            net_of_vat += Decimal(str(line.hours)) * rates[operations[line.operation_code].rate_category]
            net_of_vat += Decimal(line.paint_material_eur or 0)
    return (net_of_vat * (Decimal(1) + Decimal(str(catalog.vat_rate)))).quantize(CENT)


OEM_WINDSHIELD = [("GLA-01", "oem", ["OP-GLASS-REPLACE"]), ("GLA-05", "flat", [])]
WORKED_EXAMPLES = [
    # (policy, [(part code, price channel, operation codes)], glass claim, gross, payable)
    ("POL-CASCO-STD-101", [("LGT-02", "oem", ["OP-LAMP-REPLACE"])], False, "493.68", "343.68"),
    ("POL-CASCO-STD-113", [("GLA-01", "aftermarket", ["OP-GLASS-REPLACE"]), ("GLA-05", "flat", [])], True, "601.37", "601.37"),
    ("POL-CASCO-STD-106", [("BODY-03", "aftermarket", PANEL_REPLACE_REFINISH)], False, "701.80", "441.44"),
    ("POL-CASCO-STD-105", [
        ("BODY-01", "oem", PANEL_REPLACE_REFINISH), ("BODY-11", "flat", []),
        ("LGT-01", "oem", ["OP-LAMP-REPLACE"]), ("BODY-03", "oem", PANEL_REPLACE_REFINISH),
    ], False, "2,785.42", "2,635.42"),
    ("POL-CASCO-STD-104", [("LGT-01", "oem", ["OP-LAMP-REPLACE"])], False, "805.86", "655.86"),
    ("POL-CASCO-STD-104", [("LGT-01", "aftermarket", ["OP-LAMP-REPLACE"])], False, "442.86", "292.86"),
    ("POL-CASCO-STD-112", [
        ("BODY-01", "aftermarket", PANEL_REPLACE_REFINISH), ("BODY-02", "aftermarket", PANEL_REPLACE_REFINISH),
        ("BODY-03", "aftermarket", PANEL_REPLACE_REFINISH), ("BODY-05", "aftermarket", PANEL_REPLACE_REFINISH),
        ("BODY-08", "aftermarket", PANEL_REPLACE_REFINISH), ("LGT-02", "aftermarket", ["OP-LAMP-REPLACE"]),
        ("BODY-11", "flat", []),
    ], False, "4,107.95", "3,957.95"),
    ("POL-CASCO-PRM-103", [("BODY-01", "oem", PANEL_REPLACE_REFINISH), ("LGT-01", "oem", ["OP-LAMP-REPLACE"])],
     False, "1,805.32", "1,444.26"),
    ("POL-CASCO-STD-109", [("BODY-04", "aftermarket", PANEL_REPLACE_REFINISH)], False, "1,093.84", "1,093.84"),
    ("POL-CASCO-PRM-101", OEM_WINDSHIELD, True, "843.37", "800.00"),
    ("POL-CASCO-PRM-103", OEM_WINDSHIELD, True, "843.37", "640.00"),  # young driver: cap first, then 20 %
]


@pytest.mark.parametrize("policy_id,lines,glass,expected_gross,expected_payable", WORKED_EXAMPLES)
def test_worked_examples_recompute_from_the_catalogue(
    bundle: gsd.SeedBundle, policy_id: str, lines: list[tuple[str, str, list[str]]],
    glass: bool, expected_gross: str, expected_payable: str,
) -> None:
    """Settlement arithmetic end to end: VAT once, deductible, glass cap, then the co-payment."""
    gross = _settle(bundle, policy_id, lines)
    policy = _policy(bundle, policy_id)
    cap = gsd.resolve_glass_cap_eur(bundle.policies, policy) if glass else None
    if glass:
        assert all(gsd.glass_benefit_applies(bundle.policies, policy, code) for code, _, _ in lines), (
            "a glass example may only bill lines that Art. 4.4 settles on this policy")
    deductible = Decimal(0 if glass else gsd.resolve_deductible_eur(bundle.policies, policy))
    copay = Decimal(str(gsd.young_driver_copay(policy, REFERENCE_INCIDENT)))
    payable = max(Decimal(0), gross - deductible)
    if cap is not None:
        payable = min(payable, Decimal(cap))  # the cap applies before the co-payment (Art. 4.4)
    payable = (payable * (Decimal(1) - copay)).quantize(CENT, rounding=ROUND_HALF_UP)
    assert f"{gross:,.2f}" == expected_gross
    assert f"{payable:,.2f}" == expected_payable


def test_total_loss_example_crosses_the_75_percent_threshold(bundle: gsd.SeedBundle) -> None:
    lines = next(lines for policy_id, lines, glass, _, _ in WORKED_EXAMPLES
                 if policy_id == "POL-CASCO-STD-112" and not glass)
    gross = _settle(bundle, "POL-CASCO-STD-112", lines)
    insured = Decimal(_policy(bundle, "POL-CASCO-STD-112").insured_value_eur)
    assert insured * Decimal("0.75") == Decimal("3600.00")
    assert gross / insured >= Decimal("0.75")
