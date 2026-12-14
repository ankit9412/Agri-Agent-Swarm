# 02 — Determinism Line & Adversarial / Injection Immunity

## 1. The Determinism Line

In this architecture, **LLMs, OCR engines, and document extractors are untrusted sensors, never decision makers**.

| Layer | Allowed Responsibilities | Strictly Forbidden |
| --- | --- | --- |
| **Untrusted Extraction (`P1` inputs)** | Emit `ExtractedField` with `value`, `unit`, `raw_text`, and mandatory `Provenance` (`doc_id`, `page`, `line_span`, `confidence`, `model_version`) | Computing DSCR, cover, PD/LGD/EL, subsidy caps; emitting `APPROVE`/`REJECT`/`HALT`; overriding rules |
| **Deterministic Engine (`src/deterministic.py`, `src/disagreements.py`, `src/gates.py`)** | Whitelist filtering, unit normalization, precedence rules, financial & risk math, gate transitions, named-human assignment | Calling an LLM to weigh conflicting facts ("supervisor decides") or interpret free text |

## 2. How Prompt-Injection Immunity Works Structurally

Regex scanning (`scan_for_prompt_injection`) is **only for security audit logging** (`injection_alerts`). Even if an attacker invents phrasing that bypasses every regex, the system remains immune by construction:

1. **Schema Whitelist (`ALLOWED_EXTRACTED_FIELDS`)**: `P1` accepts only 6 typed fields (`gross_farm_income_inr`, `farm_opex_inr`, `verified_allied_income_inr`, `household_living_expense_inr`, `statement_monthly_emi_inr`, `kyc_verified`). Any injected keys such as `"decision": "APPROVE"` or `"dscr_override": 9.9` are dropped and logged as `INJECTION_SCHEMA_VIOLATION`.
2. **Free Text Never Reaches Decision Logic**: `DocumentArtifact.raw_ocr_text` and `LoanApplication.notes` are never read by `P2..P7`.
3. **Provenance & Bounds Enforcement**: Every numeric field is parsed as `float`, unit-checked (`INR` vs `LAKH`), and confidence-checked (`>= 0.75`).
4. **External Stubs Are Independent**: Bureau DPD/scores, guidance values, and EC title chains come from separate structured stubs (`P2`/`P3`), never from borrower-submitted OCR prose.

## 3. Consent Withdrawal & Data Minimization

- Consent is checked at `P0` and **before every phase boundary** `P1..P7`.
- If the borrower withdraws consent after `P2` (`withdraw_consent_after_phase == P2_KYC_AND_LAND_TITLE`):
  - `P0..P2` are recorded in `executed_phases`.
  - `P3..P7` **never execute**.
  - `BUREAU_PULL_STUB` and `VALUATION_STUB` are **never called** (verified via `external_calls_made`).
  - Terminal state is `HALTED_CONSENT_WITHDRAWN` with `credit_memo = None`.
