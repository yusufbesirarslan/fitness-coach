# Support MVP — in-app Help & feedback (first-party)

Status: **source only, inactive.** `FITX_SUPPORT_MESSAGES_ENABLED` defaults OFF
(registry `LIFECYCLE_BLOCKED`); the route answers 404 before authentication.
Migration `61e59cfd56b0` is authored and CI-tested, **never executed**.

Founder disposition: `AXISAI-LAUNCH-SUPPORT-AND-FEEDBACK-IMPLEMENTATION-02`
(FD-S1..FD-S8).

## Route decision (FD-S2)

Route A (app → backend → Resend → support mailbox) is **not used**: Resend
stores data in the US and does not sign the KVKK standard contract, so it is
not established as authorized for arbitrary support text. The fallback the
founder named is implemented: the existing backend and PostgreSQL, minimal
restricted persistence, and access from the existing private founder host
session. No new SaaS, no admin dashboard, no forwarding to GitHub.

```
app ──POST /api/v1/support/messages──▶ backend ──commit──▶ support_message (PG)
                                          │
                                          └─ optional content-free notice
                                             (SUPPORT_NOTIFY_EMAIL, default off)
founder ──host session──▶ flask support-inbox list|show|close|communicated|delete|hold|…
founder ──support@ mailbox──▶ reply to the account email (by hand)
```

## API

`POST /api/v1/support/messages` (Cognito bearer, `require_mobile_auth`,
health-boundary SAFE: works without health or analytics consent).

| | |
|---|---|
| Header | `Idempotency-Key`: `^[A-Za-z0-9._:-]{16,64}$` (client mints `support:` + 32 hex) |
| Body | exactly `category` (`suggestion\|issue\|complaint\|help`), `message`, `locale` (`tr\|en`), optional `diagnostics`, optional `health_consent` |
| Health consent (FD-4) | optional; only the exact string `support-health-consent-v1`, sent when the user ticks the optional, unticked box (WS-B mobile successor build). Any other value is 400. Absent = no consent; the key is added to the canonical fields only when present, so an unticked body keeps its pre-FD-4 payload digest. Part of the idempotent payload: the same key with the opposite tick is a 409 |
| Message | NFC, CRLF→LF, C0/C1 controls (except LF/TAB) removed, trimmed; 1–2,000 code points; at least one letter or digit; **no minimum length** |
| Diagnostics | optional, non-empty, exact allowlist: `app_version`, `build`, `platform` (`ios\|android`), `feature` (`coach\|food_search\|plan\|workout\|settings\|account`), `error_code` (`^[a-z0-9_]{1,64}$`), `request_id` (16 hex). Client: OFF by default, every value shown before sending |
| 202 | `{"support_message":{"reference":"S-XXXXXXXX","accepted_at":"…Z"}}` — committed to the support store; **not** "delivered to a mailbox" |
| 400 | `SUPPORT_INVALID_REQUEST` (key or body; nothing echoed) |
| 409 | `SUPPORT_IDEMPOTENCY_CONFLICT` (same key, different body) |
| 429 | `SUPPORT_RATE_LIMITED` + `Retry-After` (per owner: 3 / 10 min, 10 / day) |
| 503 | `SUPPORT_TEMPORARILY_UNAVAILABLE`, retryable (nothing stored) |

Idempotency is owner-scoped and lasts as long as the row: same key + same
body replays the original receipt; there is no provider idempotency window
that could expire under a blind retry. A concurrent same-key race resolves
to one row (`uq_support_message_owner_key`; the loser answers the winner's
receipt — `tests/test_support_messages_pg.py`).

Order (#547 FINAL-INTEGRATION-03): a known key is answered FIRST
(`support_inbox.known_receipt`: original receipt, or 409 for a different
body), and only a new key meets the per-owner limits. An honest retry of a
committed message therefore never consumes a slot and is never refused with
429, even at the daily cap. The limits are Flask-Limiter fixed windows;
`Retry-After` is the window length (600 s or 86,400 s), which can overstate
the remaining wait but never understates it.

## Data (migration `61e59cfd56b0`, expand, amended in place 4 Dec 2026)

`support_message`: `id`, `user_id` (FK `user` ON DELETE CASCADE),
`reference` (unique), `key_digest` / `payload_digest` (sha256; the raw key is
never stored), `category`, `locale`, `message`, `diagnostics` (JSON,
nullable), `status` (`new|read|closed`), `created_at`, `last_substantive_at`,
`retain_until` (index; CHECK `retain_until > last_substantive_at`).

`support_legal_hold` (no owner FK): `reference`, `matter_ref`,
`legal_basis`, `reviewer`, `release_trigger`, `scope`, `evidence` (only the
scoped fields), `placed_at`, `source_retain_until`; unique per message and
matter.

`support_erasure_locator` (no owner FK): `reason` (`request|account`),
`email_digest` (SHA-256 of the lower-cased address, domain-separated; never
the address), `reference_list`, `created_at`.

CHECKs on every enum and on `length(message) BETWEEN 1 AND 2000`. Downgrade
refuses while any of the three tables holds rows. The revision was amended in
place (same id and parent) while it had never run outside disposable CI
databases; its `_verify` refuses a database holding the earlier shape, so it
can never stamp one.

`support_health_consent` (migration `863578d8217f`, expand, FD-4): one row
per message sent with the optional box ticked: `message_id` (primary key, FK
`support_message.id` ON DELETE CASCADE, so it is erased with the message by
every path) and `version` (CHECK: `support-health-consent-v1` only). No row =
no consent. A side table, not a column, because the deployed `61e59cfd56b0`
`_verify` pins the exact `support_message` columns on create_all-first boots
and is not amended. Downgrade refuses while any consent is recorded.

`app/services/support_inbox.py` is the ONE owner of all four tables.

## Privacy rules (FD-S3; Support founder receipt 10, 4 Dec 2026)

* Free text is treated as potentially sensitive (it may contain health data
  the user chose to write). Logs carry only event, reference, category,
  error type and request id: never the message, account email, key or
  diagnostic values (tested).
* No link to product analytics: the route emits nothing, the client sends it
  on the plain protected transport, no analytics identifier is stored.
* Health information (FD-4, WS-C `02_CONTROLLER_DETERMINATIONS.md` §3).
  Ordinary Support needs no consent. `list` and `show` print
  `health_consent` (`v1` or `none`), and `show` prints the handling rule to
  the terminal (`support_inbox.HANDLING`): with `v1`, use the health
  information only to answer that request, never quote, forward or copy it;
  with `none`, answer without it, ask for a resend with the box ticked if it
  is needed, and erase a message that contains health information early
  (`delete … --register-ref … --yes`) once it is answered or resent. The
  consent value is never logged. Receiving unsolicited health information
  without the tick stays a minimised compliance residual, not a cured one.

### Retention: 12 calendar months, traffic-independent

* **Deadline.** `retain_until` = 12 calendar months after
  `last_substantive_at` (same day and time in UTC; a day the target month
  lacks clamps to its last day, so 29 Feb 2028 → 28 Feb 2029).
  `last_substantive_at` is the receipt time until the founder records a
  later substantive communication.
* **Anchoring a manual reply (the actual rule).** After sending a substantive
  reply from support@ (or receiving a substantive follow-up from the
  customer), the founder runs `flask support-inbox communicated S-… [--at
  <send time, ISO UTC>]`. Only that time is stored; the reply is never copied
  into PostgreSQL. The anchor only moves forward and never into the future.
  Without a recorded communication the deadline stays 12 months after
  receipt.
* **Never moves the clock.** `show` (new → read), `close`, `hold`,
  `release`, the purge and every other automated step (tested).
* **Enforcement.** `support_inbox.purge_expired` erases every message whose
  deadline is within `DEADLINE_MARGIN` (7 days). It runs in the existing
  daily maintenance pass (`run_daily_maintenance`, pass `support_retention`),
  which now has a traffic-independent trigger: the worker offers it every
  hour (`worker._daily_maintenance_tick` →
  `tasks.run_scheduled_daily_maintenance`). The offer claims the same
  fleet-wide daily lock as the request path, so the pass still runs at most
  once a day, whichever trigger comes first, and runs on a system with no
  requests at all.
* **Missed runs, retries.** The purge is idempotent and catches up: one run
  after any gap removes everything due. A failed pass (`"error"`) is retried
  by the next day's run. With a 7-day margin and the daily lock's drift of up
  to a day, five consecutive missed or failed days still erase every message
  before its deadline.
  `flask support-inbox status` shows `past_deadline` (non-zero means the
  margin was exceeded: run `purge` now and record the exception),
  `due_within_margin`, `next_deadline`, open locators, held evidence and the
  oldest hold's age (review it against its release trigger), with no content.

### Earlier erasure

* **Register before execution.** For a verified request, open a queued case in
  the existing restricted rights register outside PostgreSQL. Supply its opaque
  32-hex operation reference to `delete`, `erase-account` or `erase-mailbox`
  as `--register-ref`. Pass the queued entry on stdin as one JSON object with
  `operation_ref`, `kind` (`message`, `support_account` or `mailbox`),
  `target` (message reference, internal account ID or verified fallback sender)
  and `state: queued`. The CLI refuses mismatched or missing entries.
  File the private completion receipt in that case after
  the database commit and record independent confirmation separately. Full
  account deletion uses its existing sealed account-deletion audit; the
  operation reference also identifies the transactional locator. Capture the sealed
  account-deletion audit export and the matching private
  `locator-register-evidence --register-ref …` in that same register entry before
  the locator is completed. The founder must reconcile every completed audit into the restricted register on the
  existing rights-handling cadence and before relying on it for recovery.
  An interrupted or unrecorded completion is an open register exception.
* **Mailbox locator.** The locator commits with the deletion and keeps only
  references, the operation reference and a purpose-keyed sender digest. Use
  the dedicated HMAC subkey derived from the existing application secret.
  Qualify key continuity across the backup window and clear any outstanding
  matching work before a separately authorized rotation.
  For a verified fallback-only case without an account or Support row, run
  `erase-mailbox --register-ref … --verified-sender` with that queued entry
  on stdin. It queues mailbox work and does not assert that
  Workspace has been erased. Keep CLI evidence and inputs out of application
  logs, command history and recorded sessions.
* **Sweep.** Under the weekly founder cadence, run `mailbox-check` and resolve
  or escalate overdue locators in the register. Use `locators` and `locate`
  (sender/recipient addresses on stdin) to check incoming and sent copies and
  Trash in the relevant mailboxes. Record verification in the rights register
  and run `locator-done N --register-ref … --yes` with the register's
  `operation_ref`, `mailbox_state: verified` and UTC `mailbox_verified_at`
  on stdin only after that check.
  Preserve only lawful held evidence. The locator is then deleted.
* **Monitoring and restore.** The worker queues and logs only an aggregate
  erasure count in the existing 30-day app log. Queue success is independent
  of completion and register filing. A restore uses the checked rights-register
  export before Support can reopen. See [restore runbook §9b](
  BACKUP_RESTORE_REDELETION_RUNBOOK.md#9b-in-app-support-after-a-restore-support-founder-receipt-10-4-dec-2026).

### Proportionate legal hold

* Only for a specific documented claim or obligation recorded by the legal
  owner. `flask support-inbox hold S-… --matter … --legal-basis … --reviewer
  … --release-trigger … --field <f> [--field …]` copies ONLY the named
  fields (`category`, `locale`, `created_at`, `message`, `diagnostics`,
  `account_id`, `reply_to`, `health_consent`; the reference is always kept) into
  `support_legal_hold`, under the owner's exclusive health authority.
* The copy has no owner foreign key: it **survives account erasure, request
  erasure and the message's own retention, and blocks none of them**. The
  message keeps its status and original deadline (`source_retain_until`
  records it). A Support hold is not an account hold:
  `health_erasure.active_hold` answers only for health holds, whose path is
  unchanged.
* Hold, request erasure and self-service account deletion take the owner's
  exclusive advisory lock: either the hold copied its evidence first (it
  survives) or the erasure ran first (the hold finds nothing and copies
  nothing) — real-PostgreSQL race tests, both orders, plus two racing
  erasures. Operator cleanup takes only the owner row lock; it is still
  safe, because the evidence is a separate copy the hold re-reads.
* `holds` lists held records without matter text or evidence; `hold-show N`
  prints one for the legal owner (logged by reference only). `release N`
  deletes the copy at once; the message, if still present, keeps its
  original deadline.

### Backups

* Deleting a live row does not delete backup copies. Support coverage reuses
  the FD-4 lifecycle (`scripts/analytics_backup_inventory.py`): it covers
  Support-bearing copies from `--support-epoch` (default 2026-12-04, before
  which `61e59cfd56b0` had run nowhere; pass the production migration time
  once known), including copies before a later Analytics epoch. Eligible
  `predeploy-*` snapshots are deleted after 12 days; one older than 14 days,
  any unknown Support-bearing route (`support_unknown`) or a protected
  snapshot newer than the Support epoch (`protected_support_bearing`) fails
  the run (exit 3). The eight protected snapshots existed at the 12-04 Part A
  readback, before the migration ran anywhere, so they hold no Support rows;
  all eight stay untouched. PITR: 7 days.
* The §10 backup sentence stays non-numeric. Workspace (mailbox) recovery,
  Vault and session-transcript bounds need evidence from their own routes
  and are unverified.
* Complaints are **not** kept 3 years by default. Statutory erasure evidence
  keeps its own retention (`account_deletion_record`), unrelated to these
  tables.

## Operator notice (optional)

`SUPPORT_NOTIFY_EMAIL` empty (default) = no notice. Set, each new message
sends the fixed text "AxisAI: a support message is waiting" through the
existing email service: no category, reference, account, address or text.
Activating it is a separate founder decision (the provider still learns the
fact of a message and the operator address).

## Founder access (`flask support-inbox`, existing host session)

| Command | Effect |
|---|---|
| `list [--status new\|read\|closed\|all] [--limit N]` | content-free summaries with `retain_until` and `health_consent` (`v1\|none`) |
| `show S-XXXXXXXX` | full text, account id, reply-to address, deadline and `health_consent` in the terminal, plus the FD-4 handling rule on stderr; marks `new` → `read` (deadline unchanged) |
| `close S-XXXXXXXX` | administrative close (deadline unchanged) |
| `communicated S-XXXXXXXX [--at ISO]` | record a substantive communication; deadline = 12 calendar months after it |
| `delete S-XXXXXXXX --register-ref … --yes` / `erase-account --user-id N --register-ref … --yes` | earlier erasure on request; leaves a mailbox locator |
| `locators` / `locate` (addresses on stdin) / `locator-done N --register-ref … --yes` | mailbox sweep for earlier erasures |
| `hold S-… --matter … --legal-basis … --reviewer … --release-trigger … --field …` | copy scoped evidence for one matter |
| `holds` / `hold-show N` / `release N` | list held evidence / print one / delete it |
| `purge` | run the retention pass by hand (also scheduled daily) |
| `status` | content-free schedule health (past deadline, next deadline, open locators, oldest hold) |
| `reapply-erasures --restore-point T --quiesced-at Q --confirm-offline` | reconcile a verified rights-register export on stdin while Support is closed |

Each command writes one content-free access line (`support_inbox
event=<action> reference=S-…`; never text, account email or diagnostics —
tested). Never paste message text into issues, chats or analytics; reply
from the support mailbox only.

**Safe output handling (where `show` prints).** `show` writes the message
and reply-to address to the terminal only. Run it ONLY inside the already
running web container (`docker compose exec <web service> flask
support-inbox …`): `exec` output goes to the operator's terminal and is not
written to the container log. **Never** `docker compose run …`: a one-off
container's stdout is a container log, which the CloudWatch agent ships to
`/axisai/app` (`deploy/cloudwatch-agent/file_config.json`). Do not pipe or
redirect `show` into files, and clear the terminal afterwards. Activation
gate: read back (read-only) whether Session Manager session-data logging is
enabled for the host account; if it is, its destination would receive
`show` output, so turn the access path into one without session-data
logging, or keep `show` to `list` until that is settled.

## Activation prerequisites (all separate)

0. Migration `61e59cfd56b0` must be applied before or with any deploy of a
   backend containing this source (account deletion, operator cleanup and
   the daily retention pass read the Support tables whether the route flag is
   ON or OFF).
1. Founder verifies `support@` and `privacy@` mailboxes (FD-S1).
2. Privacy Notice EN/TR amendment approved by the legal owner (FD-S3).
3. Founder migration acceptance, then `61e59cfd56b0` applied in a release
   window (forward-only after deploy).
4. Mobile build with `AXISAI_SUPPORT_FEEDBACK_ENABLED=true` reviewed.
5. Release-window qualification (incl. FD-S7 Coach provider-disabled state).
6. Backup coverage qualified (inventory and expiry evidence with the Support
   epoch, missed-run recovery, restore re-erasure) and Session Manager
   logging readback (Privacy rules, Founder access above).
7. Founder activation GO: `FITX_SUPPORT_MESSAGES_ENABLED=1` on the host.

Rollback: flag OFF → 404 → the app offers the email fallback. Rows stay until
retention or erasure; the scheduled purge keeps running.

Tests: `tests/test_mobile_support.py`, `tests/test_support_messages_pg.py`
(PostgreSQL, both CI PG lists).
