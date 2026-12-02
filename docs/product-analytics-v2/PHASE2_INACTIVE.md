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
| Retention enforcement | `pipeline._first_party_pass`, `store.retention_backlog`, `settings.ADMIN_AUDIT_RETENTION` | A missed deletion deadline after cleanup (overdue event or outbox row) halts new capture (`halted_retention_backlog`). The access audit is purged only under an accepted bound (`None`). The report age fence holds even if physical deletion lags. |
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
- **Every pass** of an open fence advances the epoch on both records. A copy restored from any earlier point is closed (`epoch_mismatch`) and is never auto-healed.
- **Target identity** is derived from the connected engine (dialect, host, port, database) under a keyed hash. It is never read from a stored row.
- **Journal:** keyed account references, fixed codes and counters only. There is no personal data and no subject. Integrity comes from the chain MAC, gap/order detection and `flock` + `fsync`. Confidentiality relies on the keyed references and the encryption of the volume it is placed on.
- **Lock order:** fence row → preference → consent → outbox → event.
  - Dispatch takes the fence row FOR SHARE in transaction B.
  - Transitions take it FOR UPDATE.
  - Restrictions never wait on it. After a journal failure they only use a NOWAIT savepoint.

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
   - Configure the Model C subject rotation (proposed ≤ 60 d) and the `ADMIN_AUDIT_RETENTION` bound (≤ 90 d all copies).
   - Assign the cleanup schedule and alarm owners.
4. **Access plane.** Bind `reporting.ACCESS_PLANE`: an approved private operator path that attests the principal, MFA and session window, and keeps report output out of logs and transcripts. Name the founder principal(s) in `AUTHORIZED_PRINCIPALS`. Provision and bind the least-privilege read-only role `queries.REPORT_DATABASE_ROLE`.
5. **Legal.** D4 lawful basis per variant, the AWS analytics particulars (Annex correction or signed comparison), VERBİS, Apple App Privacy, and the G7 declarations. Founder-led; not counsel advice.
6. **Rehearsal and reopening.**
   - Run one disposable populated restore rehearsal: close → restore → reconcile → verify, with no capture.
   - Then a separate reopening GO.
   - Then the final-candidate qualification (packet §2).
7. Then flag ON under the separate activation acceptance.
