"""
PHI classification taxonomy (ADR-011). Lives under `app/core/` rather than `app/fabric/` or
`app/tools/` because both layers need it: `app/tools/connectors/phi_redacting.py` (the enforcement
choke point) and the `data.suggest_phi_classification`/`data.confirm_phi_classification`
capabilities in `app/fabric/` — and `app/fabric` may depend on `app/core`, but `app/tools` must
never depend on `app/fabric` (see ADR-011 and `app/fabric/__init__.py`'s documented one-way rule).

Six categories (patient identifiers and provider/clinician identifiers are tracked separately —
see `PhiClassification.PROVIDER_IDENTIFIER`; an unrecognized column is its own category —
see `PhiClassification.UNCLASSIFIED` — rather than silently folding into `NON_IDENTIFYING`).
The mapping here is the single source of truth `PhiRedactingConnector` and the classification
capabilities both key off — the value stored in
`phi_column_classifications.classification`/`transform_strategy` is one of these, never a
free-form string invented at a call site. `suggest_column_policy()` is shared by both the
suggestion capability and the enforcement fallback (below) specifically so they can never drift on
what an unrecognized `dob`-looking column defaults to.
"""

import re
from enum import Enum


class PhiClassification(str, Enum):
    """What kind of identifier a column holds. Nigerian-hospital context: NIN/BVN, Nigerian phone
    formats, LGA-level geography — the same shape of decision HIPAA Safe Harbor makes for the US,
    adapted to the identifiers this platform's tenants actually have."""

    DIRECT_IDENTIFIER = "direct_identifier"
    """Uniquely and directly identifies a PATIENT: name, NIN, BVN, MRN/hospital ID, phone, email,
    exact street address, next-of-kin name/phone, NHIS enrollee ID."""

    PROVIDER_IDENTIFIER = "provider_identifier"
    """Uniquely and directly identifies a CLINICIAN/PROVIDER/STAFF member, not a patient: provider
    or clinician name, NPI, employee/staff ID, Epic-style emp_cid/ser_cid. Kept distinct from
    `DIRECT_IDENTIFIER` (rather than folded into it) because provider-level datasets (Hivadox,
    Epic Signal-style physician-efficiency reports, any future HL7/DHIS2 source with per-clinician
    rows) are a different data-handling context than patient rosters, and a tenant/reviewer may
    reasonably want to treat the two differently — same protection mechanism (pseudonymize) today,
    but tracked as a separate risk category so that can change without conflating the two."""

    QUASI_IDENTIFIER = "quasi_identifier"
    """Not identifying alone, but narrows to a small group and can combine with other quasi-
    identifiers to re-identify: exact DOB, exact admission/discharge datetime, LGA, exact age."""

    NON_IDENTIFYING = "non_identifying"
    """Clinically/operationally meaningful but not identifying: ICD-10 codes, procedure codes,
    facility/department name, cost fields, aggregate counts. Only ever assigned on a POSITIVE
    match against `NON_IDENTIFYING_COLUMN_HINTS` below — never a default for an unrecognized
    column (see `UNCLASSIFIED`)."""

    FREE_TEXT = "free_text"
    """Unstructured content that may contain any of the above embedded in prose: clinical notes,
    free-form comments. Handled by redaction, not column-level transformation."""

    UNCLASSIFIED = "unclassified"
    """No hint list recognized this column name — NOT the same thing as a confirmed
    `NON_IDENTIFYING` finding. ADR-011's fail-closed default: `suggest_column_policy()` returns
    this (paired with `TransformStrategy.PSEUDONYMIZE`) for any column it cannot positively
    classify, rather than silently assuming it's safe. Meant to be surfaced for human review via
    `data.suggest_phi_classification` / `data.confirm_phi_classification`; a reviewer who confirms
    it's genuinely safe records that explicitly rather than the platform having guessed it."""


class TransformStrategy(str, Enum):
    """How a classified column's values are actually transformed. Kept distinct from
    `PhiClassification` (rather than folded into it) because `quasi_identifier` alone needs three
    different generalizers depending on what the column actually holds (a date, an age, or a
    geography) — the classification names the *risk category*, the strategy names the *mechanism*.
    """

    PSEUDONYMIZE = "pseudonymize"
    GENERALIZE_DATE = "generalize_date"
    GENERALIZE_AGE = "generalize_age"
    GENERALIZE_GEOGRAPHY = "generalize_geography"
    REDACT = "redact"
    PASSTHROUGH = "passthrough"


# Column-name denylist used by both `data.suggest_phi_classification` and the enforcement
# fallback below. Extends chatbot_platform/app/services/validation_service.py's existing
# PII_PATTERNS column-name awareness (that module only pattern-matches *values*; this is the
# column-*name* heuristic this codebase has never had — confirmed absent everywhere via a
# repo-wide search during design). Split by target strategy, not just by risk category, so a
# quasi-identifier match resolves to the *correct* generalizer without a second lookup.

DIRECT_IDENTIFIER_COLUMN_HINTS: frozenset[str] = frozenset(
    {
        "name", "full_name", "first_name", "last_name", "surname", "patient_name",
        "nin", "bvn", "phone", "phone_number", "mobile", "telephone", "email", "email_address",
        "address", "street_address", "next_of_kin", "next_of_kin_phone", "nok_name", "nok_phone",
        "mrn", "hospital_number", "hospital_id", "patient_id", "nhis_id", "enrollee_id",
    }
)

# Clinician/provider/staff identifiers — deliberately a SEPARATE list from the patient-identifier
# one above (see `PhiClassification.PROVIDER_IDENTIFIER`'s docstring for why). This is the list
# that was previously entirely absent, which is what let a real "Provider Name" column through as
# `non_identifying` on an actual Hivadox/Epic Signal-style upload. Bare "provider"/"physician"/
# "clinician"/"doctor" are deliberately NOT included — in healthcare data a bare "provider" column
# very often means an insurance/payer name (e.g. "coverage_provider"), not a person, and adding
# it would trade a false negative for a false positive; the compound forms below are the ones that
# are unambiguous.
PROVIDER_IDENTIFIER_COLUMN_HINTS: frozenset[str] = frozenset(
    {
        "provider_name", "clinician_name", "physician_name", "practitioner_name",
        "doctor_name", "nurse_name", "prescriber",
        "provider_id", "clinician_id", "npi", "emp_cid", "ser_cid", "staff_id", "employee_id",
        "attending_physician", "ordering_provider", "rendering_provider",
    }
)

QUASI_DATE_COLUMN_HINTS: frozenset[str] = frozenset(
    {
        "dob", "date_of_birth", "birth_date", "birthdate",
        "admission_date", "discharge_date", "admitted_at", "discharged_at",
    }
)

QUASI_AGE_COLUMN_HINTS: frozenset[str] = frozenset({"age"})

QUASI_GEOGRAPHY_COLUMN_HINTS: frozenset[str] = frozenset({"lga", "state", "ward"})

# Union of the three above, kept only for classification-level checks (e.g. "is this column a
# quasi-identifier at all") that don't need to know which specific generalizer applies.
QUASI_IDENTIFIER_COLUMN_HINTS: frozenset[str] = (
    QUASI_DATE_COLUMN_HINTS | QUASI_AGE_COLUMN_HINTS | QUASI_GEOGRAPHY_COLUMN_HINTS
)

FREE_TEXT_COLUMN_HINTS: frozenset[str] = frozenset(
    {"notes", "comment", "comments", "clinical_note", "clinical_notes", "remarks", "narrative"}
)

# Positive allowlist for NON_IDENTIFYING — this classification is now only ever reached by a real
# match here, never as the fallback for "didn't match anything else" (that fallback is
# `UNCLASSIFIED`, below). Kept short and traceable to `PhiClassification.NON_IDENTIFYING`'s own
# docstring examples (ICD-10/procedure codes, facility/department name, cost fields, aggregate
# counts) rather than guessed — extend deliberately, not by assuming a broad pattern is safe.
NON_IDENTIFYING_COLUMN_HINTS: frozenset[str] = frozenset(
    {
        "diagnosis_code", "icd10_code", "icd_10_code", "procedure_code", "cpt_code",
        "facility", "facility_name", "department", "department_name",
        "cost", "amount", "admission_cost", "count", "quantity", "status",
    }
)


def _normalize_column_name(column_name: str) -> str:
    """Lowercase and collapse any run of whitespace/hyphens/underscores to a single underscore, so
    `"Provider Name"`, `"provider-name"`, and `"provider_name"` all resolve to the same lookup key.
    This is a real, disclosed limit, not full fuzzy matching: it does NOT split camelCase
    (`"ProviderName"`/`"ClinicianFullName"` still won't match) and does NOT do substring/token
    matching (`"Provider_Name_Full"` still won't match `provider_name`) — those would need a real
    tokenizer and carry meaningful false-positive risk (e.g. naive substring matching would make
    `is_addressed` match on `address`), so they're deliberately left as an open, reported gap
    rather than folded in here.
    """
    return re.sub(r"[\s_-]+", "_", column_name.strip().lower())


def suggest_column_policy(column_name: str) -> tuple[PhiClassification, TransformStrategy]:
    """The one place a column name is mapped to a (classification, strategy) pair — used to seed
    `data.suggest_phi_classification`'s suggestions AND, unchanged, as the enforcement fallback for
    any column `PhiRedactingConnector` finds with no confirmed classification (ADR-011's fail-closed
    default). A human confirming a suggestion may still store a different strategy for the same
    classification (e.g. override a geography column to `redact` instead of `generalize_geography`)
    — this function only decides what happens absent that human decision.

    Fail-closed: a column that matches nothing below is `UNCLASSIFIED` + `PSEUDONYMIZE`, never
    `NON_IDENTIFYING` + `PASSTHROUGH`. `NON_IDENTIFYING` is only returned on a real, positive match
    against `NON_IDENTIFYING_COLUMN_HINTS` — an unrecognized column is never assumed safe.
    """
    name = _normalize_column_name(column_name)
    if name in DIRECT_IDENTIFIER_COLUMN_HINTS:
        return PhiClassification.DIRECT_IDENTIFIER, TransformStrategy.PSEUDONYMIZE
    if name in PROVIDER_IDENTIFIER_COLUMN_HINTS:
        return PhiClassification.PROVIDER_IDENTIFIER, TransformStrategy.PSEUDONYMIZE
    if name in QUASI_DATE_COLUMN_HINTS:
        return PhiClassification.QUASI_IDENTIFIER, TransformStrategy.GENERALIZE_DATE
    if name in QUASI_AGE_COLUMN_HINTS:
        return PhiClassification.QUASI_IDENTIFIER, TransformStrategy.GENERALIZE_AGE
    if name in QUASI_GEOGRAPHY_COLUMN_HINTS:
        return PhiClassification.QUASI_IDENTIFIER, TransformStrategy.GENERALIZE_GEOGRAPHY
    if name in FREE_TEXT_COLUMN_HINTS:
        return PhiClassification.FREE_TEXT, TransformStrategy.REDACT
    if name in NON_IDENTIFYING_COLUMN_HINTS:
        return PhiClassification.NON_IDENTIFYING, TransformStrategy.PASSTHROUGH
    return PhiClassification.UNCLASSIFIED, TransformStrategy.PSEUDONYMIZE
