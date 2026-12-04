# Analytics launch MVP: scope, bindings and activation overlay

#547 AXISAI-FIRST-PARTY-ANALYTICS-LAUNCH-MVP-IMPLEMENTATION-02.

This change follows founder decisions FD-1 through FD-12 on LAUNCH_MVP_PROTOCOL_V1. The protocol's SHA-256 is `fe2003562bf6eccc27207da91acfe3f8fda7372f77da4ad68ce522ba6e3c9691`. The catalog draft's SHA-256 is `7849218ce474c0201489a1043465af995d61696cda96993bd4913cb49c768d8d`.

The source is inactive. Nothing is bound, provisioned or activated. The sealed PA07 and its successor stay on HOLD and were not modified.

## 1. Product scope (FD-2 and FD-2b)

### Server events

| Event | Status |
|---|---|
| The 7 Phase 2 server events (10 variants) | Preserved |
| `axis_v2_workout_completed` | Added |

The `workout_completed` emitter already existed in `workout_completion.service`.

**Server ceiling:** 8 events, 11 variants.

### Client families

There are seven families:

- `session_started`
- `session_summary`
- `screen_viewed`
- `screen_engagement`
- `flow_step`
- `feature_interaction`
- `app_error`

They are admitted only through `allowlist.CLIENT_CEILING`. That ceiling is the union of each event's catalog `combinations` blocks, not the cross-product of its property enums:

| Measure | Value |
|---|---|
| Admitted variants | 820 |
| Cross-product of the enums | 2,945 |
| Pin | `CLIENT_VARIANT_DIGEST` |

A catalog edit that changes admission empties the client ceiling until it is reviewed.

Semantic rules:

- An error is attributed to a feature only on that feature's screens.
- `rate_limited` applies only to the 4 server-limited features.
- `timeout` latency is at least 10 s.
- `cancelled` has no latency.
- Uncaught `exception` errors have no feature.
- Each flow has only its own steps.

### Legacy client events

The legacy client events stay in `catalog.json` and outside the ceiling, so they are dropped.

### No migration

The longest variant is 84 characters. The `variant` column is `String(96)`.

## 2. Ingress

`ingress.accept` refuses the whole batch while capture is refused (`fence.capture_refusal`). It also drops any event observed before the grant's subject was issued (`fence.grant_current`).

Dispatch and storage re-check both conditions.

## 3. Reports

There is still one CLI, `flask analytics-report`. The audit actions are unchanged, so there is no CHECK widening and no migration.

| Report | Audited view | Contents |
|---|---|---|
| Overview | `overview` | DAU, WAU, rolling 30-day MAU, sessions (started, closed, unclosed), reliability |
| Engagement | `adoption` | Screens and features (most and least used), engaged-time buckets, sessions, last observed screen |
| Funnels | `funnels` | Fixed flow funnels against the committed server outcome; feature attempt, failure and retry |
| Retention | `retention` | First-seen cohorts with exact and rolling D1, D3, D7, D14 and D30; active days; return intervals; returning and reactivated |
| Journeys | `journeys_list`, `journey_view` | Unchanged (now also show client events) |

Every view carries `queries.DISCLOSURE`, which covers:

- opt-in bias;
- denominators;
- rotation and withdrawal undercount;
- unclosed sessions;
- "the last observed screen is never the reason".

Each view reads at most `MAX_ROWS` (200,000) rows. A larger window refuses with `range_too_large`; use a narrower window.

## 4. Bindings (FD-4, FD-5, FD-6, FD-9)

The bindings live in `app/services/analytics_bindings/`, outside `product_analytics`, which stays free of AWS and network imports. One code switch, `launch.LAUNCH_BINDINGS_ENABLED = False`, controls them.

| Component | Module | What it binds |
|---|---|---|
| Head | `head_store.DynamoHeadStore` | `fence.HEAD_STORE`: table `axisai-prod-analytics-head` |
| Journal | `fence.FileAuthority` (unchanged) | `fence.EXTERNAL_AUTHORITY_PATH` = `launch.JOURNAL_PATH` (bound, §7a; applied only when the switch is on) |
| Custody | `custody_policy.PolicyCustodyController` | `fence.CUSTODY_CONTROLLER` |
| Backup lifecycle | `scripts/analytics_backup_inventory.py` and `.github/workflows/analytics-backup-lifecycle.yml` | SSM parameter `/axisai/analytics/copy-inventory` |
| Access plane | `access_plane.StsAccessPlane` | `reporting.ACCESS_PLANE`, `AUTHORIZED_PRINCIPALS = {"yusuf"}` |
| Reader role | `launch.REPORT_DATABASE_ROLE` | `queries.REPORT_DATABASE_ROLE = axisai_analytics_reader` |
| Compaction | `pipeline._compact_custody` | Hourly from the worker pass |
| Statutory evidence | `evidence.S3EvidenceSink` | Existing app bucket (`launch.EVIDENCE_BUCKET` = `fitx-user-bucket-2026`, §7a), prefix `statutory-evidence/v1/` |

### Head store

- The head and its record are updated with one `TransactWriteItems` compare-and-set.
- The app never creates the head.
- Superseded records are purged and the purge is recorded.
- Recovery is operator-only (`recover_lines`).
- Table requirements:
  - encryption at rest;
  - deletion protection ON;
  - point-in-time recovery OFF;
  - no streams;
  - no replicas.

### Journal

The journal binding is accepted only after FD-5 shows encrypted, durable storage that is separate from the rollback domain. See §5.

### Custody controller

The controller works from the copy-inventory receipt:

- A receipt older than 36 hours, or one that lists an unknown route, refuses evidence and the fence closes.
- Copies older than `CAPTURE_EPOCH` hold no analytics rows, so they are excluded. These include the 8 protected snapshots.
- A point-in-time recovery (PITR) route counts as carrying analytics data from the capture epoch onwards.
- The floor is the oldest copy that carries analytics data. A floor more than 27 days old (`RESTORE_TAIL`) closes the fence, so the backup bound is enforced live.
- Coverage is the longest prefix of restrictions recorded before the floor.
- It approves no isolated recovery. The production restore runbook is unchanged.
- It attests only the bound live target.

### Backup lifecycle (FD-4)

This preserves the founder policy; it does not replace it. The rules:

- **Repair window:** 12 days.
- **Expiry:** verified by day 14 for eligible new manual snapshots.
- **Eligible:** only `predeploy-<sha40>-<hex32>` snapshots that are post-epoch, `available`, belong to a bound instance and are not protected.
- **Defaults:** read-only dry run. `--publish` writes the receipt and `--apply` deletes.
- **Exit codes:**

  | Code | Condition |
  |---|---|
  | 3 | An eligible snapshot is older than 14 days, or an unknown route exists |
  | 4 | A protected snapshot is missing |

- **Workflow:** dispatch only, only when `vars.ANALYTICS_BACKUP_LIFECYCLE_ENABLED == 'true'`, and behind the `analytics-lifecycle` environment, whose required reviewer is Yusuf.
- **Unknown routes** (independent review P2-3) cover:
  - any export started after the epoch, whatever its source name;
  - any copy of a bound instance in another region (every region is read).
- **Copy age:** a copy's content time is its `OriginalSnapshotCreateTime`.
- **Epoch** (review P2-4): one epoch only. The receipt carries the job's epoch, and the controller refuses any mismatch with `launch.CAPTURE_EPOCH`. The job also refuses an epoch before 2026-12-04 or in the future.

### Access plane (FD-6)

- The proof is read from stdin and is never a command parameter.
- STS `GetCallerIdentity` establishes which role session made the request.
- SNS `GetTopicAttributes` on the alert topic is the gate. IAM evaluates it live on every call: it needs MFA present with an age of at most 3600 s, and session revocation denies it.
- Both calls are made before the audit and again before output.

### Reader role

The role has SELECT on four columns of `product_analytics_event` only. It is applied with `SET ROLE` inside the read-only transaction. See §6.

### Statutory evidence (FD-9)

The export:

- **Contents:**
  - terminal analytics erasure receipts, with a keyed subject reference;
  - sealed account deletion records, exactly as `account-deletion-audit-export` prints them;
  - an active legal-hold snapshot.
- **Timing:** a pass with new records exports within that pass; otherwise there is a daily catch-up.
- **Continuity:** each export is hash-chained to the previous one. The cursor is a completion-time watermark, never a database id, and every pass re-reads one day behind it. Late or out-of-order commits are therefore exported (once), and a restored or receipt-purged database never stalls the export.
- **Retention:** each record has `retain_until` = completion + 3 years. Objects are never overwritten (`If-None-Match: *`) and use SSE.
- **Purging:** an export is purged only after all its records expire, and never while any legal hold is active.

## 5. FD-5 journal storage decision

The prod volume `vol-035ac038663f08097` must read back as encrypted. A historical snapshot of the host volume was unencrypted, so encryption is not assumed.

- **If encrypted:** set `JOURNAL_PATH = "/var/lib/axisai/analytics-authority/journal.jsonl"`. It is a bind mount, read-write in web and worker. It shares one filesystem, so flock works.
- **If not encrypted:** the smallest secure alternative that does not resize, replace or mutate an AWS resource is a LUKS2 container file on the existing volume:
  - It is unlocked at boot with a key from an SSM SecureString parameter, so the key is never on the volume.
  - It is mounted at the same path.
  - A failed unlock closes the fence, and withdrawal keeps working.
  - It is a host-only change made in the same window as the bind mount.
  - Any snapshot of the volume holds only ciphertext.

## 6. Reader role SQL

Run once by the founder under the FD-12 GO, as the database owner:

```sql
CREATE ROLE axisai_analytics_reader NOLOGIN;
GRANT USAGE ON SCHEMA public TO axisai_analytics_reader;
GRANT SELECT (subject, name, variant, occurred_at)
    ON product_analytics_event TO axisai_analytics_reader;
GRANT axisai_analytics_reader TO CURRENT_USER;   -- the app login may SET ROLE to it
```

`queries._begin_read_only` already issues `set_config('role', …, true)`, so the role is transaction-local.

## 7. Activation overlay (separate GO; not in this source)

Each step below is one reviewed source change that carries its evidence reference:

1. In `launch.py`, set:
   - `JOURNAL_PATH` (per §5);
   - `CAPTURE_EPOCH` (the approved activation instant);
   - `LIVE_TARGET_REF` (`fence.target_ref()` read on the host);
   - `EVIDENCE_BUCKET`;
   - `LAUNCH_BINDINGS_ENABLED = True`.
2. Set `settings.BACKUP_EXPIRY` to the verified all-copy bound from the readback. The policy candidate is 14 days: 60 + 1 + 2 + 14 = 77 ≤ 90. The value is never guessed.
3. ~~Set `settings.ADMIN_AUDIT_RETENTION = timedelta(days=59)`~~ Done in §7a (FD-7).
4. ~~Set `fence.APPROVED_NOTICE`~~ Done in §7a (L-3, notice v2).
5. Then reconcile, open the fence and set the flag, each under its own GO.

### 7a. Operational binding overlay (bound in this source, 4 Dec 2026)

FD-12 packet `a0e4c24c` §5, after FD-12 Phase 1 closed (#547 c7413339660). Capture stays OFF and the fence stays closed: `LAUNCH_BINDINGS_ENABLED`, `CAPTURE_EPOCH` and `LIVE_TARGET_REF` are unset, so `launch.apply()` binds nothing.

| Item | Bound value | Evidence |
|---|---|---|
| F-PA04-1 | `scripts/analytics_backup_inventory.py` treats a recovery point as native only if its ARN is exactly the `DBSnapshotArn` of a manual or automated snapshot of the same instance in this account and region, the identifier does not start with `awsbackup:`, and it carries no vault, `CreatedBy`, parent or composite member. Everything else, and any `awsbackup` snapshot type, is unknown. All calls stay within the lifecycle role's InventoryRead. | Part A 12-04: 15 + 5 points, all native, vault null |
| `launch.JOURNAL_PATH` | `/var/lib/axisai/analytics-authority/journal.jsonl` on the LUKS2 filesystem (§5, D-1) | Part A A9 (unencrypted root) → D-1 |
| `launch.EVIDENCE_BUCKET` | `fitx-user-bucket-2026` | Part A A12 |
| Host | `deploy/host/axisai-analytics-journal.service` + `axisai-analytics-journal-unlock` (installed in B10) | FD-12 D-1 |
| Worker mount | read-write bind of `/var/lib/axisai/analytics-authority` in `docker-compose.yml` | §5 |
| `settings.ADMIN_AUDIT_RETENTION` | 59 days | FD-7 |
| `fence.APPROVED_NOTICE` | `analytics-first-party-optin-v2`, `612d5413…9d14` | L-3, #547 c7404592187 |
| `settings.BACKUP_EXPIRY` | **still `None`**. The 14-day candidate is bound only after C5/C6 at this head and the first lifecycle run under the activation GO. | — |

**Web slot mount.** The strict, default-OFF
`AXISAI_WEB_SLOT_ANALYTICS_JOURNAL` deploy switch is independent of app capture.
With the switch on, slot preflight requires the exact B10 LUKS2 ext4 mapping,
`rw,nodev,nosuid,noexec`, trusted ancestors and a mount root owned by
`10001:10001` with mode `0700`. Candidate verification requires the same device
inside the slot, the exact private writable bind, and a regular `0600` journal
accessible as appuser. With the switch off a previous slot with no journal bind
remains eligible for rollback. A bound slot with an unavailable journal is
unproven. On either revision the existing Analytics fence requires valid
journal authority before capture. Qualify B10 and the live worker/slot handoff
before enabling the switch. C5/C6 do not depend on the web-slot transport.

