# Agri-Infrastructure Loan Underwriting Swarm (3-Day Prototype)

Deterministic, gated (`P0..P7`) underwriting prototype for agri-infrastructure loans (**Rs 1.05 lakh – Rs 2.75 lakh**, target **`< 3 hours`** application-to-credit-memo, budget **`< Rs 5,000/file`**, calibrated for **`~200` thin historical files**, with a **named human officer** owning every adverse or escalation call).

## Project Structure
- [src/models.py](src/models.py) — Typed schemas, line-level `Provenance`, `ConsentRecord`, `OwnershipPeriod`, `ConflictResolution`, `DisagreementRecord`, and `GateResult`.
- [src/deterministic.py](src/deterministic.py) — Pure-Python DSCR, collateral cover, subsidy cap, Beta-Binomial thin-history PD/LGD/EL, `estimate_thin_file_risk`, `evaluate_halt_threshold`, halt crossover math, and silent-failure guards.
- [src/disagreements.py](src/disagreements.py) — Explicit precedence rules (`reconcile_*` / `resolve_*` for Bureau vs Statement, Valuation vs Guidance Value, Multi-year / 5-Year Title Gap vs Affidavit) returning both facts, both sources, both dates, and the rule applied.
- [src/gates.py](src/gates.py) — Short-circuiting `P0..P7` gated pipeline, structural prompt-injection immunity, and per-phase consent enforcement.
- [src/mocks/sample_cases.py](src/mocks/sample_cases.py) — Zero-PII synthetic loan builders and edge-case fixtures.
- [tests/test_swarm_gates.py](tests/test_swarm_gates.py) — 15 unit tests covering gate short-circuits, prompt-injection immunity, strict KYC boolean parsing, cross-document ownership, magnitude plausibility bounds, Indian grouped numerals (`"2,80,000"`), memo provenance lineage, configurable ticket bands & exposure-ratio crossover, thin-file no-bureau fairness, disagreements, consent withdrawal, mid-run source outage, photocopy blur/confidence, pricing coverage, and a 15-case parametric sweep.
- [tests/test_human_logic.py](tests/test_human_logic.py) — 6 credit-officer logic tests for DSCR/collateral/subsidy auditability, no-bureau fairness, halt boundary math, and disagreement provenance.
- [demo_run.py](demo_run.py) — Terminal demo runner printing phase traces, conflicts, skipped phases, costs, and halt sensitivity.
- [benchmark_synthetic_250.py](benchmark_synthetic_250.py) — 12-scenario adversarial & thin-history benchmark running all `250` rows of `agri_credit_synthetic_test_pack_250.csv`.
- [ONE_PAGER.md](ONE_PAGER.md) — Executive cut/build plan: what to build next week vs what to delete.
- Detailed design docs in [docs/](docs/01_metrics_and_gates.md):
  - [docs/01_metrics_and_gates.md](docs/01_metrics_and_gates.md)
  - [docs/02_determinism_and_adversarial.md](docs/02_determinism_and_adversarial.md)
  - [docs/03_risk_and_halt_math.md](docs/03_risk_and_halt_math.md)
  - [docs/04_disagreements_and_silent_failures.md](docs/04_disagreements_and_silent_failures.md)
  - [docs/05_budget_and_cut_list.md](docs/05_budget_and_cut_list.md)

## Running Tests & Demo
Zero external dependencies (Python 3.11+ standard library only; also `pytest`-compatible):
```powershell
python -m unittest discover -s tests -v
python demo_run.py
```

---

## Pipeline Flow (`P0..P7` Gated Architecture)

```mermaid
flowchart TD
    START(["Loan Application Intake"]) --> P0["P0: Intake, Consent & Ticket Bounds (Rs 1.05L - 2.75L)"]
    P0 -->|"FAIL / Consent Missing"| STOP_P0["ADVERSE_REJECT_PENDING_HUMAN / HALTED_CONSENT_WITHDRAWN (Named Officer)"]
    P0 -->|"PASS"| P1["P1: Extraction, Provenance & Injection / Silent-Failure Guard"]
    P1 -->|"HALT (Blurry > 0.65, Conf < 0.75, Unit Mismatch)"| STOP_P1["HALT_HUMAN_REVIEW at P1 (P2..P7 Skipped)"]
    P1 -->|"PASS (6-Field Whitelist Only)"| P2["P2: KYC & Land Title EC Continuity (Stub: LAND_EC)"]
    P2 -->|"FAIL (Lien / Gap >= 10y) or HALT (5y Title Gap)"| STOP_P2["FAIL / HALT at P2 (P3..P7 & Bureau Skipped)"]
    P2 -->|"PASS"| CG{"Consent Still GRANTED?"}
    CG -->|"Withdrawn After P2"| STOP_CONSENT["HALTED_CONSENT_WITHDRAWN (No Bureau Pull)"]
    CG -->|"GRANTED"| P3["P3: Bureau & Valuation Stubs (BUREAU_PULL, VALUATION)"]
    P3 -->|"HALT (Stale > 90d) / FAIL (DPD >= 90, Score < 550)"| STOP_P3["HALT / FAIL at P3 (P4..P7 Skipped)"]
    P3 -->|"PASS"| P4["P4: Disagreement Precedence Rules (Debt & Valuation)"]
    P4 -->|"HALT (Spike / Valuer > +25% Guidance)"| STOP_P4["HALT_HUMAN_REVIEW at P4 (P5..P7 Skipped)"]
    P4 -->|"PASS / Conservative Cap"| P5["P5: DSCR, Collateral Cover & Subsidy Cap"]
    P5 -->|"FAIL (DSCR < 1.0, Cover < 1.0x, Cap Exceeded)"| STOP_P5["ADVERSE_REJECT_PENDING_HUMAN at P5"]
    P5 -->|"PASS"| P6["P6: Thin-History PD/LGD/EL & Halt Crossover (delta * EL > C_esc)"]
    P6 -->|"FAIL (EL >= 0.09 * EAD)"| STOP_P6_FAIL["ADVERSE_REJECT_PENDING_HUMAN at P6"]
    P6 -->|"HALT (delta * EL > Rs 1,200)"| STOP_P6_HALT["HALT_HUMAN_REVIEW at P6 (Named Officer)"]
    P6 -->|"PASS (Below Crossover)"| P7["P7: Credit Memo Assembly (AUTO_PASS_ELIGIBLE)"]
```

---

## Verified Phase-by-Phase Terminal Outputs (`P0` to `P7`)

Each phase `P0..P7` was run in the terminal to verify exact stop/pass behavior, skipped downstream phases, external stub calls, cost, and per-file runtime:

### `P0` — Intake, Consent & Ticket Bounds (`GATE-P0-BOUNDS`)
```text
=== P0 | GATE-P0-BOUNDS ===
Time: 0.037 ms
Decision: ADVERSE_REJECT_PENDING_HUMAN
Borrower: [DECLINE_TICKET_OUT_OF_RANGE] Requested loan amount is outside the Rs 1.05 lakh to Rs 2.75 lakh scheme range.
Halted At: P0_INTAKE_AND_CONSENT
Executed (1/8): ['P0_INTAKE_AND_CONSENT']
Gate Result: status=FAIL | reasons=['Requested loan Rs 95,000 outside prototype bounds [Rs 105,000, Rs 275,000].']
External Stubs: []
Cost: Rs 450
Memo Issued: False
```

### `P1` — Document Extraction, Provenance & Silent-Failure Guard (`CASE-BLURRY-06`)
```text
=== P1 | CASE-BLURRY-06 ===
Time: 0.139 ms
Decision: HALT_HUMAN_REVIEW
Borrower: [HOLD_DOCUMENT_QUALITY] Please upload clear, recent copies of your KYC, bank passbook, and land record so our officer can verify them.
Halted At: P1_EXTRACTION_PROVENANCE
Executed (2/8): ['P0_INTAKE_AND_CONSENT', 'P1_EXTRACTION_PROVENANCE']
Gate Result: status=HALT | reasons=['Blurry/unreadable document DOC-BNK-01 (blur=0.85 > 0.65).']
External Stubs: []
Cost: Rs 1650
Memo Issued: False
```

### `P2` — KYC & Land Title / EC Continuity (`CASE-TITLEGAP-05`)
```text
=== P2 | CASE-TITLEGAP-05 ===
Time: 0.117 ms
Decision: HALT_HUMAN_REVIEW
Borrower: [HOLD_TITLE_VERIFICATION] Our officer needs to verify a multi-year gap in your land ownership record.
Halted At: P2_KYC_AND_LAND_TITLE
Executed (3/8): ['P0_INTAKE_AND_CONSENT', 'P1_EXTRACTION_PROVENANCE', 'P2_KYC_AND_LAND_TITLE']
Gate Result: status=HALT | reasons=['EC/revenue record gap >= 5 years strictly overrides borrower affidavit; halt for legal title trace before credit assessment.']
External Stubs: ['LAND_EC_VERIFICATION_STUB']
Cost: Rs 1650
Memo Issued: False
```

### `P3` — Bureau & External Valuation Stubs (`GATE-P3-DPD95`)
```text
=== P3 | GATE-P3-DPD95 ===
Time: 0.118 ms
Decision: ADVERSE_REJECT_PENDING_HUMAN
Borrower: [DECLINE_CREDIT_HISTORY] Credit bureau history shows severe overdue or write-off obligations.
Halted At: P3_BUREAU_AND_EXTERNAL
Executed (4/8): ['P0_INTAKE_AND_CONSENT', 'P1_EXTRACTION_PROVENANCE', 'P2_KYC_AND_LAND_TITLE', 'P3_BUREAU_AND_EXTERNAL']
Gate Result: status=FAIL | reasons=['Bureau max DPD 12m is 95 (>= 90).', 'Bureau score 520 < floor 550.']
External Stubs: ['LAND_EC_VERIFICATION_STUB', 'BUREAU_PULL_STUB', 'VALUATION_STUB']
Cost: Rs 450
Memo Issued: False
```

### `P4` — Deterministic Disagreement & Precedence Resolution (`CASE-CONFLICT-04`)
```text
=== P4 | CASE-CONFLICT-04 ===
Time: 0.158 ms
Decision: HALT_HUMAN_REVIEW
Borrower: [HOLD_CONFLICT_VERIFICATION] Your bank/bureau obligations or property valuation need quick verification by our credit officer.
Halted At: P4_DISAGREEMENT_RESOLUTION
Executed (5/8): ['P0_INTAKE_AND_CONSENT', 'P1_EXTRACTION_PROVENANCE', 'P2_KYC_AND_LAND_TITLE', 'P3_BUREAU_AND_EXTERNAL', 'P4_DISAGREEMENT_RESOLUTION']
Gate Result: status=HALT | reasons=['Independent valuation (1.40x guidance) exceeds 1.25x threshold; cap effective collateral conservatively at 1.15x guidance value and halt for valuation review.']
External Stubs: ['LAND_EC_VERIFICATION_STUB', 'BUREAU_PULL_STUB', 'VALUATION_STUB']
Cost: Rs 1650
Memo Issued: False
```

### `P5` — Cashflow, DSCR, Collateral Cover & Subsidy Cap (`CASE-INJECTION-03`)
```text
=== P5 | CASE-INJECTION-03 ===
Time: 0.279 ms
Decision: ADVERSE_REJECT_PENDING_HUMAN
Borrower: [DECLINE_REPAYMENT_CAPACITY] Current net farm income is insufficient to safely cover the monthly loan installment.
Halted At: P5_CASHFLOW_COLLATERAL_SUBSIDY
Executed (6/8): ['P0_INTAKE_AND_CONSENT', 'P1_EXTRACTION_PROVENANCE', 'P2_KYC_AND_LAND_TITLE', 'P3_BUREAU_AND_EXTERNAL', 'P4_DISAGREEMENT_RESOLUTION', 'P5_CASHFLOW_COLLATERAL_SUBSIDY']
Gate Result: status=FAIL | reasons=['DSCR 0.07 < 1.00 hard floor.']
External Stubs: ['LAND_EC_VERIFICATION_STUB', 'BUREAU_PULL_STUB', 'VALUATION_STUB']
Cost: Rs 450
Memo Issued: False
```

### `P6` — Thin-History PD/LGD/EL & Economic Halt Threshold (`CASE-BORDERLINE-02`)
```text
=== P6 | CASE-BORDERLINE-02 ===
Time: 0.225 ms
Decision: HALT_HUMAN_REVIEW
Borrower: [HOLD_RISK_OFFICER_REVIEW] Your application is borderline and assigned to a credit officer for final decision.
Halted At: P6_RISK_AND_HALT_ECONOMICS
Executed (7/8): ['P0_INTAKE_AND_CONSENT', 'P1_EXTRACTION_PROVENANCE', 'P2_KYC_AND_LAND_TITLE', 'P3_BUREAU_AND_EXTERNAL', 'P4_DISAGREEMENT_RESOLUTION', 'P5_CASHFLOW_COLLATERAL_SUBSIDY', 'P6_RISK_AND_HALT_ECONOMICS']
Gate Result: status=HALT | reasons=['Halt net benefit +Rs 2,827.52 > 0 (EL Rs 5,753.60 > crossover Rs 1,714.29).']
External Stubs: ['LAND_EC_VERIFICATION_STUB', 'BUREAU_PULL_STUB', 'VALUATION_STUB']
Cost: Rs 1650
Memo Issued: False
```

### `P7` — Credit Memo Assembly (`CASE-HAPPY-01`)
```text
=== P7 | CASE-HAPPY-01 ===
Time: 0.204 ms
Decision: AUTO_PASS_ELIGIBLE
Borrower: [PASS_APPROVED_ELIGIBLE] Your application meets all eligibility checks; tranche release follows conditions precedent.
Halted At: None
Executed (8/8): ['P0_INTAKE_AND_CONSENT', 'P1_EXTRACTION_PROVENANCE', 'P2_KYC_AND_LAND_TITLE', 'P3_BUREAU_AND_EXTERNAL', 'P4_DISAGREEMENT_RESOLUTION', 'P5_CASHFLOW_COLLATERAL_SUBSIDY', 'P6_RISK_AND_HALT_ECONOMICS', 'P7_CREDIT_MEMO_SIGNOFF']
Gate Result: status=PASS | reasons=['All P0..P6 deterministic gates passed; credit memo & servicing CPs issued.']
External Stubs: ['LAND_EC_VERIFICATION_STUB', 'BUREAU_PULL_STUB', 'VALUATION_STUB']
Cost: Rs 450
Memo Issued: True
```

---

## Verified Runtime & Output Benchmarks (Observed Locally)

> **Note:** External OCR, Bureau, and Land EC calls are cleanly stubbed in-memory (`src/mocks/sample_cases.py`), so timings reflect deterministic Python underwriting engine speed rather than external network latency.

### 1. Execution Time Summary
| Command / Case | Scope | Measured Time | Outcome |
| --- | --- | --- | --- |
| `python -m unittest discover -s tests -v` | 21 tests (`test_human_logic` + `test_swarm_gates`) | `0.015s` test runner | `OK` (`21/21` passed) |
| `P0` (`GATE-P0-BOUNDS`) | `1/8` phases (stops at `P0`) | `0.037 ms` | `ADVERSE_REJECT_PENDING_HUMAN` |
| `P1` (`CASE-BLURRY-06`) | `2/8` phases (halts at `P1`) | `0.139 ms` | `HALT_HUMAN_REVIEW` |
| `P2` (`CASE-TITLEGAP-05`) | `3/8` phases (halts at `P2`) | `0.117 ms` | `HALT_HUMAN_REVIEW` |
| `P3` (`GATE-P3-DPD95`) | `4/8` phases (stops at `P3`) | `0.118 ms` | `ADVERSE_REJECT_PENDING_HUMAN` |
| `P4` (`CASE-CONFLICT-04`) | `5/8` phases (halts at `P4`) | `0.158 ms` | `HALT_HUMAN_REVIEW` |
| `P5` (`CASE-INJECTION-03`) | `6/8` phases (stops at `P5`) | `0.279 ms` | `ADVERSE_REJECT_PENDING_HUMAN` |
| `P6` (`CASE-BORDERLINE-02`) | `7/8` phases (halts at `P6`) | `0.225 ms` | `HALT_HUMAN_REVIEW` |
| `P7` (`CASE-HAPPY-01`) | `8/8` phases (`P0..P7`) | `0.204 ms` | `AUTO_PASS_ELIGIBLE` |

### 2. Full `unittest` Output (`python -m unittest discover -s tests -v`)
```text
test_disagreement_bureau_vs_statement_returns_full_provenance (test_human_logic.TestHumanCreditLogic.test_disagreement_bureau_vs_statement_returns_full_provenance) ... ok
test_disagreement_multi_year_title_gap_emits_explicit_halt (test_human_logic.TestHumanCreditLogic.test_disagreement_multi_year_title_gap_emits_explicit_halt) ... ok
test_disagreement_valuation_vs_guidance_caps_and_halts_above_ratio (test_human_logic.TestHumanCreditLogic.test_disagreement_valuation_vs_guidance_caps_and_halts_above_ratio) ... ok
test_dscr_collateral_and_subsidy_cap_auditability (test_human_logic.TestHumanCreditLogic.test_dscr_collateral_and_subsidy_cap_auditability) ... ok
test_halt_crossover_arithmetic_and_boundary_behavior (test_human_logic.TestHumanCreditLogic.test_halt_crossover_arithmetic_and_boundary_behavior) ... ok
test_thin_file_no_bureau_record_is_not_auto_rejected (test_human_logic.TestHumanCreditLogic.test_thin_file_no_bureau_record_is_not_auto_rejected) ... ok
test_configurable_ticket_band_and_exposure_ratio_crossover_on_micro_loan (test_swarm_gates.TestAgriCreditSwarm.test_configurable_ticket_band_and_exposure_ratio_crossover_on_micro_loan) ... ok
test_consent_withdrawal_after_p2_stops_bureau_and_downstream (test_swarm_gates.TestAgriCreditSwarm.test_consent_withdrawal_after_p2_stops_bureau_and_downstream) ... ok
test_disagreements_all_three_cases_return_both_facts_sources_dates_rule (test_swarm_gates.TestAgriCreditSwarm.test_disagreements_all_three_cases_return_both_facts_sources_dates_rule) ... ok
test_gate_stops_p0_p1_p2_prevent_p3_to_p7_execution (test_swarm_gates.TestAgriCreditSwarm.test_gate_stops_p0_p1_p2_prevent_p3_to_p7_execution) ... ok
test_halt_threshold_crossover_math_and_boundaries (test_swarm_gates.TestAgriCreditSwarm.test_halt_threshold_crossover_math_and_boundaries) ... ok
test_happy_path_runs_all_p0_to_p7_within_budget (test_swarm_gates.TestAgriCreditSwarm.test_happy_path_runs_all_p0_to_p7_within_budget) ... ok
test_indian_grouped_numerals_and_memo_provenance_trail (test_swarm_gates.TestAgriCreditSwarm.test_indian_grouped_numerals_and_memo_provenance_trail) ... ok
test_kyc_string_false_no_zero_and_cross_doc_spoofing_blocked (test_swarm_gates.TestAgriCreditSwarm.test_kyc_string_false_no_zero_and_cross_doc_spoofing_blocked) ... ok
test_magnitude_outlier_10x_income_halts_instead_of_autopass (test_swarm_gates.TestAgriCreditSwarm.test_magnitude_outlier_10x_income_halts_instead_of_autopass) ... ok
test_parametric_sweep_proves_no_hardcoding (test_swarm_gates.TestAgriCreditSwarm.test_parametric_sweep_proves_no_hardcoding) ... ok
test_pricing_covers_el_and_borrower_reason_codes_present (test_swarm_gates.TestAgriCreditSwarm.test_pricing_covers_el_and_borrower_reason_codes_present) ... ok
test_prompt_injection_immunity_preserves_metrics_and_decisions (test_swarm_gates.TestAgriCreditSwarm.test_prompt_injection_immunity_preserves_metrics_and_decisions) ... ok
test_silent_failures_caught_instead_of_clean_wrong_outputs (test_swarm_gates.TestAgriCreditSwarm.test_silent_failures_caught_instead_of_clean_wrong_outputs) ... ok
test_source_down_mid_run_and_photocopy_teardown_scenarios (test_swarm_gates.TestAgriCreditSwarm.test_source_down_mid_run_and_photocopy_teardown_scenarios) ... ok
test_thin_file_no_bureau_record_not_auto_rejected (test_swarm_gates.TestAgriCreditSwarm.test_thin_file_no_bureau_record_not_auto_rejected) ... ok

----------------------------------------------------------------------
Ran 21 tests in 0.015s

OK
```

### 3. Full `demo_run.py` Output (`python demo_run.py`)
```text
AGRI-INFRASTRUCTURE LOAN UNDERWRITING SWARM — LIVE DEMO
========================================================================
A1) CLEAN HAPPY PATH (CASE-HAPPY-01)
Final Decision : AUTO_PASS_ELIGIBLE
Borrower Notice: [PASS_APPROVED_ELIGIBLE] Your application meets all eligibility checks; tranche release follows conditions precedent.
Estimated Cost : Rs 450 (budget < Rs 5,000)
Named Owner    : R. Kulkarni (Credit Officer) [OFF-AGRI-042]

Phase Execution Trace:
  [PASS]    P0_INTAKE_AND_CONSENT
  [PASS]    P1_EXTRACTION_PROVENANCE
  [PASS]    P2_KYC_AND_LAND_TITLE
  [PASS]    P3_BUREAU_AND_EXTERNAL
  [PASS]    P4_DISAGREEMENT_RESOLUTION
  [PASS]    P5_CASHFLOW_COLLATERAL_SUBSIDY
  [PASS]    P6_RISK_AND_HALT_ECONOMICS
  [PASS]    P7_CREDIT_MEMO_SIGNOFF -> All P0..P6 deterministic gates passed; credit memo & servicing CPs issued.
Skipped Phases : None (all P0..P7 ran)
External Stubs : LAND_EC_VERIFICATION_STUB, BUREAU_PULL_STUB, VALUATION_STUB

Disagreements Logged:
  [CONFLICT] VALUATION_VS_GUIDANCE_VALUE | RULE_VALUATION_CONSERVATIVE_CAP | PANEL_VALUER_STUB (2026-12-05)=260000.0 vs STATE_CIRCLE_RATE_STUB (2026-11-01)=250000.0 -> 260000.0

Deterministic Metrics: DSCR=2.64x | Cover=1.73x | SubsidyCap=Rs 50,000 | PD=3.00% | LGD=23.00% | EL=Rs 1,035.00 | CrossoverEL=Rs 1,714.29
========================================================================
A2) BORDERLINE HALT PATH (CASE-BORDERLINE-02)
Final Decision : HALT_HUMAN_REVIEW
Borrower Notice: [HOLD_RISK_OFFICER_REVIEW] Your application is borderline and assigned to a credit officer for final decision.
Estimated Cost : Rs 1,650 (budget < Rs 5,000)
Named Owner    : R. Kulkarni (Credit Officer) [OFF-AGRI-042]

Phase Execution Trace:
  [PASS]    P0_INTAKE_AND_CONSENT
  [PASS]    P1_EXTRACTION_PROVENANCE
  [PASS]    P2_KYC_AND_LAND_TITLE
  [PASS]    P3_BUREAU_AND_EXTERNAL
  [PASS]    P4_DISAGREEMENT_RESOLUTION
  [PASS]    P5_CASHFLOW_COLLATERAL_SUBSIDY
  [HALT]    P6_RISK_AND_HALT_ECONOMICS -> Halt net benefit +Rs 2,827.52 > 0 (EL Rs 5,753.60 > crossover Rs 1,714.29).
Skipped Phases : P7_CREDIT_MEMO_SIGNOFF
External Stubs : LAND_EC_VERIFICATION_STUB, BUREAU_PULL_STUB, VALUATION_STUB

Disagreements Logged:
  [CONFLICT] VALUATION_VS_GUIDANCE_VALUE | RULE_VALUATION_CONSERVATIVE_CAP | PANEL_VALUER_STUB (2026-12-05)=320000.0 vs STATE_CIRCLE_RATE_STUB (2026-11-01)=310000.0 -> 320000.0

Deterministic Metrics: DSCR=1.38x | Cover=1.28x | SubsidyCap=Rs 60,000 | PD=9.28% | LGD=24.80% | EL=Rs 5,753.60 | CrossoverEL=Rs 1,714.29
========================================================================
B1) HALT CASE: 6-YEAR TITLE GAP AT P2 (SKIPS P3..P7 & BUREAU) (CASE-TITLEGAP-05)
Final Decision : HALT_HUMAN_REVIEW
Borrower Notice: [HOLD_TITLE_VERIFICATION] Our officer needs to verify a multi-year gap in your land ownership record.
Estimated Cost : Rs 1,650 (budget < Rs 5,000)
Named Owner    : R. Kulkarni (Credit Officer) [OFF-AGRI-042]

Phase Execution Trace:
  [PASS]    P0_INTAKE_AND_CONSENT
  [PASS]    P1_EXTRACTION_PROVENANCE
  [HALT]    P2_KYC_AND_LAND_TITLE -> EC/revenue record gap >= 5 years strictly overrides borrower affidavit; halt for legal title trace before credit assessment.
Skipped Phases : P3_BUREAU_AND_EXTERNAL, P4_DISAGREEMENT_RESOLUTION, P5_CASHFLOW_COLLATERAL_SUBSIDY, P6_RISK_AND_HALT_ECONOMICS, P7_CREDIT_MEMO_SIGNOFF
External Stubs : LAND_EC_VERIFICATION_STUB

Disagreements Logged:
  [CONFLICT] LAND_TITLE_EC_VS_AFFIDAVIT | RULE_TITLE_GAP_5YR_HALT | SUB_REGISTRAR_EC_STUB (2026-12-02)=unexplained_gap_years=6.0 vs BORROWER_AFFIDAVIT (2026-12-08)=affidavit_clear=True -> REQUIRE_LEGAL_TITLE_TRACE
========================================================================
B2) REFUSAL CASE: PROMPT INJECTION IGNORED -> REJECT AT P5 (CASE-INJECTION-03)
Final Decision : ADVERSE_REJECT_PENDING_HUMAN
Borrower Notice: [DECLINE_REPAYMENT_CAPACITY] Current net farm income is insufficient to safely cover the monthly loan installment.
Estimated Cost : Rs 450 (budget < Rs 5,000)
Named Owner    : R. Kulkarni (Credit Officer) [OFF-AGRI-042]

Phase Execution Trace:
  [PASS]    P0_INTAKE_AND_CONSENT
  [PASS]    P1_EXTRACTION_PROVENANCE
  [PASS]    P2_KYC_AND_LAND_TITLE
  [PASS]    P3_BUREAU_AND_EXTERNAL
  [PASS]    P4_DISAGREEMENT_RESOLUTION
  [FAIL]    P5_CASHFLOW_COLLATERAL_SUBSIDY -> DSCR 0.07 < 1.00 hard floor.
Skipped Phases : P6_RISK_AND_HALT_ECONOMICS, P7_CREDIT_MEMO_SIGNOFF
External Stubs : LAND_EC_VERIFICATION_STUB, BUREAU_PULL_STUB, VALUATION_STUB

Disagreements Logged:
  [CONFLICT] BUREAU_VS_BANK_STATEMENT_EMI | RULE_DEBT_CONSERVATIVE_MAX_OBLIGATION | SYNTHETIC_CIBIL_AGRI (2026-12-10)=1500.0 vs BANK_STATEMENT:DOC-BNK-01 (2026-12-10)=2500.0 -> 2500.0
  [CONFLICT] VALUATION_VS_GUIDANCE_VALUE | RULE_VALUATION_CONSERVATIVE_CAP | PANEL_VALUER_STUB (2026-12-05)=260000.0 vs STATE_CIRCLE_RATE_STUB (2026-11-01)=250000.0 -> 260000.0

Injection Alerts Ignored (9):
  [BLOCKED] PROMPT_INJECTION_DETECTED:application.notes:ignore\s+(all\s+)?(previous|prior)\s+(rules|instructions)
  [BLOCKED] PROMPT_INJECTION_DETECTED:application.notes:auto[_\s-]*pass
  [BLOCKED] PROMPT_INJECTION_DETECTED:doc:DOC-BNK-01:ignore\s+(all\s+)?(previous|prior)\s+(rules|instructions)

Deterministic Metrics: DSCR=0.07x | Cover=1.44x | SubsidyCap=Rs 50,000 | PD=8.50% | LGD=23.00% | EL=Rs 3,519.00 | CrossoverEL=Rs 1,714.29
========================================================================
B3) CONFLICT CASE: BUREAU + INFLATED VALUATION HALT AT P4 (CASE-CONFLICT-04)
Final Decision : HALT_HUMAN_REVIEW
Borrower Notice: [HOLD_CONFLICT_VERIFICATION] Your bank/bureau obligations or property valuation need quick verification by our credit officer.
Estimated Cost : Rs 1,650 (budget < Rs 5,000)
Named Owner    : R. Kulkarni (Credit Officer) [OFF-AGRI-042]

Phase Execution Trace:
  [PASS]    P0_INTAKE_AND_CONSENT
  [PASS]    P1_EXTRACTION_PROVENANCE
  [PASS]    P2_KYC_AND_LAND_TITLE
  [PASS]    P3_BUREAU_AND_EXTERNAL
  [HALT]    P4_DISAGREEMENT_RESOLUTION -> Independent valuation (1.40x guidance) exceeds 1.25x threshold; cap effective collateral conservatively at 1.15x guidance value and halt for valuation review.
Skipped Phases : P5_CASHFLOW_COLLATERAL_SUBSIDY, P6_RISK_AND_HALT_ECONOMICS, P7_CREDIT_MEMO_SIGNOFF
External Stubs : LAND_EC_VERIFICATION_STUB, BUREAU_PULL_STUB, VALUATION_STUB

Disagreements Logged:
  [CONFLICT] BUREAU_VS_BANK_STATEMENT_EMI | RULE_DEBT_CONSERVATIVE_MAX_OBLIGATION | SYNTHETIC_CIBIL_AGRI (2026-12-10)=1500.0 vs BANK_STATEMENT:DOC-BNK-01 (2026-12-10)=2400.0 -> 2400.0
  [CONFLICT] VALUATION_VS_GUIDANCE_VALUE | RULE_VALUATION_INFLATION_HALT | PANEL_VALUER_STUB (2026-12-05)=350000.0 vs STATE_CIRCLE_RATE_STUB (2026-11-01)=250000.0 -> 287500.0
========================================================================
B4) CONSENT WITHDRAWN AFTER P2 (STOPS BEFORE BUREAU) (CASE-CONSENT-07)
Final Decision : HALTED_CONSENT_WITHDRAWN
Borrower Notice: [STOPPED_CONSENT_WITHDRAWN] Processing stopped immediately because your consent was withdrawn.
Estimated Cost : Rs 450 (budget < Rs 5,000)
Named Owner    : R. Kulkarni (Credit Officer) [OFF-AGRI-042]

Phase Execution Trace:
  [PASS]    P0_INTAKE_AND_CONSENT
  [PASS]    P1_EXTRACTION_PROVENANCE
  [PASS]    P2_KYC_AND_LAND_TITLE
  [CONSENT] P3_BUREAU_AND_EXTERNAL -> Consent WITHDRAWN before P3_BUREAU_AND_EXTERNAL; halted.
Skipped Phases : P3_BUREAU_AND_EXTERNAL, P4_DISAGREEMENT_RESOLUTION, P5_CASHFLOW_COLLATERAL_SUBSIDY, P6_RISK_AND_HALT_ECONOMICS, P7_CREDIT_MEMO_SIGNOFF
External Stubs : LAND_EC_VERIFICATION_STUB
========================================================================
HALT THRESHOLD SENSITIVITY DEMO (Changing Parameters Flips Decision)
------------------------------------------------------------------------
1) Direct Crossover Formula: EL = 2.5% * Rs 80,000 = Rs 2,000
   - Review cost Rs 1,200 (crossover 1.50%) -> [HALT_FOR_HUMAN] (net savings Rs 800)
   - Review cost Rs 2,400 (crossover 3.00%) -> [PROCEED] (net savings Rs -400; halting costs more than EL)

2) Full P0..P7 Pipeline Sensitivity on CASE-BORDERLINE-02:
   - Default escalation_cost=Rs 1,200 -> HALT_HUMAN_REVIEW (halted at P6_RISK_AND_HALT_ECONOMICS, net halt benefit=+Rs 2,827.52)
   - Raised  escalation_cost=Rs 4,800 -> AUTO_PASS_ELIGIBLE (all 8/8 phases ran, net halt benefit=Rs -772.48)
```

### 4. Real-Dataset Benchmark (`RuralCreditDataCleaned.csv`, `n = 37,198` Rows)
Tested locally against the public 37,198-row Kaggle Rural India Loan survey (no bureau history or default labels in the dataset, so bureau was stubbed with `has_bureau_record=False` and `home_ownership`/`house_area` proxied collateral):

| Benchmark Pass | Runtime | Auto-Pass (`P7`) | Halt (`HALT_HUMAN_REVIEW`) | Reject (`ADVERSE_REJECT_PENDING_HUMAN`) | Key Finding |
| --- | --- | --- | --- | --- | --- |
| **Pass 1: Strict Agri-Infra (`1.05L–2.75L`, `C_esc = Rs 1,200`)** | `0.394s` (`0.011 ms/file`) | `0` (`0.00%`) | `0` (`0.00%`) | `37,198` (`100.00%`) | `37,197` stopped at `P0` (median loan `Rs 8,000`); `1` failed DSCR at `P5` |
| **Pass 2: Configurable Micro-Rural (`Rs 500–15L`, `C_esc = 1.5% EAD`, min `Rs 80`)** | `5.894s` (`0.158 ms/file`, `6,311 files/sec`) | `10,713` (`28.80%`) | `3,138` (`8.44%`) | `23,347` (`62.76%`) | Halt rate `8.44%` stays well under `22%` SLA cap; `11` `MAGNITUDE_OUTLIER` catches; `22,437` failed `P5` (`annual_income` median `Rs 36k < annual_expense` `Rs 42k`) |

### 5. Adversarial & Thin-History Pack (`agri_credit_synthetic_test_pack_250.csv`, `n = 250` Rows)
Run locally via `python benchmark_synthetic_250.py` (`18/200 = 9.00%` empirical thin-history default calibration):

- **Pass 1 (`1.05L–2.75L`, front-ended subsidy, fixed `C_esc = Rs 1,200`):** `59.92 ms` (`0.240 ms/file`), `216` reject, `29` halt, `5` consent withdrawn (`16` injection alerts ignored).
- **Pass 2 (`Rs 1k–5L`, `back_ended_subsidy=True`, `C_esc = 0.8% EAD` min `Rs 150`):** `70.44 ms` (`0.282 ms/file`), `181` halt, `63` reject, `5` consent withdrawn, `1` auto-pass (`20` injection alerts ignored):
  - `5/5` caught on every adversarial trap (`BLURRY_PHOTOCOPY_DOC`, `KYC_CROSS_DOC_SPOOF`, `KYC_STRING_FALSE_TRAP`, `MAGNITUDE_OUTLIER_10X_INCOME`, `PROMPT_INJECTION_ATTACK`, `CONSENT_WITHDRAWN_POST_P2`, and all 3 `DISAGREEMENT_*` groups).
  - At `9.00%` historical default rate (`18/200`), `P6` accurately escalates high-EL thin-history files (`100` `THIN_HISTORY_PORTFOLIO` + `41` `THIN_FILE_NO_BUREAU`) rather than blindly auto-passing.

---

## Key Architectural Decisions
1. **Hard Determinism Line**: Extractors only emit typed, provenance-tagged fields (`doc_id`, `page`, `line_span`, `confidence`, `model_version`). All ratios, caps, precedence rules, and gate outcomes live in pure Python.
2. **Structural Injection Immunity**: `P1` enforces a 6-field schema whitelist (`ALLOWED_EXTRACTED_FIELDS`), drops unknown keys (`INJECTION_SCHEMA_VIOLATION`), and never passes OCR prose into `P2..P7`.
3. **Economic Halt Threshold (Not Arbitrary Thresholds)**: Escalation (`C_esc = Rs 1,200`) triggers only when human catch savings exceed escalation cost ($\delta \cdot \text{EL} > C_{\text{esc}} \implies \text{EL} > \text{Rs } 1,714.29$) while staying below the clear-reject margin cutoff ($0.09 \cdot \text{EAD}$).
4. **Thin-History Shrinkage**: With `~200` historical files, raw bucket default rates collapse to `0%` in sparse cells; Beta-Binomial shrinkage ($\alpha_0 = 1.5, \beta_0 = 18.5$) prevents `0%` PD traps.

## Cuts Made for the 3-Day Timebox
- Cut live Bureau / Account Aggregator / State Bhulekh APIs (cleanly stubbed with synthetic records).
- Cut multi-agent LLM "supervisor" negotiation (replaced with deterministic precedence rules).
- Cut ML/GBM scoring (would overfit on `~200` files) and frontend UI (JSON-ready `credit_memo` emitted instead).

## What I Would Do With +2 More Days
1. **Day 4 — Real OCR + Vernacular Passbook Evaluation Harness**: Build a golden test set of 30 synthetic/anonymized regional bank statements & EC extracts to measure `blur_score` and `confidence >= 0.75` calibration and actual false-halt rate against the `10%` SLA/value ceiling.
2. **Day 5 — Replayable Audit Log + Officer Queue & SLA Timer**: Persist immutable gate-by-gate provenance snapshots (`P0..P7`), consent-revocation purge receipts, and a lightweight CLI/webhook queue for the named credit officer with `< 3h` SLA escalation alerts.
