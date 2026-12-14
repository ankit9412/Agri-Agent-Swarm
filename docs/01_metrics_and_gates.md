# 01 — Metrics, 27-Agent Map & Gated Pipeline (`P0..P7`)

## 1. Defining the "1000x" Metric Before Building
Pure throughput ("files per hour") is the wrong target if an automated swarm approves bad loans 1000x faster. We measure **Risk-Adjusted Turnaround Efficiency**:

| Metric | Baseline Today | Prototype Target | Enforcement in Code |
| --- | --- | --- | --- |
| Turnaround SLA | `30–90 days` | `< 3 hours` (180 min) | `TARGET_SLA_MINUTES = 180`; queue halt cap `sla_max_total_halt_rate = 0.22` |
| Officer Throughput | `8–12 files/officer/year` | `400+ files/officer/year` (via auto-pass below EL crossover) | `AUTO_PASS_ELIGIBLE` when $\delta \cdot \text{EL} \le C_{\text{esc}}$ |
| Ticket Size | Rs 1.05L – Rs 2.75L | Rs 1.05L – Rs 2.75L | Hard gate in `P0` (`MIN_TICKET_INR = 105_000`, `MAX_TICKET_INR = 275_000`) |
| Unit Cost / File | Manual branch ops | `< Rs 5,000` per file | `MAX_BUDGET_PER_FILE_INR = 5_000` (`Rs 450` auto, `Rs 1,650` halted) |
| Adverse Ownership | Human sign-off | 100% named human owner | `HumanOwner` required at `P0` and bound to every `FAIL` / `HALT` |

---

## 2. 27-Agent Workforce Mapped to `P0..P7` Gates

The assignment's 7 gated underwriting phases (`P0..P7`) map directly to our prototype gates. In the 3-day prototype, **8 core deterministic/stubbed components run live** while the remaining specialist roles are **stubbed or cut** (defended in [docs/05_budget_and_cut_list.md](05_budget_and_cut_list.md)):

| Phase (Brief Name -> Prototype Enum) | Planned Agents (27 Total) | Prototype Status | Gate Exit Condition |
| --- | --- | --- | --- |
| **P0 Intake** (`P0_INTAKE_AND_CONSENT`) | 1. Case Assembler, 2. Consent Validator, 3. Ticket Bounds Guard, 4. Doc Completeness Checker | **Live** (`P0` + `P1`) | Active consent + ticket in `[1.05L, 2.75L]` + named officer |
| **P1 Eligibility** (`P1_EXTRACTION_PROVENANCE`) | 5. OCR Passbook Extractor, 6. OCR Invoice/EC Extractor, 7. Unit Normalizer, 8. Injection/Blur Guard | **Live** (`P1` schema + stub OCR) | Clean docs (`blur <= 0.65`, `conf >= 0.75`), 6-field whitelist |
| **P2 Identity & Land** (`P2_KYC_AND_LAND_TITLE`) | 9. KYC Verifier, 10. Promoter Dedupe, 11. EC Title Continuity Agent, 12. Lien/Mutation Check | **Live** (`P2` + `LAND_EC` stub) | `kyc_verified=True`, no lien, title gap `< 5y` |
| **P3 Bureau & Valuation** (`P3_BUREAU_AND_EXTERNAL`) | 13. Bureau Puller, 14. Litigation/Sanction Check, 15. Panel Valuer Stub, 16. Guidance Rate Fetcher | **Live** (`P3` stubs + outage guard) | All sources `UP`, bureau `<= 90d`, no write-off, `DPD < 90` |
| **P4 Disagreement & Appraisal** (`P4` & `P5`) | 17. Debt Reconciler, 18. Valuation Reconciler, 19. Cashflow/DSCR Agent, 20. Subsidy Cap Agent | **Live** (`P4` + `P5`) | Precedence rules resolved; `DSCR >= 1.0`, `cover >= 1.0`, within cap |
| **P5 Credit Risk** (`P6_RISK_AND_HALT_ECONOMICS`) | 21. Thin-File PD Agent, 22. LGD Haircut Agent, 23. Pricing-vs-EL Agent, 24. Halt Crossover Agent | **Live** (`P6`) | `pricing_covers_el=True`; $\delta \cdot \text{EL} \le C_{\text{esc}}$ for auto-pass |
| **P6 Sanction** (`P7_CREDIT_MEMO_SIGNOFF`) | 25. Credit Memo Compiler, 26. Borrower Reason-Code Writer | **Live** (`P7` + outputs) | Memo + borrower-readable one-liner issued; human owns adverse |
| **P7 Servicing** (`P7` Conditions Precedent) | 27. Disbursement Covenant / Tranche-Release Verifier | **CP List Live** (post-sanction stub) | Stamped agreement, invoice, geotagged asset photo, e-NACH CPs |

---

## 3. Verified External Regulatory Constraints (Rule 10 Citations)

1. **RBI Collateral-Free Agricultural Loan Limit (`₹2.00 Lakh`)**
   - **Source:** Reserve Bank of India / PIB Press Release on Revision of Limit for Collateral-Free Agricultural Loans (`rbi.org.in` / `pib.gov.in`, effective **January 1, 2025**; **read 2026-12-14**).
   - **How it binds:** Within our `Rs 1.05L–2.75L` range, qualifying agricultural/allied loans up to **Rs 2.00 lakh** require waiver of land-mortgage collateral & margin under Priority Sector Lending (`P7` flags PSL/CGTMSE check for `<= Rs 2.00L`), whereas tickets **above Rs 2.00 lakh up to Rs 2.75 lakh** require full collateral cover or credit guarantee.
2. **Agriculture Infrastructure Fund (AIF) Subvention & CGTMSE Cover**
   - **Source:** Ministry of Agriculture & Farmers Welfare official AIF portal ([agriinfra.dac.gov.in](https://agriinfra.dac.gov.in/); **read 2026-12-14**).
   - **How it binds:** Eligible post-harvest and community agri-infra projects up to ₹2 crore receive **3% p.a. interest subvention** (max 7 years, suspended during NPA periods) and **CGTMSE credit guarantee coverage** with government-reimbursed guarantee fees.
3. **Capital Subsidy Caps (`scheme_cap_pct`, `scheme_cap_abs_inr`)**
   - **Source:** Parameterized per-scheme synthetic test assumptions (`25%` / `Rs 60,000` in `sample_cases.py`, not cited from memory as a universal statutory cap).
