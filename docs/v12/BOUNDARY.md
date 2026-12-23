# V1.2 integration lane: development boundary

Founder task `AXISAI-V12-BACKEND-PRODUCT-EVOLUTION-KICKOFF` (2026-12-16).

## Baseline

| Item | Value |
|---|---|
| Integration branch | `v12/integration` |
| Branch point | `main` `b713eee1be19d3daf3a3bb03d27e0d5b195f2d01`, tree `3b31b1121d05f6fac6f31961fe8b5819d30a3cb0` (#602) |
| Production backend | `e4c865ff`, unchanged; `b713eee1` differs from it only in `infra/cognito-email-sender/src/requirements.txt` |
| Alembic head at branch point | `b4e32c7d9a61` |
| Mobile baseline (WS-B) | build 101127 source `57df5628`; v1.0.1 UX head `60c1c660` (#248) contains it |
| Not included | PR #600 (FU-RQ-01, v1.0.1, merge HOLD). Merge it into `main` first, then merge `main` into `v12/integration`. Never cherry-pick it. |

## Rules

1. **Isolation.**
   - Nothing on this lane deploys. `deploy.yml` runs only after CI on `main`.
   - No production deployment, App Store submission, production switch change or activation of a new capability without a separate founder decision.
   - Build 101127 and the V1.0 release stay frozen.
2. **Branches.**
   - Work goes on `v12/<ws>/<topic>` (for example `v12/ws-a/consent-capability-request`).
   - A PR targets `v12/integration`; a PR to `v12/integration` runs CI.
   - One risk-based independent delta review per PR, by a non-author.
   - Focused tests run on the files a PR touches; no repeated qualification cycles.
3. **Compatibility with 101127.** The V1.2 backend must keep serving the 101127 client unchanged:
   - request and response changes are additive only;
   - a new request field is optional, and leaving it out keeps the current behaviour and the current idempotency fingerprint;
   - no field is removed or renamed and no enum value is narrowed.
4. **Consent and data processing.**
   - Changing an existing `ai_consent.POLICIES` entry, a disclosure text or a `LAUNCH_VERSIONS` mapping needs a new approved disclosure version, which is a founder/WS-C decision.
   - Adding a new data category or a new provider recipient also needs one.
   - Grouping, presentation and request flows may change; grants, records and withdrawal semantics may not.
5. **Migrations.**
   - Only one Alembic head is allowed on `v12/integration`.
   - A new revision chains from the integration head at the time it merges; rebase first.
   - A revision that has merged is never edited.
6. **Shared files.** Changes follow the ownership table in `IMPLEMENTATION_MAP.md`. A change to a file another workstream owns needs that owner's review on the PR.
7. **Escalate only** concrete product, security, data-processing or compatibility blockers.
