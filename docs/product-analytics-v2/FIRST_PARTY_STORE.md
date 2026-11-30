# First-party analytics store: Phase 1 (INACTIVE)

**Authority:** founder Phase 1 GO, #547 c7284587020 (F1–F7). The architecture contract is in `~/outputs/axisai-first-party-analytics-architecture-20261130/`. PostHog is **superseded** as the intended personal-data destination. Its source is kept, inactive and unreachable at runtime.

**State:**
- Capture is OFF: `FITX_PRODUCT_ANALYTICS_ENABLED` defaults to 0, `MODEL_L_AVAILABLE` is False, and the allowlist and notice are empty.
- `longitudinal.ACCEPTED` and `settings.BACKUP_EXPIRY` are both None, so even with the flag ON every capture refuses.
- There is no reporting surface (Phase 2) and no activation (Phase 4, separate GO).

## 1. What exists

| Piece | Where |
|---|---|
| Event store table `product_analytics_event` (subject, event_id, model `c`/`l`, generation, name, variant, source, occurred_at, persisted_at). Unique `(subject, event_id)`. CHECKs: model, source, `l ⇒ server`, `generation >= 0`. Indexes on `occurred_at` and `(name, occurred_at)`. **No user id, account id or other direct identifier, no JSON and no free text.** | migration `d879a3276c53` (child of `c4f8a2d61e93`, expand-only, empty, downgrade refuses rows); `app/models.py` |
| Access-audit table `product_analytics_admin_access`: `at`, fixed `admin_label`, `session_ref` (16 hex), closed `action`, `subject_ref` (keyed 16-hex hash, `journey_view` only), `range_days` 1–400 | same migration |
| The only writer of both tables: `FirstPartySink`, `erase_subject`, `expire_events`, `owed_vendor_erasures`, `record_admin_access` (contract only, never called at runtime) | `app/services/product_analytics/store.py` |
| Destination code constant `settings.DESTINATION = "first_party"`. `settings.POSTHOG` exists only for tests of the inactive adapter. | `settings.py` |
| Restore quarantine (§5) | `restore.py`; `flask product-analytics-restore-quarantine --confirm restored-database` |

## 2. Persistence: atomic outbox → store

`pipeline.run_pass()` is called by the worker task and the CLI, always without a transport. It runs `_first_party_pass`:
1. `retention.cleanup`, which runs always.
2. The owed-vendor-erasure check.
3. The capture gate.
4. `dispatch.dispatch_once(store.FirstPartySink())`.

The fencing loop is unchanged. It covers:
- exposure marker (transaction A);
- lock order preference → consent → outbox `FOR UPDATE SKIP LOCKED`;
- generation and subject match;
- a fresh `model_l.decide`;
- C/L exclusivity;
- exposure committed;
- the 48 h age limit.

The only new step is the hand-off. `FirstPartySink.deliver` runs **inside transaction B**, so the caller's single commit persists both the event and the outbox deletion, or neither. For each delivered `(outbox_row, model)` it does three things:
1. Re-validates the row against the closed catalog (`valid_properties`). It also checks: L rows are server-only, generation ≥ 0, identity is ≤ 36 characters, variant is ≤ 96 characters.
2. Inserts the row:
   ```
   INSERT … SELECT … WHERE NOT EXISTS (receipt for subject)
   ON CONFLICT (subject, event_id) DO NOTHING
   ```
3. Deletes the outbox row.

| Outcome | Count | Stored row |
|---|---|---|
| New | `sent` | inserted |
| Same identity, same `(model, name, variant, source)` | `duplicate` | first row kept |
| Same identity, different content | `conflict` (error log) | **first row kept, never replaced** |
| Subject has an erasure receipt (retired) | `refused_retired` | nothing |
| Catalog or invariant violation | `rejected` (error log) | nothing |

Failure handling:
- A database error inside B rolls back both tables. The pass stops with `aborted_before_send`, and the outbox row is kept unchanged with **no attempt counted** (review P3-1). Nothing left the database, so the row is retried on the next pass, bounded by the 48 h outbox ceiling.
- Any other error propagates with the same rollback.
- The sink does no network I/O and takes no parent lock (no FK).

## 3. Privacy lifecycle: synchronous local erasure

The founder decided the lifecycle in F3. `consent._retire_subject` is shared by every retirement:
- Model C withdrawal, rotation and account deletion;
- Model L objection, rotation and account deletion;
- the restore quarantine.

It runs under the owner's row lock in the caller's transaction:
1. `store.erase_subject(subject)` deletes the subject's stored history.
2. A **terminal receipt** is written at once:
   - `verified` / `local_deleted` when rows were deleted or exposure was committed;
   - otherwise `not_required` / `never_exposed`.

   The reasons stay `withdrawn | account_deleted | rotated`, so no CHECK is widened.
3. The receipt fences the store: no row can ever be inserted for that subject again.

An **existing** receipt is never rewritten. A vendor erasure still owed from before the pivot (`pending` / `materialized` / `requested`) is preserved, never settled locally. Any such job halts first-party capture (`capture=halted_vendor_erasure_owed`, error `event=vendor_erasure_owed`) until it has a verified disposition.

**Precondition (P-1):** the pivot assumes no subject was ever exposed to PostHog. FD-14 records that no data was sent and no vendor configuration exists. Before activation, the operator must read back zero non-terminal erasure rows and zero `vendor_exposed_at` values (Phase 4 checklist).

Everything else is unchanged:
- account-level objection outranks every grant;
- notice before capture;
- no retroactive capture;
- Model C grant and withdrawal;
- C/L exclusivity;
- forward-only fresh subjects;
- generation fences;
- fail-closed `decide`;
- account purge order (preference, then consent).

## 4. Retention

| Bound | Value | Source |
|---|---|---|
| Model C capture gate | `first_party_bounded`: rotation + 1 d backdate + 2 d cleanup margin + **verified** `BACKUP_EXPIRY` ≤ 90 d | `settings` |
| Model L capture | `l_raw_retention_days_first_party`: effective L subject ceiling (60 d until `ACCEPTED`) + 1 d + 2 d + `BACKUP_EXPIRY` | emit and dispatch both use `l_capture_retention_days` |
| `BACKUP_EXPIRY` | **None**: unverified, so every capture refuses | code constant, bound only with read-back evidence |
| Event-age backstop | L: effective L ceiling + 3 d (63 d today). C: min(rotation + 3 d, 90 d), or 90 d without a rotation | `settings.event_age_limits` → `store.expire_events` (batches of 5,000, own commits, ≤ 20 batches per model per pass). On PostgreSQL it uses `FOR UPDATE SKIP LOCKED`, so it never waits on or deadlocks with a retirement (P3-2). It also runs when another cleanup step failed (P3-5). |
| Rotation | deletes the retired subject's history (F3) | `preference.rotate_due`, Model C rotation |

`worker._product_analytics_wanted` is now always True. The pass is enqueued every 60 s, flag ON or OFF, so the flag never stretches retention.

The one-year longitudinal target is preserved as the intended future configuration (`longitudinal.py`, RETENTION.md §4b). D365 is **not** guaranteed: cohorts disappear when their subjects rotate.

## 5. Restore safety (F4)

The quarantine is `restore.quarantine_restored_database(confirm="restored-database")`. It is refused while the flag is ON or without the exact confirmation. In ONE transaction, in lock order:
1. Every live L subject is retired: history and unsent rows deleted, terminal receipt, generation + 1.
2. **Every restored L notice record is cleared**, so `decide` refuses until a notice is recorded again after the restore.
3. Every restored C grant is withdrawn, with no automatic re-grant.
4. All outbox and event rows are deleted.
5. Existing receipts are kept.

Result: capture and reporting stay closed. Restored history is gone, restored outbox rows cannot be replayed (generation and receipt fences), and a lost post-snapshot objection never becomes permission by itself.

**Residual:** reopening still needs the separate reconciliation and GO. The procedure and the backup-policy dependency are in docs/BACKUP_RESTORE_REDELETION_RUNBOOK.md §9.

## 6. Destination isolation (no egress)

Tests in `tests/test_first_party_analytics_phase1.py` prove:
- `run_pass()` with complete PostHog config present never calls `posthog_transport.build`, `configured_transport`, `process_erasures_once`, `socket.create_connection` or `socket.socket.connect`;
- capture needs no vendor credentials;
- runtime entry points never inject a transport (AST);
- `_first_party_pass` references no vendor symbol (AST);
- `store.py` has no network import.

The vendor suites (`test_product_analytics_v2*`, `test_final_binding_model_l_wiring*`, `test_consolidated_delta_model_l_longitudinal`) select `settings.POSTHOG` with an autouse fixture. They qualify the inactive adapter only.

## 7. Tests

- `tests/test_first_party_analytics_phase1.py` (SQLite) covers persistence, fail-closed behaviour, lifecycle, retention, restore, isolation and the audit contract.
- `tests/test_first_party_analytics_phase1_pg.py` (PG16/PG18, both CI PG lists) covers every retirement against an in-flight persist in **both** orders: objection, withdrawal, account purge and rotation. It also covers backstop ↔ persist, a concurrent duplicate pass, repeated mixed races with no deadlock, restore and migration on PostgreSQL.
