# ONE-PAGER: Agri-Infrastructure Underwriting Swarm (Next Week vs Delete)

**Mandate:** Underwrite **Rs 1.05L – Rs 2.75L** agri-infra loans in **`< 3 hours`** at **`< Rs 5,000/file`** (currently blended **Rs 714/file**), with **zero autonomous adverse decisions** (a named officer owns every halt/reject).

## Core Thesis
Keep LLMs strictly behind the **Extraction & Provenance Line** (`P1`). Let deterministic Python execute **`P0..P7` gates**, **precedence rules**, **thin-history Beta-Binomial PD/LGD/EL**, and **economic halt-crossover math** ($\delta \cdot \text{EL} > C_{\text{esc}} = \text{Rs } 1,200 / 0.70 = \text{Rs } 1,714.29$).

---

## What to Build Next Week (High-ROI Production Path)
1. **Consent Ledger & Post-`P2` Purge Hook**: Wire live OTP/AA consent webhooks into the `P0..P7` phase boundary guard so consent withdrawal immediately halts bureau pulls and purges ephemeral OCR buffers.
2. **Account Aggregator (AA) + State Bhulekh Adapters**: Replace `BureauReportStub` and `LandTitleRecord` adapters behind the exact typed schemas in `src/models.py`—zero changes needed in `P4..P6`.
3. **Vernacular OCR Extraction Benchmark (50 Files)**: Benchmark extraction confidence (`>= 0.75`), unit-scale normalization (`INR` vs `LAKH`), and `blur_score` thresholds so false halts stay under the **`10.0%` tolerable false-halt ceiling**.
4. **Officer Escalation Workbench (Thin Queue)**: Route `HALT_HUMAN_REVIEW` and `ADVERSE_REJECT_PENDING_HUMAN` payloads (already containing `DisagreementRecord`s with both facts, sources, dates, and rules) to the named officer with a 180-minute countdown.

## What to Delete (Do NOT Carry Into Week 2)
1. **Delete Any "LLM Supervisor" / Debate Agent**: Never let an LLM arbitrate Bureau vs Bank Statement or Valuation vs Guidance conflicts. Deterministic precedence rules (`src/disagreements.py`) are faster, cheaper, auditable, and immune to prompt injection.
2. **Delete Complex ML Risk Models Until `N >= 2,000` Defaults**: On `~200` historical files, complex tree/neural models only overfit noise. Keep Beta-Binomial shrinkage + monotonic rules until portfolio volume justifies refitting.
3. **Delete Unbounded Document Ingestion**: Do not accept arbitrary free-form PDFs into reasoning prompts. Restrict `P1` to the 3 required doc types (`KYC`, `BANK_STATEMENT`, `LAND_EC`) and the 6-field schema whitelist (`ALLOWED_EXTRACTED_FIELDS`).
4. **Delete Blanket Halts on Low-Risk Files**: Halting a clean Rs 1.05L file (`EL = Rs 525`) wastes Rs 1,200 in officer cost to save at most Rs 367.50. Enforce the `Rs 1,714.29` EL crossover strictly.
