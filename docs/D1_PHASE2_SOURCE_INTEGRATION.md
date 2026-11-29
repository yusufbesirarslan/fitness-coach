# D1 Phase 2 source integration

This change prepares five distinct purpose projections and a finite source-only allowance installer. `POLICIES`, `PUBLISHED_TEXTS`, and `APPROVED_POLICY` remain empty/inactive. All existing endpoint holds remain. It does not activate AI or publish the proposed categories, quantities, recipients, models, or legal text as approved facts.

Native Coach, Pump and QR physical calls require original operation authority; a Pump `vision` projection cannot enable an unqualified legacy image path. Cross-feature nested calls still refuse. `PHYSICAL_FEATURES` remains accounting only. Coach food/image tools and QR nested nutrition/non-AI recipient boundaries need approved scope and composition before endpoint opening. Streaming, memory, comparisons, OCR and unsupported replacements remain closed.

The mobile change depends on the read-only `GET /api/v1/ai/actions/{coach|nutrition_generation|qr_menu}` receipt. It uses the authenticated owner and `Idempotency-Key` header, returning only contract version, feature and `UNKNOWN`, `PENDING`, or `TERMINAL`. It does not settle, expire, authorize, return protected results, or mutate balances. Missing, purged, foreign and historical unbound records remain indistinguishably `UNKNOWN`. Even an expired `RESERVED` row stays `PENDING` until existing settlement records a terminal state.

A terminal receipt allows the mobile client to reconcile a lost response without another AI POST; starting another action requires a separate explicit submission. An unknown receipt never authorizes a replacement key. Durable result redelivery is not introduced. Training/Pump retain their existing recovery contracts.

The generic allowance error envelope now exposes only customer feature/scope/reset metadata for exhaustion and feature-not-in-plan. Existing subscription authority, physical budgets, spend guards, transaction/lock ordering and historical grants remain unchanged.

Endpoint opening still requires approved exact contracts/EN/TR text and route facts, finite policy installation, signed eligibility owner qualification (13–17 AI remains pending), and scoped Coach/QR tool composition or an approved bounded tool-free scope. The decision package `axisai-d1-allowance-launch-closure-01/D1_ALLOWANCE_LAUNCH_DECISION.md` remains the policy decision authority. No deployment, migration execution, AWS mutation, merge or paid provider qualification is authorized by this source change.

## Legacy stranded action keys (#547 F1, 2026-11-29; no backend change)

Clients from 101119 onward persist one `{key, fingerprint}` per account and endpoint before dispatch. A refusal outside their release list, such as a pre-reservation 403 consent refusal, leaves that record behind. Any later, different input then answers "in progress" locally.

`UNKNOWN` cannot clear such a record: absent, purged, foreign, historical-unbound and not-yet-bound keys all read `UNKNOWN`. The authority that settles it is the ledger's owner-scoped key uniqueness. `reserve_dispatch_within` runs under the owner lock, and `uq_ai_usage_reservation_key` admits **at most one dispatch per (owner, key), ever**:

| Ledger row for the key | Same-key request with a new input |
|---|---|
| none (never bound, or purged after ≥ 90 days terminal) | one fresh admission, one unit, one dispatch |
| `RESERVED` (in flight or abandoned, receipt `PENDING`) | 409 `AI_ALLOWANCE_IDEMPOTENCY_CONFLICT`, before any provider work |
| terminal (receipt `TERMINAL`) | 409 `AI_ALLOWANCE_IDEMPOTENCY_CONFLICT` (same input: `AI_ALLOWANCE_RESERVATION_CONFLICT`) |

**Client rule (WS-B).** A persisted key whose owner-bound receipt is `UNKNOWN` is never released and never replaced by a new key. The next *explicit* user attempt reuses that key and rebinds the local fingerprint to the new input. On 409 the client keeps the key and re-reads the receipt: `PENDING` keeps waiting, `TERMINAL` reconciles and then reads the canonical saved plan. Receipt failure or 404 keeps the key, as today. There is no automatic send after a grant, and no time-based release.

The rule needs the ledger ON: with `AI_ALLOWANCE_LEDGER_ENABLED` off there is no receipt (404) and no key authority.

Tests: `tests/test_post_cqa_legacy_nutrition_recovery.py`.
