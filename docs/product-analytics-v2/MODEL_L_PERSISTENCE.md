# Model L persistence (INACTIVE)

Authority: the founder direction on #547, "Model L persistence migration", approved in principle for the inactive final legal delta chain. This is source preparation and isolated synthetic migration qualification only. No production or shared-staging migration was executed. Capture stays OFF. No notice, event allowlist, PostHog call or runtime activation is bound.

## What exists

| Piece | Where |
|---|---|
| Migration | `migrations/versions/47742cf2ff11_product_analytics_preference.py` (parent `f14209ba73c6`, single head) |
| Model | `app.models.ProductAnalyticsPreference` (`product_analytics_preference`) |
| Store | `app/services/product_analytics/preference.py` (the only importer of `model_l`; nothing imports the store) |
| Rule | `app/services/product_analytics/model_l.py` `decide` (unchanged order) |

## Schema

One row per owner, all columns nullable except as noted:

| Column | Type and constraints | Meaning |
|---|---|---|
| `user_id` | PK, FK `user.id` ON DELETE CASCADE | The owner. |
| `objected_at` | DateTime | Non-NULL means the owner has objected (opted out). |
| `objection_cleared_at` | DateTime | The last time the objection was lifted. |
| `notice_version` | String(40) | The Model L notice recorded for this owner. |
| `notice_effective_at` | DateTime | When that notice took effect. The `ck_..._notice` CHECK requires this and `notice_version` to be both set or both NULL. |
| `revision` | Integer, NOT NULL, ≥ 1 | Compare-and-set counter. |
| `updated_at` | DateTime, NOT NULL | Last write. |

It does not reuse `product_analytics_consent`. That table is Model C's opt-in authority: `status` NOT NULL `granted|withdrawn`, a per-generation subject, and a withdrawal that bumps the generation and queues erasure. Recording an objection there would mean creating a row for owners who never opted in, which Model C already reads as `withdrawn` (a visible change to the Model C view). It would also tie objection to generation and erasure semantics. The new table sits in the same analytics authority package and is not a second consent system: it never grants anything and never touches a Model C row.

## Semantics

- **Missing state.** No row means nothing has been recorded. `owner_state` reports "not objected, no effective notice", so `decide` refuses with `notice_not_effective` (or `closed` before that). Reads create no rows. Nothing infers consent, enrollment or a Model C grant.
- **Objection.**
  - It is account-level and keyed by owner only. That makes it hold across sessions and devices, with no device key.
  - It outranks every grant, Model C included.
  - Repeating it keeps the first instant.
  - Lifting it is prospective: `owner_state` reports the later of the notice and lift instants, so events from the objection period stay refused (`before_notice`).
- **Notice.**
  - Only the exact approved `MODEL_L_NOTICE_VERSION` can be recorded. That constant is None in source, so every write currently refuses with `NoticeNotApproved`.
  - Recording the same version again is idempotent and keeps the first instant.
  - A new approved version supersedes the old one. It takes effect only from its own recording instant, never retroactively.
  - Recording a notice never lifts an objection.
- **Concurrency.**
  - Every write takes the owner's row lock (`FOR UPDATE`).
  - A racing first insert re-locks the winner's row and decides again.
  - `expected_revision` makes a write compare-and-set (a missing row counts as revision 0). A stale write raises `PreferenceConflict(current_revision)`.
  - Lock order for future wiring: preference row (read lock), then the Model C consent row, then the outbox.
- **Erasure.** The owner FK cascades, and `_purge_user` also deletes the row explicitly (it is in `_USER_CHILD_MODELS`). "Erasure pending" is not stored here: `owner_state(user_id, erasure_pending=…)` requires the caller to supply it, with no default.
- **Fail closed.** An unreadable store makes `owner_state` return None, which `decide` turns into `owner_state_unknown`.

## Data migration behaviour

- The upgrade creates one empty table, or verifies an existing one on create_all-first boots. The verifier checks the exact column set and nullability, the `notice_version` length, the PK, both CHECK names and the CASCADE FK, and refuses on any mismatch. It does not compare every column type.
- There is no backfill. No existing grant or opt-out is read or rewritten.
- The downgrade takes `ACCESS EXCLUSIVE` on PostgreSQL and refuses if any row exists, because an objection must never be lost.
- Expand/contract gate: `expand`, PASS (76 revisions). The R6 forward chain now ends at `47742cf2ff11`.

## Qualification

- `tests/test_final_delta_model_l_persistence.py` (27, SQLite):
  - revision identity and single head;
  - populated upgrade with no backfill;
  - constraints and owner FK;
  - drift refusal;
  - lossy-downgrade refusal, then downgrade/upgrade round trip;
  - missing state; fail closed;
  - objection persistence, idempotence and precedence over Model C;
  - prospective lift;
  - notice version binding and supersession;
  - compare-and-set; rollback;
  - owner isolation; account erasure;
  - Model C byte-compatibility both ways;
  - AST gates (no runtime importer, no network/flag/request channel); capture OFF.
- `tests/test_final_delta_model_l_persistence_pg.py` (7, PostgreSQL, in both CI PG lists):
  - a write blocked on the real row lock;
  - exactly one compare-and-set winner;
  - a racing first insert;
  - cross-account isolation under a held lock;
  - real FK cascade plus `_purge_user`;
  - Model C on PostgreSQL;
  - populated upgrade, constraint check, lossy-downgrade refusal and round trip.
- Mutation-checked (M12–M21).

## Final authority binding S2–S5 (source only, CLOSED; #547 c7271303104 F5/F6)

Done in source, all unreachable while `model_l.MODEL_L_AVAILABLE` is False:

- **S2 subject lifecycle:** migration `c4f8a2d61e93` (child of `47742cf2ff11`, expand-only, single head, 77 revisions). It adds `subject` (random UUIDv4), `subject_issued_at`, `vendor_exposed_at` and `generation` (NOT NULL, server default 0), plus a non-unique `subject` index. No backfill. The downgrade refuses any lifecycle state. The expand gate admits no unique or CHECK constraint, so the invariants are code-owned by `preference`: issued implies subject, exposed implies issued, generation ≥ 0. `47742cf2ff11`'s create_all-first verifier accepts exactly this delta by name.
- **S3 erasure:** a live subject has `subject_issued_at` set. A retired one keeps `subject` with `subject_issued_at` NULL.
  - `retire_subject` purges the owner's unsent L rows, records the vendor-erasure job through Model C's own `consent._retire_subject` (`pending` if exposed, otherwise settled `not_required`) and bumps `generation`.
  - It runs on objection (reason `withdrawn`, Model C's closed vocabulary; an `objected` label would widen the erasure CHECK and is NOT done), on rotation at ≤ 60 days (`preference.L_SUBJECT_MAX_AGE`, enforced even over a longer Model C setting and while L is closed again) and on account deletion (`_purge_user`, preference before consent).
  - `subject_erasure_pending` is the store's fact. A retired subject whose job is non-terminal or missing is pending, and a read failure makes `owner_state` return None (fail closed).
  - A new subject is minted only by an ELIGIBLE emission after that erasure is terminal. At most one owner erasure is outstanding, and every earlier one (including earlier rotations) is terminal.
  - Receipts whose subject a preference row still holds are never purged.
  - A lift is forward-only: `objection_cleared_at` bounds `notice_effective_at`, and the old subject is never reused.
  - F01 withdrawal has no Model L effect (not declared cleared; L stays closed pending D4).
- **S4 owner Settings:** `app/blueprints/mobile_analytics_preference.py`.
  - `GET /api/v1/settings/product-analytics`.
  - `PUT …/objection` `{objected, expected_revision}`; a stale revision answers 409 `ANALYTICS_PREFERENCE_CONFLICT` with `error.current_revision`.
  - `POST …/notice-displayed` `{notice_version}`; anything but the exact approved version answers 422.
  - All routes 404 before auth unless L is available with an approved notice. They are health-boundary safe, owner-scoped, and never expose a subject or erasure state.
- **S5 wiring:**
  - `emit.emit_authoritative` keeps Model C unchanged. It calls `model_l.source_open` (pure; no DB read while closed), then under the preference row lock `decide(…, properties=)` before staging. The allowlist is per exact enum variant (`MODEL_L_VARIANTS`, empty).
  - `dispatch.dispatch_once` locks preference → consent → outbox while L is available. It re-decides each L row at send time (objection, notice, erasure-pending, variant, retention) with a generation fence and committed L exposure. It skips owners whose preference row is busy, and while L is closed it issues no preference SQL.
  - `pipeline` passes `settings.l_raw_retention_days`: the 60-day L rotation + 1-day backdate + overdue alarm + 7-day margin.
  - Ingress stays Model C only: device variants never qualify.
- **Tests:**
  - `tests/test_final_binding_model_l_wiring.py`: migration, the closed source, and synthetic open precedence/erasure/rotation/dispatch/API.
  - `tests/test_final_binding_model_l_wiring_pg.py` (in both CI PG lists): the real lock order, a populated/zero-row migration, lossy-downgrade refusal and a round trip.

## Activation (not done; each step is approval-bound)

1. **S6, HOLD:** bind the exact notice version and digest, `MODEL_L_EVENTS`, `MODEL_L_VARIANTS` and `ORDINARY` (B-5, B-6). This needs D4 per variant (including Apple), the E1/G2 facts that fill the notice, B-8 hard ≤ 90-day deletion including copies and lag, and filled notice/event approval. `MODEL_L_AVAILABLE` stays False even then.
2. Close the vendor and retention evidence (B-8, G2/G3/G5/G7). By founder order c7272436751: PostHog is retained and the standard DPA is selected (execution not evidenced). PostHog **declined the KVKK SS-2**, so the Art. 9 transfer mechanism is **unresolved** and is the exact remaining activation blocker, together with D4 and a verified B-8 bound. Vendor-reported retention is evidence only. See `ACTIVATION_HANDOFF.md` and `MODEL_L_PRIVACY_TERMS_CANDIDATE.md`.
3. Run the production migrations (`47742cf2ff11`, `c4f8a2d61e93`) in an authorized window.
4. Flip `MODEL_L_AVAILABLE` and the capture flag only under the separate activation GO.
