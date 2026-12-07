# First-party analytics Phase 2: inactive source

**Authority.** Founder F1–F4 GO, [#547 c7351386168](https://github.com/yusufbesirarslan/fitness-coach/issues/547#issuecomment-7351386168).

**Base.** Backend #585 `75326fc1`, mobile #242 `b1dce835`.

**Migration.** `7c22e53a6fbc`, the one expand-only child of `d879a3276c53`.

**Status.** Everything effective is **CLOSED**:
- there is no capture, no grant and no report;
- no external analytics service is used;
- no AWS, backup or production change was made.

## 1. What this source adds

| Item | Module | What it does in this source |
|---|---|---|
| Exact 7-event / 10-variant ceiling | `product_analytics/allowlist.py` | **Code constant.** Applied at four points, so nothing outside the ceiling is ever staged, persisted or reported:<br>• admission (`emit`, grant);<br>• ingress (every client event is dropped);<br>• dispatch (rows outside the ceiling are fenced);<br>• storage (`store._record` rejects them). |
| Durable restore fence | `product_analytics/fence.py`, table `product_analytics_fence` | Two records must agree:<br>• the DB row;<br>• an external HMAC-chained journal outside the DB rollback domain.<br>They must match on target, epoch, state `open` and approved notice digest. Restrictions are journaled and replayed. Operator flow: `close` → `reconcile` → `open`. **Unbound: closed everywhere.** |
| Affirmative Model C opt-in | `consent.grant` (+ `fence.grant_refusal`, `fence.grant_current`) | Grants come only from an explicit Settings action. A grant is refused unless the fence is open under the approved notice and the account has no journaled deletion. A regrant is prospective with a fresh subject. No event that occurred before the subject was issued is captured. |
| Withdrawal / objection / erasure / notice reconciliation | `consent.withdraw`, `consent.enqueue_account_erasure`, `preference.object_to_analytics`, `fence.reconcile` | Each restriction is journaled before it commits and is never blocked. Post-restore replay makes objections and deletions durable denials. A notice digest change closes the fence (`notice_mismatch`). |
| Retention enforcement | `pipeline._first_party_pass`, `store.retention_backlog`, `settings.ADMIN_AUDIT_RETENTION` | A missed deletion deadline after cleanup (overdue event or outbox row) halts new capture (`halted_retention_backlog`). The access audit is purged only under an accepted bound (59 days, bound by the 12-04 operational overlay; see LAUNCH_MVP_BINDINGS.md §7a). The report age fence holds even if physical deletion lags. |
| Founder-only audited reporting | `product_analytics/queries.py` (sole reader), `product_analytics/reporting.py`, `flask analytics-report` | Six fixed views. The pipeline is: access-plane context (MFA, ≤ 60 min) → founder allowlist → fence + audit-retention gates → committed audit **before** output → read-only read → fence/session recheck **before** output. **Unbound plane and empty allowlist: always refused.** |

Preserved without change:
- the first-party PostgreSQL destination;
- atomic outbox settlement in dispatch transaction B;
- generation fencing;
- synchronous erasure with terminal receipts;
- C/L exclusivity;
- PostHog kept inactive and unreachable;
- `BACKUP_EXPIRY = None`, `longitudinal.ACCEPTED = None`, `MODEL_L_AVAILABLE = False`;
- the flag default OFF.

## 2. The ceiling

| Event | Variants |
|---|---|
| `axis_v2_onboarding_completed` | 1 |
| `axis_v2_training_plan_proposed` | 1 |
| `axis_v2_training_plan_created` | 3: `path` = `ai_preview_accepted` \| `ai_direct` \| `general` |
| `axis_v2_coach_reply_completed` | 1 |
| `axis_v2_coach_change_proposed` | 1: `domain=training` |
| `axis_v2_coach_change_confirmed` | 1: `domain=training` |
| `axis_v2_feature_failed` | 2: `feature=training_plan_generation`, `retryable` = `yes` \| `no` |

**Excluded:**
- `analytics_enabled`, which the grant no longer stages;
- `workout_completed`;
- `weekly_checkin_submitted`;
- `coach_mutation_applied`;
- every nutrition variant;
- every client event.

Model L's allowlist stays empty and may only ever be a subset.

## 3. Restore fence semantics

- **States:** `closed` → `reconciled` → `open`.
  - `close` moves the external epoch first, so every copy disagrees at once.
  - `reconcile` (the restore quarantine CLI when an authority is bound) does the following, and is refused while the flag is ON:
    1. closes;
    2. quarantines;
    3. replays every journaled restriction;
    4. verifies an empty history;
    5. records `reconciled`.
  - `open` is a separate GO. It requires a reconciled target at the current epoch, no restriction after the watermark, an approved notice digest and `first_party_bounded`.
- **Pending restrictions close the fence.** Any withdrawal, objection, account deletion or rotation journaled after the control row's watermark makes `status()` return `restrictions_pending`. Capture, new grants and reports stay closed until `advance` replays the pending restrictions and moves the epoch and watermark on both records. An in-flight report discards its result if the epoch changes before delivery. Two consequences:
  - Up to one pass interval (~60 s) after a restriction, events are not recorded, so counts are slightly low; nothing is over-recorded.
  - If the worker is down, the fence stays closed.
- A copy restored from before an advance carries an older epoch (`epoch_mismatch`). It is never auto-healed and needs the reconcile flow.
- Replay identifies the withdrawn grant by a keyed grant reference and by `granted_at`, with timestamps to the microsecond. Rotation never hides a lost withdrawal.
- Rotation is journaled before the retirement commits. Replay matches the exact retired subject using a keyed reference. Model C keeps its existing grant and receives a fresh subject. Model L retires its subject and uses its existing eligibility and erasure checks before minting again. If the rotation cannot be journaled, cleanup rolls back the rotation and attempts to close the fence.
- **Journal growth.** Checkpoints are appended only on transitions and replays, so the journal grows with restrictive decisions, not with time. The verified prefix is reused while the file only grows; the whole file is re-verified every 10 minutes and on any other change.
- **A failed `close`** (journal unwritable) still closes the database row (`closed_locally_*`), and the CLI exits 2.
- **Target identity** is derived from the connected engine (dialect, host, port, database) under a keyed hash. Same-connection restores require an external pre-restore epoch change when their records can still match.
- **Journal:** keyed account, grant and retired-subject references, timestamps, fixed codes and counters. Integrity comes from the chain MAC, gap/order detection and `flock` + `fsync`. Confidentiality relies on the keyed references and volume encryption.
- **Lock order:** fence row → preference → consent → outbox → event.
  - Dispatch takes the fence row FOR SHARE in transaction B. A new grant takes it FOR SHARE before the consent row, so it cannot interleave with a transition.
  - `status()` reads the control row (and its lock) before the journal.
  - Transitions and bound rotation cleanup take it FOR UPDATE.
  - Account restrictions use a NOWAIT savepoint for a local close after a journal failure.

## 4. Reporting views (Istanbul buckets, default 28 days, capped at the live window)

`overview` (events per day × event × variant, observed subjects per day and per ISO week) · `journeys_list` (50 keyed handles per page, keyset) · `journey_view` (≤ 500 events) · `funnels` (onboarding → plan 7 d by path; weekly preview and Coach Training acceptance) · `adoption` (Coach 7 d) · `retention` (D1/D7/D30).

Under Settings-only Model C, accounts usually opt in after onboarding, so the onboarding-anchored cohorts are mostly empty. That is expected: no anchor is inferred and nothing is backfilled. Ratios carry numerator and denominator, and immature cells are `null`.

## 5. Mobile (draft successor of #242)

- The client sends no observation events (`FirstPartyAnalyticsService(observations: false)`). The consent authority and its session hook are unchanged.
- Candidate EN/TR copy for the first-party, seven-step scope. It no longer mentions PostHog, workouts, check-ins or vendor deletion.
- Notice version `analytics-first-party-optin-v1`, mirrored byte-identically in `catalog.json` on both sides.
- The define stays OFF.

## 6. Remaining activation prerequisites (all HOLD, none done here)

1. **External authority.** Provision a journal location outside the RDS rollback domain, and verify its own backup/restore and encryption. Bind `fence.EXTERNAL_AUTHORITY_PATH` in a reviewed activation delta. This is an AWS change and needs its own GO.
2. **Notice.** Approve the exact EN/TR notice bytes. Bind `fence.APPROVED_NOTICE` (version + SHA-256 + evidence ref). Publication follows D4/S6/G7.
3. **Retention (FD-5):**
   - Inventory the copies and read back their expiry.
   - Bind `settings.BACKUP_EXPIRY` (≤ 27 d with the 63 d live window).
   - Configure the Model C subject rotation at 60 d. Capture is refused when the rotation is absent or above 60 d. First-party cleanup and the report age fence still enforce the 60 d subject and 63 d live ceilings.
   - Bind the `ADMIN_AUDIT_RETENTION` bound (≤ 90 d all copies).
   - Assign the cleanup schedule and alarm owners.
4. **Mobile consent sheet.** Build the explicit permission sheet and the withdrawn/regranted/conflict states from the final text (`ANALYTICS_ARB_FINAL.json` "new" keys). Draft #243 carries only the replaced Settings strings.
5. **Access plane.** Bind `reporting.ACCESS_PLANE`: an approved private operator path that attests the principal, MFA and session window, and keeps report output out of logs and transcripts. Name the founder principal(s) in `AUTHORIZED_PRINCIPALS`. Provision and bind the least-privilege read-only role `queries.REPORT_DATABASE_ROLE`.
6. **Legal.** D4 lawful basis per variant, the AWS analytics particulars (Annex correction or signed comparison), VERBİS, Apple App Privacy, and the G7 declarations. Founder-led; not counsel advice.
7. **Rehearsal and reopening.**
   - Run one disposable populated restore rehearsal: close → restore → reconcile → verify, with no capture.
   - Then a separate reopening GO.
   - Then the final-candidate qualification (packet §2).
8. Then flag ON under the separate activation acceptance.

**Accepted residuals (P3, documented).**
- Replay is deny-wins. A later "clear objection" is not journaled, so a reconcile re-applies the objection. An account deletion that rolls back after being journaled leaves that account permanently unable to grant.
- Trailing journal lines removed above the watermark are not detected.
- A torn final line closes everything until an operator repairs the file. There is no repair tool in this source.
- The journal needs one shared filesystem with working `flock`, used by every serving host.
