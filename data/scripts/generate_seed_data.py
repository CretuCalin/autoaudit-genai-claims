#!/usr/bin/env python3
"""Phase 0 - Step 4: build the shared mock enterprise seed tables.

Generates the deterministic source of truth shared by Step 5 (synthetic repair
estimates and expected outcomes), Step 6 (golden-dataset validation) and the
later services (historical-claim retrieval, recycled-photo detection and the
policy / claims / parts-pricing MCP servers):

    data/seed_db/policies_db.json         20 synthetic policy schedules and vehicles
    data/seed_db/parts_catalog.json       the 26 Annex A part codes with reference
                                          prices, labour operations, hours, rates and
                                          paint allowances
    data/seed_db/repair_shops.json        authorised repair-shop identities
    data/seed_db/historical_claims.json   90 claims, one per historical archive image

Unlike the policy PDFs these JSON files are **committed**: they are synthetic,
small and double as stable fixtures for the tests.

``historical_claims.json`` is derived from the git-ignored local image manifest
(``data/raw/image_manifest.csv``), so ``make sample-images`` must have run once.
The other three files need nothing beyond this repository.

Design constraints (see data/seed_db/README.md):
  * Part codes, groups and names come from Annex A of generate_policies.py, so
    the policy wording and the catalogue share one parts nomenclature.
  * Product and endorsement codes are exactly those of the policy wording.
  * Money is whole EUR and VAT-exclusive in the catalogue; VAT is added exactly
    once by the consumer (Step 5), never inside the seed tables.
  * No clock and no RNG: every run writes byte-identical files.

Usage
-----
    make seed-db
    # or:
    uv run --env-file .env python data/scripts/generate_seed_data.py
"""

from __future__ import annotations

import ast
import csv
import hashlib
import json
from dataclasses import dataclass
from datetime import date, timedelta
from enum import Enum
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

ROOT = Path(__file__).resolve().parents[2]
SEED_DIR = ROOT / "data" / "seed_db"
MANIFEST = ROOT / "data" / "raw" / "image_manifest.csv"
POLICY_GENERATOR = ROOT / "data" / "scripts" / "generate_policies.py"

POLICIES_FILE = "policies_db.json"
PARTS_FILE = "parts_catalog.json"
SHOPS_FILE = "repair_shops.json"
CLAIMS_FILE = "historical_claims.json"
SEED_FILES = (POLICIES_FILE, PARTS_FILE, SHOPS_FILE, CLAIMS_FILE)

INSURER = "Asigurări AutoAudit S.A."
CURRENCY = "EUR"
SCHEMA_VERSION = "1.0"
CATALOG_ID = "AUTOAUDIT-REFERENCE-CATALOGUE-2026"

# The product edition is 2026-01, effective 2026-01-01 (see generate_policies.py).
EDITION_EFFECTIVE = date(2026, 1, 1)
PRODUCT_YEAR = EDITION_EFFECTIVE.year
# The seed tables describe the portfolio as it stands on this fixed date. The
# historical archive ends the day before, so a claim dated on or after the
# snapshot always post-dates the whole archive.
SNAPSHOT_DATE = date(2026, 7, 1)
# Romanian standard VAT rate for the 2026 product year.
VAT_RATE = 0.21

# Numbers of the policy wording that the settlement arithmetic relies on.
YOUNG_DRIVER_AGE = 25
YOUNG_DRIVER_COPAY = 0.20
GLASS_CAP_EUR = 800
GLASS_CAP_ENDORSED_EUR = 1200
STRAIGHT_THROUGH_CEILING_EUR = 1500
TOTAL_LOSS_THRESHOLD = 0.75
OEM_AGE_THRESHOLD_YEARS = 4

N_POLICIES = 20
N_ANNEX_A_PARTS = 26
N_ARCHIVE_IMAGES = 90
ARCHIVE_PER_CLASS = 15
RECYCLED_IMAGE_ID = "archive_000_recycled"
RECYCLED_SOURCE_IMAGE_ID = "archive_000"

# Synthetic VINs: the make's WMI + a fixed filler + a serial. The filler makes
# them recognisable as synthetic; no check digit is computed.
VIN_FILLER = "ZZZ9XZ"


class SeedValidationError(ValueError):
    """Raised when the seed data violates its own contract."""


# --------------------------------------------------------------------------- #
# Enums - the closed vocabularies shared by every seed file
# --------------------------------------------------------------------------- #
class ProductCode(str, Enum):
    CASCO_STD = "CASCO-STD-2026"
    CASCO_PRM = "CASCO-PRM-2026"
    RCA_MAN = "RCA-MAN-2026"


class PolicyStatus(str, Enum):
    ACTIVE = "active"
    EXPIRED = "expired"


class PolicyholderType(str, Enum):
    INDIVIDUAL = "individual"
    COMPANY = "company"


class Endorsement(str, Enum):
    OEM = "END-OEM-01"
    GLS = "END-GLS-01"
    ZERO = "END-ZERO-01"
    YD = "END-YD-01"


class PartCategory(str, Enum):
    BODY = "body"
    GLAZING = "glazing"
    LIGHTING = "lighting"
    WHEELS_TYRES = "wheels_tyres"


class ItemKind(str, Enum):
    PART = "part"
    KIT = "kit"
    SERVICE = "service"


class RateCategory(str, Enum):
    BODY_REPAIR = "body_repair"
    REFINISHING = "refinishing"
    GLAZING = "glazing"
    LIGHTING = "lighting"
    WHEEL_SERVICE = "wheel_service"


class OperationCode(str, Enum):
    PANEL_REPAIR = "OP-PANEL-REPAIR"
    PANEL_REPLACE = "OP-PANEL-REPLACE"
    REFINISH = "OP-REFINISH"
    GLASS_REPLACE = "OP-GLASS-REPLACE"
    GLASS_REPAIR = "OP-GLASS-REPAIR"
    LAMP_REPLACE = "OP-LAMP-REPLACE"
    TYRE_FIT = "OP-TYRE-FIT"
    RIM_REPLACE = "OP-RIM-REPLACE"
    WHEEL_BALANCE = "OP-WHEEL-BALANCE"
    TPMS_SERVICE = "OP-TPMS-SERVICE"


class DamageClass(str, Enum):
    DENT = "dent"
    SCRATCH = "scratch"
    CRACK = "crack"
    GLASS_SHATTER = "glass shatter"
    TIRE_FLAT = "tire flat"
    LAMP_BROKEN = "lamp broken"


class ShopStatus(str, Enum):
    ACTIVE = "active"
    SUSPENDED = "suspended"
    WITHDRAWN = "withdrawn"


class ClaimOutcome(str, Enum):
    SETTLED = "settled"
    ADJUSTED = "adjusted"
    DENIED = "denied"


class ClaimFlag(str, Enum):
    INFLATED_LABOUR_HOURS = "inflated_labour_hours"
    UNRELATED_LINE_ITEMS = "unrelated_line_items"
    CATALOGUE_RATE_BREACH = "catalogue_rate_breach"


# --------------------------------------------------------------------------- #
# Pydantic models - the shared data contract
# --------------------------------------------------------------------------- #
class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


PositiveInt = Annotated[int, Field(gt=0)]
NonNegativeInt = Annotated[int, Field(ge=0)]
PositiveEur = Annotated[int, Field(gt=0, description="whole EUR")]
Sha256 = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
SnakeCase = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]*$")]
UnitRate = Annotated[float, Field(ge=0, lt=1)]


class RateCardEntry(_Model):
    category: RateCategory
    display_name: str
    # Even rates, so that any 0.5 h multiple of labour is a whole-euro amount.
    hourly_rate_eur: PositiveInt

    @field_validator("hourly_rate_eur")
    @classmethod
    def _even_rate(cls, value: int) -> int:
        if value % 2:
            raise ValueError(f"hourly_rate_eur must be an even number of EUR, got {value}")
        return value


class Operation(_Model):
    operation_code: OperationCode
    name: SnakeCase
    display_name: str
    rate_category: RateCategory


class PartOperation(_Model):
    operation_code: OperationCode
    hours: Annotated[float, Field(gt=0)]
    paint_material_eur: NonNegativeInt | None

    @field_validator("hours")
    @classmethod
    def _half_hour_steps(cls, value: float) -> float:
        if (value * 2) % 1:
            raise ValueError(f"hours must be a multiple of 0.5, got {value}")
        return value

    @model_validator(mode="after")
    def _paint_only_on_refinish(self) -> PartOperation:
        if self.operation_code is OperationCode.REFINISH:
            if self.paint_material_eur is None:
                raise ValueError("OP-REFINISH requires a paint_material_eur allowance")
        elif self.paint_material_eur is not None:
            raise ValueError("paint_material_eur is only allowed on OP-REFINISH")
        return self


class Part(_Model):
    part_code: Annotated[str, Field(pattern=r"^(BODY|GLA|LGT|WHL)-\d{2}$")]
    category: PartCategory
    name: SnakeCase
    display_name: str
    name_ro: str
    aliases: list[SnakeCase]
    item_kind: ItemKind
    oem_price_eur: PositiveEur | None
    aftermarket_price_eur: PositiveEur | None
    flat_price_eur: PositiveEur | None
    typical_estimate_line: str
    operations: list[PartOperation]

    @field_validator("aliases")
    @classmethod
    def _aliases_unique(cls, value: list[str]) -> list[str]:
        if not value:
            raise ValueError("at least one alias is required")
        if len(set(value)) != len(value):
            raise ValueError(f"duplicate aliases: {value}")
        return value

    @model_validator(mode="after")
    def _pricing_matches_kind(self) -> Part:
        if self.name in self.aliases:
            raise ValueError(f"{self.part_code}: alias {self.name!r} duplicates the canonical name")
        has_flat = self.flat_price_eur is not None
        if self.item_kind is ItemKind.PART:
            if self.oem_price_eur is None or self.aftermarket_price_eur is None or has_flat:
                raise ValueError(f"{self.part_code}: a physical part needs OEM and aftermarket prices only")
            if self.aftermarket_price_eur >= self.oem_price_eur:
                raise ValueError(f"{self.part_code}: certified aftermarket must be cheaper than OEM")
            if not self.operations:
                raise ValueError(f"{self.part_code}: a physical part needs at least one operation")
        elif self.item_kind is ItemKind.KIT:
            if not has_flat or self.oem_price_eur is not None or self.aftermarket_price_eur is not None:
                raise ValueError(f"{self.part_code}: a kit needs a flat price and no OEM/aftermarket prices")
            if self.operations:
                raise ValueError(f"{self.part_code}: a kit carries no labour of its own")
        else:
            if has_flat or self.oem_price_eur is not None or self.aftermarket_price_eur is not None:
                raise ValueError(f"{self.part_code}: a service is priced through labour only")
            if not self.operations:
                raise ValueError(f"{self.part_code}: a service needs at least one operation")
        return self


class PartsCatalog(_Model):
    schema_version: str
    catalog_id: str
    currency: str
    effective_date: date
    vat_rate: Annotated[float, Field(gt=0, lt=1)]
    price_basis: Literal["vat_exclusive"]
    rate_card: list[RateCardEntry]
    operations: list[Operation]
    parts: list[Part]

    @model_validator(mode="after")
    def _references_resolve(self) -> PartsCatalog:
        codes = [p.part_code for p in self.parts]
        if codes != sorted(codes) or len(set(codes)) != len(codes):
            raise ValueError("parts must be unique and sorted by part_code")
        rate_categories = [r.category for r in self.rate_card]
        if len(set(rate_categories)) != len(rate_categories):
            raise ValueError("rate_card categories must be unique")
        operation_codes = [o.operation_code for o in self.operations]
        if len(set(operation_codes)) != len(operation_codes):
            raise ValueError("operation codes must be unique")
        lookup = {o.operation_code: o for o in self.operations}
        for operation in self.operations:
            if operation.rate_category not in rate_categories:
                raise ValueError(f"{operation.operation_code}: rate category not in rate card")
        for part in self.parts:
            seen: set[OperationCode] = set()
            for op in part.operations:
                if op.operation_code not in lookup:
                    raise ValueError(f"{part.part_code}: unknown operation {op.operation_code}")
                if op.operation_code in seen:
                    raise ValueError(f"{part.part_code}: operation {op.operation_code} listed twice")
                seen.add(op.operation_code)
        # Lookup aliases are global: an alias may not collide with another
        # part's alias or with any canonical name.
        owners: dict[str, str] = {p.name: p.part_code for p in self.parts}
        for part in self.parts:
            for alias in part.aliases:
                if alias in owners:
                    raise ValueError(f"{part.part_code}: alias {alias!r} already used by {owners[alias]}")
                owners[alias] = part.part_code
        return self


class Product(_Model):
    product_code: ProductCode
    product_name: str
    wording_file: str
    kind: Literal["casco", "rca"]
    covers_own_vehicle: bool
    default_deductible_eur: NonNegativeInt
    default_deductible_clause: str
    glass_cap_eur: PositiveEur | None
    glass_clause: str | None
    material_damage_limit_eur: PositiveEur | None
    bodily_injury_limit_eur: PositiveEur | None

    @model_validator(mode="after")
    def _kind_consistent(self) -> Product:
        limits = (self.material_damage_limit_eur, self.bodily_injury_limit_eur)
        if self.kind == "casco":
            if not self.covers_own_vehicle or self.glass_cap_eur is None or self.glass_clause is None:
                raise ValueError(f"{self.product_code.value}: CASCO covers own-vehicle damage and has a glass benefit")
            if any(limit is not None for limit in limits):
                raise ValueError(f"{self.product_code.value}: CASCO has no RCA liability limits")
        else:
            if self.covers_own_vehicle or self.glass_cap_eur is not None or self.glass_clause is not None:
                raise ValueError(f"{self.product_code.value}: RCA never indemnifies the insured's own vehicle")
            if any(limit is None for limit in limits):
                raise ValueError(f"{self.product_code.value}: RCA needs both liability limits")
        return self


class SettlementTerms(_Model):
    """The wording's numbers that the settlement arithmetic needs (the PDFs govern)."""

    young_driver_age_threshold: PositiveInt
    young_driver_copay: UnitRate
    glass_cap_eur: PositiveEur
    straight_through_ceiling_eur: PositiveEur
    total_loss_threshold: UnitRate
    oem_age_threshold_years: PositiveInt


class EndorsementDef(_Model):
    code: Endorsement
    name: str
    modifies_clause: str
    effect: str
    glass_cap_eur: PositiveEur | None
    deductible_eur: NonNegativeInt | None
    young_driver_copay: UnitRate | None

    @model_validator(mode="after")
    def _effect_field_matches_code(self) -> EndorsementDef:
        # Each endorsement carries exactly the number it changes: END-GLS-01 the
        # glass cap, END-ZERO-01 the deductible, END-YD-01 the co-payment.
        changed = {
            Endorsement.GLS: "glass_cap_eur",
            Endorsement.ZERO: "deductible_eur",
            Endorsement.YD: "young_driver_copay",
        }.get(self.code)
        for field_name in ("glass_cap_eur", "deductible_eur", "young_driver_copay"):
            if (getattr(self, field_name) is not None) != (field_name == changed):
                raise ValueError(f"{self.code.value}: effect field {field_name} does not match the endorsement")
        return self


class Policy(_Model):
    policy_id: Annotated[str, Field(pattern=r"^POL-(CASCO-STD|CASCO-PRM|RCA-MAN)-\d{3}$")]
    product_code: ProductCode
    status: PolicyStatus
    valid_from: date
    valid_to: date
    policyholder_id: Annotated[str, Field(pattern=r"^PH-SYN-\d{4}$")]
    policyholder_type: PolicyholderType
    policyholder_name: str
    vin: Annotated[str, Field(pattern=r"^[A-HJ-NPR-Z0-9]{17}$")]
    plate: Annotated[str, Field(pattern=r"^[A-Z]{1,2}\d{3}[A-HJ-NP-Z]{3}$")]
    make: str
    model: str
    first_registration_date: date
    driver_birth_date: date | None
    insured_value_eur: PositiveEur | None
    deductible_override_eur: NonNegativeInt | None
    endorsements: list[Endorsement]

    @field_validator("endorsements")
    @classmethod
    def _endorsements_unique(cls, value: list[Endorsement]) -> list[Endorsement]:
        if len(set(value)) != len(value):
            raise ValueError(f"duplicate endorsements: {value}")
        return value

    @model_validator(mode="after")
    def _consistent(self) -> Policy:
        # POL-CASCO-STD-101 belongs to CASCO-STD-2026: compare the short product stem.
        id_stem = "-".join(self.policy_id.split("-")[1:3])
        if self.product_code.value != f"{id_stem}-{PRODUCT_YEAR}":
            raise ValueError(f"{self.policy_id}: id does not match product {self.product_code.value}")
        if self.valid_from > self.valid_to:
            raise ValueError(f"{self.policy_id}: valid_from is after valid_to")
        if self.first_registration_date >= self.valid_from:
            raise ValueError(f"{self.policy_id}: vehicle registered after the policy started")
        if self.driver_birth_date is not None and self.driver_birth_date >= self.valid_from:
            raise ValueError(f"{self.policy_id}: driver born after the policy started")
        if self.product_code is ProductCode.RCA_MAN:
            # Annex C: RCA cannot be modified by endorsement, has no deductible
            # and does not insure the vehicle's own value.
            if self.endorsements or self.deductible_override_eur is not None or self.insured_value_eur is not None:
                raise ValueError(f"{self.policy_id}: RCA has no endorsements, deductible override or insured value")
        elif self.insured_value_eur is None:
            raise ValueError(f"{self.policy_id}: CASCO needs insured_value_eur")
        if Endorsement.ZERO in self.endorsements and self.product_code is not ProductCode.CASCO_STD:
            raise ValueError(f"{self.policy_id}: END-ZERO-01 modifies Art. 4.2.b (CASCO-STD-2026) only")
        return self


class PoliciesDB(_Model):
    schema_version: str
    insurer: str
    currency: str
    snapshot_date: date
    terms_source: str
    products: list[Product]
    settlement_terms: SettlementTerms
    endorsements: list[EndorsementDef]
    policies: list[Policy]

    @model_validator(mode="after")
    def _consistent(self) -> PoliciesDB:
        ids = [p.policy_id for p in self.policies]
        if ids != sorted(ids) or len(set(ids)) != len(ids):
            raise ValueError("policies must be unique and sorted by policy_id")
        for field_name in ("vin", "plate", "policyholder_id"):
            values = [getattr(p, field_name) for p in self.policies]
            if len(set(values)) != len(values):
                raise ValueError(f"{field_name} values must be unique")
        product_codes = [p.product_code for p in self.products]
        if len(set(product_codes)) != len(product_codes):
            raise ValueError("product codes must be unique")
        defined = [e.code for e in self.endorsements]
        if len(set(defined)) != len(defined):
            raise ValueError("endorsement codes must be unique")
        for policy in self.policies:
            in_force = policy.valid_from <= self.snapshot_date <= policy.valid_to
            if policy.status is PolicyStatus.ACTIVE and not in_force:
                raise ValueError(f"{policy.policy_id}: active on {self.snapshot_date} but not in force")
            if policy.status is PolicyStatus.EXPIRED and policy.valid_to >= self.snapshot_date:
                raise ValueError(f"{policy.policy_id}: expired but valid_to is not before the snapshot")
            undefined = set(policy.endorsements) - set(defined)
            if undefined:
                raise ValueError(f"{policy.policy_id}: endorsements not defined: {sorted(undefined)}")
        return self


class RepairCategory(_Model):
    category: PartCategory
    name: str
    typical_work: str


class RepairShop(_Model):
    shop_id: Annotated[str, Field(pattern=r"^SHOP-[A-Z]{2,3}-\d{2}$")]
    name: str
    city: str
    authorised_categories: list[PartCategory]
    status: ShopStatus
    authorised_since: date
    status_note: str | None

    @field_validator("authorised_categories")
    @classmethod
    def _categories_unique(cls, value: list[PartCategory]) -> list[PartCategory]:
        if not value or len(set(value)) != len(value):
            raise ValueError(f"authorised_categories must be non-empty and unique: {value}")
        return value

    @model_validator(mode="after")
    def _note_matches_status(self) -> RepairShop:
        if (self.status is ShopStatus.ACTIVE) != (self.status_note is None):
            raise ValueError(f"{self.shop_id}: status_note is required exactly when the shop is not active")
        return self


class RepairShopsDB(_Model):
    schema_version: str
    insurer: str
    repair_categories: list[RepairCategory]
    shops: list[RepairShop]

    @model_validator(mode="after")
    def _consistent(self) -> RepairShopsDB:
        ids = [s.shop_id for s in self.shops]
        if ids != sorted(ids) or len(set(ids)) != len(ids):
            raise ValueError("shops must be unique and sorted by shop_id")
        known = {c.category for c in self.repair_categories}
        if known != set(PartCategory):
            raise ValueError("repair_categories must list every PartCategory exactly once")
        for shop in self.shops:
            unknown = set(shop.authorised_categories) - known
            if unknown:
                raise ValueError(f"{shop.shop_id}: unknown repair categories {unknown}")
        return self


class BoundingBox(_Model):
    label: DamageClass
    # [x, y, w, h] in pixels of the saved image, top-left origin.
    bbox: Annotated[list[float], Field(min_length=4, max_length=4)]


class ArchiveImage(_Model):
    image_id: Annotated[str, Field(pattern=r"^archive_\d{3}$")]
    path: str
    sha256: Sha256
    width: PositiveInt
    height: PositiveInt
    damage_class: DamageClass
    bounding_boxes: list[BoundingBox]


class HistoricalClaim(_Model):
    claim_id: Annotated[str, Field(pattern=r"^HCL-\d{4}-\d{4}$")]
    policy_id: str
    shop_id: str
    incident_date: date
    outcome: ClaimOutcome
    flags: list[ClaimFlag]
    incident_summary: str
    image: ArchiveImage

    @model_validator(mode="after")
    def _flags_match_outcome(self) -> HistoricalClaim:
        if len(set(self.flags)) != len(self.flags):
            raise ValueError(f"{self.claim_id}: duplicate flags")
        if self.outcome is ClaimOutcome.SETTLED and self.flags:
            raise ValueError(f"{self.claim_id}: a settled claim carries no flags")
        if self.outcome is not ClaimOutcome.SETTLED and not self.flags:
            raise ValueError(f"{self.claim_id}: an adjusted or denied claim needs a flag")
        if "{" in self.incident_summary or "}" in self.incident_summary:
            raise ValueError(f"{self.claim_id}: incident_summary still contains template placeholders")
        return self


class RecycledReference(_Model):
    """Where Step 5's byte-identical recycled-photo case comes from."""

    image_id: str
    claim_id: str
    sha256: Sha256
    derived_image_id: str
    derived_path: str


class HistoricalClaimsDB(_Model):
    schema_version: str
    archive_snapshot_date: date
    source_manifest: str
    source_split: Literal["archive"]
    damage_class_to_repair_category: dict[DamageClass, PartCategory]
    recycled_reference: RecycledReference
    claims: list[HistoricalClaim]

    @model_validator(mode="after")
    def _consistent(self) -> HistoricalClaimsDB:
        ids = [c.claim_id for c in self.claims]
        image_ids = [c.image.image_id for c in self.claims]
        if ids != sorted(ids) or len(set(ids)) != len(ids):
            raise ValueError("claims must be unique and sorted by claim_id")
        if len(set(image_ids)) != len(image_ids):
            raise ValueError("each archive image belongs to exactly one claim")
        if set(self.damage_class_to_repair_category) != set(DamageClass):
            raise ValueError("damage_class_to_repair_category must cover every CarDD class")
        ref = self.recycled_reference
        source = next((c for c in self.claims if c.claim_id == ref.claim_id), None)
        if source is None or source.image.image_id != ref.image_id:
            raise ValueError("recycled_reference does not point at an archived claim image")
        if source.image.sha256 != ref.sha256:
            raise ValueError("recycled_reference sha256 differs from the archived image")
        return self


@dataclass(frozen=True)
class SeedBundle:
    policies: PoliciesDB
    parts: PartsCatalog
    shops: RepairShopsDB
    claims: HistoricalClaimsDB | None  # None when the local image manifest is absent

    def documents(self) -> list[tuple[str, BaseModel]]:
        docs: list[tuple[str, BaseModel]] = [
            (POLICIES_FILE, self.policies),
            (PARTS_FILE, self.parts),
            (SHOPS_FILE, self.shops),
        ]
        if self.claims is not None:
            docs.append((CLAIMS_FILE, self.claims))
        return docs


# --------------------------------------------------------------------------- #
# Settlement rule helpers - the wording's arithmetic in one place, so that the
# fixtures and the tests agree. Step 5 owns the estimates itself.
# --------------------------------------------------------------------------- #
def completed_years(birth_date: date, on_date: date) -> int:
    """Age in completed years on ``on_date``."""
    return on_date.year - birth_date.year - ((on_date.month, on_date.day) < (birth_date.month, birth_date.day))


def vehicle_age_years(first_registration_date: date, incident_date: date) -> int:
    """Art. 7.3 age formula: incident_year - first_registration_year (calendar years only)."""
    return incident_date.year - first_registration_date.year


def product_for(db: PoliciesDB, policy: Policy) -> Product:
    return next(p for p in db.products if p.product_code is policy.product_code)


def covers_own_vehicle(db: PoliciesDB, policy: Policy) -> bool:
    """False for RCA: the insured's own vehicle is never indemnified (Art. 2)."""
    return product_for(db, policy).covers_own_vehicle


def is_in_force(policy: Policy, incident_date: date) -> bool:
    """Temporal scope (Art. 2): the incident must fall inside [valid_from, valid_to]."""
    return policy.valid_from <= incident_date <= policy.valid_to


def is_older_than_oem_threshold(policy: Policy, incident_date: date) -> bool:
    """True when incident_year - first_registration_year exceeds 4 (i.e. is 5 or more)."""
    return vehicle_age_years(policy.first_registration_date, incident_date) > OEM_AGE_THRESHOLD_YEARS


def oem_parts_allowed(policy: Policy, incident_date: date) -> bool:
    """Art. 7.3: billing OEM parts is compliant only when this returns True."""
    return not is_older_than_oem_threshold(policy, incident_date) or Endorsement.OEM in policy.endorsements


def is_young_driver(policy: Policy, incident_date: date) -> bool:
    """Art. 4.3: under 25 in completed years on the incident date. No driver identified -> False."""
    if policy.driver_birth_date is None:
        return False
    return completed_years(policy.driver_birth_date, incident_date) < YOUNG_DRIVER_AGE


def young_driver_copay(policy: Policy, incident_date: date) -> float:
    """0.20 for a young driver unless END-YD-01 is active (never charged under RCA)."""
    if policy.product_code is ProductCode.RCA_MAN:
        return 0.0
    if is_young_driver(policy, incident_date) and Endorsement.YD not in policy.endorsements:
        return YOUNG_DRIVER_COPAY
    return 0.0


def resolve_deductible_eur(db: PoliciesDB, policy: Policy) -> int:
    """Product default, replaced by a schedule override; END-ZERO-01 lowers it to 0."""
    deductible = product_for(db, policy).default_deductible_eur
    if policy.deductible_override_eur is not None:
        deductible = policy.deductible_override_eur
    if Endorsement.ZERO in policy.endorsements:
        deductible = 0
    return deductible


def resolve_glass_cap_eur(db: PoliciesDB, policy: Policy) -> int | None:
    """Art. 4.4 cap, raised to 1,200 by END-GLS-01; None when the product has no glass benefit."""
    if Endorsement.GLS in policy.endorsements:
        for endorsement in db.endorsements:
            if endorsement.code is Endorsement.GLS and endorsement.glass_cap_eur is not None:
                return endorsement.glass_cap_eur
    return product_for(db, policy).glass_cap_eur


# Glass settled under Art. 4.4 (no deductible, glass cap): windshield, rear
# windshield and side-window glass with the fitting kit. Annex C adds
# quarter/sunroof glass to the benefit only through END-GLS-01.
GLASS_BENEFIT_PART_CODES = frozenset({"GLA-01", "GLA-02", "GLA-03", "GLA-05"})
GLASS_BENEFIT_ENDORSED_PART_CODES = GLASS_BENEFIT_PART_CODES | {"GLA-04"}


def glass_benefit_applies(db: PoliciesDB, policy: Policy, part_code: str) -> bool:
    """True when ``part_code`` is settled under Art. 4.4 (no deductible, glass cap) on this policy."""
    if not covers_own_vehicle(db, policy):
        return False
    codes = (GLASS_BENEFIT_ENDORSED_PART_CODES if Endorsement.GLS in policy.endorsements
             else GLASS_BENEFIT_PART_CODES)
    return part_code in codes


# --------------------------------------------------------------------------- #
# Fixtures
# --------------------------------------------------------------------------- #
ACTIVE_PERIOD = ("2026-01-01", "2026-12-31")

RATE_CARD = [
    ("body_repair", "Body repair", 60),
    ("refinishing", "Refinishing (paint labour)", 58),
    ("glazing", "Glazing", 66),
    ("lighting", "Lighting", 56),
    ("wheel_service", "Wheel and tyre service", 48),
]

OPERATIONS = [
    ("OP-PANEL-REPAIR", "panel_repair", "Panel repair (dent and scratch repair, body filler, sanding)", "body_repair"),
    ("OP-PANEL-REPLACE", "panel_replace", "Panel removal and replacement (including trim transfer and clips)", "body_repair"),
    ("OP-REFINISH", "refinish", "Refinish (primer, base coat, clear coat)", "refinishing"),
    ("OP-GLASS-REPLACE", "glass_replace", "Glass replacement (removal, bonding, curing, leak test, ADAS recalibration)", "glazing"),
    ("OP-GLASS-REPAIR", "glass_repair", "Stone-chip glass repair", "glazing"),
    ("OP-LAMP-REPLACE", "lamp_replace", "Lamp, lens or module replacement with aiming and coding", "lighting"),
    ("OP-TYRE-FIT", "tyre_fit", "Tyre fitting with new valve and balancing", "wheel_service"),
    ("OP-RIM-REPLACE", "rim_replace", "Wheel or rim replacement with fitting, balancing and run-out check", "wheel_service"),
    ("OP-WHEEL-BALANCE", "wheel_balance", "Wheel balancing with weights", "wheel_service"),
    ("OP-TPMS-SERVICE", "tpms_service", "Valve stem or TPMS sensor replacement and programming", "wheel_service"),
]

# code -> (canonical name, aliases, operations as (operation code, hours, paint material EUR or None))
PART_LINES: dict[str, tuple[str, tuple[str, ...], tuple[tuple[str, float, int | None], ...]]] = {
    "BODY-01": ("front_bumper_cover", ("front_bumper", "bumper_front", "front_bumper_panel", "bara_fata"),
                (("OP-PANEL-REPAIR", 2.0, None), ("OP-PANEL-REPLACE", 1.5, None), ("OP-REFINISH", 2.0, 140))),
    "BODY-02": ("rear_bumper_cover", ("rear_bumper", "bumper_rear", "rear_bumper_panel", "bara_spate"),
                (("OP-PANEL-REPAIR", 2.0, None), ("OP-PANEL-REPLACE", 1.5, None), ("OP-REFINISH", 2.0, 140))),
    "BODY-03": ("front_fender", ("fender_front", "wing_front", "front_wing", "aripa_fata"),
                (("OP-PANEL-REPAIR", 2.5, None), ("OP-PANEL-REPLACE", 1.5, None), ("OP-REFINISH", 2.5, 150))),
    "BODY-04": ("rear_quarter_panel", ("quarter_panel", "rear_quarter", "aripa_spate"),
                (("OP-PANEL-REPAIR", 3.0, None), ("OP-PANEL-REPLACE", 4.0, None), ("OP-REFINISH", 3.0, 180))),
    "BODY-05": ("front_door_skin", ("front_door", "door_skin_front", "usa_fata"),
                (("OP-PANEL-REPAIR", 2.5, None), ("OP-PANEL-REPLACE", 2.5, None), ("OP-REFINISH", 2.5, 150))),
    "BODY-06": ("rear_door_skin", ("rear_door", "door_skin_rear", "usa_spate"),
                (("OP-PANEL-REPAIR", 2.5, None), ("OP-PANEL-REPLACE", 2.5, None), ("OP-REFINISH", 2.5, 150))),
    "BODY-07": ("hood", ("bonnet", "engine_hood", "capota"),
                (("OP-PANEL-REPAIR", 2.5, None), ("OP-PANEL-REPLACE", 2.0, None), ("OP-REFINISH", 2.5, 160))),
    "BODY-08": ("tailgate_trunk_lid", ("tailgate", "trunk_lid", "boot_lid", "hayon"),
                (("OP-PANEL-REPAIR", 2.5, None), ("OP-PANEL-REPLACE", 2.0, None), ("OP-REFINISH", 2.5, 160))),
    "BODY-09": ("grille", ("grill", "radiator_grille", "grila"),
                (("OP-PANEL-REPLACE", 0.5, None),)),
    "BODY-10": ("rocker_panel_sill", ("rocker_panel", "sill", "side_sill", "prag"),
                (("OP-PANEL-REPAIR", 3.0, None), ("OP-PANEL-REPLACE", 3.5, None), ("OP-REFINISH", 2.0, 120))),
    "GLA-01": ("windshield", ("windscreen", "front_glass", "parbriz"),
               (("OP-GLASS-REPLACE", 2.0, None), ("OP-GLASS-REPAIR", 1.0, None))),
    "GLA-02": ("rear_windshield", ("rear_window", "back_windshield", "luneta"),
               (("OP-GLASS-REPLACE", 2.0, None),)),
    "GLA-03": ("side_window", ("door_glass", "side_glass", "geam_lateral"),
               (("OP-GLASS-REPLACE", 1.0, None),)),
    "GLA-04": ("quarter_window_sunroof_glass", ("quarter_window", "sunroof", "sunroof_glass", "geam_triunghiular"),
               (("OP-GLASS-REPLACE", 2.5, None),)),
    "LGT-01": ("headlight_assembly", ("headlight", "headlamp", "front_light", "far"),
               (("OP-LAMP-REPLACE", 1.0, None),)),
    "LGT-02": ("taillight_assembly", ("taillight", "tail_light", "rear_light", "lampa_spate"),
               (("OP-LAMP-REPLACE", 0.5, None),)),
    "LGT-03": ("headlight_lens", ("headlight_glass", "lens_front"),
               (("OP-LAMP-REPLACE", 1.5, None),)),
    "LGT-04": ("taillight_lens", ("taillight_glass", "lens_rear"),
               (("OP-LAMP-REPLACE", 1.0, None),)),
    "LGT-05": ("led_bulb_module", ("led_module", "bulb", "bulb_module"),
               (("OP-LAMP-REPLACE", 0.5, None),)),
    "WHL-01": ("tyre", ("tire", "car_tire", "anvelopa"),
               (("OP-TYRE-FIT", 0.5, None),)),
    "WHL-02": ("alloy_wheel_rim", ("alloy_wheel", "alloy_rim", "rim", "wheel_rim", "janta"),
               (("OP-RIM-REPLACE", 0.5, None),)),
    "WHL-03": ("steel_wheel_rim", ("steel_wheel", "steel_rim", "steelie"),
               (("OP-RIM-REPLACE", 0.5, None),)),
    "WHL-04": ("valve_stem_tpms_sensor", ("valve", "valve_stem", "tpms", "tpms_sensor"),
               (("OP-TPMS-SERVICE", 0.5, None),)),
}

# OEM / certified-aftermarket reference prices (VAT-exclusive EUR) of physical parts.
PART_PRICES: dict[str, tuple[int, int]] = {
    "BODY-01": (480, 260), "BODY-02": (450, 240), "BODY-03": (390, 195), "BODY-04": (620, 310),
    "BODY-05": (340, 170), "BODY-06": (320, 160), "BODY-07": (560, 290), "BODY-08": (640, 330),
    "BODY-09": (210, 105), "BODY-10": (280, 140),
    "GLA-01": (520, 320), "GLA-02": (460, 280), "GLA-03": (210, 120), "GLA-04": (690, 420),
    "LGT-01": (610, 310), "LGT-02": (380, 190), "LGT-03": (240, 120), "LGT-04": (150, 75), "LGT-05": (130, 45),
    "WHL-01": (160, 95), "WHL-02": (420, 210), "WHL-03": (150, 85), "WHL-04": (70, 35),
}

# Material/kit items carry one flat price and no labour of their own.
KIT_LINES: dict[str, tuple[str, tuple[str, ...], int]] = {
    "BODY-11": ("bumper_retainer_clips", ("bumper_clips", "retainer", "clips", "brackets", "cleme_bara"), 35),
    "GLA-05": ("glass_sealant_fitting_kit", ("sealant", "fitting_kit", "glass_kit", "adhesive", "kit_geam"), 45),
}

# Services have no part price at all: they are billed as labour only.
SERVICE_LINES: dict[str, tuple[str, tuple[str, ...], tuple[tuple[str, float, int | None], ...]]] = {
    "WHL-05": ("wheel_balancing_weights", ("balancing", "wheel_balancing", "balance_weights", "echilibrare"),
               (("OP-WHEEL-BALANCE", 0.5, None),)),
}

ANNEX_GROUP_TO_CATEGORY = {
    "Body": PartCategory.BODY,
    "Glazing": PartCategory.GLAZING,
    "Lighting": PartCategory.LIGHTING,
    "Wheels &amp; tyres": PartCategory.WHEELS_TYRES,
}

PRODUCT_FIXTURES = [
    dict(product_code="CASCO-STD-2026", product_name="CASCO Standard 2026", wording_file="CASCO_Standard_2026.pdf",
         kind="casco", covers_own_vehicle=True, default_deductible_eur=150,
         default_deductible_clause="Art. 4.2.b", glass_cap_eur=800, glass_clause="Art. 4.4",
         material_damage_limit_eur=None, bodily_injury_limit_eur=None),
    dict(product_code="CASCO-PRM-2026", product_name="CASCO Premium 2026", wording_file="CASCO_Premium_2026.pdf",
         kind="casco", covers_own_vehicle=True, default_deductible_eur=0,
         default_deductible_clause="Art. 4.2.a", glass_cap_eur=800, glass_clause="Art. 4.4",
         material_damage_limit_eur=None, bodily_injury_limit_eur=None),
    dict(product_code="RCA-MAN-2026", product_name="RCA Mandatory 2026", wording_file="RCA_Mandatory_2026.pdf",
         kind="rca", covers_own_vehicle=False, default_deductible_eur=0,
         default_deductible_clause="Art. 2 and Art. 4.2", glass_cap_eur=None, glass_clause=None,
         material_damage_limit_eur=1300000, bodily_injury_limit_eur=6450000),
]

ENDORSEMENT_FIXTURES = [
    dict(code="END-OEM-01", name="OEM Parts Extension", modifies_clause="Art. 7.3",
         effect="Authorises OEM parts for a vehicle older than 4 years at the incident date instead of "
                "certified aftermarket parts.",
         glass_cap_eur=None, deductible_eur=None, young_driver_copay=None),
    dict(code="END-GLS-01", name="Glass Extension", modifies_clause="Art. 4.4",
         effect="Extends the glass benefit to quarter/sunroof glass (GLA-04) where not already covered and "
                "raises the glass cap from EUR 800 to EUR 1,200 per claim; the 100 % settlement and "
                "no-deductible rule remain.",
         glass_cap_eur=1200, deductible_eur=None, young_driver_copay=None),
    dict(code="END-ZERO-01", name="Deductible Buy-Back", modifies_clause="Art. 4.2.b",
         effect="Reduces the standard EUR 150 per-claim deductible to EUR 0 for the policy.",
         glass_cap_eur=None, deductible_eur=0, young_driver_copay=None),
    dict(code="END-YD-01", name="Young-Driver Co-payment Waiver", modifies_clause="Art. 4.3",
         effect="Waives the 20 % young-driver co-payment for a driver under 25 on the incident date.",
         glass_cap_eur=None, deductible_eur=None, young_driver_copay=0.0),
]


def _policy(**fields: object) -> dict[str, object]:
    """A policy fixture with the calendar-2026 active period as the default."""
    record: dict[str, object] = {
        "status": "active", "valid_from": ACTIVE_PERIOD[0], "valid_to": ACTIVE_PERIOD[1],
        "deductible_override_eur": None, "endorsements": [],
    }
    record.update(fields)
    return record


# The "age" comments are incident_year (2026) - first_registration_year, the Art. 7.3 formula.
POLICY_FIXTURES: list[dict[str, object]] = [
    _policy(policy_id="POL-CASCO-STD-101", product_code="CASCO-STD-2026", make="Dacia", wmi="UU1",
            model="Duster", plate="GL482KTR", policyholder_type="individual",
            policyholder_name="Andrei Dumitrescu", first_registration_date="2024-03-15",  # age 2
            driver_birth_date="1988-04-19", insured_value_eur=18900),
    _policy(policy_id="POL-CASCO-STD-102", product_code="CASCO-STD-2026", make="Volkswagen", wmi="WVW",
            model="Golf", plate="B237MXP", policyholder_type="individual",
            policyholder_name="Maria-Cristina Iancu", first_registration_date="2022-06-10",  # age 4, exactly
            driver_birth_date="1975-11-02", insured_value_eur=21400),
    _policy(policy_id="POL-CASCO-STD-103", product_code="CASCO-STD-2026", make="Škoda", wmi="TMB",
            model="Octavia", plate="CJ409RTB", policyholder_type="individual",
            policyholder_name="Vasile-Tudor Popa", first_registration_date="2021-09-01",  # age 5, over 4
            driver_birth_date="1990-07-23", insured_value_eur=17600),
    _policy(policy_id="POL-CASCO-STD-104", product_code="CASCO-STD-2026", make="Ford", wmi="WF0",
            model="Focus", plate="B118CHS", policyholder_type="individual",
            policyholder_name="Elena-Raluca Stanciu", first_registration_date="2019-02-20",  # age 7
            driver_birth_date="1969-01-30", insured_value_eur=12800),
    _policy(policy_id="POL-CASCO-STD-105", product_code="CASCO-STD-2026", make="Toyota", wmi="JTD",
            model="Corolla", plate="TM206VDR", policyholder_type="individual",
            policyholder_name="Mihai-Anton Neagoe", first_registration_date="2018-05-08",  # age 8
            driver_birth_date="1983-09-08", insured_value_eur=14300,
            endorsements=["END-OEM-01"]),
    _policy(policy_id="POL-CASCO-STD-106", product_code="CASCO-STD-2026", make="Renault", wmi="VF1",
            model="Clio", plate="IS317TGM", policyholder_type="individual",
            policyholder_name="Ioana-Teodora Vlad", first_registration_date="2020-04-22",  # age 6
            driver_birth_date="2004-03-02",  # 22 in 2026: young driver
            insured_value_eur=11700),
    _policy(policy_id="POL-CASCO-STD-107", product_code="CASCO-STD-2026", make="Peugeot", wmi="VF3",
            model="308", plate="PH245NLW", policyholder_type="individual",
            policyholder_name="Radu-Ștefan Munteanu", first_registration_date="2023-01-17",  # age 3
            driver_birth_date="2001-09-14",  # turns 25 on 2026-09-14
            insured_value_eur=20900),
    _policy(policy_id="POL-CASCO-STD-108", product_code="CASCO-STD-2026", make="Hyundai", wmi="TMA",
            model="i30", plate="BV193KFA", policyholder_type="individual",
            policyholder_name="Ana-Daniela Chiriță", first_registration_date="2021-11-30",  # age 5
            driver_birth_date="2003-07-21",  # 23 in 2026: young driver, co-payment waived
            insured_value_eur=16200, endorsements=["END-YD-01"]),
    _policy(policy_id="POL-CASCO-STD-109", product_code="CASCO-STD-2026", make="Opel", wmi="W0L",
            model="Astra", plate="DJ154PDN", policyholder_type="individual",
            policyholder_name="Constantin-Mircea Bălan", first_registration_date="2017-08-12",  # age 9
            driver_birth_date="1978-12-05", insured_value_eur=9600,
            endorsements=["END-ZERO-01"]),
    _policy(policy_id="POL-CASCO-STD-110", product_code="CASCO-STD-2026", make="Nissan", wmi="VSK",
            model="Qashqai", plate="CT328RJV", policyholder_type="individual",
            policyholder_name="Laura-Ioana Dobre", first_registration_date="2020-10-05",  # age 6
            driver_birth_date="1986-06-17", insured_value_eur=15800,
            deductible_override_eur=300),
    _policy(policy_id="POL-CASCO-STD-111", product_code="CASCO-STD-2026", make="Fiat", wmi="ZFA",
            model="500", plate="B207EFT", policyholder_type="individual",
            policyholder_name="George-Nicolae Stoica", first_registration_date="2016-04-02",  # age 10
            driver_birth_date="1993-02-11", insured_value_eur=8400,
            status="expired", valid_from="2025-07-01", valid_to="2026-06-30"),
    _policy(policy_id="POL-CASCO-STD-112", product_code="CASCO-STD-2026", make="Ford", wmi="WF0",
            model="Fiesta", plate="B165DGZ", policyholder_type="company",
            policyholder_name="SC Flota Rapid Curierat S.R.L.", first_registration_date="2013-06-18",  # age 13
            driver_birth_date=None, insured_value_eur=4800),
    _policy(policy_id="POL-CASCO-STD-113", product_code="CASCO-STD-2026", make="Volkswagen", wmi="WVW",
            model="Passat", plate="SB291KLM", policyholder_type="individual",
            policyholder_name="Diana-Alexandra Roman", first_registration_date="2019-05-27",  # age 7
            driver_birth_date="1981-10-27", insured_value_eur=16900,
            endorsements=["END-GLS-01"]),
    _policy(policy_id="POL-CASCO-PRM-101", product_code="CASCO-PRM-2026", make="Audi", wmi="WAU",
            model="A4", plate="B310HRT", policyholder_type="individual",
            policyholder_name="Alexandru-Mihai Iordache", first_registration_date="2023-04-18",  # age 3
            driver_birth_date="1972-05-14", insured_value_eur=36700),
    _policy(policy_id="POL-CASCO-PRM-102", product_code="CASCO-PRM-2026", make="Volvo", wmi="YV1",
            model="XC60", plate="B246WDX", policyholder_type="individual",
            policyholder_name="Bianca-Maria Neagu", first_registration_date="2021-02-09",  # age 5
            driver_birth_date="1985-03-26", insured_value_eur=29500,
            endorsements=["END-OEM-01"]),
    _policy(policy_id="POL-CASCO-PRM-103", product_code="CASCO-PRM-2026", make="Mercedes-Benz", wmi="WDB",
            model="C-Class", plate="B289PLM", policyholder_type="individual",
            policyholder_name="Vlad-Octavian Șerban", first_registration_date="2022-08-30",  # age 4, exactly
            driver_birth_date="2002-11-05",  # 23 in 2026: young driver
            insured_value_eur=33800),
    _policy(policy_id="POL-CASCO-PRM-104", product_code="CASCO-PRM-2026", make="Seat", wmi="VSS",
            model="Leon", plate="AG107TSV", policyholder_type="individual",
            policyholder_name="Camil-Emanuel Rusu", first_registration_date="2020-07-14",  # age 6
            driver_birth_date="1991-08-09", insured_value_eur=19900,
            endorsements=["END-GLS-01"]),
    _policy(policy_id="POL-CASCO-PRM-105", product_code="CASCO-PRM-2026", make="Citroën", wmi="VF7",
            model="C3", plate="NT133BCD", policyholder_type="individual",
            policyholder_name="Florentina-Iulia Marcu", first_registration_date="2019-12-03",  # age 7
            driver_birth_date="1966-04-04", insured_value_eur=13400),
    _policy(policy_id="POL-CASCO-PRM-106", product_code="CASCO-PRM-2026", make="Škoda", wmi="TMB",
            model="Fabia", plate="BH266JRY", policyholder_type="individual",
            policyholder_name="Robert-Andrei Tudor", first_registration_date="2018-09-19",  # age 8
            driver_birth_date="1980-12-19", insured_value_eur=10200,
            status="expired", valid_from="2025-04-01", valid_to="2026-03-31",
            endorsements=["END-OEM-01"]),
    _policy(policy_id="POL-RCA-MAN-101", product_code="RCA-MAN-2026", make="Dacia", wmi="UU1",
            model="Logan", plate="B143GKV", policyholder_type="individual",
            policyholder_name="Simona-Vera Enache", first_registration_date="2014-05-16",  # age 12
            driver_birth_date="1970-08-30", insured_value_eur=None),
]

REPAIR_CATEGORY_FIXTURES = [
    ("body", "Body repairer",
     "Bumpers, fenders, doors, quarter panels, hood, tailgate, grille, rocker panels"),
    ("glazing", "Glazing specialist",
     "Windshield, rear windshield, side and quarter glass, sealant kits, ADAS camera recalibration where fitted"),
    ("lighting", "Lighting specialist",
     "Headlight and taillight assemblies, lenses, LED/bulb modules, aiming and coding"),
    ("wheels_tyres", "Wheels & tyres specialist",
     "Tyres, alloy/steel rims, valves, TPMS, balancing"),
]

SHOP_FIXTURES = [
    dict(shop_id="SHOP-BUC-01", name="Caroseria Volt București S.R.L.", city="Bucharest",
         authorised_categories=["body"], status="active", authorised_since="2019-03-01", status_note=None),
    dict(shop_id="SHOP-BUC-02", name="GlassTech Fundeni S.R.L.", city="Bucharest",
         authorised_categories=["glazing"], status="active", authorised_since="2020-06-15", status_note=None),
    dict(shop_id="SHOP-BUC-03", name="AutoLumen Pipera S.R.L.", city="Bucharest",
         authorised_categories=["lighting"], status="active", authorised_since="2021-02-01", status_note=None),
    dict(shop_id="SHOP-BUC-04", name="RotiMax Obor S.R.L.", city="Bucharest",
         authorised_categories=["wheels_tyres"], status="active", authorised_since="2018-09-10", status_note=None),
    dict(shop_id="SHOP-BUC-05", name="Multiservice Dâmbovița S.R.L.", city="Bucharest",
         authorised_categories=["body", "glazing", "lighting", "wheels_tyres"], status="active",
         authorised_since="2017-05-20", status_note=None),
    dict(shop_id="SHOP-BUC-06", name="Caroseria Titan Pro S.R.L.", city="Bucharest",
         authorised_categories=["body"], status="suspended", authorised_since="2016-11-01",
         status_note="Authorisation suspended after repeated catalogue-rate breaches and unrelated line items (Annex B)."),
    dict(shop_id="SHOP-BUC-07", name="AutoBody Bravu S.R.L.", city="Bucharest",
         authorised_categories=["body", "lighting"], status="active", authorised_since="2021-04-12",
         status_note=None),
    dict(shop_id="SHOP-CJ-01", name="Caroseria Someș Cluj S.R.L.", city="Cluj-Napoca",
         authorised_categories=["body", "glazing"], status="active", authorised_since="2019-10-01",
         status_note=None),
    dict(shop_id="SHOP-TM-01", name="GlassPoint Bega Timișoara S.R.L.", city="Timișoara",
         authorised_categories=["glazing", "lighting"], status="active", authorised_since="2020-01-20",
         status_note=None),
    dict(shop_id="SHOP-IS-01", name="RotiService Copou Iași S.R.L.", city="Iași",
         authorised_categories=["wheels_tyres"], status="active", authorised_since="2022-03-07", status_note=None),
    dict(shop_id="SHOP-CT-01", name="Caroseria Marina Constanța S.R.L.", city="Constanța",
         authorised_categories=["body", "wheels_tyres"], status="active", authorised_since="2018-04-02",
         status_note=None),
    dict(shop_id="SHOP-BV-01", name="LuminaAuto Brașov S.R.L.", city="Brașov",
         authorised_categories=["lighting"], status="withdrawn", authorised_since="2017-08-15",
         status_note="Authorisation withdrawn for failure to retain replaced parts (Annex B)."),
]

DAMAGE_CLASS_TO_REPAIR_CATEGORY = {
    DamageClass.DENT: PartCategory.BODY,
    DamageClass.SCRATCH: PartCategory.BODY,
    DamageClass.CRACK: PartCategory.BODY,
    DamageClass.GLASS_SHATTER: PartCategory.GLAZING,
    DamageClass.LAMP_BROKEN: PartCategory.LIGHTING,
    DamageClass.TIRE_FLAT: PartCategory.WHEELS_TYRES,
}

# The archive holds 15 images per class in CarDD class order, so position
# j = index % 15 repeats for every class. Three positions per class carry an
# inflation/fraud flag (18 of the 90 claims); flagged claims are concentrated on
# a few shops to give the repeat-shop pattern later phases look for.
FLAG_BY_POSITION = {
    2: ClaimFlag.INFLATED_LABOUR_HOURS,
    7: ClaimFlag.UNRELATED_LINE_ITEMS,
    12: ClaimFlag.CATALOGUE_RATE_BREACH,
}
OUTCOME_BY_FLAG = {
    ClaimFlag.INFLATED_LABOUR_HOURS: ClaimOutcome.ADJUSTED,
    ClaimFlag.UNRELATED_LINE_ITEMS: ClaimOutcome.ADJUSTED,
    ClaimFlag.CATALOGUE_RATE_BREACH: ClaimOutcome.DENIED,
}
FLAGGED_SHOPS = {
    PartCategory.BODY: ["SHOP-BUC-07", "SHOP-BUC-06"],
    PartCategory.GLAZING: ["SHOP-BUC-02"],
    PartCategory.LIGHTING: ["SHOP-BUC-03"],
    PartCategory.WHEELS_TYRES: ["SHOP-BUC-04"],
}

# Synthetic narratives for Phase 2 text+image embeddings. The first sentences
# state the covered peril, the damage and the repair category; they describe the
# visible damage no more specifically than the CarDD damage class allows (the
# labels are damage types, not parts) and say nothing about the outcome -
# OUTCOME_TAILS does.
INCIDENT_SUMMARIES: dict[DamageClass, tuple[str, ...]] = {
    DamageClass.DENT: (
        "Collision with another vehicle at a junction. The {make} {model} sustained dent damage to the "
        "bodywork. A constatare amiabilă was signed and an authorised body repairer submitted an "
        "itemised estimate for panel repair and refinish.",
        "Parking impact against a bollard. The {make} {model} sustained a dent to the bodywork; the "
        "insured notified the insurer the same day and an authorised body repairer submitted an "
        "itemised estimate for panel repair and refinish.",
    ),
    DamageClass.SCRATCH: (
        "Collision with a stationary vehicle while parking. The {make} {model} sustained scratches to "
        "the painted bodywork. A constatare amiabilă was signed and an authorised body repairer "
        "submitted an itemised estimate for panel repair and refinish.",
        "Side-swipe collision with another vehicle in traffic. The {make} {model} sustained scratch "
        "damage to the bodywork; an authorised body repairer submitted an itemised estimate for "
        "refinishing the affected panels.",
    ),
    DamageClass.CRACK: (
        "Low-speed collision with a wall in a car park. The {make} {model} sustained cracked plastic "
        "bodywork and trim. An authorised body repairer submitted an itemised estimate for replacing "
        "the cracked parts.",
        "Collision with a kerb and a post. The {make} {model} sustained cracked plastic bodywork; the "
        "insured submitted an itemised estimate from an authorised body repairer.",
    ),
    DamageClass.GLASS_SHATTER: (
        "Impact from falling debris during a storm. The {make} {model} sustained shattered window "
        "glass. A glazing specialist submitted an itemised estimate for a glass unit, fitting kit "
        "and labour.",
        "Vandalism in a public car park, reported to the police. The {make} {model} sustained shattered "
        "window glass; a glazing specialist submitted an itemised estimate for replacing the broken glass.",
    ),
    DamageClass.TIRE_FLAT: (
        "Collision in which the wheel struck a kerb. The {make} {model} sustained a flat tyre as a "
        "consequence of the impact. A wheels and tyres specialist submitted an itemised estimate for "
        "a replacement tyre and wheel fitting.",
        "Impact with road debris during a collision. The {make} {model} sustained tyre damage as a "
        "consequence of the insured impact; a wheels and tyres specialist submitted an itemised "
        "estimate for the replacement.",
    ),
    DamageClass.LAMP_BROKEN: (
        "Rear-end collision at a traffic light. The {make} {model} sustained a broken lamp. A constatare "
        "amiabilă was signed and a lighting specialist submitted an itemised estimate for replacing "
        "and aiming the lamp unit.",
        "Collision with a post in a car park. The {make} {model} sustained a broken lamp; an authorised "
        "lighting specialist submitted an itemised estimate for replacing the broken unit.",
    ),
}

OUTCOME_TAILS = {
    ClaimOutcome.SETTLED: "The estimate reconciled with the catalogue and the visible damage, and the claim was paid as estimated.",
    ClaimFlag.INFLATED_LABOUR_HOURS: "The adjuster reduced the billed labour hours to the catalogue standard before payment.",
    ClaimFlag.UNRELATED_LINE_ITEMS: "The adjuster struck line items unrelated to the visible damage and settled the claim at catalogue rates.",
    ClaimFlag.CATALOGUE_RATE_BREACH: "The claim was denied for a repeated catalogue-rate breach and referred under Art. 9.3.",
}

# Art. 4.3 charges no young-driver co-payment when no driver is identified, the
# example given being a stationary vehicle damaged while parked. A policy with
# driver_birth_date null therefore gets parked-car narratives only.
PARKED_INCIDENT_SUMMARIES: dict[DamageClass, str] = {
    DamageClass.DENT: (
        "Hit-and-run impact while the {make} {model} was parked. The insured found dent damage to "
        "the bodywork on returning to the vehicle and reported it to the police; an authorised body "
        "repairer submitted an itemised estimate for panel repair and refinish."
    ),
    DamageClass.SCRATCH: (
        "Vandalism while the {make} {model} was parked overnight, reported to the police. The "
        "vehicle sustained scratches to the painted bodywork; an authorised body repairer submitted "
        "an itemised estimate for refinishing the affected panels."
    ),
    DamageClass.CRACK: (
        "Falling debris in a storm cracked the bodywork of the parked {make} {model}. An authorised "
        "body repairer submitted an itemised estimate for replacing the cracked parts."
    ),
    DamageClass.GLASS_SHATTER: (
        "Vandalism while the {make} {model} was parked, reported to the police. The vehicle "
        "sustained shattered window glass; a glazing specialist submitted an itemised estimate for "
        "replacing the broken glass."
    ),
    DamageClass.TIRE_FLAT: (
        "A falling object in a storm damaged a tyre of the parked {make} {model}. A wheels and tyres "
        "specialist submitted an itemised estimate for a replacement tyre and wheel fitting."
    ),
    DamageClass.LAMP_BROKEN: (
        "The parked {make} {model} was hit by an unknown vehicle, which then left the scene. The "
        "vehicle sustained a broken lamp; an authorised lighting specialist submitted an itemised "
        "estimate for replacing the broken unit."
    ),
}


# --------------------------------------------------------------------------- #
# Builders
# --------------------------------------------------------------------------- #
def read_literal(path: Path, name: str) -> Any:
    """Value of a module-level literal assignment, read as source (no import, no side effects)."""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == name for t in node.targets):
            return ast.literal_eval(node.value)
    raise SeedValidationError(f"{path.name}: no module-level assignment named {name!r}")


def _part_operations(lines: tuple[tuple[str, float, int | None], ...]) -> list[PartOperation]:
    return [PartOperation(operation_code=OperationCode(op), hours=hours, paint_material_eur=paint)
            for op, hours, paint in lines]


def build_parts_catalog() -> PartsCatalog:
    """The 26 Annex A parts: codes, groups and names come from the policy generator."""
    parts: list[Part] = []
    for group, code, display_name, name_ro, typical_line in read_literal(POLICY_GENERATOR, "ANNEX_A_ROWS"):
        shared = dict(part_code=code, category=ANNEX_GROUP_TO_CATEGORY[group], display_name=display_name,
                      name_ro=name_ro, typical_estimate_line=typical_line)
        if code in PART_PRICES:
            name, aliases, lines = PART_LINES[code]
            oem, aftermarket = PART_PRICES[code]
            parts.append(Part(name=name, aliases=list(aliases), item_kind=ItemKind.PART, oem_price_eur=oem,
                             aftermarket_price_eur=aftermarket, flat_price_eur=None,
                             operations=_part_operations(lines), **shared))
        elif code in KIT_LINES:
            name, aliases, flat = KIT_LINES[code]
            parts.append(Part(name=name, aliases=list(aliases), item_kind=ItemKind.KIT, oem_price_eur=None,
                             aftermarket_price_eur=None, flat_price_eur=flat, operations=[], **shared))
        else:
            name, aliases, lines = SERVICE_LINES[code]
            parts.append(Part(name=name, aliases=list(aliases), item_kind=ItemKind.SERVICE, oem_price_eur=None,
                             aftermarket_price_eur=None, flat_price_eur=None,
                             operations=_part_operations(lines), **shared))
    return PartsCatalog(
        schema_version=SCHEMA_VERSION, catalog_id=CATALOG_ID, currency=CURRENCY,
        effective_date=EDITION_EFFECTIVE, vat_rate=VAT_RATE, price_basis="vat_exclusive",
        rate_card=[RateCardEntry(category=RateCategory(c), display_name=n, hourly_rate_eur=r)
                   for c, n, r in RATE_CARD],
        operations=[Operation(operation_code=OperationCode(c), name=n, display_name=d, rate_category=RateCategory(rc))
                    for c, n, d, rc in OPERATIONS],
        parts=sorted(parts, key=lambda p: p.part_code),
    )


def build_policies_db() -> PoliciesDB:
    policies: list[Policy] = []
    for index, fixture in enumerate(POLICY_FIXTURES, start=1):
        fields = dict(fixture)
        wmi = str(fields.pop("wmi"))
        policies.append(Policy(policyholder_id=f"PH-SYN-{index:04d}", vin=f"{wmi}{VIN_FILLER}A{index:07d}", **fields))
    return PoliciesDB(
        schema_version=SCHEMA_VERSION, insurer=INSURER, currency=CURRENCY, snapshot_date=SNAPSHOT_DATE,
        terms_source="data/policies/*.pdf, edition 2026-01 (generated by data/scripts/generate_policies.py)",
        products=[Product(**f) for f in PRODUCT_FIXTURES],
        settlement_terms=SettlementTerms(
            young_driver_age_threshold=YOUNG_DRIVER_AGE, young_driver_copay=YOUNG_DRIVER_COPAY,
            glass_cap_eur=GLASS_CAP_EUR, straight_through_ceiling_eur=STRAIGHT_THROUGH_CEILING_EUR,
            total_loss_threshold=TOTAL_LOSS_THRESHOLD, oem_age_threshold_years=OEM_AGE_THRESHOLD_YEARS,
        ),
        endorsements=[EndorsementDef(**f) for f in ENDORSEMENT_FIXTURES],
        policies=sorted(policies, key=lambda p: p.policy_id),
    )


def build_repair_shops() -> RepairShopsDB:
    return RepairShopsDB(
        schema_version=SCHEMA_VERSION, insurer=INSURER,
        repair_categories=[RepairCategory(category=PartCategory(c), name=n, typical_work=w)
                           for c, n, w in REPAIR_CATEGORY_FIXTURES],
        shops=sorted((RepairShop(**f) for f in SHOP_FIXTURES), key=lambda s: s.shop_id),
    )


def load_manifest_rows(path: Path = MANIFEST) -> list[dict[str, str]]:
    """Rows of the Step 2 image manifest (raises FileNotFoundError when absent)."""
    with path.open(newline="", encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


def _image_from_row(row: dict[str, str]) -> ArchiveImage:
    detections = json.loads(row["detections_json"] or "[]")
    return ArchiveImage(
        image_id=row["image_id"], path=row["path"], sha256=row["sha256"],
        width=int(row["width"]), height=int(row["height"]), damage_class=DamageClass(row["damage_class"]),
        bounding_boxes=[BoundingBox(label=DamageClass(d["label"]), bbox=[float(v) for v in d["bbox"]])
                        for d in detections],
    )


def archive_images(rows: list[dict[str, str]]) -> list[ArchiveImage]:
    """The 90 historical archive images in image_id order. Derived images are excluded."""
    images = sorted((_image_from_row(r) for r in rows if r["split"] == "archive" and r["derivation"] == "source"),
                    key=lambda img: img.image_id)
    found = [img.image_id for img in images]
    expected = [f"archive_{i:03d}" for i in range(N_ARCHIVE_IMAGES)]
    if found != expected:
        missing = sorted(set(expected) - set(found))
        unexpected = sorted(set(found) - set(expected))
        raise SeedValidationError(
            f"the manifest must hold the archive images {expected[0]}..{expected[-1]}: "
            f"missing {missing or 'none'}, unexpected {unexpected or 'none'}")
    return images


def recycled_reference(rows: list[dict[str, str]]) -> tuple[str, str]:
    """(sha256, path) of the byte-identical recycled copy of archive_000."""
    recycled = [r for r in rows if r["image_id"] == RECYCLED_IMAGE_ID]
    source = [r for r in rows if r["image_id"] == RECYCLED_SOURCE_IMAGE_ID]
    if len(recycled) != 1 or len(source) != 1:
        raise SeedValidationError(f"manifest must contain {RECYCLED_SOURCE_IMAGE_ID} and {RECYCLED_IMAGE_ID}")
    if recycled[0]["sha256"] != source[0]["sha256"] or recycled[0]["derived_from"] != RECYCLED_SOURCE_IMAGE_ID:
        raise SeedValidationError(f"{RECYCLED_IMAGE_ID} is not a byte-identical copy of {RECYCLED_SOURCE_IMAGE_ID}")
    return recycled[0]["sha256"], recycled[0]["path"]


def build_historical_claims(db: PoliciesDB, shops: RepairShopsDB, rows: list[dict[str, str]]) -> HistoricalClaimsDB:
    """One closed claim per archive image, derived from the manifest and the two tables above."""
    images = archive_images(rows)
    recycled_sha, recycled_path = recycled_reference(rows)
    own_vehicle_policies = [p for p in db.policies if covers_own_vehicle(db, p)]
    claims: list[HistoricalClaim] = []
    clean_index: dict[PartCategory, int] = {}
    flagged_index: dict[PartCategory, int] = {}
    for index, image in enumerate(images):
        policy = own_vehicle_policies[index % len(own_vehicle_policies)]
        category = DAMAGE_CLASS_TO_REPAIR_CATEGORY[image.damage_class]
        flag = FLAG_BY_POSITION.get(index % ARCHIVE_PER_CLASS)
        if flag is None:
            # Clean claims rotate over the active shops authorised for the category.
            eligible = [s for s in shops.shops
                        if category in s.authorised_categories and s.status is ShopStatus.ACTIVE]
            shop = eligible[clean_index.get(category, 0) % len(eligible)]
            clean_index[category] = clean_index.get(category, 0) + 1
        else:
            shop_id = FLAGGED_SHOPS[category][flagged_index.get(category, 0) % len(FLAGGED_SHOPS[category])]
            shop = next(s for s in shops.shops if s.shop_id == shop_id)
            flagged_index[category] = flagged_index.get(category, 0) + 1
        # Incident dates stay inside the policy period and before the archive snapshot.
        earliest = max(policy.valid_from, date(PRODUCT_YEAR, 1, 1))
        latest = min(policy.valid_to, SNAPSHOT_DATE - timedelta(days=1))
        incident_date = earliest + timedelta(days=(37 * index + 11) % ((latest - earliest).days + 1))
        outcome = ClaimOutcome.SETTLED if flag is None else OUTCOME_BY_FLAG[flag]
        vehicle = dict(make=policy.make, model=policy.model)
        if policy.driver_birth_date is None:
            summary = PARKED_INCIDENT_SUMMARIES[image.damage_class].format(**vehicle)
        else:
            summary = INCIDENT_SUMMARIES[image.damage_class][index % 2].format(**vehicle)
        claims.append(HistoricalClaim(
            claim_id=f"HCL-{PRODUCT_YEAR}-{index + 1:04d}",
            policy_id=policy.policy_id, shop_id=shop.shop_id, incident_date=incident_date,
            outcome=outcome, flags=[flag] if flag is not None else [],
            incident_summary=f"{summary} {OUTCOME_TAILS[flag if flag is not None else outcome]}",
            image=image,
        ))
    return HistoricalClaimsDB(
        schema_version=SCHEMA_VERSION, archive_snapshot_date=SNAPSHOT_DATE,
        source_manifest=MANIFEST.relative_to(ROOT).as_posix(), source_split="archive",
        damage_class_to_repair_category=DAMAGE_CLASS_TO_REPAIR_CATEGORY,
        recycled_reference=RecycledReference(
            image_id=RECYCLED_SOURCE_IMAGE_ID, claim_id=claims[0].claim_id, sha256=recycled_sha,
            derived_image_id=RECYCLED_IMAGE_ID, derived_path=recycled_path,
        ),
        claims=claims,
    )


def build_seed_bundle(manifest_rows: list[dict[str, str]] | None = None) -> SeedBundle:
    """Build and cross-validate every seed document. Pass ``None`` to skip the manifest-derived claims."""
    policies = build_policies_db()
    shops = build_repair_shops()
    claims = build_historical_claims(policies, shops, manifest_rows) if manifest_rows is not None else None
    bundle = SeedBundle(policies=policies, parts=build_parts_catalog(), shops=shops, claims=claims)
    validate_bundle(bundle)  # nothing invalid is ever written to the tracked files
    return bundle


# --------------------------------------------------------------------------- #
# Cross-file validation
# --------------------------------------------------------------------------- #
def check_policy_generator_agreement(
    db: PoliciesDB, catalog: PartsCatalog, generator: Path = POLICY_GENERATOR
) -> None:
    """The seed tables must reuse the wording's nomenclature, product codes and key numbers."""
    source = generator.read_text(encoding="utf-8")
    wording = [(ANNEX_GROUP_TO_CATEGORY[g], code, english, romanian)
               for g, code, english, romanian, _ in read_literal(generator, "ANNEX_A_ROWS")]
    seeded = [(p.category, p.part_code, p.display_name, p.name_ro) for p in catalog.parts]
    if seeded != wording:
        raise SeedValidationError(
            "part codes, groups or names differ from ANNEX_A_ROWS in generate_policies.py")
    wording_products = [(p["code"], p["name"], p["file"], p["deductible_clause"])
                        for p in read_literal(generator, "PRODUCTS")]
    seeded_products = [(p.product_code.value, p.product_name, p.wording_file, p.default_deductible_clause)
                       for p in db.products]
    if seeded_products != wording_products:
        raise SeedValidationError("products differ from PRODUCTS in generate_policies.py")
    for endorsement in db.endorsements:
        if endorsement.code.value not in source:
            raise SeedValidationError(f"{endorsement.code.value} is not defined in generate_policies.py")
    rca = next(p for p in db.products if p.kind == "rca")
    mirrored = {
        f"€{GLASS_CAP_ENDORSED_EUR:,}": "END-GLS-01 glass cap",
        f"€{STRAIGHT_THROUGH_CEILING_EUR:,}": "straight-through ceiling",
        f"€{rca.material_damage_limit_eur:,}": "RCA material-damage limit",
        f"€{rca.bodily_injury_limit_eur:,}": "RCA bodily-injury limit",
        f"{round(YOUNG_DRIVER_COPAY * 100)} %": "young-driver co-payment",
        f"{round(TOTAL_LOSS_THRESHOLD * 100)} %": "total-loss threshold",
        f"{OEM_AGE_THRESHOLD_YEARS} years": "OEM age threshold",
    }
    for product in db.products:
        if product.glass_cap_eur is not None:
            mirrored[f"€{product.glass_cap_eur:,}"] = f"glass cap of {product.product_code.value}"
        mirrored[f"€{product.default_deductible_eur:,}"] = f"deductible of {product.product_code.value}"
    for token, meaning in mirrored.items():
        if token not in source:
            raise SeedValidationError(f"generate_policies.py does not state the {meaning} as {token!r}")


def validate_bundle(bundle: SeedBundle) -> None:
    """Cross-file invariants; raises SeedValidationError when anything disagrees."""
    db, catalog, shops, claims = bundle.policies, bundle.parts, bundle.shops, bundle.claims
    check_policy_generator_agreement(db, catalog)
    if len(db.policies) != N_POLICIES:
        raise SeedValidationError(f"policies_db.json must hold {N_POLICIES} policies, found {len(db.policies)}")
    if len(catalog.parts) != N_ANNEX_A_PARTS:
        raise SeedValidationError(f"parts_catalog.json must hold {N_ANNEX_A_PARTS} parts, found {len(catalog.parts)}")
    if "SHOP-BUC-07" not in {s.shop_id for s in shops.shops}:
        raise SeedValidationError("repair_shops.json must contain SHOP-BUC-07 (the Step 5 planning example)")
    if claims is None:
        return
    if len(claims.claims) != N_ARCHIVE_IMAGES:
        raise SeedValidationError(
            f"historical_claims.json must hold {N_ARCHIVE_IMAGES} claims, found {len(claims.claims)}")
    policies_by_id = {p.policy_id: p for p in db.policies}
    shops_by_id = {s.shop_id: s for s in shops.shops}
    for claim in claims.claims:
        policy = policies_by_id.get(claim.policy_id)
        if policy is None:
            raise SeedValidationError(f"{claim.claim_id}: unknown policy {claim.policy_id}")
        if not covers_own_vehicle(db, policy):
            raise SeedValidationError(
                f"{claim.claim_id}: own-vehicle damage is never covered under {policy.policy_id} (RCA)")
        if not is_in_force(policy, claim.incident_date):
            raise SeedValidationError(
                f"{claim.claim_id}: incident on {claim.incident_date} is outside the period of {policy.policy_id}")
        if claim.incident_date >= claims.archive_snapshot_date:
            raise SeedValidationError(f"{claim.claim_id}: archived incident dated on/after the snapshot")
        shop = shops_by_id.get(claim.shop_id)
        category = claims.damage_class_to_repair_category[claim.image.damage_class]
        if shop is None:
            raise SeedValidationError(f"{claim.claim_id}: unknown shop {claim.shop_id}")
        if category not in shop.authorised_categories:
            raise SeedValidationError(f"{claim.claim_id}: {shop.shop_id} is not authorised for {category.value}")
        if not claim.flags and shop.status is not ShopStatus.ACTIVE:
            raise SeedValidationError(f"{claim.claim_id}: a clean claim cannot sit at a {shop.status.value} shop")


# --------------------------------------------------------------------------- #
# Serialisation and I/O
# --------------------------------------------------------------------------- #
SEED_MODELS: dict[str, type[BaseModel]] = {
    POLICIES_FILE: PoliciesDB,
    PARTS_FILE: PartsCatalog,
    SHOPS_FILE: RepairShopsDB,
    CLAIMS_FILE: HistoricalClaimsDB,
}


def dump_json(model: BaseModel) -> str:
    """Canonical form: schema-ordered keys, 2-space indent, UTF-8, trailing newline."""
    return json.dumps(model.model_dump(mode="json"), indent=2, ensure_ascii=False) + "\n"


def write_seed_files(bundle: SeedBundle, out_dir: Path) -> dict[str, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    written: dict[str, Path] = {}
    for name, model in bundle.documents():
        path = out_dir / name
        path.write_text(dump_json(model), encoding="utf-8", newline="\n")
        written[name] = path
    return written


def load_seed_dir(seed_dir: Path) -> SeedBundle:
    """Load and validate the four committed seed files from ``seed_dir``."""

    def read(name: str) -> str:
        path = seed_dir / name
        if not path.exists():
            raise SeedValidationError(f"missing seed file {path}")
        return path.read_text(encoding="utf-8")

    return SeedBundle(
        policies=PoliciesDB.model_validate_json(read(POLICIES_FILE)),
        parts=PartsCatalog.model_validate_json(read(PARTS_FILE)),
        shops=RepairShopsDB.model_validate_json(read(SHOPS_FILE)),
        claims=HistoricalClaimsDB.model_validate_json(read(CLAIMS_FILE)),
    )


def verify_seed_files(bundle: SeedBundle, out_dir: Path) -> list[dict[str, Any]]:
    """Re-read what was written, validate it and confirm it is byte-identical to the bundle."""
    validate_bundle(bundle)
    counts = {
        POLICIES_FILE: len(bundle.policies.policies),
        PARTS_FILE: len(bundle.parts.parts),
        SHOPS_FILE: len(bundle.shops.shops),
        CLAIMS_FILE: len(bundle.claims.claims) if bundle.claims is not None else 0,
    }
    summary: list[dict[str, Any]] = []
    for name, model in bundle.documents():
        raw = (out_dir / name).read_bytes()
        if raw != dump_json(model).encode("utf-8"):
            raise SeedValidationError(f"{name}: written file differs from the generated document")
        SEED_MODELS[name].model_validate_json(raw.decode("utf-8"))
        summary.append({"file": name, "records": counts[name], "bytes": len(raw),
                        "sha256": hashlib.sha256(raw).hexdigest()})
    return summary


def _display_path(path: Path) -> str:
    """Path relative to the repo when it is inside it, for the summary lines."""
    try:
        return path.relative_to(ROOT).as_posix()
    except ValueError:
        return path.as_posix()


def main() -> int:
    print(f"Repo root: {ROOT}")
    print(f"Output dir: {_display_path(SEED_DIR)}")
    try:
        manifest_rows = load_manifest_rows()
    except FileNotFoundError:
        raise SystemExit(
            f"Missing {_display_path(MANIFEST)} (the image corpus is git-ignored).\n"
            "Run `make sample-images` first, then `make seed-db`. On a fresh clone the committed\n"
            "files under data/seed_db/ are already up to date and need no regeneration."
        ) from None
    bundle = build_seed_bundle(manifest_rows)
    write_seed_files(bundle, SEED_DIR)
    summary = verify_seed_files(bundle, SEED_DIR)

    print("\n=== SUMMARY ===")
    for row in summary:
        print(f"  data/seed_db/{row['file']:24s} records={row['records']:3d}  "
              f"bytes={row['bytes']:6d}  sha256={row['sha256'][:12]}")
    claims = bundle.claims
    if claims is not None:
        reference = claims.recycled_reference
        print(f"  recycled-photo reference: {reference.derived_image_id} is byte-identical to "
              f"{reference.image_id} ({reference.claim_id}), sha256 {reference.sha256[:12]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
