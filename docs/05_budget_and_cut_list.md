# 05 — 27-Agent Budget, Halving Cut List & "Never Cut" Check

## 1. Per-Agent Cost & Wall-Clock Budget (`< Rs 5,000` & `< 3 Hours`)

| Phase | Agent Group (27 Planned) | Prototype Status | Cost / File (Rs) | Wall Clock |
| --- | --- | --- | --- | --- |
| **P0 Intake** | `#1` Case Assembler, `#2` Consent Guard, `#3` Ticket Bounds, `#4` Doc Completeness | Live (`P0`) | Rs 10 | `< 1 sec` |
| **P1 Extraction** | `#5` Passbook OCR, `#6` EC/Invoice OCR, `#7` Unit Normalizer, `#8` Blur/Injection Guard | Live (`P1`, stub OCR) | Rs 120 | `~2 min` (live OCR) |
| **P2 Identity & Land** | `#9` KYC Verifier, `#10` Promoter Dedupe, `#11` EC Continuity, `#12` Lien Check | Live (`P2`, EC stub; `#10` cut) | Rs 90 | `~2 min` |
| **P3 Bureau & Val** | `#13` Bureau Pull, `#14` Litigation Scrape, `#15` Panel Valuer, `#16` Guidance Rate | Live (`P3` stubs; `#14` cut) | Rs 220 (`140 + 80`) | `~3 min` |
| **P4 Appraisal** | `#17` Debt Reconciler, `#18` Val Reconciler, `#19` DSCR/Cashflow, `#20` Subsidy Cap | Live (`P4` + `P5`) | Rs 5 | `< 1 sec` |
| **P5 Credit Risk** | `#21` Thin-File PD, `#22` LGD Haircut, `#23` Pricing-vs-EL, `#24` Halt Crossover | Live (`P6`) | Rs 5 | `< 1 sec` |
| **P6–P7 Memo & CPs** | `#25` Memo Compiler, `#26` Borrower Reason-Code, `#27` Servicing CP Verifier | Live (`P7` + CPs) | Rs 0 | `< 1 sec` |
| **Human Escalation** | Named Credit Officer Review (triggered ONLY when $\delta \cdot \text{EL} > C_{\text{esc}}$ or hard flag) | Live assignment | Rs 1,200 (on ~22% files) | `~45–120 min` |
| **Total** | **Auto Happy Path / Blended / Max Escalated** | **All `< Rs 5,000`** | **Rs 450 / Rs 714 / Rs 1,650** | **`~7 min` auto / `< 2.2h` halted** |

---

## 2. When the Budget Halves: Priority-Ordered Cut List

If the per-file budget ceiling halves (**Rs 5,000 -> Rs 2,500**, or even **Rs 1,650 -> Rs 825**), cut in strict reverse ROI order:

1. **Cut #1 — Secondary LLM Narrative / Debate Agents (`"supervisor"`):** Cut first. Saves token cost and latency; deterministic precedence rules in `src/disagreements.py` replace them with zero loss in auditability.
2. **Cut #2 — Litigation / High-Court Scrape (`#14`) & Promoter Cross-Registry (`#10`):** Expensive external scrapers with high false-positive noise on rural names at `Rs 1.05L–2.75L` ticket size.
3. **Cut #3 — Paid Panel Field Valuer (`#15`) for Tickets `<= Rs 2.00 Lakh`:** Under RBI's PSL mandate (effective Jan 1, 2025, `rbi.org.in`, read `2026-12-14`), agricultural loans up to `Rs 2.00 lakh` waive collateral security; rely on free/cheap state guidance rate + equipment invoice (`Rs 80` saved per file).
4. **Cut #4 — Automated Escalation to Officer on Low-EL Borderline Files:** Raise halt crossover strictly using `C_esc / delta` (`Rs 1,714.29` -> higher if review cost rises) and use phone-verification checklist instead of Rs 1,200 full field re-appraisal.
5. **Cut #5 — Multi-Page VLM OCR on Full 6-Month Statements:** Parse only structured AA JSON / summary inflow-outflow pages (`Rs 120 -> Rs 40`).

### The ONE Check We NEVER Cut (and Why)
**`P2` Land Title / Encumbrance Certificate (EC) + Active Lien & Consent/KYC Verification (`Rs 90`)** is **never cut**, even if the budget drops by 80%:
- **Why:** Cashflow projections (`DSCR`) and borrower affidavits are useless if the underlying agri parcel already carries a prior registered charge, has a broken ownership chain (`>= 5-year` gap), or belongs to a non-consented/impersonated applicant. An unverified lien causes near-100% LGD (`LGD -> 0.95`) and legal recovery failure — wiping out the margin of 10+ good Rs `1.5L` loans in a single default.
