# ADR 0001: Native Mobile Authentication

- Status: Accepted
- Date: 2026-07-28
- Decision owners: AxisAI backend and mobile architecture
- Scope: Backend PR4 only
- Cross-client contract: [../AUTH_CONTRACT.md](../AUTH_CONTRACT.md) — what this
  path shares with the web path, and the machine-readable error envelope below
  recorded there as an intentional difference

> **Amendment (2026-08-03, hardening PR3).** The body below is kept as the
> record of the decision as accepted. One setting it describes has since been
> retired: `MOBILE_AUTH_VALIDATION_CLOCK_SKEW_SECONDS` no longer exists.
> Request-authentication expiry leeway is pinned to `0` on both clients, so
> every `+ MOBILE_AUTH_VALIDATION_CLOCK_SKEW_SECONDS` term in the coverage
> formulas below is now structurally zero and the deadline equals the credential
> expiry. A host that still sets the key is rejected at boot. Rationale and
> migration: [../AUTH_CONTRACT.md](../AUTH_CONTRACT.md) §3.

> **Amendment (2026-09-28, LP-01).** Registration and e-mail verification are
> no longer deferred: `POST /api/v1/auth/register`, `/api/v1/auth/verify` and
> `/api/v1/auth/verify/resend` use this ADR's envelope and blueprint and share
> one registration authority with the web routes. They issue no session.
> Contract: [../MOBILE_REGISTRATION.md](../MOBILE_REGISTRATION.md).

> **Amendment (2026-09-29, LP-02).** Password recovery is no longer deferred:
> `POST /api/v1/auth/password/forgot` and `/api/v1/auth/password/reset` use
> this ADR's envelope and blueprint and share one recovery authority with the
> web `/forgot-password` and `/reset-password`. They issue no session; a
> successful reset revokes every existing web and native session exactly as
> the web reset already did. No new error code.
> Contract: [../MOBILE_PASSWORD_RECOVERY.md](../MOBILE_PASSWORD_RECOVERY.md).

## Context

AxisAI web authentication uses Flask-Login and a signed browser cookie containing
an opaque `cognito_sid`. Cognito access and refresh tokens are encrypted in a
server-side `CognitoSession` row. Protected web routes resolve three identities:
the Flask-Login user, the session row owner, and the `sub` from a validated
Cognito access token.

The Flutter client cannot depend on browser cookies, browser redirects, or
Flask-Login. It needs a versioned JSON contract with deterministic login,
refresh, logout, current-user resolution, and machine-readable errors. Existing
web behavior must remain unchanged.

The existing Cognito app client is console-managed rather than defined in IaC.
Repository evidence describes it as a public/unsigned client and leaves
`COGNITO_CLIENT_SECRET` empty by default. The live app client's secret,
revocation, rotation, and token-lifetime settings have not been verified and
must not be changed or deployed in this PR.

## Decision

AxisAI will issue its own opaque mobile credentials. Cognito remains the
credential authority, while the AxisAI backend owns mobile session transport,
refresh rotation, revocation, and application-user resolution.

The mobile contract is isolated under `/api/v1/`:

```text
POST /api/v1/auth/login
POST /api/v1/auth/refresh
POST /api/v1/auth/logout
GET  /api/v1/account/me
```

The Flutter application is not modified in PR4.

### Dark launch and rollout

`MOBILE_AUTH_ENABLED` defaults to `0`. While disabled, AxisAI does not import or
register the mobile blueprint, parse or require the mobile derivation keyring,
or query the mobile tables for derivation-key readiness. Web routes,
Flask-Login, browser cookies, CSRF, and existing Cognito web sessions remain
unchanged. When the flag is `1`, the independent derivation keyring and active
version are mandatory, mobile readiness fails closed, and the complete approved
`/api/v1/` contract is registered without weaker defaults.

Production rollout is deliberately staged:

1. Merge and deploy the application with mobile authentication disabled.
2. Apply the additive mobile-auth migration.
3. Provision the independent derivation keyring and active version.
4. Verify database and derivation-key readiness.
5. Enable mobile authentication in a controlled deployment.

There is no insecure default derivation key, and PR4 does not change live
production configuration.

## Alternatives

### Direct Cognito access tokens

Flutter would authenticate directly with a dedicated public Cognito app client
and send Cognito access tokens to AxisAI. This is rejected for PR4 because it
requires a separately verified native app-client configuration and moves
provider errors, refresh ownership, revocation, and token lifecycle into the
mobile client. It also bypasses the backend's existing encrypted-token session
foundation.

### Backend-mediated Cognito tokens

AxisAI would authenticate credentials but return Cognito access and refresh
tokens to Flutter. This is rejected because it distributes Cognito refresh
tokens to devices and still requires backend revocation state if locally
validated JWTs must stop working immediately after logout.

### AxisAI opaque mobile sessions

Selected. Cognito tokens remain encrypted on the backend. Mobile clients receive
only high-entropy AxisAI credentials. The design preserves provider
encapsulation, immediate local revocation, multi-device isolation, stable error
mapping, and reuse of the existing Cognito/JWKS boundary.

## Session Model

One `MobileAuthSession` represents one device login and one credential family.
It stores:

- A non-secret public family identifier
- `user_id`, Cognito username, and expected Cognito `sub`
- Fernet-encrypted Cognito access and refresh tokens
- Cognito access-token expiry
- Original mobile refresh absolute expiry
- Revocation timestamp and reason
- An optimistic version counter
- Created, last-used, and updated timestamps

Separate access- and refresh-credential rows store only indexed, unique
SHA-256 hashes. Raw mobile credentials are never persisted, encrypted, logged,
or included in telemetry.

Initial login credentials are generated from at least 32 bytes from Python's
cryptographically secure `secrets` source. Replacement credentials are
deterministic 256-bit PRF outputs as defined below, seeded by both an independent
256-bit server key and the 256-bit parent refresh credential. All credentials
are the unpadded base64url encoding of exactly 32 bytes. Input is rejected unless
it decodes to 32 bytes and re-encodes byte-for-byte to the presented ASCII form.
The indexed database digest is SHA-256 of that canonical ASCII form. Credential
comparison is hash lookup followed by constant-time hash comparison where an
in-memory comparison is necessary.

Default configuration:

```text
MOBILE_AUTH_ACCESS_TTL_SECONDS=900
MOBILE_AUTH_REFRESH_ABSOLUTE_DAYS=7
MOBILE_AUTH_REFRESH_RETRY_GRACE_SECONDS=10
MOBILE_AUTH_COGNITO_EXPIRY_LEEWAY_SECONDS=60
MOBILE_AUTH_VALIDATION_CLOCK_SKEW_SECONDS=0
MOBILE_AUTH_DERIVATION_KEY_RETENTION_BUFFER_SECONDS=300
MOBILE_AUTH_ACTIVE_DERIVATION_KEY_VERSION=<configured-version>
MOBILE_AUTH_DERIVATION_KEYRING=<secret version-to-key mapping>
```

The lifetime, validator-skew, and key-retention values are application
configuration, validated as non-negative or positive as appropriate and bounded
at startup. The mobile JWT validator uses the same configured clock-skew value
as the coverage calculation; the default zero preserves the current strict
expiry behavior. The derivation keyring has no insecure default. Every decoded
key must contain at least 256 bits, and the configured active version must
exist. Invalid or missing key configuration fails startup. Refresh never changes
the original absolute expiry.

## Login

Login accepts JSON only and requires username and password. It applies the
existing IP and per-account throttles and the existing fail-closed login policy.
The backend calls Cognito `USER_PASSWORD_AUTH`, validates the returned ID token,
validates the returned access token, and resolves or reconciles the local user
from the verified `sub`.

Login fixes `now` once for the transaction, sets the family absolute expiry to
`now + MOBILE_AUTH_REFRESH_ABSOLUTE_DAYS`, and calculates:

```text
access_expires_at = min(
    now + MOBILE_AUTH_ACCESS_TTL_SECONDS,
    family_absolute_expires_at
)
coverage_deadline = (
    access_expires_at + MOBILE_AUTH_VALIDATION_CLOCK_SKEW_SECONDS
)
renewal_trigger = max(
    now + MOBILE_AUTH_COGNITO_EXPIRY_LEEWAY_SECONDS,
    coverage_deadline
)
```

The Cognito expiry is taken from the verified access JWT `exp`. If it is at or
before `renewal_trigger`, login renews the provider token set with the returned
refresh token before creating the family. The resulting verified Cognito access
token must expire strictly after `coverage_deadline`. Otherwise login returns
retryable `AUTH_TEMPORARILY_UNAVAILABLE`, emits a safe structured event, and
does not persist a family or return opaque credentials.

A successful login creates a new mobile session family and returns:

```json
{
  "session": {
    "type": "opaque",
    "token_type": "Bearer",
    "access_credential": "opaque-value",
    "refresh_credential": "opaque-value",
    "access_expires_at": "ISO-8601 UTC timestamp",
    "refresh_expires_at": "ISO-8601 UTC timestamp"
  }
}
```

No Flask login is established, no browser session is read or written, and no
Cognito token or provider metadata is exposed.

## Refresh Rotation

The first successful use of refresh generation N returns a new access
credential and refresh credential for exactly one child generation N+1.
Refresh credentials are one-time members of a session family, subject only to
idempotent replay of that committed response: for everybody during the grace
window, and for the client that sent a `repeat_key` as long as Lost answers
below allows.

The refresh transaction locks the session family and presented credential row
with `SELECT ... FOR UPDATE` on PostgreSQL and also uses an optimistic version
predicate. A version conflict retries a bounded number of times or returns a
retryable temporary error; it never issues an untracked credential.

On first use:

1. Validate the hash, family state, original absolute expiry, and credential
   state while holding the lock.
2. Fix one transaction `now` and calculate the child access expiry as
   `min(now + MOBILE_AUTH_ACCESS_TTL_SECONDS, family_absolute_expires_at)`.
3. Calculate `coverage_deadline` and `renewal_trigger` with the same formulas
   used by login.
4. Renew the encrypted Cognito token set when its verified access-token expiry
   is at or before `renewal_trigger`. Verify that the resulting provider access
   token expires strictly after `coverage_deadline`.
5. Select the active derivation-key version and fixed child issuance and expiry
   timestamps.
6. Mark the presented refresh credential consumed, set its grace deadline, and
   record the child generation, key version, child row identifiers, and fixed
   issuance and expiry timestamps.
7. Revoke access credentials belonging to generations older than the new
   generation.
8. Derive exactly one access/refresh pair, create exactly one hashed access row
   and one hashed refresh row, and link them from the consumed parent.
9. Increment the family version once and commit all provider and opaque
   credential changes atomically.
10. Return the raw derived credentials only from process memory with the stored
   issuance and expiry timestamps.

If renewal fails temporarily or the renewed, fully validated provider access
token still expires at or before `coverage_deadline`, the transaction rolls
back. The parent remains unconsumed, no child or opaque credential row is
created, no credential is returned, and the response is retryable
`AUTH_TEMPORARILY_UNAVAILABLE`. A safe structured event records only request
ID, family identifier, key version where applicable, and a redacted failure
category.

### Lost answers (amended 2026-12-26)

A client may send an optional `repeat_key` next to `refresh_credential`: 32
secure random bytes as unpadded base64url, exactly 43 characters. It creates one
value per refresh credential, saves it before the first send, sends the same
value with every repeat of that credential and drops it once the new pair is
saved. The server stores only a SHA-256 of it under its own label
(`MobileRefreshCredential.repeat_key_hash`, on the consumed parent) and never
returns or logs the value or the hash. A missing or malformed value is not an
error; the renewal then follows the short grace below.

Every consumed parent returns its one replacement for
`MOBILE_AUTH_REFRESH_RETRY_GRACE_SECONDS` after the renewal. This deadline is
never moved. After it, only a presentation with the same `repeat_key` is
answered, and only

- while the replacement is unused: `MobileAuthSession.used_generation` equals
  the parent's generation and the child is unconsumed; or
- up to the same short grace after `used_at`, the first use of the replacement,
  for copies already on their way.

Everything else is reuse and revokes the family. It is always the one existing
pair; no second pair is ever created. When less than half an access lifetime is
left on an unused replacement, a presentation with the same `repeat_key` gives
the same access row a new full lifetime, never past the family's absolute
expiry, after the usual provider coverage check. The provider call holds no
lock; the write revalidates the family version and the rule under the family
and parent locks. A repeat that loses this race is `refresh_conflict`
(retryable), never reuse.

`used_generation` is the newest generation this build knows somebody has
presented since the last renewal with a `repeat_key`. It says nothing about who
that was. NULL means nothing is recorded: the last renewal carried no
`repeat_key`, or an operator closed the late repeats. Uses served by an earlier
build are missing. A renewal with a `repeat_key` records the presented parent. Presenting a newer access credential records it in its own commit after
the revocation and absolute-expiry checks and before the access-expiry and
provider checks; presenting a newer refresh credential records it before the
provider call. A request that is refused after that point still counts as a use.
One that is refused before it does not: a rate limit (429), an unknown route or
method, a route without mobile sign-in, or a renewal while the stored provider
expiry is missing. If the use cannot be saved, the answer is retryable
`AUTH_TEMPORARILY_UNAVAILABLE`. After it is saved the session is read again, so
one that ended at that moment is refused as ended.

A renewal without a `repeat_key` sets both columns to NULL. A client that never
sends one causes no additional write; after a renewal that carried one, the
first use is still recorded. When the first use is itself a renewal without a
`repeat_key`, there is no short grace after it: the older credential is reuse at
once.

Logout, credential change, account deletion and the absolute expiry end the
window at once.

Security effect. A stolen consumed credential without its `repeat_key` has the
short grace after the renewal and nothing more, as before this amendment. If a
thief and the device hold the same current credential, the first renewal
decides the `repeat_key`: the later renewal by the other holder ends the family
once the short grace has passed, whoever was first and whether or not the new
pair was used. Two holders that both renew inside the short grace receive the
same pair and are not told apart by that renewal; this is also as before. The
`repeat_key` protects nothing against somebody who can read the device's
storage, because it is kept next to the credential. Every repeat answered after
the short grace logs `refresh_late_repeat` with the family identifier.

Builds from before this amendment ignore the columns and record neither a use
nor a `repeat_key`.

- While both run, a replacement that only an earlier build has served can still
  look unused, to the client that knows its `repeat_key` and to nobody else.
  After the last process of the earlier build has stopped,
  `flask mobile-auth-close-repeats --apply` returns live sessions to the short
  grace until their next renewal. A device whose renewal answer was just lost
  and which repeats it after that must sign in again. At the first release no
  session has a `repeat_key` yet, so there is nothing to change.
- After an earlier build renewed an unused replacement, the start check may keep
  asking for the older derivation key, at most until the family's absolute
  expiry. That is only stricter than necessary.
- Going back: a process of the earlier build that is already running keeps
  working, but a new web process of it does not start on the migrated database, neither in
  the read-only mode (`unknown_revision`) nor in the self-migrating one ("Can't
  locate revision"). The preferred way back is a new commit that undoes the code
  and keeps the migration file. Otherwise stop every process of this build, run
  `FITX_SKIP_DB_INIT=1 flask --app starter db downgrade 8cd4850fe042` with THIS
  build's image, then start the earlier one. The downgrade drops only the three
  columns: sessions stay signed in and have the short grace.

### Repeats

A concurrent or repeated presentation of the same parent inside grace waits for
the family and parent locks. It then observes the committed child, recomputes the
same access/refresh pair, verifies both SHA-256 hashes in constant time against
the linked child rows, and returns that pair with the originally stored
timestamps. This replay path performs no write, version increment, child
creation, access creation, or Cognito renewal. A missing derivation key, missing
child, or hash mismatch returns retryable `AUTH_TEMPORARILY_UNAVAILABLE`, emits a
redacted high-severity event, and never issues a different or untracked pair.

Use of a consumed credential after grace, except a repeat with its `repeat_key`
as described under Lost answers, or of any known revoked refresh credential is
credential reuse. The entire affected local session family is irreversibly
revoked, its Cognito ciphertext is cleared, and the response is
`AUTH_REFRESH_FAILED`. An unknown random credential cannot be associated with a
family and therefore returns the same error without affecting other sessions.

Refresh rotation is an AxisAI rule independent of Cognito refresh-token
rotation.

## Idempotent Credential Derivation

`MOBILE_AUTH_DERIVATION_KEYRING` is an independently managed keyring. Its raw
keys are never stored in the database or logs and are not the Fernet key. For
key version V, the credential codec first derives a 32-byte replacement subkey
with HKDF-SHA-256 from the configured root key. The HKDF salt is the ASCII bytes
`axisai/mobile-auth/credential-derivation/salt/v1`. Its info is the ASCII bytes
`axisai/mobile-auth/replacement-subkey/v1`, one NUL byte, the unsigned 16-bit
big-endian byte length of the canonical ASCII family identifier, the family
identifier bytes, then unsigned 64-bit big-endian parent and child generations.

The codec then computes two HMAC-SHA-256 PRF outputs over the presented raw
parent refresh credential. Each message is its fixed ASCII label
(`axisai/mobile-auth/access/v1` or `axisai/mobile-auth/refresh/v1`), one NUL
byte, and the decoded 32 parent bytes. The 32-byte outputs are encoded with
unpadded base64url. This explicit HKDF and HMAC domain separation prevents
cross-purpose key reuse and does not use raw Fernet material as an HMAC key.

The consumed parent persists only non-secret derivation context: key version,
parent and child generations, linked child row identifiers, original child
issuance time, access expiry, refresh expiry, and grace deadline. Credential
rows still persist only indexed SHA-256 hashes. The parent raw credential is
supplied again by the retry and is never persisted.

Key rotation adds a new key version before making it active. A version used for
issuance must remain available until every parent issued with it is outside its
retry-grace interval, including configured clock-skew and deployment-drain
allowance represented by
`MOBILE_AUTH_DERIVATION_KEY_RETENTION_BUFFER_SECONDS`. Startup validates the
active key and every configured retained key. Startup/readiness preflight rejects
a deployment if a replayable parent references a missing version. A key version
cannot be removed until the last referencing grace deadline plus the retention
buffer has passed. For a parent with a `repeat_key` it is also needed while the
replacement is unused, at most until the family's absolute expiry, and for the
short grace plus the buffer after the first use. Replays always use the recorded
version, while new first-use rotations use the active version.

To remove a version sooner, make another version active in every process first,
then run `flask mobile-auth-retire-key VERSION` (it counts) and again with
`--apply` (it ends the sessions that still need the version; those users sign in
again), and remove the version last. Sessions that need another version are not
touched; this is asked again under the family lock before each one. Within the
short grace plus the buffer after the switch the start check can still find a
new reference; run the command again then.

For a version that leaked this is not enough: with an old refresh credential and
the family identifier, which is in the logs, it also gives credentials that are
already in use. `--leaked` therefore ends every live session that ever got a
credential from that version. Sessions that never did are not touched.

Every session is ended in its own commit and then signed out at the provider
before the next one. A storage failure stops the command with the number done so
far; running it again continues with the rest. Only a process killed between
those two steps can leave one provider sign-in to expire by itself.

## Cognito Token Renewal

The encrypted Cognito token set remains attached to the mobile session family.
During refresh, the backend checks the verified stored Cognito access expiry
while the family lock is held. It renews with the encrypted Cognito refresh token
when:

```text
cognito_access_expires_at <= max(
    now + MOBILE_AUTH_COGNITO_EXPIRY_LEEWAY_SECONDS,
    child_access_expires_at + MOBILE_AUTH_VALIDATION_CLOCK_SKEW_SECONDS
)
```

This retains the proactive 60-second provider leeway while also guaranteeing
that Cognito validation material outlives the opaque child access credential and
the validator's allowed clock skew.

Successful provider renewal atomically replaces the encrypted Cognito access
token, optional ID token, optional rotated Cognito refresh token, and provider
expiry before mobile credentials are committed. A definitive Cognito refresh
failure revokes the local family and returns `AUTH_REFRESH_FAILED`. A temporary
Cognito/network failure preserves the family and old refresh credential state,
rolls back the transaction, and returns retryable
`AUTH_TEMPORARILY_UNAVAILABLE`.

Renewed-token validation uses refresh-specific classification. Invalid
signature, malformed token, wrong issuer, wrong audience/client, wrong
`token_use`, expiry, missing required claims, and verified-subject mismatch are
definitive: only the affected family is irreversibly revoked, Cognito ciphertext
is cleared, all local credential rows are revoked, and `AUTH_REFRESH_FAILED` is
returned after the revocation commit succeeds. `jwks_unavailable` and temporary
Cognito/network failures remain retryable and preserve the parent and family.
`/api/v1/auth/refresh` never exposes the login-only
`AUTH_INVALID_CREDENTIALS` code.

The renewed access JWT is fully validated before its `exp` is trusted. It must
expire strictly after
`child_access_expires_at + MOBILE_AUTH_VALIDATION_CLOCK_SKEW_SECONDS`.
Insufficient renewed lifetime is classified as temporary provider coverage
failure: the transaction rolls back without consuming the parent or issuing
opaque credentials and emits a safe structured event without provider text or
token material.

A replay inside grace, or of an unused replacement with enough access lifetime
left, returns the already committed opaque pair without a provider call. Only
the first N-to-N+1 transition and the lifetime extension of an unused
replacement may renew Cognito.

The current Cognito app client uses `REFRESH_TOKEN_AUTH` according to repository
configuration. PR4 does not enable or assume Cognito refresh-token rotation.
If Cognito rotation is later enabled, the provider adapter must move to
`GetTokensFromRefreshToken` and persist the returned provider refresh token in
the same locked transaction.

## Protected Mobile Requests

Protected `/api/v1/` routes accept only:

```text
Authorization: Bearer <AxisAI opaque access credential>
```

They never authenticate from Flask-Login or browser cookies. The middleware:

1. Hashes and resolves the active access credential.
2. Rejects expired or revoked credentials with
   `AUTH_SESSION_EXPIRED`.
3. Decrypts and validates the Cognito access token signature, issuer,
   client/audience, expiry, `token_use=access`, and `sub`.
4. Requires the access row's family `user_id`, family `cognito_sub`, validated
   token `sub`, and resolved local `User.cognito_sub` to agree.
5. Places the resolved user and verified claims in dedicated request context.

Client-supplied user identifiers never select application data.

## JWKS Availability

JWKS entries are cached by `kid`. A token with a cached matching key is verified
with that key even if a refresh fetch temporarily fails. Signature failure with
a cached matching key is definitive cryptographic invalidity.

When no cached matching `kid` exists, the validator fetches JWKS once. A
temporary fetch failure then returns `AUTH_TEMPORARILY_UNAVAILABLE` and preserves
the session because verification could not proceed. It must not be mapped to an
invalid signature or forced logout. A successful refresh that still lacks the
token's `kid` is a definitive validation failure.

## Logout and Revocation

Logout accepts an available mobile access or refresh credential and is
idempotent. While holding the family lock, it:

1. Copies the provider refresh token into request-local memory if available.
2. Marks the local family revoked.
3. Revokes all access and refresh credential rows.
4. Clears the encrypted Cognito token columns.
5. Commits the local revocation.

After the commit, local logout is complete. The backend attempts Cognito
`RevokeToken` using only the request-local provider token. Provider failure is
logged with request ID, family identifier, safe provider category, and a metric
or structured event. It never restores local state, exposes raw provider text,
or changes the response.

Logout returns `204 No Content` after local revocation, including repeated calls
for an already revoked or unknown credential. The client clears local
credentials regardless of remote outcome. `AUTH_LOGOUT_FAILED` is not part of
the normal PR4 client contract.

Revocation is per mobile session family. Other device families remain locally
valid. Cognito `RevokeToken` is preferred over `GlobalSignOut`; live app-client
support for token revocation must be verified and documented but is not mutated
or deployed in PR4.

## Current User

`GET /api/v1/account/me` returns only fields supported by the existing model:

- `username` as the current public account identifier
- `display_name` from `full_name` with username fallback
- `profile_complete` — the canonical onboarding rule
  (`account_profile.onboarding_state`: flag AND canonical `UserSession`), the
  same answer the first-plan prerequisite gives (LP-03)
- `preferred_language`
- `goal` — the locale-independent token `lose_weight` / `build_muscle`, or
  `null` when the stored value is not a canonical goal; never the stored
  Turkish literal (LP-03)
- `goal_type`

`PUT /api/v1/account/profile` (LP-03, [MOBILE_ONBOARDING.md](../MOBILE_ONBOARDING.md))
answers with exactly this projection.

`PUT /api/v1/account/language` (LP14 PR-D) also returns this same
`account_projection` with HTTP 200 after commit. Its closed JSON object is
exactly `{"language":"en"}` or `{"language":"tr"}`; no normalization or
extra keys are accepted. The verified Bearer principal selects the owner;
only `User.language` is written. Repeated values succeed without side effects.
It reuses account/profile's verified-user default limiter (`DEFAULT_RATELIMIT`,
600 per hour by default) and the mobile feature gate, no-store and CSRF policy.
Invalid bodies return 400 `LANGUAGE_INVALID_REQUEST` (retryable=false), and
storage/projection failures return 503 `LANGUAGE_TEMPORARILY_UNAVAILABLE`
(retryable=true), using the envelope below. Missing Bearer credentials use
401 `AUTH_SESSION_EXPIRED`; throttling uses 429 `AUTH_RATE_LIMITED` with
`Retry-After`. Account/profile's closed replacement body and web
`POST /set-language` remain unchanged. This updates the local account language
only; Cognito locale is not synchronized.

Units, a separate onboarding flag, public UUID, and provider account state are
omitted because the backend does not currently store authoritative values for
them. Authentication provider identifiers and database primary keys are not
returned.

## Error Contract

Every non-204 error uses:

```json
{
  "error": {
    "code": "AUTH_INVALID_REQUEST",
    "message": "Safe user-facing message.",
    "retryable": false,
    "request_id": "server-generated-request-id"
  }
}
```

| Condition | HTTP | Code | Retryable | Client action |
|---|---:|---|---|---|
| Missing, malformed, or non-JSON input | 400 | `AUTH_INVALID_REQUEST` | false | Correct request |
| Invalid or unknown login credentials | 401 | `AUTH_INVALID_CREDENTIALS` | false | Correct credentials |
| Verification required | 403 | `AUTH_VERIFICATION_REQUIRED` | false | Start verification flow |
| Login or refresh throttled | 429 | `AUTH_RATE_LIMITED` | true | Honor `Retry-After` |
| Access credential missing, invalid, revoked, or expired | 401 | `AUTH_SESSION_EXPIRED` | false | Attempt one refresh if available |
| Refresh credential invalid, expired, revoked, or reused | 401 | `AUTH_REFRESH_FAILED` | false | Clear credentials and return to login |
| Cognito, JWKS, database-lock, or network failure classified as temporary | 503 | `AUTH_TEMPORARILY_UNAVAILABLE` | true | Preserve credentials and retry |
| Successful or repeated logout after local revocation | 204 | none | n/a | Clear local credentials |

Provider account-disabled responses that are not distinguishable from invalid
credentials by a stable Cognito error code remain
`AUTH_INVALID_CREDENTIALS` to avoid account enumeration. PR4 does not inspect
raw provider message text to manufacture `AUTH_ACCOUNT_DISABLED`.

## Web, CSRF, and CORS Compatibility

The existing web `/login`, `/logout`, password recovery, Flask-Login,
`CognitoSession`, cookie settings, redirects, and `@require_auth` behavior are
unchanged.

The `/api/v1/` blueprint is explicitly API-only and ignores browser cookies.
Its state-changing routes are excluded from browser synchronizer-token CSRF only
because they never authorize with ambient cookies. Existing CSRF checks remain
unchanged for every web route. No CORS origin is added and wildcard production
CORS is prohibited.

## Security and Observability

- Passwords, Authorization headers, raw credentials, token hashes, Cognito
  tokens, and provider payloads are never logged.
- Request IDs are always server-generated and returned in errors.
- Authentication headers are excluded or redacted from telemetry.
- Login keeps existing fail-closed distributed throttling.
- Refresh and logout receive per-IP and per-credential-family limits without
  logging the credential or hash.
- Revocation, refresh reuse, temporary JWKS failure, provider renewal failure,
  and remote logout-revocation failure emit safe structured events.
- Cognito ciphertext is cleared when a family is revoked or expires. Expiry
  cleanup is idempotent and tested.

## Infrastructure Boundary

No live Cognito or AWS configuration is changed. PR4 documents the following
undeployed checks or future IaC work:

- Verify the current app client has no secret or keep any secret server-only.
- Verify `EnableTokenRevocation` for per-session `RevokeToken`.
- Record access, ID, and refresh token lifetimes.
- Record Cognito refresh-token rotation state.
- Keep `PreventUserExistenceErrors=ENABLED`.
- Keep required password and refresh auth flows until a reviewed migration.
- Move the console-managed user pool/app client into reviewed IaC or strengthen
  the existing drift check.

## Deferred Flows

Flutter secure storage, Flutter refresh interception, authenticated mobile
routing, and all non-auth product APIs remain deferred. (Registration and
verification: see the LP-01 amendment above; password recovery: the LP-02
amendment; account deletion: LP-11, docs/MOBILE_ACCOUNT_DELETION.md.)

## Rollback

The mobile blueprint and middleware are additive. Rollback disables or removes
the `/api/v1/` mobile auth registration while leaving web routes unchanged.
Database changes are expand-only: new mobile session tables can remain unused
after code rollback. No existing table or column is removed or reinterpreted.
Active mobile clients must be treated as signed out after rollback.
