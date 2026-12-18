# FD-4 / FD-5 expanded consent: implementation and contracts

Authority: WS-C records 42 (FD-4/FD-5 contracts), 43 (consent architecture C-1..C-9, X-1..X-6) and 45 (pins), founder-approved. Branch `v12/ws-a/expanded-consent`, based on PR #603's head.

This is source only:
- No migration and no record rewrite.
- `LAUNCH_VERSIONS` is unchanged.
- `EXPANDED_OFFERS` is empty, so every expanded offer, grant and binding is closed in production.

Opening a purpose requires a reviewed source change that adds its version to `EXPANDED_OFFERS`. That change may be made only when **all** of these hold for that purpose (#615 review P3-2):

| Prerequisite | Pump Check (FD-4) `v12-pump-check-analysis-v2` | Weekly Check-in (FD-5) `d1-pd6-weekly-checkin-review-v2` |
|---|---|---|
| WS-E implementation merged into the same release | **#611** (Pump Check goal context: `CONSENT_FEATURE`/capture through `selected_feature`, goal payload) | **#612** (weekly review workouts: `weekly_review.provider` through `selected_feature`, workout payload) |
| Published Privacy notice | WS-C confirms Privacy §5 is published (43 P-6, 42 V-5) | same |
| Activation approval | founder GO naming this version | founder GO naming this version |

Each WS-E PR is a feature-specific prerequisite: #611 gates only FD-4 and #612 only FD-5, and neither switch may open on a release that lacks its own PR. Without it, the legacy call site still admits only under the legacy binding, so a v2 holder is refused on that path: fail closed, but a functional outage for every user who accepted v2. The two switches open independently of each other.

## Registered versions

| | Pump Check (FD-4) | Weekly Check-in (FD-5) |
|---|---|---|
| purpose | `pump_check.analysis` | `coach.weekly_checkin_review` |
| legacy L (launched) | `d1-closure02-pump-check-candidate` | `d1-pd6-weekly-checkin-review-v1` |
| expanded S (registered) | `v12-pump-check-analysis-v2` | `d1-pd6-weekly-checkin-review-v2` |
| S adds category | `fitness_preferences` (goal) | `training_history` (workouts) |
| S recipients | Sonnet 5.5 + Haiku 5.5 (= L) | Sonnet 5.5 (= L) |
| S text sha256 EN | `854ab7a6eb543fcd39798bcd6e4e0677ed60e43375914a9e8d2102bc8c1243d1` | `ab014d39e0e7487726fc4d3807de74cffd75aeaa940a5c5b42530ad22c0e5e81` |
| S text sha256 TR | `eca73d99956c02f2c6474ba9282296b0a88fa0913b1346a157727cb3a9a05a2f` | `1b2894126544a69b8c341c2c2d9ac70b1638b294130cfa2e6f1f76dda4d2893a` |
| S `contract_digest` | `9abfe95d6b91362d9650ea825c0672a0aee08a6dd302750ec0de9cf1ddef6a55` | `49f2ef9d056a2d0f00e0af449247ade174c687e98aadca9662d655daa507f869` |
| legacy feature (binding) | `vision` | `coach_weekly_review` |
| expanded feature (binding) | `vision_goal` | `coach_weekly_review_workouts` |

The full text digests are pinned in `tests/test_v12_expanded_consent.py::PINS`. The weekly v2 in-app copies are `app/services/weekly_review/PD6_DISCLOSURE_V2.{en,tr}.txt`; the v1 files are untouched.

The S→L relation (`ai_consent.EXPANSIONS`) is static. It is honoured only while `covers(S)` holds:
- same purpose;
- categories a strict superset;
- identical recipients and external scopes;
- both bindings exactly equal to their policies.

## WS-B: expanded-offer contract (`GET /api/v1/ai-consent`)

The legacy members `generation`, `scopes`, `available_disclosures` and `disclosure_groups` are unchanged for 101127 (C-1, T-9):
- `available_disclosures` never lists an expanded version, whether the switch is open or not.
- `disclosure_groups` is computed from it, so it is unchanged too.

The response gains two additive members:

- **`upgrade_disclosures`**: a list, `[]` until a purpose's switch opens (C-2).
  - Entries have exactly the shape of `available_disclosures` entries: `version, purpose, categories, recipients, external_scopes, contract_digest, texts, localized_texts`.
  - The list is account-independent. Show it only to a user who does not already hold the expanded version (`granted_versions[purpose] != entry.version`).
- **`granted_versions`**: `{purpose: version}` for every valid (granted, unrevoked) record. This is the TRUE stored version.
  - In the legacy `scopes`, a valid S whose L is the listed entry reads as `{"state": "granted", "version": L}` (X-2 alias for 101127).
  - V1.2 reads `granted_versions`, never `scopes.version`, to decide what the user consented to.

How the client acts on it:

- **Grant the expanded version**: `POST /api/v1/ai-consent` with the upgrade entry's own values: `action=affirmative_grant, purpose, version=S, locale, text_digest=entry.texts[locale], contract_digest=entry.contract_digest, expected_generation, request_id`.
  - Show the FULL text first (C-3). For a new V1.2 user in grouped onboarding, this is an ordinary grant once the full text has been shown (C-6 clarification).
  - Granting S while its offer is closed returns 403 `AI_CONSENT_DISCLOSURE_UNAVAILABLE` and writes nothing.
- **Decline** = send nothing (C-5). The existing L grant stays as it is.
- **New V1.2 user**: offer only S for these two purposes while the offer is open (C-8). Show the purpose's `upgrade_disclosures` entry instead of its `available_disclosures` entry.
- **Withdrawal** is per purpose, from any client (C-9, X-4). Revoking with L or S values revokes the current record, after which both bindings refuse. A later L grant creates a plain L record; S is never restored (X-3).
- **101127 re-granting L over a valid S** (X-1) keeps S.
  - `generation` goes up by 1.
  - The audit event stores the L values that were sent.
  - `granted_versions` stays S, and `scopes` still shows L.

## WS-E: authorization-selection contract

Payload selection must follow the STORED grant, never the client or the switch alone (C-4, X-5):

| stored record | switch | selected feature | payload |
|---|---|---|---|
| L | any | legacy (`vision` / `coach_weekly_review`) | v1 payload only |
| S | open | expanded (`vision_goal` / `coach_weekly_review_workouts`) | v2 payload (goal / workouts) |
| S | closed | legacy | v1 payload only (narrower than consented, never wider) |
| absent / revoked / invalid / unknown | — | `ConsentDenied("AI_CONSENT_REQUIRED")` | none |

Interfaces:
- **`ai_consent.begin_selected_operation(owner, legacy_feature, recipient, model) -> OperationAuthority`**: selection and capture in ONE account-locked transaction. Use it at the operation start instead of `begin_operation(owner, legacy_feature, ...)`.
  - Build the provider payload ONLY from `authority.feature`.
  - Inside an already active operation of the same family, the current operation is kept and never switched.
- **`ai_launch.select_operation_feature(owner, legacy_feature)`**: an advisory read under the same lock, for display or pre-checks. It authorizes nothing.

Every dispatch still rechecks:
- `_authorize` and `_check_operation` compare categories against the contract the stored grant is admitted under now (`admitted_version`).
- An expanded operation started before the switch closed is refused (`AI_CONSENT_RECIPIENT_OR_SCOPE_UNAVAILABLE`).
- Both expanded features are operation-scoped (`NATIVE_OPERATION_FEATURES`): a dispatch outside a captured operation is refused (`AI_CONSENT_PATH_UNAVAILABLE`).
- `ai_launch.admit_endpoint(owner, "vision_goal")` is refused while closed (`AI_CONSENT_DISCLOSURE_UNAVAILABLE`).

Not wired on this branch, deliberately, because that is WS-E scope:
- the existing call sites (`ai_allowances.execution.CONSENT_FEATURE["pump_check"] = "vision"`, `weekly_review.provider.FEATURE = "coach_weekly_review"`);
- the goal and workout payload builders.

While a purpose's switch is closed (`EXPANDED_OFFERS` without its version), every grant of that purpose is served the v1 payload, which is always within consent. Once WS-E's call sites (#611, #612) are merged, payload selection follows the stored grant as in the table above; the switch still decides whether an S grant is admitted as S or as L.

Out of scope here: `v12-pump-check-comparison-v1` (`pump_check.comparison`, record 42 W8-1). It needs its own purpose registration and endpoint opening.

## Tests

- `tests/test_v12_expanded_consent.py`: registration and pins; corrupt stored versions never reach a mapping lookup (`_expansion`, #615 review P3-1); C-1 (both with real `LAUNCH_VERSIONS` and with `LAUNCH_VERSIONS` empty); C-2 shape; C-7 per purpose; X-2; the C-4/X-5/V-1 matrix; operation stop on close.
- `tests/test_v12_expanded_consent_pg.py` (PG): real route, policies and cohort gate. T-1..T-9 and C-3/C-5/C-6/C-7, for both purposes; a corrupt (non-text) stored version answers GET/POST normally, fails admission closed and is repaired by an explicit grant (#615 review P3-1).
- Updated registry pins in `test_ai_consent`, `test_d1_phase2_structure`, `test_lp21_d1_operation_fencing`, `test_final_binding_coach_capability_candidates`, `consent_projection_support` and `test_v12_consent_disclosure_groups` (status key set). `test_d1_launch_integration`'s synthetic fixture now covers launched bindings only.
