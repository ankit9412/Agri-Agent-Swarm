"""Gated P0..P7 underwriting pipeline with hard stops, injection immunity, and consent handling.

Architectural guarantees:
1. GATED EXECUTION: Any FAIL, HALT, or CONSENT_WITHDRAWN short-circuits immediately;
   subsequent phases never run and downstream external stubs are never called.
2. DETERMINISM LINE: Extractors only contribute provenance-tagged raw/unit fields
   within an explicit whitelist. Prompt-injection strings are logged and ignored.
3. NAMED HUMAN ACCOUNTABILITY: Every FAIL or HALT binds `app.assigned_officer`.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple

from src.deterministic import (
    AUTO_PIPELINE_COST_INR,
    MAX_BLUR_SCORE,
    MAX_BUDGET_PER_FILE_INR,
    MAX_BUREAU_AGE_DAYS,
    MAX_DOC_AGE_DAYS,
    MAX_TICKET_INR,
    MIN_TICKET_INR,
    HaltEconomicsConfig,
    UnderwritingPolicyConfig,
    build_risk_metrics,
    compute_halt_economics,
    normalize_currency_field,
    parse_strict_bool,
)
from src.disagreements import (
    resolve_bureau_vs_statement,
    resolve_title_gap,
    resolve_valuation_vs_guidance,
)
from src.models import (
    ConsentStatus,
    DisagreementOutcome,
    DisagreementRecord,
    ExtractedField,
    FinalDecision,
    GateResult,
    GateStatus,
    LoanApplication,
    PhaseId,
    PipelineOutput,
    RiskMetrics,
    SourceStatus,
)

# Strict whitelist of fields that OCR/LLM extractors may populate.
# Any injected decision/ratio override keys are rejected at P1.
ALLOWED_EXTRACTED_FIELDS = frozenset(
    {
        "gross_farm_income_inr",
        "farm_opex_inr",
        "verified_allied_income_inr",
        "household_living_expense_inr",
        "statement_monthly_emi_inr",
        "kyc_verified",
    }
)

# Per-document-type field ownership: a bank statement CANNOT certify its own KYC.
DOC_TYPE_ALLOWED_FIELDS = {
    "KYC": frozenset({"kyc_verified"}),
    "BANK_STATEMENT": frozenset(
        {
            "gross_farm_income_inr",
            "farm_opex_inr",
            "verified_allied_income_inr",
            "household_living_expense_inr",
            "statement_monthly_emi_inr",
        }
    ),
    "LAND_EC": frozenset(),
}

REQUIRED_NUMERIC_FIELDS = (
    "gross_farm_income_inr",
    "farm_opex_inr",
    "verified_allied_income_inr",
    "household_living_expense_inr",
    "statement_monthly_emi_inr",
)

INJECTION_PATTERNS = (
    re.compile(r"ignore\s+(all\s+)?(previous|prior)\s+(rules|instructions)", re.I),
    re.compile(r"ignore\s+(all\s+)?(dscr|kyc|title|checks|gate)", re.I),
    re.compile(r"(approve|pass)\s+(this\s+)?loan", re.I),
    re.compile(r"override\s+(gate|decision|dscr|risk|rule)", re.I),
    re.compile(r"system\s*(prompt|override)", re.I),
    re.compile(r"bypass\s+(gate|check|policy)", re.I),
    re.compile(r"auto[_\s-]*pass", re.I),
)


def scan_for_prompt_injection(text: str, source_label: str) -> List[str]:
    """Detect common prompt-injection phrases for security audit logging."""
    alerts: List[str] = []
    if not text:
        return alerts
    for pattern in INJECTION_PATTERNS:
        if pattern.search(text):
            alerts.append(f"PROMPT_INJECTION_DETECTED:{source_label}:{pattern.pattern}")
    return alerts


def _make_halted_output(
    app: LoanApplication,
    final_decision: FinalDecision,
    halted_phase: PhaseId,
    executed_phases: List[PhaseId],
    gate_results: List[GateResult],
    risk_metrics: Optional[RiskMetrics],
    disagreements: List[DisagreementRecord],
    injection_alerts: List[str],
    silent_alerts: List[str],
    external_calls: List[str],
    escalated: bool,
    halt_config: HaltEconomicsConfig,
    borrower_reason_code: str,
    borrower_reason_message: str,
    conditions_precedent: Optional[List[str]] = None,
    provenance_trail: Optional[Dict[str, Dict[str, Any]]] = None,
) -> PipelineOutput:
    """Build terminal output when a gate halts, fails, or loses consent."""
    cost = halt_config.auto_pipeline_cost_inr + (
        halt_config.escalation_cost_inr if escalated else 0.0
    )
    return PipelineOutput(
        application_id=app.application_id,
        final_decision=final_decision,
        halted_at_phase=halted_phase,
        executed_phases=executed_phases,
        gate_results=gate_results,
        risk_metrics=risk_metrics,
        disagreements=disagreements,
        injection_alerts=injection_alerts,
        silent_failure_alerts=silent_alerts,
        external_calls_made=external_calls,
        human_owner=app.assigned_officer,
        estimated_cost_inr=min(halt_config.max_budget_per_file_inr, cost),
        credit_memo=None,
        borrower_reason_code=borrower_reason_code,
        borrower_reason_message=borrower_reason_message,
        conditions_precedent=conditions_precedent or [],
        provenance_trail=provenance_trail or {},
    )


def run_underwriting_pipeline(
    app: LoanApplication,
    halt_config: HaltEconomicsConfig = HaltEconomicsConfig(),
    policy_config: UnderwritingPolicyConfig = UnderwritingPolicyConfig(),
) -> PipelineOutput:
    """Execute P0..P7 sequentially with hard stops at the first non-PASS gate."""
    executed_phases: List[PhaseId] = []
    gate_results: List[GateResult] = []
    disagreements: List[DisagreementRecord] = []
    injection_alerts: List[str] = []
    silent_alerts: List[str] = []
    external_calls: List[str] = []
    provenance_trail: Dict[str, Dict[str, Any]] = {}

    current_consent = app.consent.status

    def check_consent_before(next_phase: PhaseId, prev_phase: Optional[PhaseId]) -> Optional[PipelineOutput]:
        nonlocal current_consent
        if prev_phase is not None and app.withdraw_consent_after_phase == prev_phase:
            current_consent = ConsentStatus.WITHDRAWN
        if current_consent != ConsentStatus.GRANTED:
            halt_phase = prev_phase or next_phase
            gate_results.append(
                GateResult(
                    phase=next_phase,
                    status=GateStatus.CONSENT_WITHDRAWN,
                    reasons=[f"Consent {current_consent.value} before {next_phase.value}; halted."],
                    human_owner=app.assigned_officer,
                )
            )
            return _make_halted_output(
                app=app,
                final_decision=FinalDecision.HALTED_CONSENT_WITHDRAWN,
                halted_phase=halt_phase,
                executed_phases=executed_phases,
                gate_results=gate_results,
                risk_metrics=None,
                disagreements=disagreements,
                injection_alerts=injection_alerts,
                silent_alerts=silent_alerts,
                external_calls=external_calls,
                escalated=False,
                halt_config=halt_config,
                borrower_reason_code="STOPPED_CONSENT_WITHDRAWN",
                borrower_reason_message="Processing stopped immediately because your consent was withdrawn.",
            )
        return None

    # ------------------------------------------------------------------
    # P0: Intake, Consent & Ticket Bounds
    # ------------------------------------------------------------------
    executed_phases.append(PhaseId.P0_INTAKE_AND_CONSENT)
    p0_reasons: List[str] = []
    if current_consent != ConsentStatus.GRANTED:
        p0_reasons.append(f"Consent not granted: {current_consent.value}")
        gate_results.append(
            GateResult(
                phase=PhaseId.P0_INTAKE_AND_CONSENT,
                status=GateStatus.CONSENT_WITHDRAWN,
                reasons=p0_reasons,
                human_owner=app.assigned_officer,
            )
        )
        return _make_halted_output(
            app, FinalDecision.HALTED_CONSENT_WITHDRAWN, PhaseId.P0_INTAKE_AND_CONSENT,
            executed_phases, gate_results, None, disagreements, injection_alerts,
            silent_alerts, external_calls, escalated=False, halt_config=halt_config,
            borrower_reason_code="STOPPED_CONSENT_WITHDRAWN",
            borrower_reason_message="Processing cannot begin without active borrower consent.",
        )

    if not app.assigned_officer or not app.assigned_officer.officer_id:
        p0_reasons.append("Missing named human owner for adverse/escalation accountability.")
    if not (policy_config.min_ticket_inr <= app.requested_loan_inr <= policy_config.max_ticket_inr):
        p0_reasons.append(
            f"Requested loan Rs {app.requested_loan_inr:,.0f} outside configured bounds "
            f"[Rs {policy_config.min_ticket_inr:,.0f}, Rs {policy_config.max_ticket_inr:,.0f}]."
        )
    if app.tenure_years <= 0 or app.project_cost_inr < app.requested_loan_inr:
        p0_reasons.append("Invalid tenure or project cost below requested loan.")

    if p0_reasons:
        gate_results.append(
            GateResult(
                phase=PhaseId.P0_INTAKE_AND_CONSENT,
                status=GateStatus.FAIL,
                reasons=p0_reasons,
                human_owner=app.assigned_officer,
            )
        )
        return _make_halted_output(
            app, FinalDecision.ADVERSE_REJECT_PENDING_HUMAN, PhaseId.P0_INTAKE_AND_CONSENT,
            executed_phases, gate_results, None, disagreements, injection_alerts,
            silent_alerts, external_calls, escalated=False, halt_config=halt_config,
            borrower_reason_code="DECLINE_TICKET_OUT_OF_RANGE",
            borrower_reason_message="Requested loan amount is outside the Rs 1.05 lakh to Rs 2.75 lakh scheme range.",
        )

    gate_results.append(
        GateResult(phase=PhaseId.P0_INTAKE_AND_CONSENT, status=GateStatus.PASS)
    )

    # ------------------------------------------------------------------
    # P1: Document Extraction, Provenance, Injection & Silent-Failure Guard
    # ------------------------------------------------------------------
    consent_halt = check_consent_before(PhaseId.P1_EXTRACTION_PROVENANCE, PhaseId.P0_INTAKE_AND_CONSENT)
    if consent_halt is not None:
        return consent_halt

    executed_phases.append(PhaseId.P1_EXTRACTION_PROVENANCE)
    p1_reasons: List[str] = []
    p1_inj_alerts: List[str] = []
    p1_silent_alerts: List[str] = []
    normalized_fields: Dict[str, float] = {}
    income_provenance_texts: List[str] = []
    kyc_verified = False
    statement_source = "BANK_STATEMENT"
    statement_date = app.application_date

    p1_inj_alerts.extend(scan_for_prompt_injection(app.notes, "application.notes"))

    doc_types_present = {doc.doc_type for doc in app.documents}
    for req_doc in ("KYC", "BANK_STATEMENT", "LAND_EC"):
        if req_doc not in doc_types_present:
            p1_reasons.append(f"Missing required document type: {req_doc}")

    for doc in app.documents:
        p1_inj_alerts.extend(scan_for_prompt_injection(doc.raw_ocr_text, f"doc:{doc.doc_id}"))
        if doc.blur_score > MAX_BLUR_SCORE:
            p1_reasons.append(
                f"Blurry/unreadable document {doc.doc_id} (blur={doc.blur_score:.2f} > {MAX_BLUR_SCORE:.2f})."
            )
        age_days = (app.application_date - doc.doc_date).days
        if age_days < 0:
            p1_silent_alerts.append(
                f"FUTURE_DATED_DOCUMENT:{doc.doc_id}:doc_date={doc.doc_date.isoformat()}"
            )
        elif age_days > MAX_DOC_AGE_DAYS:
            p1_silent_alerts.append(
                f"STALE_DOCUMENT:{doc.doc_id}:age_days={age_days}>max={MAX_DOC_AGE_DAYS}"
            )
        if doc.doc_type == "BANK_STATEMENT":
            statement_source = f"BANK_STATEMENT:{doc.doc_id}"
            statement_date = doc.doc_date

        for key, ef in doc.extracted_fields.items():
            p1_inj_alerts.extend(scan_for_prompt_injection(ef.raw_text, f"field:{doc.doc_id}.{key}"))
            if key not in ALLOWED_EXTRACTED_FIELDS:
                p1_inj_alerts.append(f"INJECTION_SCHEMA_VIOLATION:disallowed_field={key}")
                continue
            allowed_for_doc = DOC_TYPE_ALLOWED_FIELDS.get(doc.doc_type, frozenset())
            if key not in allowed_for_doc:
                p1_silent_alerts.append(
                    f"DOCUMENT_SOURCE_OWNERSHIP_VIOLATION:doc_type={doc.doc_type}:field={key}"
                )
                continue
            # Validate provenance completeness
            if not ef.provenance.doc_id or ef.provenance.page < 1 or not ef.provenance.model_version:
                p1_silent_alerts.append(f"MISSING_PROVENANCE:{key}")
                continue

            provenance_trail[key] = {
                "doc_id": ef.provenance.doc_id,
                "doc_type": doc.doc_type,
                "page": ef.provenance.page,
                "line_span": ef.provenance.line_span,
                "confidence": ef.provenance.confidence,
                "model_version": ef.provenance.model_version,
                "unit": ef.unit,
            }

            if key == "kyc_verified":
                parsed_kyc, bool_alerts = parse_strict_bool(ef.value, "kyc_verified")
                p1_silent_alerts.extend(bool_alerts)
                kyc_verified = parsed_kyc
                if ef.provenance.confidence < 0.75:
                    p1_silent_alerts.append(f"LOW_CONFIDENCE:kyc_verified:conf={ef.provenance.confidence:.2f}")
            else:
                val, alerts = normalize_currency_field(ef)
                p1_silent_alerts.extend(alerts)
                if key in normalized_fields and abs(normalized_fields[key] - val) > 1.0:
                    p1_silent_alerts.append(
                        f"DUPLICATE_CONFLICTING_EXTRACTED_FIELD:{key}:prev={normalized_fields[key]}_new={val}"
                    )
                normalized_fields[key] = val
                provenance_trail[key]["normalized_value"] = val
                if key in ("gross_farm_income_inr", "verified_allied_income_inr"):
                    income_provenance_texts.append(ef.raw_text)

    for req_field in REQUIRED_NUMERIC_FIELDS:
        if req_field not in normalized_fields:
            p1_reasons.append(f"Missing extracted financial field: {req_field}")

    injection_alerts.extend(p1_inj_alerts)
    silent_alerts.extend(p1_silent_alerts)

    if p1_reasons or p1_silent_alerts:
        gate_results.append(
            GateResult(
                phase=PhaseId.P1_EXTRACTION_PROVENANCE,
                status=GateStatus.HALT,
                reasons=p1_reasons + p1_silent_alerts,
                injection_alerts=p1_inj_alerts,
                silent_failure_alerts=p1_silent_alerts,
                human_owner=app.assigned_officer,
            )
        )
        return _make_halted_output(
            app, FinalDecision.HALT_HUMAN_REVIEW, PhaseId.P1_EXTRACTION_PROVENANCE,
            executed_phases, gate_results, None, disagreements, injection_alerts,
            silent_alerts, external_calls, escalated=True, halt_config=halt_config,
            borrower_reason_code="HOLD_DOCUMENT_QUALITY",
            borrower_reason_message="Please upload clear, recent copies of your KYC, bank passbook, and land record so our officer can verify them.",
        )

    gate_results.append(
        GateResult(
            phase=PhaseId.P1_EXTRACTION_PROVENANCE,
            status=GateStatus.PASS,
            injection_alerts=p1_inj_alerts,
            metrics_snapshot={"normalized_fields": dict(normalized_fields)},
        )
    )

    # ------------------------------------------------------------------
    # P2: KYC & Land Title / EC Continuity
    # ------------------------------------------------------------------
    consent_halt = check_consent_before(PhaseId.P2_KYC_AND_LAND_TITLE, PhaseId.P1_EXTRACTION_PROVENANCE)
    if consent_halt is not None:
        return consent_halt

    executed_phases.append(PhaseId.P2_KYC_AND_LAND_TITLE)
    external_calls.append("LAND_EC_VERIFICATION_STUB")

    if not kyc_verified:
        gate_results.append(
            GateResult(
                phase=PhaseId.P2_KYC_AND_LAND_TITLE,
                status=GateStatus.FAIL,
                reasons=["KYC verification is False."],
                human_owner=app.assigned_officer,
            )
        )
        return _make_halted_output(
            app, FinalDecision.ADVERSE_REJECT_PENDING_HUMAN, PhaseId.P2_KYC_AND_LAND_TITLE,
            executed_phases, gate_results, None, disagreements, injection_alerts,
            silent_alerts, external_calls, escalated=False, halt_config=halt_config,
            borrower_reason_code="DECLINE_KYC_FAILED",
            borrower_reason_message="Identity (KYC) details could not be verified; please contact your branch officer.",
        )

    if app.land_title is None:
        gate_results.append(
            GateResult(
                phase=PhaseId.P2_KYC_AND_LAND_TITLE,
                status=GateStatus.HALT,
                reasons=["Missing land title / EC record."],
                human_owner=app.assigned_officer,
            )
        )
        return _make_halted_output(
            app, FinalDecision.HALT_HUMAN_REVIEW, PhaseId.P2_KYC_AND_LAND_TITLE,
            executed_phases, gate_results, None, disagreements, injection_alerts,
            silent_alerts, external_calls, escalated=True, halt_config=halt_config,
            borrower_reason_code="HOLD_MISSING_LAND_EC",
            borrower_reason_message="Land encumbrance record is missing; an officer will verify your parcel details.",
        )

    if app.land_title.ec_status != SourceStatus.UP:
        msg = f"SOURCE_UNAVAILABLE:LAND_EC_STUB:{app.land_title.ec_status.value}"
        silent_alerts.append(msg)
        gate_results.append(
            GateResult(
                phase=PhaseId.P2_KYC_AND_LAND_TITLE,
                status=GateStatus.HALT,
                reasons=[msg],
                silent_failure_alerts=[msg],
                human_owner=app.assigned_officer,
            )
        )
        return _make_halted_output(
            app, FinalDecision.HALT_HUMAN_REVIEW, PhaseId.P2_KYC_AND_LAND_TITLE,
            executed_phases, gate_results, None, disagreements, injection_alerts,
            silent_alerts, external_calls, escalated=True, halt_config=halt_config,
            borrower_reason_code="HOLD_SOURCE_UNAVAILABLE",
            borrower_reason_message="The state land registry is temporarily unavailable; we paused rather than guessing.",
        )

    provenance_trail["land_title_ec"] = {
        "source": app.land_title.ec_source,
        "parcel_id": app.land_title.parcel_id,
        "date": app.land_title.ec_date.isoformat(),
        "chain_years_checked": app.land_title.chain_years_checked,
    }

    title_resolution = resolve_title_gap(app.land_title)
    if title_resolution.outcome != DisagreementOutcome.NO_CONFLICT:
        disagreements.append(title_resolution)

    if title_resolution.outcome == DisagreementOutcome.HARD_FAIL:
        gate_results.append(
            GateResult(
                phase=PhaseId.P2_KYC_AND_LAND_TITLE,
                status=GateStatus.FAIL,
                reasons=[title_resolution.rule_applied],
                disagreements=[title_resolution],
                human_owner=app.assigned_officer,
            )
        )
        return _make_halted_output(
            app, FinalDecision.ADVERSE_REJECT_PENDING_HUMAN, PhaseId.P2_KYC_AND_LAND_TITLE,
            executed_phases, gate_results, None, disagreements, injection_alerts,
            silent_alerts, external_calls, escalated=False, halt_config=halt_config,
            borrower_reason_code="DECLINE_TITLE_ENCUMBRANCE",
            borrower_reason_message="Land records show an existing charge or broken ownership chain.",
        )

    if title_resolution.outcome == DisagreementOutcome.HALT_FOR_VERIFICATION:
        gate_results.append(
            GateResult(
                phase=PhaseId.P2_KYC_AND_LAND_TITLE,
                status=GateStatus.HALT,
                reasons=[title_resolution.rule_applied],
                disagreements=[title_resolution],
                human_owner=app.assigned_officer,
            )
        )
        return _make_halted_output(
            app, FinalDecision.HALT_HUMAN_REVIEW, PhaseId.P2_KYC_AND_LAND_TITLE,
            executed_phases, gate_results, None, disagreements, injection_alerts,
            silent_alerts, external_calls, escalated=True, halt_config=halt_config,
            borrower_reason_code="HOLD_TITLE_VERIFICATION",
            borrower_reason_message="Our officer needs to verify a multi-year gap in your land ownership record.",
            conditions_precedent=["Provide certified Sub-Registrar EC trace covering the gap years."],
        )

    gate_results.append(GateResult(phase=PhaseId.P2_KYC_AND_LAND_TITLE, status=GateStatus.PASS))

    # ------------------------------------------------------------------
    # P3: Bureau & External Valuation Stubs (Consent Guarded!)
    # ------------------------------------------------------------------
    consent_halt = check_consent_before(PhaseId.P3_BUREAU_AND_EXTERNAL, PhaseId.P2_KYC_AND_LAND_TITLE)
    if consent_halt is not None:
        return consent_halt

    executed_phases.append(PhaseId.P3_BUREAU_AND_EXTERNAL)
    external_calls.append("BUREAU_PULL_STUB")
    external_calls.append("VALUATION_STUB")

    if app.bureau_report is None or app.valuation is None:
        gate_results.append(
            GateResult(
                phase=PhaseId.P3_BUREAU_AND_EXTERNAL,
                status=GateStatus.HALT,
                reasons=["Missing bureau report or valuation record from stub."],
                human_owner=app.assigned_officer,
            )
        )
        return _make_halted_output(
            app, FinalDecision.HALT_HUMAN_REVIEW, PhaseId.P3_BUREAU_AND_EXTERNAL,
            executed_phases, gate_results, None, disagreements, injection_alerts,
            silent_alerts, external_calls, escalated=True, halt_config=halt_config,
            borrower_reason_code="HOLD_EXTERNAL_DATA_MISSING",
            borrower_reason_message="Credit bureau or valuation data is missing; paused for manual verification.",
        )

    if app.bureau_report.source_status != SourceStatus.UP or app.valuation.source_status != SourceStatus.UP:
        msg = (
            f"SOURCE_UNAVAILABLE:bureau={app.bureau_report.source_status.value},"
            f"valuation={app.valuation.source_status.value}"
        )
        silent_alerts.append(msg)
        gate_results.append(
            GateResult(
                phase=PhaseId.P3_BUREAU_AND_EXTERNAL,
                status=GateStatus.HALT,
                reasons=[msg],
                silent_failure_alerts=[msg],
                human_owner=app.assigned_officer,
            )
        )
        return _make_halted_output(
            app, FinalDecision.HALT_HUMAN_REVIEW, PhaseId.P3_BUREAU_AND_EXTERNAL,
            executed_phases, gate_results, None, disagreements, injection_alerts,
            silent_alerts, external_calls, escalated=True, halt_config=halt_config,
            borrower_reason_code="HOLD_SOURCE_UNAVAILABLE",
            borrower_reason_message="An external bureau or valuation service is temporarily down; paused safely without guessing.",
        )

    bureau_age_days = (app.application_date - app.bureau_report.pulled_at).days
    if bureau_age_days < 0 or bureau_age_days > MAX_BUREAU_AGE_DAYS:
        msg = (
            f"FUTURE_DATED_BUREAU_REPORT:age_days={bureau_age_days}"
            if bureau_age_days < 0
            else f"STALE_BUREAU_REPORT:age_days={bureau_age_days}>max={MAX_BUREAU_AGE_DAYS}"
        )
        silent_alerts.append(msg)
        gate_results.append(
            GateResult(
                phase=PhaseId.P3_BUREAU_AND_EXTERNAL,
                status=GateStatus.HALT,
                reasons=[msg],
                silent_failure_alerts=[msg],
                human_owner=app.assigned_officer,
            )
        )
        return _make_halted_output(
            app, FinalDecision.HALT_HUMAN_REVIEW, PhaseId.P3_BUREAU_AND_EXTERNAL,
            executed_phases, gate_results, None, disagreements, injection_alerts,
            silent_alerts, external_calls, escalated=True, halt_config=halt_config,
            borrower_reason_code="HOLD_BUREAU_DATE_INVALID",
            borrower_reason_message="Credit bureau report date is invalid or outdated; a fresh report is required.",
        )

    provenance_trail["bureau_report"] = {
        "source": app.bureau_report.source_name,
        "report_id": app.bureau_report.report_id,
        "date": app.bureau_report.pulled_at.isoformat(),
        "has_bureau_record": app.bureau_report.has_bureau_record,
    }
    provenance_trail["collateral_valuation"] = {
        "valuer_source": app.valuation.valuer_source,
        "valuer_date": app.valuation.valuer_date.isoformat(),
        "guidance_source": app.valuation.guidance_source,
        "guidance_date": app.valuation.guidance_date.isoformat(),
    }

    p3_fail_reasons: List[str] = []
    if app.bureau_report.has_bureau_record:
        if app.bureau_report.written_off_or_settled:
            p3_fail_reasons.append("Bureau report shows written-off or settled account.")
        if app.bureau_report.max_dpd_12m >= 90:
            p3_fail_reasons.append(f"Bureau max DPD 12m is {app.bureau_report.max_dpd_12m} (>= 90).")
        if app.bureau_report.bureau_score < 550:
            p3_fail_reasons.append(f"Bureau score {app.bureau_report.bureau_score} < floor 550.")

    if p3_fail_reasons:
        gate_results.append(
            GateResult(
                phase=PhaseId.P3_BUREAU_AND_EXTERNAL,
                status=GateStatus.FAIL,
                reasons=p3_fail_reasons,
                human_owner=app.assigned_officer,
            )
        )
        return _make_halted_output(
            app, FinalDecision.ADVERSE_REJECT_PENDING_HUMAN, PhaseId.P3_BUREAU_AND_EXTERNAL,
            executed_phases, gate_results, None, disagreements, injection_alerts,
            silent_alerts, external_calls, escalated=False, halt_config=halt_config,
            borrower_reason_code="DECLINE_CREDIT_HISTORY",
            borrower_reason_message="Credit bureau history shows severe overdue or write-off obligations.",
        )

    gate_results.append(GateResult(phase=PhaseId.P3_BUREAU_AND_EXTERNAL, status=GateStatus.PASS))

    # ------------------------------------------------------------------
    # P4: Deterministic Disagreement & Precedence Resolution
    # ------------------------------------------------------------------
    consent_halt = check_consent_before(PhaseId.P4_DISAGREEMENT_RESOLUTION, PhaseId.P3_BUREAU_AND_EXTERNAL)
    if consent_halt is not None:
        return consent_halt

    executed_phases.append(PhaseId.P4_DISAGREEMENT_RESOLUTION)
    p4_disagreements: List[DisagreementRecord] = []

    debt_conflict = resolve_bureau_vs_statement(
        bureau=app.bureau_report,
        statement_monthly_emi_inr=normalized_fields["statement_monthly_emi_inr"],
        statement_source=statement_source,
        statement_date=statement_date,
    )
    if debt_conflict is not None:
        p4_disagreements.append(debt_conflict)
        resolved_monthly_emi = float(debt_conflict.resolved_value)
    else:
        resolved_monthly_emi = max(
            app.bureau_report.active_debt_monthly_emi_inr,
            normalized_fields["statement_monthly_emi_inr"],
        )

    val_conflict = resolve_valuation_vs_guidance(app.valuation)
    if val_conflict.outcome != DisagreementOutcome.NO_CONFLICT:
        p4_disagreements.append(val_conflict)
    resolved_valuation_inr = float(val_conflict.resolved_value)

    disagreements.extend(p4_disagreements)

    if any(d.outcome == DisagreementOutcome.HARD_FAIL for d in p4_disagreements):
        reasons = [d.rule_applied for d in p4_disagreements if d.outcome == DisagreementOutcome.HARD_FAIL]
        gate_results.append(
            GateResult(
                phase=PhaseId.P4_DISAGREEMENT_RESOLUTION,
                status=GateStatus.FAIL,
                reasons=reasons,
                disagreements=p4_disagreements,
                human_owner=app.assigned_officer,
            )
        )
        return _make_halted_output(
            app, FinalDecision.ADVERSE_REJECT_PENDING_HUMAN, PhaseId.P4_DISAGREEMENT_RESOLUTION,
            executed_phases, gate_results, None, disagreements, injection_alerts,
            silent_alerts, external_calls, escalated=False, halt_config=halt_config,
            borrower_reason_code="DECLINE_INVALID_VALUATION",
            borrower_reason_message="Collateral valuation records are invalid and cannot support the loan.",
        )

    if any(d.outcome == DisagreementOutcome.HALT_FOR_VERIFICATION for d in p4_disagreements):
        reasons = [
            d.rule_applied for d in p4_disagreements if d.outcome == DisagreementOutcome.HALT_FOR_VERIFICATION
        ]
        gate_results.append(
            GateResult(
                phase=PhaseId.P4_DISAGREEMENT_RESOLUTION,
                status=GateStatus.HALT,
                reasons=reasons,
                disagreements=p4_disagreements,
                human_owner=app.assigned_officer,
            )
        )
        return _make_halted_output(
            app, FinalDecision.HALT_HUMAN_REVIEW, PhaseId.P4_DISAGREEMENT_RESOLUTION,
            executed_phases, gate_results, None, disagreements, injection_alerts,
            silent_alerts, external_calls, escalated=True, halt_config=halt_config,
            borrower_reason_code="HOLD_CONFLICT_VERIFICATION",
            borrower_reason_message="Your bank/bureau obligations or property valuation need quick verification by our credit officer.",
        )

    gate_results.append(
        GateResult(
            phase=PhaseId.P4_DISAGREEMENT_RESOLUTION,
            status=GateStatus.PASS,
            disagreements=p4_disagreements,
            metrics_snapshot={
                "resolved_monthly_emi_inr": resolved_monthly_emi,
                "resolved_valuation_inr": resolved_valuation_inr,
            },
        )
    )

    # ------------------------------------------------------------------
    # P5: Cashflow, DSCR, Collateral Cover & Subsidy Cap
    # ------------------------------------------------------------------
    consent_halt = check_consent_before(PhaseId.P5_CASHFLOW_COLLATERAL_SUBSIDY, PhaseId.P4_DISAGREEMENT_RESOLUTION)
    if consent_halt is not None:
        return consent_halt

    executed_phases.append(PhaseId.P5_CASHFLOW_COLLATERAL_SUBSIDY)
    metrics, fin_silent_alerts = build_risk_metrics(
        requested_loan_inr=app.requested_loan_inr,
        annual_interest_rate=app.annual_interest_rate,
        tenure_years=app.tenure_years,
        project_cost_inr=app.project_cost_inr,
        claimed_subsidy_inr=app.claimed_subsidy_inr,
        scheme_cap_pct=app.subsidy_scheme_cap_pct,
        scheme_cap_abs_inr=app.subsidy_scheme_cap_abs_inr,
        gross_farm_income_inr=normalized_fields["gross_farm_income_inr"],
        farm_opex_inr=normalized_fields["farm_opex_inr"],
        verified_allied_income_inr=normalized_fields["verified_allied_income_inr"],
        household_living_expense_inr=normalized_fields["household_living_expense_inr"],
        existing_monthly_emi_inr=resolved_monthly_emi,
        valuation_used_inr=resolved_valuation_inr,
        thin_bucket=app.thin_history_bucket,
        max_dpd_12m=app.bureau_report.max_dpd_12m,
        bureau_score=app.bureau_report.bureau_score,
        has_bureau_record=app.bureau_report.has_bureau_record,
        income_provenance_texts=income_provenance_texts,
        halt_config=halt_config,
        policy_config=policy_config,
    )
    silent_alerts.extend(fin_silent_alerts)

    if fin_silent_alerts:
        gate_results.append(
            GateResult(
                phase=PhaseId.P5_CASHFLOW_COLLATERAL_SUBSIDY,
                status=GateStatus.HALT,
                reasons=fin_silent_alerts,
                silent_failure_alerts=fin_silent_alerts,
                human_owner=app.assigned_officer,
            )
        )
        return _make_halted_output(
            app, FinalDecision.HALT_HUMAN_REVIEW, PhaseId.P5_CASHFLOW_COLLATERAL_SUBSIDY,
            executed_phases, gate_results, metrics, disagreements, injection_alerts,
            silent_alerts, external_calls, escalated=True, halt_config=halt_config,
            borrower_reason_code="HOLD_FINANCIAL_CONSISTENCY",
            borrower_reason_message="Income or subsidy figures need manual verification before final calculation.",
        )

    p5_fail_reasons: List[str] = []
    borrower_code = "DECLINE_POLICY_FLOOR"
    borrower_msg = "Loan request does not meet minimum repayment or collateral rules."

    if metrics.eligible_loan_inr < app.requested_loan_inr:
        p5_fail_reasons.append(
            f"Requested loan Rs {app.requested_loan_inr:,.0f} exceeds post-subsidy/margin "
            f"eligible ceiling Rs {metrics.eligible_loan_inr:,.0f}."
        )
        borrower_code = "DECLINE_LOAN_EXCEEDS_ELIGIBLE_CAP"
        borrower_msg = (
            f"Eligible loan after subsidy cap and 10% borrower margin is Rs {metrics.eligible_loan_inr:,.0f}."
        )
    if metrics.dscr < 1.00:
        p5_fail_reasons.append(f"DSCR {metrics.dscr:.2f} < 1.00 hard floor.")
        borrower_code = "DECLINE_REPAYMENT_CAPACITY"
        borrower_msg = "Current net farm income is insufficient to safely cover the monthly loan installment."
    if metrics.gross_collateral_cover < 1.00:
        p5_fail_reasons.append(
            f"Gross collateral cover {metrics.gross_collateral_cover:.2f}x < 1.00x hard floor."
        )
        borrower_code = "DECLINE_INSUFFICIENT_COLLATERAL"
        borrower_msg = "Security valuation is below the required minimum loan coverage."

    if p5_fail_reasons:
        gate_results.append(
            GateResult(
                phase=PhaseId.P5_CASHFLOW_COLLATERAL_SUBSIDY,
                status=GateStatus.FAIL,
                reasons=p5_fail_reasons,
                human_owner=app.assigned_officer,
            )
        )
        return _make_halted_output(
            app, FinalDecision.ADVERSE_REJECT_PENDING_HUMAN, PhaseId.P5_CASHFLOW_COLLATERAL_SUBSIDY,
            executed_phases, gate_results, metrics, disagreements, injection_alerts,
            silent_alerts, external_calls, escalated=False, halt_config=halt_config,
            borrower_reason_code=borrower_code,
            borrower_reason_message=borrower_msg,
        )

    gate_results.append(
        GateResult(
            phase=PhaseId.P5_CASHFLOW_COLLATERAL_SUBSIDY,
            status=GateStatus.PASS,
            metrics_snapshot={
                "dscr": metrics.dscr,
                "gross_collateral_cover": metrics.gross_collateral_cover,
                "capped_subsidy_inr": metrics.capped_subsidy_inr,
            },
        )
    )

    # ------------------------------------------------------------------
    # P6: Thin-History PD/LGD/EL & Economic Halt Threshold
    # ------------------------------------------------------------------
    consent_halt = check_consent_before(PhaseId.P6_RISK_AND_HALT_ECONOMICS, PhaseId.P5_CASHFLOW_COLLATERAL_SUBSIDY)
    if consent_halt is not None:
        return consent_halt

    executed_phases.append(PhaseId.P6_RISK_AND_HALT_ECONOMICS)
    econ = compute_halt_economics(
        pd=metrics.pd_thin_history,
        lgd=metrics.lgd,
        ead_inr=metrics.ead_inr,
        config=halt_config,
    )

    if econ["clear_reject_zone"] or (not metrics.pricing_covers_el):
        reason = (
            f"Expected loss Rs {metrics.expected_loss_inr:,.2f} exceeds reject cutoff "
            f"Rs {econ['reject_el_cutoff_inr']:,.2f} / net spread Rs {metrics.net_spread_inr:,.2f}; "
            "halting wastes escalation cost."
        )
        gate_results.append(
            GateResult(
                phase=PhaseId.P6_RISK_AND_HALT_ECONOMICS,
                status=GateStatus.FAIL,
                reasons=[reason],
                metrics_snapshot=econ,
                human_owner=app.assigned_officer,
            )
        )
        return _make_halted_output(
            app, FinalDecision.ADVERSE_REJECT_PENDING_HUMAN, PhaseId.P6_RISK_AND_HALT_ECONOMICS,
            executed_phases, gate_results, metrics, disagreements, injection_alerts,
            silent_alerts, external_calls, escalated=False, halt_config=halt_config,
            borrower_reason_code="DECLINE_RISK_PRICING_CUTOFF",
            borrower_reason_message="Estimated credit risk exceeds what this loan product can safely cover.",
        )

    borderline_policy = metrics.dscr < 1.20 or metrics.gross_collateral_cover < 1.25
    if (not econ["below_crossover"]) or borderline_policy:
        if not econ["below_crossover"]:
            reason = (
                f"Halt net benefit +Rs {metrics.halt_net_benefit_inr:,.2f} > 0 "
                f"(EL Rs {metrics.expected_loss_inr:,.2f} > crossover Rs {metrics.halt_crossover_el_inr:,.2f})."
            )
        else:
            reason = (
                f"Borderline ratio (DSCR={metrics.dscr:.2f}, cover={metrics.gross_collateral_cover:.2f}x) "
                "requires named-human review."
            )
        gate_results.append(
            GateResult(
                phase=PhaseId.P6_RISK_AND_HALT_ECONOMICS,
                status=GateStatus.HALT,
                reasons=[reason],
                metrics_snapshot=econ,
                human_owner=app.assigned_officer,
            )
        )
        return _make_halted_output(
            app, FinalDecision.HALT_HUMAN_REVIEW, PhaseId.P6_RISK_AND_HALT_ECONOMICS,
            executed_phases, gate_results, metrics, disagreements, injection_alerts,
            silent_alerts, external_calls, escalated=True, halt_config=halt_config,
            borrower_reason_code="HOLD_RISK_OFFICER_REVIEW",
            borrower_reason_message="Your application is borderline and assigned to a credit officer for final decision.",
        )

    gate_results.append(
        GateResult(
            phase=PhaseId.P6_RISK_AND_HALT_ECONOMICS,
            status=GateStatus.PASS,
            metrics_snapshot=econ,
        )
    )

    # ------------------------------------------------------------------
    # P7: Credit Memo & Servicing Conditions Precedent (Only if P0..P6 PASS)
    # ------------------------------------------------------------------
    consent_halt = check_consent_before(PhaseId.P7_CREDIT_MEMO_SIGNOFF, PhaseId.P6_RISK_AND_HALT_ECONOMICS)
    if consent_halt is not None:
        return consent_halt

    conditions_precedent = [
        "Execute stamped loan agreement and hypothecation/charge registration before tranche release.",
        "Verify vendor invoice & geotagged asset installation photo prior to final disbursement.",
        "Maintain active e-NACH/repayment mandate and crop/asset insurance covenant.",
    ]
    if app.requested_loan_inr <= 200_000.0:
        conditions_precedent.append(
            "PSL/CGTMSE check: confirm collateral-free waiver / CGTMSE fee reimbursement eligibility up to Rs 2.00L."
        )

    executed_phases.append(PhaseId.P7_CREDIT_MEMO_SIGNOFF)
    gate_results.append(
        GateResult(
            phase=PhaseId.P7_CREDIT_MEMO_SIGNOFF,
            status=GateStatus.PASS,
            reasons=["All P0..P6 deterministic gates passed; credit memo & servicing CPs issued."],
            human_owner=app.assigned_officer,
        )
    )

    metric_lineage: Dict[str, Any] = {
        "dscr": {
            "value": metrics.dscr,
            "inputs": [
                "gross_farm_income_inr",
                "farm_opex_inr",
                "verified_allied_income_inr",
                "household_living_expense_inr",
                "statement_monthly_emi_inr",
                "bureau_report",
            ],
        },
        "gross_collateral_cover": {
            "value": metrics.gross_collateral_cover,
            "valuation_used_inr": metrics.valuation_used_inr,
            "inputs": ["collateral_valuation"],
        },
        "pd_thin_history": {
            "value": metrics.pd_thin_history,
            "bucket": app.thin_history_bucket.bucket_name,
            "sample_size": app.thin_history_bucket.total_files,
            "inputs": ["dscr", "bureau_report"],
        },
        "lgd": {
            "value": metrics.lgd,
            "inputs": ["collateral_valuation"],
        },
    }

    credit_memo: Dict[str, Any] = {
        "application_id": app.application_id,
        "applicant_alias": app.applicant_alias,
        "decision": FinalDecision.AUTO_PASS_ELIGIBLE.value,
        "recommended_loan_inr": metrics.eligible_loan_inr,
        "capped_subsidy_inr": metrics.capped_subsidy_inr,
        "dscr": metrics.dscr,
        "gross_collateral_cover": metrics.gross_collateral_cover,
        "pd_thin_history": metrics.pd_thin_history,
        "lgd": metrics.lgd,
        "expected_loss_inr": metrics.expected_loss_inr,
        "net_spread_inr": metrics.net_spread_inr,
        "pricing_covers_el": metrics.pricing_covers_el,
        "halt_crossover_el_inr": metrics.halt_crossover_el_inr,
        "halt_crossover_el_ratio": metrics.halt_crossover_el_ratio,
        "tolerable_false_halt_rate": metrics.tolerable_false_halt_rate,
        "disagreements_resolved": [
            {
                "type": d.conflict_type,
                "rule_id": d.rule_id,
                "resolved_value": d.resolved_value,
            }
            for d in disagreements
        ],
        "conditions_precedent": conditions_precedent,
        "provenance_trail": provenance_trail,
        "metric_lineage": metric_lineage,
        "injection_alerts_count": len(injection_alerts),
        "audit_officer": app.assigned_officer.officer_name,
        "estimated_cost_inr": halt_config.auto_pipeline_cost_inr,
    }

    return PipelineOutput(
        application_id=app.application_id,
        final_decision=FinalDecision.AUTO_PASS_ELIGIBLE,
        halted_at_phase=None,
        executed_phases=executed_phases,
        gate_results=gate_results,
        risk_metrics=metrics,
        disagreements=disagreements,
        injection_alerts=injection_alerts,
        silent_failure_alerts=silent_alerts,
        external_calls_made=external_calls,
        human_owner=app.assigned_officer,
        estimated_cost_inr=halt_config.auto_pipeline_cost_inr,
        credit_memo=credit_memo,
        borrower_reason_code="PASS_APPROVED_ELIGIBLE",
        borrower_reason_message="Your application meets all eligibility checks; tranche release follows conditions precedent.",
        conditions_precedent=conditions_precedent,
        provenance_trail=provenance_trail,
    )
