"""Deterministic underwriting, silent-failure guards, and halt-economics math.

Written the way a careful agri credit officer thinks:
- Every ratio has a plain-English formula and step-by-step audit breakdown.
- Thin-file borrowers (no bureau record, ~200 historical files) are NEVER
  auto-rejected solely for missing bureau history.
- Halt thresholds are derived from expected loss vs officer review cost,
  not guesswork.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

from src.models import ExtractedField, RiskMetrics, ThinHistoryBucket

# Ticket bounds for agri-infrastructure prototype (Rs 1.05 lakh to Rs 2.75 lakh)
MIN_TICKET_INR = 105_000.0
MAX_TICKET_INR = 275_000.0

# Budget & SLA constants
MAX_BUDGET_PER_FILE_INR = 5_000.0
AUTO_PIPELINE_COST_INR = 450.0  # OCR + Bureau stub + Land EC stub + compute
TARGET_SLA_MINUTES = 180        # < 3 hours

# Silent-failure guardrails
MIN_FIELD_CONFIDENCE = 0.75
MAX_BLUR_SCORE = 0.65
MAX_BUREAU_AGE_DAYS = 90
MAX_DOC_AGE_DAYS = 180


@dataclass(frozen=True)
class HaltEconomicsConfig:
    """Explicit parameters governing pipeline halt economics & false-halt tolerance."""

    escalation_cost_inr: float = 1_200.0
    escalation_cost_pct_of_ead: Optional[float] = None  # e.g. 0.008 scales review cost with exposure
    min_escalation_cost_inr: float = 150.0
    human_catch_rate: float = 0.70
    auto_pipeline_cost_inr: float = AUTO_PIPELINE_COST_INR
    max_budget_per_file_inr: float = MAX_BUDGET_PER_FILE_INR
    sla_max_total_halt_rate: float = 0.22
    expected_true_halt_rate: float = 0.12
    churn_cost_on_false_halt_inr: float = 600.0
    net_performing_margin_rate: float = 0.09
    assumed_true_halt_avg_net_gain_inr: float = 1_500.0

    def effective_escalation_cost(self, ead_inr: float) -> float:
        """Return fixed review cost or exposure-proportional cost when configured."""
        if self.escalation_cost_pct_of_ead is not None:
            return round(
                max(self.min_escalation_cost_inr, ead_inr * self.escalation_cost_pct_of_ead),
                2,
            )
        return self.escalation_cost_inr


@dataclass(frozen=True)
class UnderwritingPolicyConfig:
    """Configurable ticket and magnitude plausibility bounds (no hardcoded gate traps)."""

    min_ticket_inr: float = MIN_TICKET_INR
    max_ticket_inr: float = MAX_TICKET_INR
    max_gross_farm_income_inr: float = 1_200_000.0
    max_income_to_loan_ratio: float = 8.0
    max_dscr_plausibility: float = 6.0
    min_household_expense_inr: float = 12_000.0
    back_ended_subsidy: bool = False  # True for NABARD/AIF back-ended subsidy reserve schemes


# ---------------------------------------------------------------------------
# 1. Core Credit-Officer Functions (Audit-Ready, Transparent Math)
# ---------------------------------------------------------------------------


def compute_dscr(
    net_operating_income: float,
    annual_debt_service: float,
    floor: float = 1.25,
) -> Dict[str, Any]:
    """Compute Debt Service Coverage Ratio (DSCR) with step-by-step audit breakdown.

    Formula:
        DSCR = net_operating_income / annual_debt_service

    A zero or negative `annual_debt_service` is flagged explicitly instead of
    returning infinity or silently passing the loan.
    """
    alerts: List[str] = []
    if annual_debt_service <= 0.0:
        alerts.append("ZERO_OR_MISSING_ANNUAL_DEBT_SERVICE")
        return {
            "dscr": 0.0,
            "meets_floor": False,
            "floor": floor,
            "alerts": alerts,
            "breakdown": {
                "net_operating_income_inr": round(net_operating_income, 2),
                "annual_debt_service_inr": round(annual_debt_service, 2),
                "surplus_after_debt_inr": round(net_operating_income, 2),
                "formula": "net_operating_income / annual_debt_service (blocked: debt <= 0)",
            },
        }

    dscr = round(net_operating_income / annual_debt_service, 4)
    surplus = round(net_operating_income - annual_debt_service, 2)
    return {
        "dscr": dscr,
        "meets_floor": dscr >= floor,
        "floor": floor,
        "alerts": alerts,
        "breakdown": {
            "net_operating_income_inr": round(net_operating_income, 2),
            "annual_debt_service_inr": round(annual_debt_service, 2),
            "surplus_after_debt_inr": surplus,
            "margin_above_floor": round(dscr - floor, 4),
            "formula": f"{net_operating_income:.2f} / {annual_debt_service:.2f} = {dscr:.4f}",
        },
    }


def compute_collateral_cover(
    effective_collateral_value: float,
    loan_amount: float,
    min_cover_ratio: float = 1.25,
) -> Dict[str, Any]:
    """Compute collateral cover ratio and shortfall against policy cover floor."""
    if loan_amount <= 0.0:
        raise ValueError("loan_amount must be positive.")

    cover_ratio = round(max(0.0, effective_collateral_value) / loan_amount, 4)
    required_collateral = round(loan_amount * min_cover_ratio, 2)
    shortfall_inr = round(max(0.0, required_collateral - effective_collateral_value), 2)
    principal_shortfall_inr = round(max(0.0, loan_amount - effective_collateral_value), 2)

    return {
        "cover_ratio": cover_ratio,
        "min_cover_ratio": min_cover_ratio,
        "meets_cover_floor": cover_ratio >= min_cover_ratio,
        "required_collateral_inr": required_collateral,
        "shortfall_inr": shortfall_inr,
        "principal_shortfall_inr": principal_shortfall_inr,
        "effective_collateral_value_inr": round(effective_collateral_value, 2),
        "loan_amount_inr": round(loan_amount, 2),
    }


def apply_subsidy_cap(
    project_cost: float,
    claimed_subsidy: float,
    max_subsidy_pct: float,
    max_subsidy_cap_inr: float,
) -> Dict[str, Any]:
    """Cap claimed capital subsidy at min(claimed, pct * project_cost, abs_cap).

    Returns eligible subsidy, excess/disallowed amount, and plain-English reason.
    """
    if project_cost <= 0.0:
        raise ValueError("project_cost must be positive.")

    claimed = max(0.0, claimed_subsidy)
    pct_cap_inr = round(project_cost * max(0.0, max_subsidy_pct), 2)
    abs_cap_inr = round(max(0.0, max_subsidy_cap_inr), 2)
    eligible_subsidy = round(min(claimed, pct_cap_inr, abs_cap_inr), 2)
    excess_subsidy = round(max(0.0, claimed - eligible_subsidy), 2)

    if excess_subsidy == 0.0:
        reason = "Claimed subsidy is within both percentage and absolute scheme caps."
    elif pct_cap_inr <= abs_cap_inr:
        reason = (
            f"Capped at {max_subsidy_pct * 100:.1f}% of project cost "
            f"(Rs {pct_cap_inr:,.2f}); excess Rs {excess_subsidy:,.2f} disallowed."
        )
    else:
        reason = (
            f"Capped at scheme ceiling Rs {abs_cap_inr:,.2f}; "
            f"excess Rs {excess_subsidy:,.2f} disallowed."
        )

    return {
        "eligible_subsidy": eligible_subsidy,
        "excess_subsidy": excess_subsidy,
        "claimed_subsidy": round(claimed, 2),
        "pct_cap_inr": pct_cap_inr,
        "abs_cap_inr": abs_cap_inr,
        "was_capped": excess_subsidy > 0.0,
        "adjustment_reason": reason,
    }


def estimate_thin_file_risk(
    has_bureau_record: bool,
    bureau_score: int | None,
    monthly_cashflow_inr: float,
    monthly_emi_inr: float,
    collateral_cover: float,
    thin_sample_count: int = 200,
) -> Dict[str, Any]:
    """Transparent thin-file risk assessment calibrated for ~200 historical files.

    Key credit-officer principle:
    - A farmer with NO bureau record (`has_bureau_record=False`) is a thin-file
      borrower, NOT a defaulter. Never auto-reject solely for missing bureau data.
    - Combines a thin-sample Beta-Binomial base rate with transparent cashflow,
      collateral, and bureau-score bands, and explicitly flags sample uncertainty.
    """
    rule_trace: List[str] = []

    # Anchor base PD with Beta-Binomial shrinkage so ~200 thin files do not overfit
    prior_alpha, prior_beta = 1.5, 18.5  # 7.5% portfolio prior
    est_defaults = round(0.075 * max(0, thin_sample_count))
    pd_estimate = (est_defaults + prior_alpha) / (
        max(0, thin_sample_count) + prior_alpha + prior_beta
    )

    high_sample_uncertainty = thin_sample_count < 250 or not has_bureau_record
    uncertainty_reasons: List[str] = []
    if thin_sample_count < 250:
        uncertainty_reasons.append(
            f"Thin historical sample (n={thin_sample_count} < 250) widens confidence band."
        )

    # 1. Bureau band (never auto-reject purely for absence of bureau record)
    if not has_bureau_record or bureau_score is None:
        pd_estimate += 0.015
        uncertainty_reasons.append(
            "No bureau record (thin-file); rely on cashflow & collateral instead of auto-rejecting."
        )
        rule_trace.append("BUREAU_MISSING: +1.5% uncertainty buffer (no auto-reject)")
    elif bureau_score >= 720:
        pd_estimate -= 0.020
        rule_trace.append(f"BUREAU_STRONG ({bureau_score} >= 720): -2.0% PD")
    elif bureau_score >= 650:
        rule_trace.append(f"BUREAU_ACCEPTABLE ({bureau_score}): neutral")
    elif bureau_score >= 580:
        pd_estimate += 0.040
        rule_trace.append(f"BUREAU_SUBPRIME ({bureau_score}): +4.0% PD")
    else:
        pd_estimate += 0.080
        rule_trace.append(f"BUREAU_WEAK ({bureau_score} < 580): +8.0% PD")

    # 2. Monthly cashflow coverage band
    if monthly_emi_inr <= 0.0:
        cashflow_ratio = 0.0
        pd_estimate += 0.050
        rule_trace.append("EMI_INVALID_OR_ZERO: +5.0% PD penalty")
    else:
        cashflow_ratio = monthly_cashflow_inr / monthly_emi_inr
        if cashflow_ratio >= 2.00:
            pd_estimate -= 0.015
            rule_trace.append(f"CASHFLOW_STRONG ({cashflow_ratio:.2f}x EMI): -1.5% PD")
        elif cashflow_ratio >= 1.35:
            rule_trace.append(f"CASHFLOW_HEALTHY ({cashflow_ratio:.2f}x EMI): neutral")
        elif cashflow_ratio >= 1.10:
            pd_estimate += 0.025
            rule_trace.append(f"CASHFLOW_TIGHT ({cashflow_ratio:.2f}x EMI): +2.5% PD")
        else:
            pd_estimate += 0.060
            rule_trace.append(f"CASHFLOW_DEFICIT ({cashflow_ratio:.2f}x EMI): +6.0% PD")

    # 3. Collateral cover band
    if collateral_cover >= 1.50:
        pd_estimate -= 0.015
        rule_trace.append(f"COLLATERAL_STRONG ({collateral_cover:.2f}x): -1.5% PD")
    elif collateral_cover >= 1.25:
        rule_trace.append(f"COLLATERAL_ADEQUATE ({collateral_cover:.2f}x): neutral")
    elif collateral_cover >= 1.00:
        pd_estimate += 0.025
        rule_trace.append(f"COLLATERAL_THIN ({collateral_cover:.2f}x): +2.5% PD")
    else:
        pd_estimate += 0.060
        rule_trace.append(f"COLLATERAL_SHORTFALL ({collateral_cover:.2f}x): +6.0% PD")

    estimated_pd = round(max(0.02, min(0.45, pd_estimate)), 4)

    if estimated_pd < 0.06:
        risk_band = "LOW"
    elif estimated_pd < 0.11:
        risk_band = "MODERATE"
    elif estimated_pd < 0.18:
        risk_band = "ELEVATED"
    else:
        risk_band = "HIGH"

    # Never auto-reject solely for missing bureau record; require actual financial distress
    weak_cashflow = cashflow_ratio < 1.10
    weak_collateral = collateral_cover < 1.00
    weak_bureau = has_bureau_record and bureau_score is not None and bureau_score < 550
    auto_reject = (weak_cashflow and weak_collateral) or (weak_bureau and weak_cashflow)

    requires_human_review = (not auto_reject) and (
        high_sample_uncertainty or risk_band in ("MODERATE", "ELEVATED", "HIGH")
    )

    return {
        "estimated_pd": estimated_pd,
        "risk_band": risk_band,
        "auto_reject": auto_reject,
        "requires_human_review": requires_human_review,
        "high_sample_uncertainty": high_sample_uncertainty,
        "uncertainty_reason": " ".join(uncertainty_reasons),
        "cashflow_to_emi_ratio": round(cashflow_ratio, 2),
        "thin_sample_count": thin_sample_count,
        "rule_trace": rule_trace,
    }


def evaluate_halt_threshold(
    prob_wrong_pass: float,
    loss_given_default_inr: float,
    officer_review_cost_inr: float,
    false_halt_tolerance: float = 0.15,
) -> Dict[str, Any]:
    """Decide HALT_FOR_HUMAN vs PROCEED using expected-loss crossover arithmetic.

    Arithmetic:
      Expected loss of a wrong auto-pass = prob_wrong_pass * loss_given_default_inr
      Crossover probability = officer_review_cost_inr / loss_given_default_inr
      - If expected_loss > officer_review_cost_inr -> HALT_FOR_HUMAN
      - If expected_loss <= officer_review_cost_inr -> PROCEED

    When halting is WORSE than deciding:
      1) Below crossover (expected_loss <= officer_review_cost_inr): halting spends
         more on officer review than the expected loss it prevents.
      2) Time-sensitive agri-input / harvest windows: if escalation delays push the
         farmer past a sowing or irrigation window, crop failure or borrower churn
         destroys more livelihood/margin than the marginal credit risk, especially
         when false halts exceed `false_halt_tolerance` (e.g., 15%) and clog SLA.
    """
    p = max(0.0, min(1.0, prob_wrong_pass))
    lgd_inr = max(0.0, loss_given_default_inr)
    review_cost = max(0.0, officer_review_cost_inr)

    expected_loss_inr = round(p * lgd_inr, 2)
    crossover_prob = (
        round(min(1.0, review_cost / lgd_inr), 6) if lgd_inr > 0.0 else 1.0
    )
    net_savings = round(expected_loss_inr - review_cost, 2)
    decision = "HALT_FOR_HUMAN" if expected_loss_inr > review_cost else "PROCEED"

    return {
        "decision": decision,
        "expected_loss_inr": expected_loss_inr,
        "officer_review_cost_inr": round(review_cost, 2),
        "crossover_prob": crossover_prob,
        "net_savings_if_halted_inr": net_savings,
        "false_halt_tolerance": false_halt_tolerance,
        "halt_is_worse_than_deciding": expected_loss_inr <= review_cost,
    }


# ---------------------------------------------------------------------------
# 2. Pipeline Helpers Used by src/gates.py (Composing the Above Primitives)
# ---------------------------------------------------------------------------


_TRUE_STRINGS = frozenset({"true", "yes", "y", "verified", "pass", "1"})
_FALSE_STRINGS = frozenset({"false", "no", "n", "unverified", "fail", "failed", "0"})

_PLAIN_NUMBER_RE = re.compile(r"^[+-]?\d+(?:\.\d+)?$")
_WESTERN_GROUPED_RE = re.compile(r"^[+-]?\d{1,3}(?:,\d{3})+(?:\.\d+)?$")
_INDIAN_GROUPED_RE = re.compile(r"^[+-]?\d{1,2}(?:,\d{2})*,\d{3}(?:\.\d+)?$")


def parse_strict_bool(value: Any, field_name: str) -> Tuple[bool, List[str]]:
    """Strictly parse boolean OCR outputs so strings like 'NO' or 'False' are NEVER truthy."""
    if isinstance(value, bool):
        return value, []
    if isinstance(value, (int, float)) and value in (0, 1):
        return value == 1, []
    if isinstance(value, str):
        cleaned = value.strip().lower()
        if cleaned in _TRUE_STRINGS:
            return True, []
        if cleaned in _FALSE_STRINGS:
            return False, []
    return False, [f"AMBIGUOUS_BOOLEAN_VALUE:{field_name}:value={value!r}"]


def parse_currency_amount(raw_value: Any) -> float:
    """Parse numeric or Indian/Western grouped currency strings (e.g., '2,80,000')."""
    if isinstance(raw_value, bool):
        raise ValueError(f"Boolean is not a currency amount: {raw_value!r}")
    if isinstance(raw_value, (int, float)):
        return float(raw_value)
    if not isinstance(raw_value, str):
        raise ValueError(f"Unsupported currency type: {type(raw_value).__name__}")

    cleaned = raw_value.strip()
    cleaned = re.sub(r"^(?:rs\.?|inr|₹)\s*", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"/-$", "", cleaned).strip()

    if (
        _PLAIN_NUMBER_RE.match(cleaned)
        or _WESTERN_GROUPED_RE.match(cleaned)
        or _INDIAN_GROUPED_RE.match(cleaned)
    ):
        return float(cleaned.replace(",", ""))
    raise ValueError(f"Malformed currency string: {raw_value!r}")


def normalize_currency_field(field: ExtractedField) -> Tuple[float, List[str]]:
    """Normalize INR/LAKH units (including Indian comma grouping) and detect silent failures."""
    alerts: List[str] = []
    if field.provenance.confidence < MIN_FIELD_CONFIDENCE:
        alerts.append(
            f"LOW_CONFIDENCE:{field.field_name}:conf={field.provenance.confidence:.2f}"
            f"<min={MIN_FIELD_CONFIDENCE:.2f}"
        )

    try:
        numeric_val = parse_currency_amount(field.value)
    except (TypeError, ValueError):
        alerts.append(f"NON_NUMERIC_VALUE:{field.field_name}:value={field.value!r}")
        return 0.0, alerts

    unit_upper = field.unit.strip().upper()
    raw_lower = field.raw_text.lower()

    if unit_upper == "LAKH":
        numeric_val *= 100_000.0
    elif unit_upper == "INR":
        if ("lakh" in raw_lower or "lac" in raw_lower) and 0 < abs(numeric_val) < 100.0:
            alerts.append(
                f"UNIT_SCALE_MISMATCH:{field.field_name}:raw_text={field.raw_text!r}"
                f":value={numeric_val}_labeled_INR"
            )
    else:
        alerts.append(f"UNKNOWN_UNIT:{field.field_name}:unit={field.unit!r}")

    return numeric_val, alerts


def compute_annual_emi(
    principal_inr: float,
    annual_interest_rate: float,
    tenure_years: int,
) -> float:
    """Compute annual amortizing debt service (12 * monthly EMI) in INR."""
    if principal_inr <= 0 or tenure_years <= 0:
        raise ValueError("principal_inr and tenure_years must be positive.")
    if annual_interest_rate < 0:
        raise ValueError("annual_interest_rate cannot be negative.")

    months = tenure_years * 12
    monthly_rate = annual_interest_rate / 12.0
    if monthly_rate == 0.0:
        monthly_emi = principal_inr / months
    else:
        factor = (1.0 + monthly_rate) ** months
        monthly_emi = principal_inr * monthly_rate * factor / (factor - 1.0)
    return round(monthly_emi * 12.0, 2)


def compute_subsidy_cap(
    requested_loan_inr: float,
    project_cost_inr: float,
    claimed_subsidy_inr: float,
    scheme_cap_pct: float,
    scheme_cap_abs_inr: float,
    min_borrower_margin_pct: float = 0.10,
    back_ended_subsidy: bool = False,
) -> Tuple[float, float]:
    """Compute capped subsidy and post-margin eligible loan ceiling."""
    sub_res = apply_subsidy_cap(
        project_cost=project_cost_inr,
        claimed_subsidy=claimed_subsidy_inr,
        max_subsidy_pct=scheme_cap_pct,
        max_subsidy_cap_inr=scheme_cap_abs_inr,
    )
    capped_subsidy = float(sub_res["eligible_subsidy"])
    min_margin = project_cost_inr * min_borrower_margin_pct
    if back_ended_subsidy:
        # Back-ended subsidy sits in reserve; term loan funds up to (project_cost - margin).
        max_fundable_loan = max(0.0, project_cost_inr - min_margin)
    else:
        max_fundable_loan = max(0.0, project_cost_inr - min_margin - capped_subsidy)
    eligible_loan = min(requested_loan_inr, max_fundable_loan)
    return round(capped_subsidy, 2), round(eligible_loan, 2)


def compute_agri_dscr_from_components(
    gross_farm_income_inr: float,
    farm_opex_inr: float,
    verified_allied_income_inr: float,
    household_living_expense_inr: float,
    proposed_annual_emi_inr: float,
    existing_monthly_emi_inr: float,
    claimed_subsidy_inr: float = 0.0,
    income_provenance_texts: List[str] | None = None,
) -> Tuple[float, float, float, List[str]]:
    """Compute agri DSCR from farm/household components with silent-failure guards."""
    alerts: List[str] = []
    if farm_opex_inr < 0 or household_living_expense_inr < 0:
        alerts.append("NEGATIVE_EXPENSE_INPUT")

    if claimed_subsidy_inr > 0:
        if abs(verified_allied_income_inr - claimed_subsidy_inr) < 1.0:
            alerts.append("SUBSIDY_DOUBLE_COUNTED_AS_ALLIED_INCOME")
        for text in income_provenance_texts or []:
            if "subsidy" in text.lower():
                alerts.append("SUBSIDY_TEXT_DETECTED_IN_CASHFLOW_INCOME")

    net_cashflow = (
        gross_farm_income_inr
        - max(0.0, farm_opex_inr)
        + verified_allied_income_inr
        - max(0.0, household_living_expense_inr)
    )
    annual_debt_service = proposed_annual_emi_inr + (12.0 * max(0.0, existing_monthly_emi_inr))
    dscr_res = compute_dscr(net_cashflow, annual_debt_service)
    alerts.extend(dscr_res["alerts"])
    return (
        float(dscr_res["dscr"]),
        round(net_cashflow, 2),
        round(annual_debt_service, 2),
        alerts,
    )


def compute_collateral_cover_with_subsidy(
    valuation_used_inr: float,
    loan_amount_inr: float,
    capped_subsidy_inr: float,
) -> Tuple[float, float]:
    """Compute gross and subsidy-adjusted net collateral cover ratios."""
    gross = float(compute_collateral_cover(valuation_used_inr, loan_amount_inr)["cover_ratio"])
    net_exposure = max(1.0, loan_amount_inr - capped_subsidy_inr)
    net_cover = round(valuation_used_inr / net_exposure, 4)
    return gross, net_cover


def compute_thin_history_pd(
    bucket: ThinHistoryBucket,
    dscr: float,
    max_dpd_12m: int,
    bureau_score: int,
    has_bureau_record: bool = True,
    prior_alpha: float = 1.5,
    prior_beta: float = 18.5,
) -> float:
    """Compute shrinkage PD on thin historical data (~200 files)."""
    n = max(0, bucket.total_files)
    k = max(0, min(bucket.defaults, n))
    pd_base = (k + prior_alpha) / (n + prior_alpha + prior_beta)

    adj = 0.0
    if dscr < 1.15:
        adj += 0.045
    elif dscr < 1.35:
        adj += 0.015
    elif dscr >= 1.65:
        adj -= 0.010

    if not has_bureau_record:
        # Thin-file farmer without bureau history gets a modest uncertainty buffer,
        # never a punitive subprime penalty.
        adj += 0.015
    else:
        if max_dpd_12m >= 60:
            adj += 0.080
        elif max_dpd_12m >= 30:
            adj += 0.040
        elif max_dpd_12m >= 1:
            adj += 0.015

        if bureau_score < 620:
            adj += 0.050
        elif bureau_score >= 740:
            adj -= 0.010

    return round(max(0.015, min(0.45, pd_base + adj)), 4)


def compute_lgd(
    gross_collateral_cover: float,
    liquidation_cost_pct: float = 0.08,
    recovery_haircut: float = 0.65,
    lgd_floor: float = 0.20,
) -> float:
    """Compute Loss Given Default accounting for rural collateral enforcement haircut."""
    effective_recovery = min(0.85, max(0.0, gross_collateral_cover) * recovery_haircut)
    lgd = 1.0 - effective_recovery + liquidation_cost_pct
    return round(max(lgd_floor, min(0.95, lgd)), 4)


def compute_pricing_coverage(
    ead_inr: float,
    expected_loss_inr: float,
    annual_interest_rate: float,
    tenure_years: int,
    cost_of_funds_rate: float = 0.065,
    servicing_opex_rate: float = 0.015,
    avg_outstanding_factor: float = 0.55,
) -> Dict[str, Any]:
    """Check whether lifetime net interest spread covers Expected Loss (EL).

    Amortizing loans carry roughly `avg_outstanding_factor` (~55%) of initial
    principal over `tenure_years`. Net spread after cost of funds and servicing
    must exceed EL for the cutoff to be unit-economically sound.
    """
    annual_net_margin = max(0.0, annual_interest_rate - cost_of_funds_rate - servicing_opex_rate)
    net_spread_inr = round(ead_inr * annual_net_margin * avg_outstanding_factor * max(1, tenure_years), 2)
    margin_after_el_inr = round(net_spread_inr - expected_loss_inr, 2)
    covers_el = net_spread_inr > expected_loss_inr
    return {
        "net_spread_inr": net_spread_inr,
        "expected_loss_inr": round(expected_loss_inr, 2),
        "margin_after_el_inr": margin_after_el_inr,
        "pricing_covers_el": covers_el,
    }


def check_financial_plausibility(
    gross_farm_income_inr: float,
    farm_opex_inr: float,
    household_living_expense_inr: float,
    requested_loan_inr: float,
    dscr: float,
    policy: UnderwritingPolicyConfig = UnderwritingPolicyConfig(),
) -> List[str]:
    """Catch silent magnitude outliers (e.g., 10x income OCR digit injection)."""
    alerts: List[str] = []
    if gross_farm_income_inr > policy.max_gross_farm_income_inr:
        alerts.append(
            f"MAGNITUDE_OUTLIER:gross_farm_income_inr={gross_farm_income_inr:,.0f}"
            f">max={policy.max_gross_farm_income_inr:,.0f}"
        )
    income_ref_loan = max(requested_loan_inr, 100_000.0)
    if gross_farm_income_inr > income_ref_loan * policy.max_income_to_loan_ratio:
        alerts.append(
            f"MAGNITUDE_OUTLIER:income_to_loan_ratio={gross_farm_income_inr / income_ref_loan:.2f}x"
            f">max={policy.max_income_to_loan_ratio:.1f}x"
        )
    if dscr > policy.max_dscr_plausibility:
        alerts.append(
            f"MAGNITUDE_OUTLIER:dscr={dscr:.2f}x>plausibility_max={policy.max_dscr_plausibility:.1f}x"
        )
    if farm_opex_inr > 2.0 * max(1.0, gross_farm_income_inr):
        alerts.append("MAGNITUDE_OUTLIER:farm_opex_exceeds_2x_gross_income")
    if household_living_expense_inr < policy.min_household_expense_inr and requested_loan_inr >= 50_000.0:
        alerts.append(
            f"MAGNITUDE_OUTLIER:household_expense={household_living_expense_inr:,.0f}"
            f"<min={policy.min_household_expense_inr:,.0f}"
        )
    return alerts


def compute_halt_economics(
    pd: float,
    lgd: float,
    ead_inr: float,
    config: HaltEconomicsConfig = HaltEconomicsConfig(),
) -> Dict[str, object]:
    """Derive halt crossover (INR & exposure ratio), net benefit, and false-halt rate."""
    el_inr = pd * lgd * ead_inr
    esc_cost = config.effective_escalation_cost(ead_inr)
    crossover_el = esc_cost / config.human_catch_rate
    crossover_el_ratio = crossover_el / max(1.0, ead_inr)
    denom = config.human_catch_rate * max(1e-6, lgd * ead_inr)
    crossover_pd = min(1.0, esc_cost / denom)

    halt_net_benefit = (config.human_catch_rate * el_inr) - esc_cost
    reject_el_cutoff = config.net_performing_margin_rate * ead_inr

    below_crossover = halt_net_benefit <= 0.0
    clear_reject_zone = el_inr >= reject_el_cutoff
    halt_worse_than_deciding = below_crossover or clear_reject_zone

    budget_headroom_halts = (
        config.max_budget_per_file_inr - config.auto_pipeline_cost_inr
    ) / max(1.0, esc_cost)
    r_fh_budget = budget_headroom_halts - config.expected_true_halt_rate
    r_fh_sla = config.sla_max_total_halt_rate - config.expected_true_halt_rate
    r_fh_value = (
        config.expected_true_halt_rate * config.assumed_true_halt_avg_net_gain_inr
    ) / (esc_cost + config.churn_cost_on_false_halt_inr)
    tolerable_false_halt_rate = max(0.0, min(r_fh_budget, r_fh_sla, r_fh_value))

    if clear_reject_zone:
        recommended = "ADVERSE_REJECT_TO_HUMAN"
    elif below_crossover:
        recommended = "AUTO_PASS_ZONE"
    else:
        recommended = "HALT_FOR_HUMAN_REVIEW"

    return {
        "expected_loss_inr": round(el_inr, 2),
        "effective_escalation_cost_inr": round(esc_cost, 2),
        "halt_crossover_el_inr": round(crossover_el, 2),
        "halt_crossover_el_ratio": round(crossover_el_ratio, 6),
        "halt_crossover_pd": round(crossover_pd, 4),
        "halt_net_benefit_inr": round(halt_net_benefit, 2),
        "reject_el_cutoff_inr": round(reject_el_cutoff, 2),
        "below_crossover": below_crossover,
        "clear_reject_zone": clear_reject_zone,
        "halt_worse_than_deciding": halt_worse_than_deciding,
        "tolerable_false_halt_rate": round(tolerable_false_halt_rate, 4),
        "recommended_zone": recommended,
    }


def build_risk_metrics(
    requested_loan_inr: float,
    annual_interest_rate: float,
    tenure_years: int,
    project_cost_inr: float,
    claimed_subsidy_inr: float,
    scheme_cap_pct: float,
    scheme_cap_abs_inr: float,
    gross_farm_income_inr: float,
    farm_opex_inr: float,
    verified_allied_income_inr: float,
    household_living_expense_inr: float,
    existing_monthly_emi_inr: float,
    valuation_used_inr: float,
    thin_bucket: ThinHistoryBucket,
    max_dpd_12m: int,
    bureau_score: int,
    has_bureau_record: bool = True,
    income_provenance_texts: List[str] | None = None,
    halt_config: HaltEconomicsConfig = HaltEconomicsConfig(),
    policy_config: UnderwritingPolicyConfig = UnderwritingPolicyConfig(),
) -> Tuple[RiskMetrics, List[str]]:
    """Compute the full deterministic RiskMetrics snapshot and silent-failure alerts."""
    capped_subsidy, eligible_loan = compute_subsidy_cap(
        requested_loan_inr=requested_loan_inr,
        project_cost_inr=project_cost_inr,
        claimed_subsidy_inr=claimed_subsidy_inr,
        scheme_cap_pct=scheme_cap_pct,
        scheme_cap_abs_inr=scheme_cap_abs_inr,
        back_ended_subsidy=policy_config.back_ended_subsidy,
    )
    proposed_annual_emi = compute_annual_emi(
        principal_inr=requested_loan_inr,
        annual_interest_rate=annual_interest_rate,
        tenure_years=tenure_years,
    )
    dscr, net_cashflow, annual_debt_service, dscr_alerts = compute_agri_dscr_from_components(
        gross_farm_income_inr=gross_farm_income_inr,
        farm_opex_inr=farm_opex_inr,
        verified_allied_income_inr=verified_allied_income_inr,
        household_living_expense_inr=household_living_expense_inr,
        proposed_annual_emi_inr=proposed_annual_emi,
        existing_monthly_emi_inr=existing_monthly_emi_inr,
        claimed_subsidy_inr=claimed_subsidy_inr,
        income_provenance_texts=income_provenance_texts,
    )
    plausibility_alerts = check_financial_plausibility(
        gross_farm_income_inr=gross_farm_income_inr,
        farm_opex_inr=farm_opex_inr,
        household_living_expense_inr=household_living_expense_inr,
        requested_loan_inr=requested_loan_inr,
        dscr=dscr,
        policy=policy_config,
    )
    all_alerts = dscr_alerts + plausibility_alerts
    gross_cover, net_cover = compute_collateral_cover_with_subsidy(
        valuation_used_inr=valuation_used_inr,
        loan_amount_inr=requested_loan_inr,
        capped_subsidy_inr=capped_subsidy,
    )
    pd = compute_thin_history_pd(
        bucket=thin_bucket,
        dscr=dscr,
        max_dpd_12m=max_dpd_12m,
        bureau_score=bureau_score,
        has_bureau_record=has_bureau_record,
    )
    lgd = compute_lgd(gross_collateral_cover=gross_cover)
    ead_inr = requested_loan_inr
    econ = compute_halt_economics(pd=pd, lgd=lgd, ead_inr=ead_inr, config=halt_config)
    pricing = compute_pricing_coverage(
        ead_inr=ead_inr,
        expected_loss_inr=float(econ["expected_loss_inr"]),
        annual_interest_rate=annual_interest_rate,
        tenure_years=tenure_years,
    )

    metrics = RiskMetrics(
        dscr=dscr,
        net_agri_cashflow_inr=net_cashflow,
        annual_debt_service_inr=annual_debt_service,
        gross_collateral_cover=gross_cover,
        net_collateral_cover=net_cover,
        valuation_used_inr=round(valuation_used_inr, 2),
        capped_subsidy_inr=capped_subsidy,
        eligible_loan_inr=eligible_loan,
        pd_thin_history=pd,
        lgd=lgd,
        ead_inr=round(ead_inr, 2),
        expected_loss_inr=float(econ["expected_loss_inr"]),
        halt_crossover_el_inr=float(econ["halt_crossover_el_inr"]),
        halt_crossover_el_ratio=float(econ["halt_crossover_el_ratio"]),
        halt_crossover_pd=float(econ["halt_crossover_pd"]),
        halt_net_benefit_inr=float(econ["halt_net_benefit_inr"]),
        halt_worse_than_deciding=bool(econ["halt_worse_than_deciding"]),
        tolerable_false_halt_rate=float(econ["tolerable_false_halt_rate"]),
        net_spread_inr=float(pricing["net_spread_inr"]),
        pricing_covers_el=bool(pricing["pricing_covers_el"]),
    )
    return metrics, all_alerts
