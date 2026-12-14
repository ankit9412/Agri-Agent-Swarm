"""Typed data models, provenance, consent state, and gate result schemas.

Design principle (Determinism Line):
- Extractor outputs carry strict provenance (`Provenance`) and never hold
  computed ratios or lending decisions.
- Every adverse or escalation outcome (`REJECT`, `HALT`, `ESCALATE`) carries
  a named human owner (`HumanOwner`) who owns the call.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from enum import Enum
from typing import Any, Dict, List, Optional


class PhaseId(str, Enum):
    """Sequential gated pipeline phases P0 through P7.

    P0 is pre-flight intake & consent/ticket bounds; P1..P7 are the 7 core
    underwriting and credit-memo stages.
    """

    P0_INTAKE_AND_CONSENT = "P0_INTAKE_AND_CONSENT"
    P1_EXTRACTION_PROVENANCE = "P1_EXTRACTION_PROVENANCE"
    P2_KYC_AND_LAND_TITLE = "P2_KYC_AND_LAND_TITLE"
    P3_BUREAU_AND_EXTERNAL = "P3_BUREAU_AND_EXTERNAL"
    P4_DISAGREEMENT_RESOLUTION = "P4_DISAGREEMENT_RESOLUTION"
    P5_CASHFLOW_COLLATERAL_SUBSIDY = "P5_CASHFLOW_COLLATERAL_SUBSIDY"
    P6_RISK_AND_HALT_ECONOMICS = "P6_RISK_AND_HALT_ECONOMICS"
    P7_CREDIT_MEMO_SIGNOFF = "P7_CREDIT_MEMO_SIGNOFF"


class ConsentStatus(str, Enum):
    """Borrower data-processing and bureau-pull consent state."""

    PENDING = "PENDING"
    GRANTED = "GRANTED"
    WITHDRAWN = "WITHDRAWN"
    EXPIRED = "EXPIRED"


class GateStatus(str, Enum):
    """Outcome of an individual gate P0..P7."""

    PASS = "PASS"
    HALT = "HALT"
    FAIL = "FAIL"
    CONSENT_WITHDRAWN = "CONSENT_WITHDRAWN"


class SourceStatus(str, Enum):
    """Availability status of an external data source stub."""

    UP = "UP"
    TIMEOUT = "TIMEOUT"
    DOWN = "DOWN"


class FinalDecision(str, Enum):
    """Terminal underwriting outcome."""

    AUTO_PASS_ELIGIBLE = "AUTO_PASS_ELIGIBLE"
    HALT_HUMAN_REVIEW = "HALT_HUMAN_REVIEW"
    ADVERSE_REJECT_PENDING_HUMAN = "ADVERSE_REJECT_PENDING_HUMAN"
    HALTED_CONSENT_WITHDRAWN = "HALTED_CONSENT_WITHDRAWN"


class DisagreementOutcome(str, Enum):
    """Resolution outcome from deterministic precedence rules."""

    NO_CONFLICT = "NO_CONFLICT"
    RESOLVED_CONSERVATIVE = "RESOLVED_CONSERVATIVE"
    HALT_FOR_VERIFICATION = "HALT_FOR_VERIFICATION"
    HARD_FAIL = "HARD_FAIL"


@dataclass(frozen=True)
class Provenance:
    """Line-level provenance required for every extracted or normalized field."""

    doc_id: str
    page: int
    line_span: str
    confidence: float
    model_version: str
    source_system: str = "ocr_extractor"
    extracted_at: Optional[str] = None


@dataclass(frozen=True)
class ExtractedField:
    """A single field emitted by an OCR/LLM extractor with strict provenance.

    Note: Extractors never emit ratios or decisions; `raw_text` is kept solely
    for audit and injection scanning, never evaluated as code or rules.
    """

    field_name: str
    value: Any
    unit: str
    provenance: Provenance
    raw_text: str = ""


@dataclass(frozen=True)
class HumanOwner:
    """Named human officer accountable for every adverse or escalation call."""

    officer_id: str
    officer_name: str
    role: str
    assigned_at: str


@dataclass(frozen=True)
class ConsentRecord:
    """Immutable snapshot of borrower consent state."""

    status: ConsentStatus
    consent_id: str
    updated_at: str
    purpose_scope: str = "AGRI_INFRA_UNDERWRITING"
    withdrawal_reason: Optional[str] = None


@dataclass(frozen=True)
class DocumentArtifact:
    """Raw document metadata + simulated OCR text + extracted fields."""

    doc_id: str
    doc_type: str  # e.g., "LAND_EC", "BANK_STATEMENT", "VALUATION", "INVOICE", "KYC"
    doc_date: date
    page_count: int
    blur_score: float  # 0.0 (sharp) to 1.0 (unreadable)
    raw_ocr_text: str
    extracted_fields: Dict[str, ExtractedField] = field(default_factory=dict)


@dataclass(frozen=True)
class BureauReportStub:
    """Synthetic credit bureau payload (no live PII or external network call)."""

    report_id: str
    pulled_at: date
    bureau_score: int
    active_debt_monthly_emi_inr: float
    max_dpd_12m: int
    written_off_or_settled: bool
    has_bureau_record: bool = True
    source_name: str = "SYNTHETIC_CIBIL_AGRI"
    source_status: SourceStatus = SourceStatus.UP


@dataclass(frozen=True)
class ValuationRecord:
    """Field/panel valuation vs government guidance/circle value."""

    valuer_amount_inr: float
    valuer_source: str
    valuer_date: date
    guidance_value_inr: float
    guidance_source: str
    guidance_date: date
    source_status: SourceStatus = SourceStatus.UP


@dataclass(frozen=True)
class LandTitleRecord:
    """Synthetic land title / Encumbrance Certificate summary."""

    parcel_id: str
    chain_years_checked: int
    max_unexplained_gap_years: float
    ec_source: str
    ec_date: date
    borrower_affidavit_claims_clear: bool
    affidavit_date: Optional[date] = None
    has_active_lien: bool = False
    ec_status: SourceStatus = SourceStatus.UP


@dataclass(frozen=True)
class OwnershipPeriod:
    """Single recorded period in a land title / Encumbrance Certificate chain."""

    owner_name: str
    start_year: int
    end_year: int
    source: str
    record_date: str


@dataclass(frozen=True)
class ConflictResolution:
    """Credit-officer-friendly structured output for a fact disagreement."""

    fact_a: Any
    source_a: str
    date_a: str
    fact_b: Any
    source_b: str
    date_b: str
    rule_applied: str
    resolution_action: str
    requires_human: bool
    resolved_value: Any = None
    rule_id: str = ""
    notes: str = ""


@dataclass(frozen=True)
class DisagreementRecord:
    """Structured conflict output returning both facts, sources, dates, and rule."""

    conflict_type: str
    fact_a_value: Any
    fact_a_source: str
    fact_a_date: str
    fact_b_value: Any
    fact_b_source: str
    fact_b_date: str
    rule_id: str
    rule_applied: str
    resolved_value: Any
    outcome: DisagreementOutcome
    notes: str = ""


@dataclass(frozen=True)
class RiskMetrics:
    """All deterministic underwriting and halt-economics numbers."""

    dscr: float
    net_agri_cashflow_inr: float
    annual_debt_service_inr: float
    gross_collateral_cover: float
    net_collateral_cover: float
    valuation_used_inr: float
    capped_subsidy_inr: float
    eligible_loan_inr: float
    pd_thin_history: float
    lgd: float
    ead_inr: float
    expected_loss_inr: float
    halt_crossover_el_inr: float
    halt_crossover_pd: float
    halt_net_benefit_inr: float
    halt_worse_than_deciding: bool
    tolerable_false_halt_rate: float
    halt_crossover_el_ratio: float = 0.0
    net_spread_inr: float = 0.0
    pricing_covers_el: bool = True


@dataclass(frozen=True)
class GateResult:
    """Result recorded by each gated phase P0..P7."""

    phase: PhaseId
    status: GateStatus
    reasons: List[str] = field(default_factory=list)
    metrics_snapshot: Dict[str, Any] = field(default_factory=dict)
    disagreements: List[DisagreementRecord] = field(default_factory=list)
    injection_alerts: List[str] = field(default_factory=list)
    silent_failure_alerts: List[str] = field(default_factory=list)
    human_owner: Optional[HumanOwner] = None


@dataclass(frozen=True)
class ThinHistoryBucket:
    """Bucket counts from the ~200 thin historical loan files."""

    bucket_name: str
    total_files: int
    defaults: int


@dataclass
class LoanApplication:
    """Complete synthetic loan file entering the P0..P7 pipeline."""

    application_id: str
    applicant_alias: str  # Synthetic alias only; no real PII
    application_date: date
    requested_loan_inr: float
    tenure_years: int
    annual_interest_rate: float
    project_cost_inr: float
    claimed_subsidy_inr: float
    subsidy_scheme_cap_pct: float
    subsidy_scheme_cap_abs_inr: float
    consent: ConsentRecord
    documents: List[DocumentArtifact]
    bureau_report: Optional[BureauReportStub]
    valuation: Optional[ValuationRecord]
    land_title: Optional[LandTitleRecord]
    thin_history_bucket: ThinHistoryBucket
    assigned_officer: HumanOwner
    withdraw_consent_after_phase: Optional[PhaseId] = None
    # Optional explicit extracted numeric overrides (populated from documents in P1)
    notes: str = ""


@dataclass
class PipelineOutput:
    """Final output returned by the gated P0..P7 engine."""

    application_id: str
    final_decision: FinalDecision
    halted_at_phase: Optional[PhaseId]
    executed_phases: List[PhaseId]
    gate_results: List[GateResult]
    risk_metrics: Optional[RiskMetrics]
    disagreements: List[DisagreementRecord]
    injection_alerts: List[str]
    silent_failure_alerts: List[str]
    external_calls_made: List[str]
    human_owner: Optional[HumanOwner]
    estimated_cost_inr: float
    credit_memo: Optional[Dict[str, Any]]
    borrower_reason_code: str = "PENDING"
    borrower_reason_message: str = ""
    conditions_precedent: List[str] = field(default_factory=list)
    provenance_trail: Dict[str, Dict[str, Any]] = field(default_factory=dict)
