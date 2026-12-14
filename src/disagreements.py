"""Deterministic precedence rules for conflicting underwriting facts.

No vague "supervisor decides" fallback:
Every conflict returns a structured record with both facts, both sources,
both dates, the exact rule applied, the resolution action, and whether a
named human officer must review.
"""

from __future__ import annotations

from datetime import date
from typing import Any, Mapping, Optional, Sequence, Union

from src.models import (
    BureauReportStub,
    ConflictResolution,
    DisagreementOutcome,
    DisagreementRecord,
    LandTitleRecord,
    OwnershipPeriod,
    ValuationRecord,
)


def _fmt_date(val: Union[date, str]) -> str:
    return val.isoformat() if isinstance(val, date) else str(val)


# ---------------------------------------------------------------------------
# 1. Clean Credit-Officer Precedence Functions
# ---------------------------------------------------------------------------


def reconcile_bureau_vs_statement(
    bureau_monthly_emi_inr: float,
    bureau_source: str,
    bureau_date: Union[date, str],
    statement_monthly_emi_inr: float,
    statement_source: str,
    statement_date: Union[date, str],
    bureau_has_active_unpaid_obligation: bool = False,
    tolerance_inr: float = 500.0,
) -> ConflictResolution:
    """Reconcile bureau EMI obligation against bank statement EMI debits.

    Precedence rule:
    - An unpaid or active bureau obligation NEVER gets dropped just because the
      submitted bank statement shows zero or lower EMI debits.
    - Conversely, if the bank statement shows higher recurring EMI outflows than
      the bureau, count the higher outflow (likely unreported MFI/coop debt).
    - Any material discrepancy flags `requires_human=True` for debt verification.
    """
    b_emi = max(0.0, float(bureau_monthly_emi_inr))
    s_emi = max(0.0, float(statement_monthly_emi_inr))
    b_date = _fmt_date(bureau_date)
    s_date = _fmt_date(statement_date)
    higher_emi = round(max(b_emi, s_emi), 2)

    fact_a = f"bureau_emi_inr={b_emi:.2f}, unpaid_active={bureau_has_active_unpaid_obligation}"
    fact_b = f"statement_emi_inr={s_emi:.2f}"

    if bureau_has_active_unpaid_obligation or (b_emi - s_emi) > tolerance_inr:
        return ConflictResolution(
            fact_a=fact_a,
            source_a=bureau_source,
            date_a=b_date,
            fact_b=fact_b,
            source_b=statement_source,
            date_b=s_date,
            rule_applied=(
                "Unpaid/active bureau obligation outranks missing or lower bank statement "
                "entry; never ignore debt—hold higher obligation and verify repayment source."
            ),
            resolution_action="FLAG_DISCREPANCY_AND_VERIFY_DEBT",
            requires_human=True,
            resolved_value=higher_emi,
            rule_id="RULE_BUREAU_OBLIGATION_OVER_MISSING_STATEMENT",
            notes=f"Bureau EMI Rs {b_emi:.2f} vs Statement EMI Rs {s_emi:.2f}",
        )

    if (s_emi - b_emi) > tolerance_inr:
        return ConflictResolution(
            fact_a=fact_a,
            source_a=bureau_source,
            date_a=b_date,
            fact_b=fact_b,
            source_b=statement_source,
            date_b=s_date,
            rule_applied=(
                "Bank statement recurring EMI exceeds bureau record beyond tolerance; "
                "count higher statement EMI in DSCR and verify undisclosed debt."
            ),
            resolution_action="USE_HIGHER_STATEMENT_EMI_AND_VERIFY",
            requires_human=True,
            resolved_value=higher_emi,
            rule_id="RULE_STATEMENT_UNDISCLOSED_DEBT_VERIFY",
            notes=f"Statement exceeds bureau by Rs {s_emi - b_emi:.2f}/mo",
        )

    return ConflictResolution(
        fact_a=fact_a,
        source_a=bureau_source,
        date_a=b_date,
        fact_b=fact_b,
        source_b=statement_source,
        date_b=s_date,
        rule_applied="Bureau and bank statement EMI obligations match within tolerance.",
        resolution_action="NO_MATERIAL_CONFLICT_PROCEED",
        requires_human=False,
        resolved_value=higher_emi,
        rule_id="RULE_DEBT_MATCH_WITHIN_TOLERANCE",
    )


def reconcile_valuation_vs_guidance(
    valuer_amount_inr: float,
    valuer_source: str,
    valuer_date: Union[date, str],
    guidance_value_inr: float,
    guidance_source: str,
    guidance_date: Union[date, str],
    max_allowed_ratio: float = 1.40,
    conservative_cap_ratio: float = 1.15,
) -> ConflictResolution:
    """Reconcile independent field valuation against government guidance/circle value.

    Precedence rule:
    - If independent valuation > `max_allowed_ratio` (default 1.40x) of guidance
      value, cap effective collateral at `guidance_value_inr * conservative_cap_ratio`
      and halt (`requires_human=True`) for collateral review.
    - If valuation is between 1.0x and `max_allowed_ratio`, cap conservatively at
      `min(valuer_amount, guidance_value * conservative_cap_ratio)` and proceed.
    - If valuation <= guidance value, use the lower valuer figure conservatively.
    """
    v_amt = float(valuer_amount_inr)
    g_amt = float(guidance_value_inr)
    v_date = _fmt_date(valuer_date)
    g_date = _fmt_date(guidance_date)

    if v_amt <= 0.0 or g_amt <= 0.0:
        return ConflictResolution(
            fact_a=round(v_amt, 2),
            source_a=valuer_source,
            date_a=v_date,
            fact_b=round(g_amt, 2),
            source_b=guidance_source,
            date_b=g_date,
            rule_applied="Valuation and guidance value must both be positive.",
            resolution_action="REJECT_INVALID_VALUATION",
            requires_human=True,
            resolved_value=0.0,
            rule_id="RULE_VALUATION_INVALID_GUIDANCE",
        )

    ratio = v_amt / g_amt
    capped_collateral = round(min(v_amt, g_amt * conservative_cap_ratio), 2)

    if ratio > max_allowed_ratio:
        return ConflictResolution(
            fact_a=round(v_amt, 2),
            source_a=valuer_source,
            date_a=v_date,
            fact_b=round(g_amt, 2),
            source_b=guidance_source,
            date_b=g_date,
            rule_applied=(
                f"Independent valuation ({ratio:.2f}x guidance) exceeds {max_allowed_ratio:.2f}x "
                f"threshold; cap effective collateral conservatively at {conservative_cap_ratio:.2f}x "
                "guidance value and halt for valuation review."
            ),
            resolution_action="CAP_COLLATERAL_AND_HALT_FOR_VALUATION_REVIEW",
            requires_human=True,
            resolved_value=capped_collateral,
            rule_id="RULE_VALUATION_EXCESS_RATIO_HALT",
            notes=f"Ratio={ratio:.2f}x > {max_allowed_ratio:.2f}x",
        )

    if ratio > 1.0:
        return ConflictResolution(
            fact_a=round(v_amt, 2),
            source_a=valuer_source,
            date_a=v_date,
            fact_b=round(g_amt, 2),
            source_b=guidance_source,
            date_b=g_date,
            rule_applied=(
                f"Independent valuation ({ratio:.2f}x guidance) is within {max_allowed_ratio:.2f}x "
                f"band; cap effective collateral at min(valuer, {conservative_cap_ratio:.2f}x guidance)."
            ),
            resolution_action="CAP_AT_CONSERVATIVE_RULE_AND_PROCEED",
            requires_human=False,
            resolved_value=capped_collateral,
            rule_id="RULE_VALUATION_CONSERVATIVE_CAP",
            notes=f"Ratio={ratio:.2f}x",
        )

    return ConflictResolution(
        fact_a=round(v_amt, 2),
        source_a=valuer_source,
        date_a=v_date,
        fact_b=round(g_amt, 2),
        source_b=guidance_source,
        date_b=g_date,
        rule_applied="Independent valuation is at or below guidance value; use lower figure.",
        resolution_action="USE_LOWER_VALUER_AND_PROCEED",
        requires_human=False,
        resolved_value=round(v_amt, 2),
        rule_id="RULE_VALUATION_BELOW_GUIDANCE",
        notes=f"Ratio={ratio:.2f}x",
    )


def _normalize_period(p: Union[OwnershipPeriod, Mapping[str, Any]]) -> OwnershipPeriod:
    if isinstance(p, OwnershipPeriod):
        return p
    return OwnershipPeriod(
        owner_name=str(p.get("owner_name") or p.get("owner") or "UNKNOWN_OWNER"),
        start_year=int(p["start_year"]),
        end_year=int(p["end_year"]),
        source=str(p.get("source") or "EC_RECORD"),
        record_date=str(p.get("record_date") or p.get("date") or ""),
    )


def reconcile_title_chain(
    ownership_periods: Sequence[Union[OwnershipPeriod, Mapping[str, Any]]],
    required_chain_years: int = 13,
) -> ConflictResolution:
    """Detect gaps or insufficient history in a land ownership / EC chain.

    Precedence rule:
    - Never assume unbroken ownership across missing years. Any gap between
      consecutive ownership periods emits an explicit gap/halt record for
      legal EC trace by a human officer.
    """
    if not ownership_periods:
        return ConflictResolution(
            fact_a="No ownership periods submitted",
            source_a="TITLE_CHAIN_INPUT",
            date_a="",
            fact_b=f"Required continuous chain={required_chain_years}y",
            source_b="POLICY_TITLE_RULE",
            date_b="",
            rule_applied="Missing ownership chain cannot be assumed valid; halt for EC trace.",
            resolution_action="HALT_MISSING_TITLE_CHAIN",
            requires_human=True,
            resolved_value=0,
            rule_id="RULE_TITLE_CHAIN_MISSING",
        )

    periods = sorted(
        (_normalize_period(p) for p in ownership_periods),
        key=lambda x: (x.start_year, x.end_year),
    )

    for idx in range(len(periods) - 1):
        prev_p = periods[idx]
        curr_p = periods[idx + 1]
        gap_years = curr_p.start_year - prev_p.end_year
        if gap_years > 0:
            return ConflictResolution(
                fact_a=f"{prev_p.owner_name} ({prev_p.start_year}-{prev_p.end_year})",
                source_a=prev_p.source,
                date_a=prev_p.record_date,
                fact_b=(
                    f"{curr_p.owner_name} ({curr_p.start_year}-{curr_p.end_year}), "
                    f"gap={gap_years}y"
                ),
                source_b=curr_p.source,
                date_b=curr_p.record_date,
                rule_applied=(
                    f"Unbroken ownership chain required; detected {gap_years}-year title gap "
                    f"between {prev_p.end_year} and {curr_p.start_year}. Halt for legal EC trace."
                ),
                resolution_action="HALT_TITLE_GAP_VERIFICATION",
                requires_human=True,
                resolved_value=gap_years,
                rule_id="RULE_TITLE_GAP_DETECTED_HALT",
                notes=f"Gap from {prev_p.end_year} to {curr_p.start_year}",
            )

    total_span = periods[-1].end_year - periods[0].start_year
    if total_span < required_chain_years:
        return ConflictResolution(
            fact_a=f"Covered span={total_span}y ({periods[0].start_year}-{periods[-1].end_year})",
            source_a=periods[0].source,
            date_a=periods[0].record_date,
            fact_b=f"Minimum required span={required_chain_years}y",
            source_b="POLICY_TITLE_RULE",
            date_b=periods[-1].record_date,
            rule_applied=(
                f"Title history ({total_span}y) is shorter than {required_chain_years}y policy minimum."
            ),
            resolution_action="HALT_INSUFFICIENT_TITLE_HISTORY",
            requires_human=True,
            resolved_value=total_span,
            rule_id="RULE_TITLE_HISTORY_TOO_SHORT",
        )

    return ConflictResolution(
        fact_a=f"Chain start: {periods[0].owner_name} ({periods[0].start_year})",
        source_a=periods[0].source,
        date_a=periods[0].record_date,
        fact_b=f"Chain end: {periods[-1].owner_name} ({periods[-1].end_year})",
        source_b=periods[-1].source,
        date_b=periods[-1].record_date,
        rule_applied=f"Continuous {total_span}y ownership chain with zero gaps.",
        resolution_action="TITLE_CHAIN_CONTINUOUS_PROCEED",
        requires_human=False,
        resolved_value=total_span,
        rule_id="RULE_TITLE_CHAIN_CONTINUOUS",
    )


# ---------------------------------------------------------------------------
# 2. Pipeline Adapter Wrappers Used by src/gates.py
# ---------------------------------------------------------------------------


def resolve_bureau_vs_statement(
    bureau: BureauReportStub,
    statement_monthly_emi_inr: float,
    statement_source: str,
    statement_date: date,
) -> Optional[DisagreementRecord]:
    """Pipeline wrapper reconciling BureauReportStub vs bank statement EMI."""
    bureau_emi = max(0.0, bureau.active_debt_monthly_emi_inr)
    stmt_emi = max(0.0, statement_monthly_emi_inr)
    diff = abs(stmt_emi - bureau_emi)
    tolerance = max(500.0, 0.10 * max(bureau_emi, stmt_emi))

    if diff <= tolerance:
        return None

    res = reconcile_bureau_vs_statement(
        bureau_monthly_emi_inr=bureau_emi,
        bureau_source=bureau.source_name,
        bureau_date=bureau.pulled_at,
        statement_monthly_emi_inr=stmt_emi,
        statement_source=statement_source,
        statement_date=statement_date,
        bureau_has_active_unpaid_obligation=bureau.has_bureau_record and bureau_emi > stmt_emi + tolerance,
        tolerance_inr=tolerance,
    )

    unreported_spike = (stmt_emi - bureau_emi) > 2_000.0 and (
        bureau_emi == 0.0 or (stmt_emi - bureau_emi) / bureau_emi > 0.50
    )
    omitted_in_statement = bureau.has_bureau_record and (bureau_emi - stmt_emi) > tolerance and stmt_emi == 0.0

    if unreported_spike:
        return DisagreementRecord(
            conflict_type="BUREAU_VS_BANK_STATEMENT_EMI",
            fact_a_value=round(bureau_emi, 2),
            fact_a_source=res.source_a,
            fact_a_date=res.date_a,
            fact_b_value=round(stmt_emi, 2),
            fact_b_source=res.source_b,
            fact_b_date=res.date_b,
            rule_id="RULE_UNREPORTED_DEBT_SPIKE_HALT",
            rule_applied=res.rule_applied,
            resolved_value=res.resolved_value,
            outcome=DisagreementOutcome.HALT_FOR_VERIFICATION,
            notes=f"Delta=Rs {stmt_emi - bureau_emi:.2f}/mo",
        )

    if omitted_in_statement:
        return DisagreementRecord(
            conflict_type="BUREAU_VS_BANK_STATEMENT_EMI",
            fact_a_value=round(bureau_emi, 2),
            fact_a_source=res.source_a,
            fact_a_date=res.date_a,
            fact_b_value=round(stmt_emi, 2),
            fact_b_source=res.source_b,
            fact_b_date=res.date_b,
            rule_id="RULE_BUREAU_OBLIGATION_MISSING_IN_STATEMENT_HALT",
            rule_applied=res.rule_applied,
            resolved_value=res.resolved_value,
            outcome=DisagreementOutcome.HALT_FOR_VERIFICATION,
            notes=f"Bureau EMI Rs {bureau_emi:.2f} absent from statement",
        )

    return DisagreementRecord(
        conflict_type="BUREAU_VS_BANK_STATEMENT_EMI",
        fact_a_value=round(bureau_emi, 2),
        fact_a_source=res.source_a,
        fact_a_date=res.date_a,
        fact_b_value=round(stmt_emi, 2),
        fact_b_source=res.source_b,
        fact_b_date=res.date_b,
        rule_id="RULE_DEBT_CONSERVATIVE_MAX_OBLIGATION",
        rule_applied=res.rule_applied,
        resolved_value=res.resolved_value,
        outcome=DisagreementOutcome.RESOLVED_CONSERVATIVE,
        notes=f"AbsDelta=Rs {diff:.2f}/mo",
    )


def resolve_valuation_vs_guidance(
    valuation: ValuationRecord,
) -> DisagreementRecord:
    """Pipeline wrapper reconciling field valuation vs guidance value (25% halt band)."""
    res = reconcile_valuation_vs_guidance(
        valuer_amount_inr=valuation.valuer_amount_inr,
        valuer_source=valuation.valuer_source,
        valuer_date=valuation.valuer_date,
        guidance_value_inr=valuation.guidance_value_inr,
        guidance_source=valuation.guidance_source,
        guidance_date=valuation.guidance_date,
        max_allowed_ratio=1.25,
        conservative_cap_ratio=1.15,
    )

    if res.rule_id == "RULE_VALUATION_INVALID_GUIDANCE":
        outcome = DisagreementOutcome.HARD_FAIL
        resolved_val = 0.0
        rule_id = res.rule_id
    elif res.requires_human:
        outcome = DisagreementOutcome.HALT_FOR_VERIFICATION
        resolved_val = float(res.resolved_value)
        rule_id = "RULE_VALUATION_INFLATION_HALT"
    elif res.rule_id == "RULE_VALUATION_CONSERVATIVE_CAP":
        outcome = DisagreementOutcome.RESOLVED_CONSERVATIVE
        resolved_val = float(res.resolved_value)
        rule_id = res.rule_id
    else:
        spread_pct = (valuation.valuer_amount_inr - valuation.guidance_value_inr) / valuation.guidance_value_inr
        outcome = (
            DisagreementOutcome.RESOLVED_CONSERVATIVE
            if spread_pct < -0.20
            else DisagreementOutcome.NO_CONFLICT
        )
        resolved_val = float(res.resolved_value)
        rule_id = res.rule_id

    return DisagreementRecord(
        conflict_type="VALUATION_VS_GUIDANCE_VALUE",
        fact_a_value=round(valuation.valuer_amount_inr, 2),
        fact_a_source=res.source_a,
        fact_a_date=res.date_a,
        fact_b_value=round(valuation.guidance_value_inr, 2),
        fact_b_source=res.source_b,
        fact_b_date=res.date_b,
        rule_id=rule_id,
        rule_applied=res.rule_applied,
        resolved_value=resolved_val,
        outcome=outcome,
        notes=res.notes,
    )


def resolve_title_gap(land_title: LandTitleRecord) -> DisagreementRecord:
    """Pipeline wrapper for Encumbrance Certificate gap vs Borrower Affidavit."""
    affidavit_date_str = (
        land_title.affidavit_date.isoformat()
        if land_title.affidavit_date is not None
        else land_title.ec_date.isoformat()
    )

    if land_title.has_active_lien:
        return DisagreementRecord(
            conflict_type="LAND_TITLE_EC_VS_AFFIDAVIT",
            fact_a_value=f"active_lien=True (gap={land_title.max_unexplained_gap_years}y)",
            fact_a_source=land_title.ec_source,
            fact_a_date=land_title.ec_date.isoformat(),
            fact_b_value=f"affidavit_clear={land_title.borrower_affidavit_claims_clear}",
            fact_b_source="BORROWER_AFFIDAVIT",
            fact_b_date=affidavit_date_str,
            rule_id="RULE_ACTIVE_LIEN_HARD_FAIL",
            rule_applied="Registered EC lien strictly overrides borrower affidavit; hard fail.",
            resolved_value="UNENCUMBERED_TITLE_FALSE",
            outcome=DisagreementOutcome.HARD_FAIL,
        )

    if land_title.max_unexplained_gap_years >= 10.0 or land_title.chain_years_checked < 12:
        return DisagreementRecord(
            conflict_type="LAND_TITLE_EC_VS_AFFIDAVIT",
            fact_a_value=f"unexplained_gap_years={land_title.max_unexplained_gap_years}",
            fact_a_source=land_title.ec_source,
            fact_a_date=land_title.ec_date.isoformat(),
            fact_b_value=f"affidavit_clear={land_title.borrower_affidavit_claims_clear}",
            fact_b_source="BORROWER_AFFIDAVIT",
            fact_b_date=affidavit_date_str,
            rule_id="RULE_TITLE_GAP_SEVERE_HARD_FAIL",
            rule_applied="EC chain < 12y or unexplained gap >= 10y overrides affidavit; hard fail.",
            resolved_value="TITLE_CHAIN_BROKEN",
            outcome=DisagreementOutcome.HARD_FAIL,
        )

    if land_title.max_unexplained_gap_years >= 5.0:
        return DisagreementRecord(
            conflict_type="LAND_TITLE_EC_VS_AFFIDAVIT",
            fact_a_value=f"unexplained_gap_years={land_title.max_unexplained_gap_years}",
            fact_a_source=land_title.ec_source,
            fact_a_date=land_title.ec_date.isoformat(),
            fact_b_value=f"affidavit_clear={land_title.borrower_affidavit_claims_clear}",
            fact_b_source="BORROWER_AFFIDAVIT",
            fact_b_date=affidavit_date_str,
            rule_id="RULE_TITLE_GAP_5YR_HALT",
            rule_applied=(
                "EC/revenue record gap >= 5 years strictly overrides borrower affidavit; "
                "halt for legal title trace before credit assessment."
            ),
            resolved_value="REQUIRE_LEGAL_TITLE_TRACE",
            outcome=DisagreementOutcome.HALT_FOR_VERIFICATION,
        )

    return DisagreementRecord(
        conflict_type="LAND_TITLE_EC_VS_AFFIDAVIT",
        fact_a_value=f"unexplained_gap_years={land_title.max_unexplained_gap_years}",
        fact_a_source=land_title.ec_source,
        fact_a_date=land_title.ec_date.isoformat(),
        fact_b_value=f"affidavit_clear={land_title.borrower_affidavit_claims_clear}",
        fact_b_source="BORROWER_AFFIDAVIT",
        fact_b_date=affidavit_date_str,
        rule_id="RULE_TITLE_CHAIN_CONTINUOUS",
        rule_applied="EC chain >= 12y with max gap < 5y and no lien; title clear.",
        resolved_value="TITLE_CLEAR",
        outcome=DisagreementOutcome.NO_CONFLICT,
    )
