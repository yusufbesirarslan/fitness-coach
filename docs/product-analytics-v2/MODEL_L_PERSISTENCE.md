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

## Activation (not done; each step is approval-bound)

1. Bind the exact notice, event allowlist and ordinary classification (B-5, B-6).
2. Settle the Model L subject design and the erasure-pending source.
3. Wire `decide` and `owner_state` into emit, ingress and dispatch.
4. Add a Settings objection API and mobile control.
5. Close the vendor and retention evidence (B-8).
6. Run the production migration in an authorized window.
