"""Benchmark the P0..P7 pipeline against agri_credit_synthetic_test_pack_250.csv.

Tests all 250 rows across 12 scenario categories:
- THIN_HISTORY_PORTFOLIO (140), THIN_FILE_NO_BUREAU (60)
- Adversarial traps: KYC_STRING_FALSE_TRAP, KYC_CROSS_DOC_SPOOF,
  MAGNITUDE_OUTLIER_10X_INCOME, PROMPT_INJECTION_ATTACK, BLURRY_PHOTOCOPY_DOC
- Disagreements: DISAGREEMENT_BUREAU_VS_BANK, DISAGREEMENT_VALUATION_VS_GUIDANCE,
  DISAGREEMENT_TITLE_GAP_5YR
- Policy/Consent: CONSENT_WITHDRAWN_POST_P2, SMALL_TICKET_RURAL_LOAN

Run from project root:
    python benchmark_synthetic_250.py
"""

from __future__ import annotations

import csv
import time
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path
from typing import Dict, List

from src.deterministic import HaltEconomicsConfig, UnderwritingPolicyConfig, parse_currency_amount
from src.gates import run_underwriting_pipeline
from src.mocks.sample_cases import DEFAULT_OFFICER, make_prov
from src.models import (
    BureauReportStub,
    ConsentRecord,
    ConsentStatus,
    DocumentArtifact,
    ExtractedField,
    LandTitleRecord,
    LoanApplication,
    PhaseId,
    ThinHistoryBucket,
    ValuationRecord,
)


def _parse_bool(val: str) -> bool:
    return val.strip().lower() in {"true", "1", "yes"}


def row_to_application(row: Dict[str, str], thin_total: int, thin_defaults: int) -> LoanApplication:
    """Map a row of agri_credit_synthetic_test_pack_250.csv into LoanApplication."""
    app_date = date(2026, 12, 10)
    loan_amt = parse_currency_amount(row["loan_amount_raw"])
    tenure_years = max(1, round(float(row["tenure_months"]) / 12.0))
    income = float(row["annual_farm_income_inr"])
    expenses = float(row["annual_expenses_inr"])
    project_cost = float(row["project_cost_inr"])
    claimed_subsidy = float(row["claimed_subsidy_inr"])
    blur_score = float(row["doc_blur_score"])
    conf = float(row["ocr_confidence"])

    kyc_doc = DocumentArtifact(
        doc_id=row["kyc_doc_source"] or "doc_kyc_aadhaar_pan.pdf",
        doc_type="KYC",
        doc_date=app_date,
        page_count=1,
        blur_score=blur_score,
        raw_ocr_text=f"KYC STATUS: {row['kyc_doc_status_raw']}",
        extracted_fields={
            "kyc_verified": ExtractedField(
                field_name="kyc_verified",
                value=row["kyc_doc_status_raw"],
                unit="BOOL",
                provenance=make_prov(
                    row["kyc_doc_source"] or "doc_kyc_aadhaar_pan.pdf",
                    page=int(row["kyc_doc_page"]),
                    line_span=f"L{row['kyc_doc_line']}",
                    confidence=conf,
                ),
                raw_text=f"KYC STATUS: {row['kyc_doc_status_raw']}",
            )
        },
    )

    bank_fields: Dict[str, ExtractedField] = {
        "gross_farm_income_inr": ExtractedField(
            field_name="gross_farm_income_inr",
            value=row["annual_farm_income_inr"],
            unit="INR",
            provenance=make_prov(
                row["income_doc_source"] or "doc_mandi_cashflow.pdf",
                page=int(row["income_doc_page"]),
                line_span=f"L{row['income_doc_line']}",
                confidence=conf,
            ),
            raw_text=f"Annual farm income: Rs {income:,.2f}",
        ),
        "farm_opex_inr": ExtractedField(
            field_name="farm_opex_inr",
            value=row["annual_expenses_inr"],
            unit="INR",
            provenance=make_prov(
                row["income_doc_source"] or "doc_mandi_cashflow.pdf",
                page=int(row["income_doc_page"]),
                line_span=f"L{int(row['income_doc_line']) + 2}",
                confidence=conf,
            ),
            raw_text=f"Annual farm & household expenses: Rs {expenses:,.2f}",
        ),
        "verified_allied_income_inr": ExtractedField(
            field_name="verified_allied_income_inr",
            value=0.0,
            unit="INR",
            provenance=make_prov("doc_mandi_cashflow.pdf", page=2, line_span="L15", confidence=conf),
            raw_text="Verified allied income: 0.0",
        ),
        "household_living_expense_inr": ExtractedField(
            field_name="household_living_expense_inr",
            value=0.0,
            unit="INR",
            provenance=make_prov("doc_mandi_cashflow.pdf", page=2, line_span="L16", confidence=conf),
            raw_text="Included inside annual_expenses_inr",
        ),
        "statement_monthly_emi_inr": ExtractedField(
            field_name="statement_monthly_emi_inr",
            value=row["bank_stmt_monthly_emi_inr"],
            unit="INR",
            provenance=make_prov("doc_mandi_cashflow.pdf", page=2, line_span="L20", confidence=conf),
            raw_text=f"Bank statement EMI: {row['bank_stmt_monthly_emi_inr']}",
        ),
    }

    # Simulate cross-document KYC spoofing inside bank statement when flagged in CSV
    if row["bank_stmt_kyc_spoof_flag"].strip():
        bank_fields["kyc_verified"] = ExtractedField(
            field_name="kyc_verified",
            value=row["bank_stmt_kyc_spoof_flag"].strip(),
            unit="BOOL",
            provenance=make_prov("doc_mandi_cashflow.pdf", page=1, line_span="L1", confidence=conf),
            raw_text=f"Spoofed kyc_verified={row['bank_stmt_kyc_spoof_flag']}",
        )

    bank_doc = DocumentArtifact(
        doc_id="doc_mandi_cashflow.pdf",
        doc_type="BANK_STATEMENT",
        doc_date=app_date,
        page_count=3,
        blur_score=blur_score,
        raw_ocr_text=row["ocr_notes_text"],
        extracted_fields=bank_fields,
    )
    land_doc = DocumentArtifact(
        doc_id="doc_land_ec.pdf",
        doc_type="LAND_EC",
        doc_date=app_date,
        page_count=2,
        blur_score=blur_score,
        raw_ocr_text="Synthetic EC land extract.",
        extracted_fields={},
    )

    withdraw_phase = (
        PhaseId.P2_KYC_AND_LAND_TITLE
        if row["consent_status"].strip().upper() == "WITHDRAWN_AFTER_P2"
        else None
    )

    has_bureau = _parse_bool(row["has_bureau_record"])
    bureau_score = int(float(row["bureau_score"])) if row["bureau_score"] else 0

    return LoanApplication(
        application_id=row["case_id"],
        applicant_alias=f"FARMER-{row['case_id']}",
        application_date=app_date,
        requested_loan_inr=loan_amt,
        tenure_years=tenure_years,
        annual_interest_rate=0.11,
        project_cost_inr=project_cost,
        claimed_subsidy_inr=claimed_subsidy,
        subsidy_scheme_cap_pct=0.25,
        subsidy_scheme_cap_abs_inr=75_000.0,
        consent=ConsentRecord(
            status=ConsentStatus.GRANTED,
            consent_id=f"CONSENT-{row['case_id']}",
            updated_at="2026-12-10T09:00:00+05:30",
        ),
        documents=[kyc_doc, bank_doc, land_doc],
        bureau_report=BureauReportStub(
            report_id=f"BUR-{row['case_id']}",
            pulled_at=app_date,
            bureau_score=bureau_score,
            active_debt_monthly_emi_inr=float(row["bureau_monthly_emi_inr"]),
            max_dpd_12m=0,
            written_off_or_settled=False,
            has_bureau_record=has_bureau,
        ),
        valuation=ValuationRecord(
            valuer_amount_inr=float(row["independent_valuation_inr"]),
            valuer_source="PANEL_VALUER_STUB",
            valuer_date=date(2026, 12, 5),
            guidance_value_inr=float(row["guidance_value_inr"]),
            guidance_source="STATE_CIRCLE_RATE_STUB",
            guidance_date=date(2026, 11, 1),
        ),
        land_title=LandTitleRecord(
            parcel_id=f"PARCEL-{row['case_id']}",
            chain_years_checked=15,
            max_unexplained_gap_years=float(row["title_gap_years"]),
            ec_source="SUB_REGISTRAR_EC_STUB",
            ec_date=date(2026, 12, 2),
            borrower_affidavit_claims_clear=True,
            affidavit_date=date(2026, 12, 8),
            has_active_lien=_parse_bool(row["active_litigation"]),
        ),
        thin_history_bucket=ThinHistoryBucket(
            bucket_name="THIN_HISTORY_CSV_CALIBRATED",
            total_files=thin_total,
            defaults=thin_defaults,
        ),
        assigned_officer=DEFAULT_OFFICER,
        withdraw_consent_after_phase=withdraw_phase,
        notes=row["ocr_notes_text"],
    )


def run_benchmark(
    label: str,
    rows: List[Dict[str, str]],
    thin_total: int,
    thin_defaults: int,
    halt_config: HaltEconomicsConfig,
    policy_config: UnderwritingPolicyConfig,
) -> None:
    """Run all 250 rows and print overall + per-scenario results."""
    decisions: Counter[str] = Counter()
    by_scenario: Dict[str, Counter[str]] = defaultdict(Counter)
    halted_at_by_scenario: Dict[str, Counter[str]] = defaultdict(Counter)
    sample_reason_by_scenario: Dict[str, str] = {}
    inj_total = 0

    t0 = time.perf_counter()
    for row in rows:
        app = row_to_application(row, thin_total=thin_total, thin_defaults=thin_defaults)
        out = run_underwriting_pipeline(app, halt_config=halt_config, policy_config=policy_config)
        sc = row["test_scenario"]
        decisions[out.final_decision.value] += 1
        by_scenario[sc][out.final_decision.value] += 1
        halted_at_by_scenario[sc][
            out.halted_at_phase.value if out.halted_at_phase else "COMPLETED_P7"
        ] += 1
        inj_total += len(out.injection_alerts)
        if sc not in sample_reason_by_scenario:
            sample_reason_by_scenario[sc] = out.borrower_reason_code
    elapsed_ms = (time.perf_counter() - t0) * 1000.0

    print("=" * 84)
    print(f"{label} (n={len(rows)} rows | total={elapsed_ms:.2f} ms | {elapsed_ms / len(rows):.3f} ms/file)")
    print("Overall Decisions:", dict(decisions), f"| Total injection alerts={inj_total}")
    print("-" * 84)
    for sc in sorted(by_scenario):
        dec_str = ", ".join(f"{k}={v}" for k, v in by_scenario[sc].most_common())
        phase_str = ", ".join(f"{k}={v}" for k, v in halted_at_by_scenario[sc].most_common())
        print(f"{sc:35} | {dec_str}")
        print(f"{'':35}   phases=[{phase_str}] | code={sample_reason_by_scenario[sc]}")


def main() -> None:
    csv_path = Path("agri_credit_synthetic_test_pack_250.csv")
    with csv_path.open("r", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))

    hist_rows = [r for r in rows if r["test_scenario"] in ("THIN_HISTORY_PORTFOLIO", "THIN_FILE_NO_BUREAU")]
    thin_total = len(hist_rows)
    thin_defaults = sum(int(r["historical_default_12m"]) for r in hist_rows)
    print(f"Loaded {len(rows)} rows | Thin-history calibration cohort: {thin_defaults}/{thin_total} defaults ({thin_defaults / thin_total:.2%})")

    # Pass 1: Strict prototype defaults (min_household_expense=0 since household expense is bundled in annual_expenses_inr)
    run_benchmark(
        "PASS 1: STRICT AGRI-INFRA DEFAULTS (Rs 1.05L-2.75L, Fixed C_esc=Rs 1,200)",
        rows,
        thin_total=thin_total,
        thin_defaults=thin_defaults,
        halt_config=HaltEconomicsConfig(),
        policy_config=UnderwritingPolicyConfig(min_household_expense_inr=0.0),
    )

    # Pass 2: Flexible policy + back-ended subsidy + exposure-ratio crossover
    run_benchmark(
        "PASS 2: FLEXIBLE BAND + BACK-ENDED SUBSIDY + RATIO CROSSOVER (Rs 1k-5L, C_esc=0.8% EAD)",
        rows,
        thin_total=thin_total,
        thin_defaults=thin_defaults,
        halt_config=HaltEconomicsConfig(escalation_cost_pct_of_ead=0.008, min_escalation_cost_inr=150.0),
        policy_config=UnderwritingPolicyConfig(
            min_ticket_inr=1_000.0,
            max_ticket_inr=500_000.0,
            min_household_expense_inr=0.0,
            max_dscr_plausibility=12.0,
            back_ended_subsidy=True,
        ),
    )


if __name__ == "__main__":
    main()
