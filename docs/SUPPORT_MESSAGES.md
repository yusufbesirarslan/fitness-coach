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
to one row (`uq_support_message_owner_key`).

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
* Retention: **365 days after the last interaction** (`last_activity_at`;
  `close` restarts the clock). Daily maintenance runs
  `support_inbox.purge_expired`. Earlier deletion: account deletion (FK
  cascade + `_purge_user`) or `flask support-inbox delete --yes`.
* Legal hold: only for a documented, justified hold recorded by the legal
  owner. `flask support-inbox hold S-… --yes` sets status `held`: the daily
  retention pass skips it and `close` / `delete` refuse it until
  `release` (which closes it and restarts the 365-day clock). Limitation: a
  hold does **not** block account deletion (the owner FK cascades), so the
  legal owner must copy what the hold requires into the legal record before
  a held account's deletion completes.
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

Each command writes one content-free access line. Never paste message text
into issues, chats or analytics; reply from the support mailbox only.

## Activation prerequisites (all separate)

1. Founder verifies `support@` and `privacy@` mailboxes (FD-S1).
2. Privacy Notice EN/TR amendment approved by the legal owner (FD-S3).
3. Founder migration acceptance, then `61e59cfd56b0` applied in a release
   window (forward-only after deploy).
4. Mobile build with `AXISAI_SUPPORT_FEEDBACK_ENABLED=true` reviewed.
5. Release-window qualification (incl. FD-S7 Coach provider-disabled state).
6. Founder activation GO: `FITX_SUPPORT_MESSAGES_ENABLED=1` on the host.

Rollback: flag OFF → 404 → the app offers the email fallback. Rows stay until
retention or deletion.

Tests: `tests/test_mobile_support.py`.
