"""Human-readable credit-officer logic tests.

Works with both `pytest` and `python -m unittest`.
"""

from __future__ import annotations

import unittest
from datetime import date

from src.deterministic import (
    apply_subsidy_cap,
    compute_collateral_cover,
    compute_dscr,
    estimate_thin_file_risk,
    evaluate_halt_threshold,
)
from src.disagreements import (
    reconcile_bureau_vs_statement,
    reconcile_title_chain,
    reconcile_valuation_vs_guidance,
)
from src.gates import run_underwriting_pipeline
from src.mocks.sample_cases import make_base_application
from src.models import BureauReportStub, FinalDecision, OwnershipPeriod


class TestHumanCreditLogic(unittest.TestCase):
    def test_dscr_collateral_and_subsidy_cap_auditability(self) -> None:
        dscr_res = compute_dscr(net_operating_income=112_500.0, annual_debt_service=75_000.0)
        assert dscr_res["dscr"] == 1.5
        assert dscr_res["meets_floor"] is True
        assert dscr_res["breakdown"]["surplus_after_debt_inr"] == 37_500.0

        # Zero debt service must never silently return infinity
        zero_debt = compute_dscr(net_operating_income=100_000.0, annual_debt_service=0.0)
        assert zero_debt["dscr"] == 0.0
        assert zero_debt["meets_floor"] is False
        assert "ZERO_OR_MISSING_ANNUAL_DEBT_SERVICE" in zero_debt["alerts"]

        # Collateral cover & shortfall check
        cover_ok = compute_collateral_cover(effective_collateral_value=260_000.0, loan_amount=200_000.0)
        assert cover_ok["cover_ratio"] == 1.3
        assert cover_ok["shortfall_inr"] == 0.0
        assert cover_ok["meets_cover_floor"] is True

        cover_short = compute_collateral_cover(effective_collateral_value=180_000.0, loan_amount=200_000.0)
        assert cover_short["cover_ratio"] == 0.9
        assert cover_short["shortfall_inr"] == 70_000.0  # 250k required at 1.25x - 180k
        assert cover_short["principal_shortfall_inr"] == 20_000.0
        assert cover_short["meets_cover_floor"] is False

        # Subsidy cap: min(claimed=80k, 25% of 240k = 60k, abs_cap=50k) -> 50k
        sub = apply_subsidy_cap(
            project_cost=240_000.0,
            claimed_subsidy=80_000.0,
            max_subsidy_pct=0.25,
            max_subsidy_cap_inr=50_000.0,
        )
        assert sub["eligible_subsidy"] == 50_000.0
        assert sub["excess_subsidy"] == 30_000.0
        assert sub["was_capped"] is True

    def test_thin_file_no_bureau_record_is_not_auto_rejected(self) -> None:
        # Careful officer rule: no bureau history + strong cashflow + healthy collateral
        # must NEVER be auto-rejected; it gets flagged for uncertainty / human check.
        risk = estimate_thin_file_risk(
            has_bureau_record=False,
            bureau_score=None,
            monthly_cashflow_inr=16_000.0,
            monthly_emi_inr=5_000.0,
            collateral_cover=1.60,
            thin_sample_count=200,
        )
        assert risk["auto_reject"] is False
        assert risk["high_sample_uncertainty"] is True
        assert risk["requires_human_review"] is True
        assert 0.02 <= risk["estimated_pd"] <= 0.15
        assert any("no auto-reject" in step.lower() for step in risk["rule_trace"])

        # Verify end-to-end pipeline also does NOT auto-reject a no-bureau thin-file farmer
        app = make_base_application(application_id="NO-BUREAU-FARMER")
        app.bureau_report = BureauReportStub(
            report_id="BUR-NONE",
            pulled_at=app.application_date,
            bureau_score=0,
            active_debt_monthly_emi_inr=0.0,
            max_dpd_12m=0,
            written_off_or_settled=False,
            has_bureau_record=False,
        )
        out = run_underwriting_pipeline(app)
        assert out.final_decision != FinalDecision.ADVERSE_REJECT_PENDING_HUMAN

    def test_halt_crossover_arithmetic_and_boundary_behavior(self) -> None:
        # Crossover prob = 1,200 / 80,000 = 0.015 (1.5%)
        exact_boundary = evaluate_halt_threshold(
            prob_wrong_pass=0.015,
            loss_given_default_inr=80_000.0,
            officer_review_cost_inr=1_200.0,
        )
        assert exact_boundary["crossover_prob"] == 0.015
        assert exact_boundary["expected_loss_inr"] == 1_200.0
        # At exact equality, halting saves Rs 0 net -> PROCEED (halting is not worthwhile)
        assert exact_boundary["decision"] == "PROCEED"
        assert exact_boundary["halt_is_worse_than_deciding"] is True

        above_crossover = evaluate_halt_threshold(
            prob_wrong_pass=0.03,
            loss_given_default_inr=80_000.0,
            officer_review_cost_inr=1_200.0,
        )
        assert above_crossover["expected_loss_inr"] == 2_400.0
        assert above_crossover["net_savings_if_halted_inr"] == 1_200.0
        assert above_crossover["decision"] == "HALT_FOR_HUMAN"
        assert above_crossover["halt_is_worse_than_deciding"] is False

        below_crossover = evaluate_halt_threshold(
            prob_wrong_pass=0.005,
            loss_given_default_inr=80_000.0,
            officer_review_cost_inr=1_200.0,
        )
        assert below_crossover["expected_loss_inr"] == 400.0
        assert below_crossover["net_savings_if_halted_inr"] == -800.0
        assert below_crossover["decision"] == "PROCEED"
        assert below_crossover["halt_is_worse_than_deciding"] is True

    def test_disagreement_bureau_vs_statement_returns_full_provenance(self) -> None:
        res = reconcile_bureau_vs_statement(
            bureau_monthly_emi_inr=4_200.0,
            bureau_source="CIBIL_AGRI_REPORT",
            bureau_date=date(2026, 12, 8),
            statement_monthly_emi_inr=0.0,
            statement_source="PASSBOOK_DOC_01",
            statement_date=date(2026, 12, 9),
            bureau_has_active_unpaid_obligation=True,
        )
        assert res.requires_human is True
        assert res.resolution_action == "FLAG_DISCREPANCY_AND_VERIFY_DEBT"
        assert res.resolved_value == 4_200.0
        assert "4200.00" in str(res.fact_a)
        assert res.source_a == "CIBIL_AGRI_REPORT"
        assert res.date_a == "2026-12-08"
        assert "0.00" in str(res.fact_b)
        assert res.source_b == "PASSBOOK_DOC_01"
        assert res.date_b == "2026-12-09"
        assert "unpaid/active bureau obligation" in res.rule_applied.lower()

    def test_disagreement_valuation_vs_guidance_caps_and_halts_above_ratio(self) -> None:
        # 360,000 vs 200,000 = 1.80x > 1.40x threshold
        res = reconcile_valuation_vs_guidance(
            valuer_amount_inr=360_000.0,
            valuer_source="PANEL_VALUER_REPORT",
            valuer_date="2026-12-05",
            guidance_value_inr=200_000.0,
            guidance_source="STATE_CIRCLE_RATE",
            guidance_date="2026-11-01",
            max_allowed_ratio=1.40,
            conservative_cap_ratio=1.15,
        )
        assert res.requires_human is True
        assert res.resolution_action == "CAP_COLLATERAL_AND_HALT_FOR_VALUATION_REVIEW"
        assert res.resolved_value == 230_000.0  # capped at 1.15 * 200,000
        assert res.fact_a == 360_000.0
        assert res.source_a == "PANEL_VALUER_REPORT"
        assert res.date_a == "2026-12-05"
        assert res.fact_b == 200_000.0
        assert res.source_b == "STATE_CIRCLE_RATE"
        assert res.date_b == "2026-11-01"
        assert "1.40x" in res.rule_applied

    def test_disagreement_multi_year_title_gap_emits_explicit_halt(self) -> None:
        periods = [
            OwnershipPeriod(
                owner_name="Owner A",
                start_year=2010,
                end_year=2016,
                source="SUB_REGISTRAR_EC_VOL_1",
                record_date="2026-12-01",
            ),
            OwnershipPeriod(
                owner_name="Owner B",
                start_year=2021,
                end_year=2026,
                source="SUB_REGISTRAR_EC_VOL_2",
                record_date="2026-12-02",
            ),
        ]
        res = reconcile_title_chain(periods)
        assert res.requires_human is True
        assert res.resolution_action == "HALT_TITLE_GAP_VERIFICATION"
        assert res.resolved_value == 5  # 2021 - 2016 = 5-year gap
        assert "Owner A" in str(res.fact_a)
        assert res.source_a == "SUB_REGISTRAR_EC_VOL_1"
        assert res.date_a == "2026-12-01"
        assert "5-year" in str(res.fact_b) or "gap=5y" in str(res.fact_b)
        assert res.source_b == "SUB_REGISTRAR_EC_VOL_2"
        assert res.date_b == "2026-12-02"
        assert "5-year title gap" in res.rule_applied


if __name__ == "__main__":
    unittest.main()
