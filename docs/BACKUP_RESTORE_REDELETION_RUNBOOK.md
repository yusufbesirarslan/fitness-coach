# Backup, restore and re-deletion of deleted accounts

Task `AXISAI-V1-DELETION-AUDIT-LEGAL-HOLD-SOURCE-CLOSURE-20261114`.

**Status: `RESTORE_REDELETION=HOLD`.** This document states the procedure
that would be followed and names the piece that does not exist yet. It is not
an accepted recovery mechanism until section 2 is closed and the procedure has
been rehearsed on a restored copy. Nothing here has been executed.

## 1. Confirmed facts (from existing receipts, not re-read for this task)

- RDS `database-1-dr`: automated backups with point-in-time recovery, 7 days.
- Three encrypted manual pre-deploy snapshots, founder-owned, no automatic
  deletion. Review dates 2026-11-17 and 2026-11-19. One EBS snapshot, review
  2026-11-19.
- Application log group `/axisai/app`: 30 days by configuration; live value
  not read.
- This task modifies or deletes no backup, snapshot or log setting.

## 2. Why a restore is a deletion problem, and what is missing

A restore to a point T brings back every account deleted after T, and removes
every tombstone, destruction record and legal hold written after T. The
restored rows look like ordinary live accounts.

To re-delete them, something outside the database must say which accounts
were deleted after T. Today:

| Source | Survives a restore? | Names the account? |
|---|---|---|
| `account_deletion_record` rows | No (same database) | By fingerprint |
| `deleted_identity_tombstone` rows | No (same database) | By fingerprint |
| Log line `account_deletion_audit event=recorded` | Yes, for 30 days | No. Operation reference, time, MAC |
| Log line `account_deletion event=completed` | Yes, for 30 days | No |
| Cognito user pool | Yes | Indirectly, see section 4 |
| `account-deletion-audit-export` output kept off the database | Yes, if someone takes and stores it | By fingerprint |

The last row is the minimum independent durable source. **It does not exist
yet**: no schedule, no storage location, no access rule, and creating storage
needs separate approval. A manual snapshot can also be older than the 30-day
log. Therefore `RESTORE_REDELETION=HOLD`.

Smallest closure (needs founder approval, not done here): take the export on
a fixed schedule and after every deletion batch, store it encrypted outside
RDS and outside the snapshot set, keep it as long as the oldest retained
snapshot plus the record's own three years, and rehearse section 3 once.

## 3. Procedure after any restore (snapshot or point-in-time)

Keep the application closed to users until step 6 is done.

1. **Record the restore point T** (snapshot creation time or PITR target) and
   who authorized the restore.
2. **Re-place legal holds first.** Holds placed after T are gone. The
   controller re-creates each one from the matter register
   (`flask health-legal-hold-add`) before any deletion step. A hold released
   after T is active again in the restored data; release it again only on the
   controller's instruction.
3. **Identify deletions after T.**
   - With an export (section 2): feed every export line with
     `completed_at >= T` to `flask account-deletion-reconcile` (stdin). It
     verifies each line's MAC, prints the local accounts that exist again
     (`user_id`, `username`, `legal_hold`) and deletes nothing. Feed the
     export from a file; do not paste it into a logged session.
   - Without an export: count `account_deletion_audit event=recorded` log
     lines after T. That gives the number of lost deletions and their
     operation references, not the accounts. Use section 4 for candidates. If
     T is older than the log retention, the number is unknown: stop and
     escalate to the founder; do not reopen on a guess.
4. **Review the list.** Two people. Any account with `legal_hold: true` is
   not deleted; it goes to the controller.
5. **Re-delete** each confirmed account with the operator path:
   `flask cleanup-test-users --username <username>` first WITHOUT `--yes`:
   the match is case-insensitive, so confirm the dry run lists exactly the one
   reviewed user id. Then repeat with `--yes`. It refuses a
   held account, purges in one transaction and writes a new
   `operator_cleanup` destruction record. Media was already released by the
   original deletion; whether the bucket keeps old object versions is
   unverified.
6. **Check.** `flask account-deletion-audit-verify` must exit 0. Run
   `account-deletion-reconcile` again: it must print nothing. Take a fresh
   export. Only then reopen.
7. **File the evidence**: T, the export or log extract used, the reviewed
   list, the commands run, the verify output. The export lines for the
   original deletions remain the record of those operations; they are not
   re-inserted into the database.

## 4. Cognito comparison: candidates, not proof

A restored local account whose Cognito subject no longer exists in the user
pool is a **candidate** for "deleted after T". It is not proof:

- an incomplete deletion (identity deleted, local purge pending) looks the
  same and is a legitimate pending state the user can still finish;
- an identity can be missing for other reasons (administrative removal, a
  pool-side fault, an account created by seed or test tooling);
- an account whose first deletion attempt ended incomplete and was then put
  under a legal hold looks the same and must not be deleted;
- the reverse also fails: operator cleanup does not delete the Cognito user,
  so an operator-deleted account still has an identity and is not found this
  way.

So a missing Cognito user starts a review; it never authorizes a deletion
alone. It needs one corroboration: an export line, a matching count and time
window in the log, or the user's own deletion request on file. Listing the
user pool is an AWS read on production and needs its own authorization.

## 5. Keeping deleted accounts inactive during recovery

- A self-service-deleted account cannot sign in after a restore: its Cognito
  identity is gone. Its restored session rows are another matter. An access
  credential that had not expired at T is valid again in the restored
  database. The application therefore stays closed until step 5 has purged
  those accounts (the purge removes their sessions).
- The tombstone for a re-deleted account is written again by the purge only
  on the self-service path. Operator cleanup writes the destruction record
  but no tombstone; for an account whose identity is already gone at Cognito
  that is sufficient, because no login can present that subject.
- An operator-deleted account (identity still in Cognito) could sign in again
  after a restore. These are test accounts; step 3 with an export finds them.

## 6. Legal holds and destruction records across recovery

- Holds: restored to their state at T. Step 2 repairs them from the matter
  register before anything is deleted. The matter register is kept outside
  the application for this reason.
- Destruction records: rows after T are lost. Their off-database copy (the
  export, or the log line while it lasts) is the surviving evidence. New
  records are written for the re-deletions.
- Never restore over a database to "fix" a record: a restore loses more
  records than it recovers.

## 7. Snapshot expiry and reassessment

| Item | Owner | Date | Decision to record |
|---|---|---|---|
| Manual RDS snapshots (3) | Founder | 2026-11-17, 2026-11-19 | Keep with a new review date and reason, or delete. Either way written down |
| EBS snapshot (1) | Founder | 2026-11-19 | Same |
| PITR window | Automatic | 7 days rolling | None; deleted data ages out |

Rule proposed for founder adoption (not yet adopted): a manual snapshot has a
maximum age, set when it is taken, and is deleted at the first review after
its purpose (rollback of a specific release) has passed. Every snapshot kept
past that holds accounts that users have since deleted, and extends how far
back section 3 may have to reach. Until a maximum age is adopted,
`MANUAL_SNAPSHOT_DISPOSITION` is documented here but the retention limit
itself remains an open founder decision. No snapshot is deleted or modified
under this task.

## 8. Open items

1. Independent export: schedule, encrypted location, access, retention
   (section 2). Blocks `RESTORE_REDELETION`.
2. One rehearsal of section 3 on a restored copy.
3. Snapshot maximum age and the 11-17 / 11-19 review outcomes.
4. Whether the media bucket keeps non-current object versions.
5. Live log-group retention readback.

## 9. First-party product analytics after a restore (#547 c7284587020 F4)

Status: **prepared and tested on disposable local databases only.** Nothing has been executed on any AWS database or backup.

A restored database can hold analytics history, unsent outbox rows, live pseudonyms, Model L notice records and Model C grants that a later objection, withdrawal or account deletion had removed. Nothing restored is trusted.

1. Set `FITX_PRODUCT_ANALYTICS_ENABLED=0` in **both** web and worker (and keep any later reporting surface closed), then **stop the worker**.
   - The quarantine's own "refused while ON" check reads only the CLI process's configuration, so the operator must verify the web and worker settings.
   - Nothing durable marks the database as awaiting reconciliation. Running the quarantine at all is part of this procedure: an accepted P3 residual from the Phase 1 review.
   - The quarantine locks every preference and consent row in one transaction. Run it in the maintenance window, before users return. It can safely be rerun.
2. Run `flask product-analytics-restore-quarantine --confirm restored-database` **once**, before step 3 of section 3 reopens anything. In one transaction it:
   - retires every live Model L subject (history deleted, terminal receipt, generation + 1);
   - clears every restored Model L notice record;
   - withdraws every restored Model C grant;
   - deletes every outbox and stored event row.

   Existing receipts, including any owed pre-pivot vendor erasure, are kept. It prints counts only.
3. Run the account re-deletion procedure (section 3). A re-deleted account's retired subjects already have receipts.
4. **Reopening is a separate GO.** A lost post-snapshot objection or withdrawal cannot be recovered from the restored rows. After the quarantine:
   - Model L refuses until a notice is recorded again after the restore;
   - Model C refuses until the owner grants again.

   Whether a re-displayed notice is enough, or an out-of-database objection ledger is required, is the counsel residual (FD-6). Where reconciliation is impossible, capture stays closed.

**Backup-policy dependency (not decided, no AWS change made):** a finite all-copy retention bound for analytics, which is what `settings.BACKUP_EXPIRY` would carry, needs all of the following:
- (a) a human read-back of the actual RDS automated-backup / PITR retention and any replicas, since the 7 days in section 1 was not re-read;
- (b) a written maximum age for every manual RDS and EBS snapshot, since today they have no automatic deletion (section 7);
- (c) the WAL/PITR window, which is covered by (a);
- (d) this restore behaviour.

Until all four exist, `BACKUP_EXPIRY` stays None and every first-party capture refuses. Deleting live rows never deletes a backup copy. No snapshot is deleted or modified under this item.


### 9a. Phase 2 durable restore fence (#547 c7351386168 F4)

Status: **source only. The fence is CLOSED in this source**, because `fence.EXTERNAL_AUTHORITY_PATH` is `None` (`fence.APPROVED_NOTICE` is bound to notice v2 by the operational binding overlay; the journal is bound only under the activation GO). It is qualified on disposable local SQLite/PostgreSQL only. Nothing has been executed on any AWS database, volume or backup. See `docs/product-analytics-v2/PHASE2_INACTIVE.md`.

The Phase 1 residual ("nothing durable marks the database as awaiting reconciliation") is closed in source by two records that must agree:
- the database row `product_analytics_fence`;
- an append-only, HMAC-chained journal **outside the database's rollback domain**.

A copy with an older epoch or different connection identity is closed. A restore at the same connection identity can retain the current epoch. A restriction after its watermark closes that copy, and the pre-restore procedure below closes the fence even when there are no pending restrictions. Capture, new grants and reports check the fence on every use.

Once the authority is bound (separate activation GO), the procedure becomes:
1. **Before** any restore, clone, PITR or promotion: run `flask product-analytics-fence close` and verify the new closed epoch in the external journal. Then set the flag OFF in web and worker and stop the worker, as in step 1 above. If the command exits with `closed_locally_*`, stop the restore. Repair the journal, rerun `close`, and verify the external checkpoint before proceeding.
2. After the restore, run `flask product-analytics-restore-quarantine --confirm restored-database`. With a bound authority it now runs `fence.reconcile`:
   - it closes again with a new epoch;
   - it runs the step 2 quarantine;
   - it **replays every journaled restriction**: an objection or account deletion becomes a durable Model L objection on any restored account, a resurrected deleted account is refused a grant, and rotation entries identify only the retired subject;
   - it verifies zero events, outbox rows and grants;
   - it records `reconciled` with the journal watermark.
3. Run the account re-deletion procedure (section 3).
4. Reopening is a separate founder GO: `flask product-analytics-fence open --evidence-ref <GO>`. It is refused unless all of these hold:
   - the target is reconciled at the current epoch;
   - no restriction has been journaled since;
   - the approved notice digest is bound;
   - `settings.first_party_bounded` holds, which needs a verified `BACKUP_EXPIRY`.

   Reopening starts from an empty history. Only a fresh grant on the effective notice captures again. On rollback to another target, repeat from step 1.

Failure handling, all fail closed:
- A crash between the external append and the database write leaves the two records disagreeing, so the fence is closed until reconciled. It is never auto-healed.
- If the journal fails during a withdrawal, objection or deletion, the restriction still commits and a local close is attempted (`journal_unavailable`).
- If a rotation append fails, the rotation transaction rolls back and cleanup attempts to close the fence. Repair the journal and reconcile before reopening.
- An unreadable or invalid journal fails closed. If truncation removes the matching checkpoint, the fence also closes.

A restriction after a same-target copy's watermark, including a subject rotation, keeps it closed (`restrictions_pending`). A worker pass applies pending restrictions before advancing both records. An older epoch requires operator quarantine and reconciliation. A same-target restore with matching records and no pending restriction needs the external pre-restore close in step 1. Verify this restore interlock before binding production authority.

If the journal append fails during an account restriction, any conflicting control-row lock can prevent the NOWAIT local close. The account restriction still commits. Step 2 withdraws every restored Model C grant. Model L stays closed in this source. The journal storage must prevent silent loss of trailing restrictions that have yet to be checkpointed.

### 9b. In-app Support after a restore (Support founder receipt 10, 4 Dec 2026)

Support stays disabled and web and worker stay quiesced throughout the
reconciliation. Record the restore point T and the time writes stopped.
Workspace is outside the database restore. Keep the register and its evidence
in the existing restricted rights-handling location outside the restore set.

1. Reconcile Support holds from the matter register. Reconcile full-account
   erasures using section 3 first. For the reviewed, exact-account operator
   call, use `--restore-support-from-register` with that account's verified
   `deleted_account` entry on stdin. The command checks it against the locked
   account before suppressing a duplicate locator. This avoids issuing a second locator
   under a new operation. Keep health-hold restrictions in effect.
2. Obtain an independently checked export of the rights register. Reconcile
   **every** database completion, including the canonical account-deletion
   audit, through the time writes stopped. Resolve queued or interrupted cases
   explicitly before certifying completeness. Include all mailbox operations
   open in the snapshot, even if they began before T, with their current status.
   The export is one object: `version: 1`, UTC `coverage_from` and
   `coverage_through`, `verified_complete: true`, and `entries`. Each entry
   has `operation_ref`, `kind` (`message`, `support_account`,
   `deleted_account` or `mailbox`), `target` (message reference, internal
   account ID for Support-only requests, sealed subject fingerprint for full
   account erasure, or null for mailbox-only). A legacy operator-deleted
   account with no Cognito subject uses the reviewed local ID recorded
   privately before the purge. Include `references` (sorted unique
   references), `mailbox_digest` (keyed digest or null), `mailbox_state`
   (`pending`, `verified` or `not_applicable`), `database_state`
   (`completed` or independently `verified`), `completed_at` (actual UTC
   completion) and `registered_at: null`. A mailbox-only operation uses
   `database_state: not_applicable`, `completed_at: null`, and its actual
   UTC `registered_at`; the register separately records sweep verification.
   These fields are a handoff from the existing register, not a second register.
3. Run `flask support-inbox reapply-erasures --restore-point T --quiesced-at Q
   --confirm-offline` with the checked export on stdin via the restricted
   operator channel. Incomplete dates, invalid or duplicate entries, an
   unaccounted restored locator, and a full account still awaiting deletion
   refuse reconciliation. Do not reopen on a refusal. Escalate to the founder
   and complete the register coverage first. CloudWatch health metrics never
   select cases for replay.
4. Verify the re-erasure and locator results against the export. A previously
   completed sweep removes a restored locator; a pending sweep is recreated
   using the registered evidence and original age. Run `support-inbox purge`,
   record `status`, and use `mailbox-check` to escalate overdue work. Sweep
   pending support and privacy correspondence and Trash or resolve and record
   any lawful preservation before reopening. Record independent verification
   in the rights register. A separate GO controls reopening.
