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
founder ──host session──▶ flask support-inbox list|show|close|delete|purge
founder ──support@ mailbox──▶ reply to the account email (by hand)
```

## API

`POST /api/v1/support/messages` (Cognito bearer, `require_mobile_auth`,
health-boundary SAFE: works without health or analytics consent).

| | |
|---|---|
| Header | `Idempotency-Key`: `^[A-Za-z0-9._:-]{16,64}$` (client mints `support:` + 32 hex) |
| Body | exactly `category` (`suggestion\|issue\|complaint\|help`), `message`, `locale` (`tr\|en`), optional `diagnostics` |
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

## Data (`support_message`, migration `61e59cfd56b0`, expand)

`id`, `user_id` (FK `user` ON DELETE CASCADE), `reference` (unique),
`key_digest` / `payload_digest` (sha256; the raw key is never stored),
`category`, `locale`, `message`, `diagnostics` (JSON, nullable), `status`
(`new|read|closed|held`), `created_at`, `last_activity_at`. CHECKs on every enum and
on `length(message) BETWEEN 1 AND 2000`. Downgrade refuses while rows exist.

`app/services/support_inbox.py` is the ONE owner of the table.

## Privacy rules (FD-S3)

* Free text is treated as potentially sensitive (it may contain health data
  the user chose to write). Logs carry only event, reference, category,
  error type and request id: never the message, account email, key or
  diagnostic values (tested).
* No link to product analytics: the route emits nothing, the client sends it
  on the plain protected transport, no analytics identifier is stored.
* Retention: **at most 365 days after the last interaction**
  (`last_activity_at`; `close` restarts the clock). This is a ceiling, not a
  target: close a resolved conversation and delete what is no longer needed
  earlier. Enforcement is code, not policy: the worker's daily maintenance
  job (`app.jobs.tasks.run_daily_maintenance`, pass `support_retention`)
  runs `support_inbox.purge_expired` every day, whether the route flag is
  ON or OFF; `flask support-inbox purge` runs the same pass by hand.
  Earlier deletion: `flask support-inbox delete S-… --yes` (a request or a
  mistaken submission), and account deletion (`_purge_user` deletes the
  rows explicitly; the owner FK CASCADE is the database backstop).
* Legal hold: only for a documented, justified hold recorded by the legal
  owner. `flask support-inbox hold S-… --yes` sets status `held` under the
  owner's exclusive health authority (the lock account deletion holds): the
  daily retention pass skips it, `close` / `delete` refuse it, and **account
  deletion and operator cleanup refuse the whole account** through the one
  account-level check `health_erasure.active_hold` (self-service: the
  existing 503 `ACCOUNT_DELETION_UNAVAILABLE` before the Cognito call,
  nothing deleted, log `event=refused stage=legal_hold`; `_purge_user`
  refuses before its first delete), so neither the purge nor the FK CASCADE
  can remove a held message. `release` closes it and restarts the clock; the
  controller then answers the deletion request and the deletion completes.
* Backups: deleting a live row does not delete backup copies. Copies of a
  support message can persist in the RDS automated backups / PITR (7 days
  per the existing receipt, not re-read) and in any manual `predeploy-*`
  snapshot taken while the row existed. Those snapshots expire by day 14
  only once the FD-4 snapshot lifecycle (`scripts/analytics_backup_inventory.py`,
  FD-12 GO) runs; today manual snapshots have no automatic deletion. The
  eight protected historical snapshots predate this table and hold no
  support rows. Activation gate: the same verified all-copy backup bound
  the Analytics launch needs (`BACKUP_EXPIRY`), or a founder-recorded
  maximum snapshot age, before the first real message is accepted.
* Complaints are **not** kept 3 years by default. Statutory erasure evidence
  keeps its own retention (`account_deletion_record`), unrelated to this
  table.

## Operator notice (optional)

`SUPPORT_NOTIFY_EMAIL` empty (default) = no notice. Set, each new message
sends the fixed text "AxisAI: a support message is waiting" through the
existing email service: no category, reference, account, address or text.
Activating it is a separate founder decision (the provider still learns the
fact of a message and the operator address).

## Founder access (`flask support-inbox`, existing host session)

| Command | Effect |
|---|---|
| `list [--status new\|read\|closed\|held] [--limit N]` | content-free summaries |
| `show S-XXXXXXXX` | full text, account id and reply-to address in the terminal; marks `new` → `read` |
| `close S-XXXXXXXX` | final interaction recorded; retention counts from now |
| `delete S-XXXXXXXX --yes` | earlier deletion |
| `hold S-XXXXXXXX --yes` / `release S-XXXXXXXX` | documented legal hold on / off |
| `purge [--keep S-…]` | run the retention pass by hand (never deletes held) |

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
   the daily retention pass read `support_message` whether the route flag is
   ON or OFF).
1. Founder verifies `support@` and `privacy@` mailboxes (FD-S1).
2. Privacy Notice EN/TR amendment approved by the legal owner (FD-S3).
3. Founder migration acceptance, then `61e59cfd56b0` applied in a release
   window (forward-only after deploy).
4. Mobile build with `AXISAI_SUPPORT_FEEDBACK_ENABLED=true` reviewed.
5. Release-window qualification (incl. FD-S7 Coach provider-disabled state).
6. Backup bound and Session Manager logging readback (Privacy rules,
   Founder access above).
7. Founder activation GO: `FITX_SUPPORT_MESSAGES_ENABLED=1` on the host.

Rollback: flag OFF → 404 → the app offers the email fallback. Rows stay until
retention or deletion.

Tests: `tests/test_mobile_support.py`, `tests/test_support_messages_pg.py`
(PostgreSQL, both CI PG lists).
