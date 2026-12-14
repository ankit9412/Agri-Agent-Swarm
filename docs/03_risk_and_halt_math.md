# 03 — Risk Arithmetic, Thin-History Validation & Halt Economics

All formulas live in `src/deterministic.py` and use pure Python arithmetic.

## 1. Financial, Subsidy & Pricing Formulas

### Subsidy Cap & Borrower Margin (`apply_subsidy_cap` / `compute_subsidy_cap`)
$$\text{Capped Subsidy} = \min\left(\text{Claimed},\ \text{Project Cost} \times r_{\text{cap}},\ S_{\max}\right)$$
$$\text{Eligible Loan} = \min\left(\text{Requested Loan},\ \max\left(0,\ \text{Project Cost} - 0.10 \cdot \text{Project Cost} - \text{Capped Subsidy}\right)\right)$$

### DSCR (`compute_dscr`)
$$\text{DSCR} = \frac{\text{Net Operating Income}}{\text{Annual Debt Service}}$$
- Zero or missing `Annual Debt Service` triggers `ZERO_OR_MISSING_ANNUAL_DEBT_SERVICE` rather than `ZeroDivisionError` or `inf`.

### Pricing vs Expected Loss Check (`compute_pricing_coverage`)
$$\text{Net Spread} = \text{EAD} \times \max(0,\ r_{\text{loan}} - r_{\text{CoF}} - r_{\text{opex}}) \times 0.55 \times \text{Tenure}_{\text{yrs}}$$
- With `11.0%` loan rate, `6.5%` cost of funds, `1.5%` servicing opex, `55%` average amortizing principal over `5` years: $\text{Net Spread} = 8.25\% \times \text{EAD}$ (`Rs 12,375` on Rs `1.50L`, covering `EL = Rs 1,035` by `11.96x`).
- `P6` fails any file where `net_spread_inr <= expected_loss_inr` (`pricing_covers_el == False`).

---

## 2. Thin-History PD / LGD / Validation (`~200` Files)

With only `~200` historical loan files (~15 defaults at 7.5% base rate), complex ML models collapse or overfit:

1. **Beta-Binomial Shrinkage PD (`compute_thin_history_pd`)**:
   $$\text{PD}_{\text{base}} = \frac{k + \alpha_0}{n + \alpha_0 + \beta_0}, \quad \alpha_0 = 1.5,\ \beta_0 = 18.5$$
   - A sparse bucket with `0/10` defaults shrinks safely to `1.5 / 30 = 5.0%` rather than `0%`.
   - **No-bureau fairness (`estimate_thin_file_risk` & `P3`/`P5`)**: Farmers without a bureau record (`has_bureau_record=False`) are **never auto-rejected**; they receive a modest `+1.5%` uncertainty buffer and are judged on cashflow and collateral.
2. **LGD (`compute_lgd`)**:
   $$\text{Effective Recovery} = \min\left(0.85,\ 0.65 \times \text{Gross Cover}\right), \quad \text{LGD} = \text{clamp}\left(1 - \text{Effective Recovery} + 0.08,\ 0.20,\ 0.95\right)$$
3. **What We Refuse to Model at `N ~ 200` (and What We Do Instead)**:
   - *Refuse*: Gradient-boosted trees (XGBoost/LightGBM), neural nets, multi-way feature interactions, or taluk-level LGD regressions — with ~15 total defaults, >5 free parameters memorize noise.
   - *Instead*: Conjugate Beta-Binomial shrinkage + 3 domain-monotonic step bands (DSCR, DPD, bureau score) + forced-sale collateral haircut.
4. **How We Validate on `~200` Files**:
   - **Rank Ordering:** Leave-one-out (LOO) or 5-fold stratified cross-validation measuring AUC-ROC and KS statistic across DSCR/PD bands (target `AUC >= 0.68`, strictly monotonic default rate across `LOW -> MODERATE -> ELEVATED -> HIGH`).
   - **Calibration Curve:** Reliability plot in 4 coarse quartile bins (~50 files/bin) + **Brier score** vs constant base-rate baseline.
   - **Out-of-Sample & Time Stability:** Rolling out-of-time split (first 140 files train prior vs last 60 files validation) + Population Stability Index (**PSI < 0.25**) on DSCR, collateral cover, and thin-file share.

---

## 3. Halt Threshold Crossover Math (`compute_halt_economics` & `evaluate_halt_threshold`)

- Let $C_{\text{esc}} = \text{Rs } 1,200$ (officer escalation cost), $\delta = 0.70$ (human defect catch rate), $m = 0.09$ (performing spread cutoff).
- **Crossover Condition**:
  $$\delta \cdot \text{EL} > C_{\text{esc}} \iff \text{EL}_{\text{crossover}} = \frac{1,200}{0.70} = \text{Rs } 1,714.29, \quad \text{PD}_{\text{crossover}} = \frac{C_{\text{esc}}}{\delta \cdot \text{LGD} \cdot \text{EAD}}$$
  *(Standalone direct check in `evaluate_halt_threshold` uses $\text{EL} = p_{\text{wrong\_pass}} \cdot \text{LGD}_{\text{INR}} > C_{\text{review}}$ with crossover $C_{\text{review}} / \text{LGD}_{\text{INR}}$.)*

### When Halting Is Worse Than Deciding
1. **Below Crossover ($\delta \cdot \text{EL} \le C_{\text{esc}}$):** Clean Rs `1.05L` file (`EL = Rs 525`) -> max catchable loss = `0.70 * 525 = Rs 367.50 < Rs 1,200`. Halting wastes **Rs 832.50** net.
2. **Clear Adverse Reject ($\text{EL} \ge 0.09 \cdot \text{EAD}$ or `!pricing_covers_el`):** Halting adds `Rs 1,200` on top of a loan that should go straight to `ADVERSE_REJECT_PENDING_HUMAN`.
3. **Time-Sensitive Harvest/Sowing Windows:** Escalation delay past sowing/irrigation timing causes crop/livelihood loss and borrower churn (`C_churn = Rs 600`) exceeding marginal risk.

### Tolerable False-Halt Rate ($r_{\text{fh}}$) & Exposure-Ratio Crossover
Tightest of Budget (`3.67`), SLA queue capacity (`0.22 - 0.12 = 0.10`), and EV breakeven (`0.12 * 1500 / 1800 = 0.10`): **$\le 10.0\%$**.

- **Fixed vs Exposure-Proportional Crossover:** With fixed `C_esc = Rs 1,200` (`crossover = Rs 1,714.29`), `halt_crossover_el_ratio` is `1.14%` at `Rs 1.50L` vs `21.4%` at `Rs 8,000`. Setting `HaltEconomicsConfig(escalation_cost_pct_of_ead=0.015, min_escalation_cost_inr=100.0)` scales triage cost smoothly across ticket sizes.
- **Honest Limit When Bureau & Defaults Are Both Absent:** On a dataset with zero bureau history and zero observed defaults (e.g., 40k-row rural survey), PD genuinely collapses to the `~7.5%–9.0%` portfolio shrinkage prior (`EL ~ Rs 8,708` unsecured at `Rs 1.50L`). Artificially lowering PD `< 2.7%` without a repayment proxy would misprice risk; reducing the ~37% halt rate requires Account Aggregator / dairy-coop cashflow repayment history rather than lowering the cutoff blindly.
