"""Simple CLI demo runner for the agri-credit-swarm underwriting prototype.

Run from project root:
    python demo_run.py
"""

from __future__ import annotations

from src.deterministic import HaltEconomicsConfig, evaluate_halt_threshold
from src.gates import run_underwriting_pipeline
from src.mocks.sample_cases import (
    case_borderline_halt,
    case_conflicting_bureau_and_valuation,
    case_consent_withdrawn_after_p2,
    case_happy_auto_pass,
    case_prompt_injection_attack,
    case_title_gap_5yr_vs_affidavit,
)
from src.models import GateStatus, PhaseId, PipelineOutput

ALL_PHASES = list(PhaseId)


def _tag(status: GateStatus) -> str:
    if status == GateStatus.PASS:
        return "[PASS]"
    if status == GateStatus.HALT:
        return "[HALT]"
    if status == GateStatus.CONSENT_WITHDRAWN:
        return "[CONSENT]"
    return "[FAIL]"


def print_pipeline_run(title: str, out: PipelineOutput) -> None:
    """Print an audit-friendly summary of one P0..P7 run."""
    print("=" * 72)
    print(f"{title} ({out.application_id})")
    print(f"Final Decision : {out.final_decision.value}")
    print(f"Borrower Notice: [{out.borrower_reason_code}] {out.borrower_reason_message}")
    print(f"Estimated Cost : Rs {out.estimated_cost_inr:,.0f} (budget < Rs 5,000)")
    if out.human_owner is not None:
        print(f"Named Owner    : {out.human_owner.officer_name} [{out.human_owner.officer_id}]")

    print("\nPhase Execution Trace:")
    for gr in out.gate_results:
        reason = f" -> {gr.reasons[0]}" if gr.reasons else ""
        print(f"  {_tag(gr.status):9} {gr.phase.value}{reason}")

    executed_set = set(out.executed_phases)
    skipped = [p.value for p in ALL_PHASES if p not in executed_set]
    print(f"Skipped Phases : {', '.join(skipped) if skipped else 'None (all P0..P7 ran)'}")
    print(f"External Stubs : {', '.join(out.external_calls_made) if out.external_calls_made else 'None'}")

    if out.disagreements:
        print("\nDisagreements Logged:")
        for d in out.disagreements:
            print(
                f"  [CONFLICT] {d.conflict_type} | {d.rule_id} | "
                f"{d.fact_a_source} ({d.fact_a_date})={d.fact_a_value} vs "
                f"{d.fact_b_source} ({d.fact_b_date})={d.fact_b_value} -> {d.resolved_value}"
            )

    if out.injection_alerts:
        print(f"\nInjection Alerts Ignored ({len(out.injection_alerts)}):")
        for alert in out.injection_alerts[:3]:
            print(f"  [BLOCKED] {alert}")

    if out.risk_metrics is not None:
        m = out.risk_metrics
        print(
            f"\nDeterministic Metrics: DSCR={m.dscr:.2f}x | Cover={m.gross_collateral_cover:.2f}x | "
            f"SubsidyCap=Rs {m.capped_subsidy_inr:,.0f} | PD={m.pd_thin_history:.2%} | "
            f"LGD={m.lgd:.2%} | EL=Rs {m.expected_loss_inr:,.2f} | "
            f"CrossoverEL=Rs {m.halt_crossover_el_inr:,.2f}"
        )


def print_halt_sensitivity_demo() -> None:
    """Show how changing halt threshold parameters flips the decision."""
    print("=" * 72)
    print("HALT THRESHOLD SENSITIVITY DEMO (Changing Parameters Flips Decision)")
    print("-" * 72)

    # 1. Direct crossover formula sensitivity
    prob_wrong_pass = 0.025  # 2.5% chance an ambiguous file is a bad auto-pass
    lgd_inr = 80_000.0       # Expected Loss = 0.025 * 80,000 = Rs 2,000
    low_cost = evaluate_halt_threshold(prob_wrong_pass, lgd_inr, officer_review_cost_inr=1_200.0)
    high_cost = evaluate_halt_threshold(prob_wrong_pass, lgd_inr, officer_review_cost_inr=2_400.0)

    print("1) Direct Crossover Formula: EL = 2.5% * Rs 80,000 = Rs 2,000")
    print(
        f"   - Review cost Rs 1,200 (crossover {low_cost['crossover_prob']:.2%}) -> "
        f"[{low_cost['decision']}] (net savings Rs {low_cost['net_savings_if_halted_inr']:,.0f})"
    )
    print(
        f"   - Review cost Rs 2,400 (crossover {high_cost['crossover_prob']:.2%}) -> "
        f"[{high_cost['decision']}] (net savings Rs {high_cost['net_savings_if_halted_inr']:,.0f}; "
        "halting costs more than EL)"
    )

    # 2. Full P0..P7 pipeline sensitivity on the borderline case
    borderline = case_borderline_halt()
    out_default = run_underwriting_pipeline(
        borderline,
        halt_config=HaltEconomicsConfig(escalation_cost_inr=1_200.0, human_catch_rate=0.70),
    )
    out_high_cost = run_underwriting_pipeline(
        borderline,
        halt_config=HaltEconomicsConfig(escalation_cost_inr=4_800.0, human_catch_rate=0.70),
    )

    print("\n2) Full P0..P7 Pipeline Sensitivity on CASE-BORDERLINE-02:")
    print(
        f"   - Default escalation_cost=Rs 1,200 -> {out_default.final_decision.value} "
        f"(halted at {out_default.halted_at_phase.value}, "
        f"net halt benefit=+Rs {out_default.risk_metrics.halt_net_benefit_inr:,.2f})"
    )
    print(
        f"   - Raised  escalation_cost=Rs 4,800 -> {out_high_cost.final_decision.value} "
        f"(all {len(out_high_cost.executed_phases)}/8 phases ran, "
        f"net halt benefit=Rs {out_high_cost.risk_metrics.halt_net_benefit_inr:,.2f})"
    )


def main() -> None:
    print("AGRI-INFRASTRUCTURE LOAN UNDERWRITING SWARM — LIVE DEMO")
    print_pipeline_run("A1) CLEAN HAPPY PATH", run_underwriting_pipeline(case_happy_auto_pass()))
    print_pipeline_run("A2) BORDERLINE HALT PATH", run_underwriting_pipeline(case_borderline_halt()))
    print_pipeline_run(
        "B1) HALT CASE: 6-YEAR TITLE GAP AT P2 (SKIPS P3..P7 & BUREAU)",
        run_underwriting_pipeline(case_title_gap_5yr_vs_affidavit()),
    )
    print_pipeline_run(
        "B2) REFUSAL CASE: PROMPT INJECTION IGNORED -> REJECT AT P5",
        run_underwriting_pipeline(case_prompt_injection_attack()),
    )
    print_pipeline_run(
        "B3) CONFLICT CASE: BUREAU + INFLATED VALUATION HALT AT P4",
        run_underwriting_pipeline(case_conflicting_bureau_and_valuation()),
    )
    print_pipeline_run(
        "B4) CONSENT WITHDRAWN AFTER P2 (STOPS BEFORE BUREAU)",
        run_underwriting_pipeline(case_consent_withdrawn_after_p2()),
    )
    print_halt_sensitivity_demo()


if __name__ == "__main__":
    main()
