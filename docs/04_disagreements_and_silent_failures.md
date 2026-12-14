# 04 — Disagreement Precedence, Silent Failures & Post-Ship Monitoring

## 1. Explicit Precedence Rules (No "Supervisor Decides")

Every conflict in `src/disagreements.py` returns both facts, both sources, both dates, the applied rule, resolved value, and whether human review is required:

| Conflict | Rule ID | Precedence Logic | Outcome |
| --- | --- | --- | --- |
| **Unpaid/Active Bureau EMI Omitted in Statement** | `RULE_BUREAU_OBLIGATION_MISSING_IN_STATEMENT_HALT` | Unpaid/active bureau obligation cannot be ignored when bank statement omits it; hold higher obligation and halt | `HALT_FOR_VERIFICATION` (`P4`) |
| **Bureau vs Bank Statement EMI** (`diff > max(500, 10%)`) | `RULE_DEBT_CONSERVATIVE_MAX_OBLIGATION` | Take `max(bureau_emi, statement_emi)` so neither formal nor informal outflows are understated | `RESOLVED_CONSERVATIVE` |
| **Unreported Debt Spike** (`stmt > bureau` by `>50%` and `>Rs 2,000/mo`) | `RULE_UNREPORTED_DEBT_SPIKE_HALT` | Use higher `statement_emi` provisionally and halt for undisclosed loan verification | `HALT_FOR_VERIFICATION` (`P4`) |
| **Valuer vs Guidance Value** (`0 < spread <= +25%` or `1.40x`) | `RULE_VALUATION_CONSERVATIVE_CAP` | Cap effective collateral at `min(valuer, 1.15 * guidance)` | `RESOLVED_CONSERVATIVE` |
| **Valuer Inflation** (`valuer > +25%` / `>1.40x` guidance) | `RULE_VALUATION_INFLATION_HALT` | Cap provisionally at `1.15 * guidance` and halt for collateral re-check | `HALT_FOR_VERIFICATION` (`P4`) |
| **Multi-Year Land Title / EC Gap vs Affidavit** | `RULE_TITLE_GAP_5YR_HALT` / `RULE_TITLE_GAP_DETECTED_HALT` | Registered EC continuity overrides affidavit; `gap >= 5y` halts at `P2`, `gap >= 10y` or `active_lien` hard-fails | `HALT_FOR_VERIFICATION` / `HARD_FAIL` (`P2`) |

---

## 2. Silent Failures & Cheapest Weekly Tests (`tests/test_swarm_gates.py`)

1. **Unit-Scale Confusion (`UNIT_SCALE_MISMATCH`):** `"Rs 2.80 lakh"` extracted as `2.80` `INR` -> `normalize_currency_field` checks `raw_text` for `"lakh"`/`"lac"` when `0 < |val| < 100`.
2. **Photocopy / Low-Confidence Digit Flip (`LOW_CONFIDENCE`):** `"80,000"` OCRs as `"8,000"` at `conf = 0.42` or `blur = 0.82` -> halts at `P1` (`HOLD_DOCUMENT_QUALITY`) rather than guessing.
3. **Stale or Future-Dated Bureau / Docs (`STALE_BUREAU_REPORT`, `FUTURE_DATED_DOCUMENT`):** Rejects/halts reports `> 90` days (`> 180` docs) or `< 0` days old.
4. **Zero / Missing Debt Service (`ZERO_OR_MISSING_ANNUAL_DEBT_SERVICE`):** Never returns `DSCR = inf`; halts at `P5`.
5. **Subsidy Double-Counting (`SUBSIDY_DOUBLE_COUNTED_AS_ALLIED_INCOME`):** Flags allied income matching `claimed_subsidy_inr` or containing `"subsidy"` in provenance text.
6. **Duplicate Conflicting Fields (`DUPLICATE_CONFLICTING_EXTRACTED_FIELD`):** Prevents a second document from silently overwriting an earlier extracted metric at `P1`.
7. **Mid-Run Source Outage (`SOURCE_UNAVAILABLE`):** If Land EC (`P2`), Bureau, or Valuation (`P3`) goes `DOWN`/`TIMEOUT`, pipeline halts honestly (`HOLD_SOURCE_UNAVAILABLE`) instead of filling `0`.

---

## 3. How We Know the Model Got Worse After Shipping (Post-Ship Monitoring)

| Signal Monitored | Alert Threshold | What It Catches |
| --- | --- | --- |
| **Early Delinquency (3-MOB / 6-MOB 30+ DPD)** vs Predicted PD | Observed 30+ DPD `> 1.5x` predicted PD band for 2 consecutive cohorts | Silent miscalibration or adverse selection slipping past `P5`/`P6` |
| **False-Halt Rate** (`halted_and_later_approved / total_files`) | Exceeds `10.0%` tolerable ceiling (`0.10`) | OCR confidence drift or overly aggressive valuer/statement tolerances |
| **Input Distribution Drift (PSI)** on DSCR, Collateral Cover, Bureau Score | `PSI >= 0.25` vs the ~200 calibration baseline | Seasonal shift, regional mix change, or uncalibrated vendor feeds |
| **OCR Low-Confidence & Blur Rate** | `> 15%` weekly files halting at `P1` | Field camera degradation or new vernacular passbook formats |
| **Shadow Backtest on Halted-Rejected Files** | Periodic manual audit of 10% auto-passed files | Catches "silent passes" that never triggered a flag |
