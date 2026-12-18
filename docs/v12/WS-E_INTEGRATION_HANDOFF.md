# WS-E integration handoff (V12-06 to V12-09, FD-4, FD-5)

For WS-B (wire) and WS-A (consent and merge order). Branch `v12/ws-e/integration-composed` is the composed evidence tree. The slices are reviewed and merged from their own PRs, not from here.

## Opt-ins

Each is read exactly as written. Build 101127 sends none of them and gets its exact legacy objects.

| Feature | Request | Added member | Malformed value |
| --- | --- | --- | --- |
| Personalized Pump Check (V12-07) | `POST /api/v1/pump-checks?include_personalized=1`, `GET /api/v1/pump-checks/<id>?include_personalized=1` | `pump_check.personalized_analysis` | 400 `INVALID_PUMP_CHECK_REQUEST`, before any work |
| Weekly trends (V12-09) | `GET /api/v1/progress/check-ins/<id>/evaluation?contract_version=<1 or 2>&include_longitudinal=1` | `evaluation.longitudinal`, and `evaluation.workout_evidence` under FD-5 | 400 `CHECKIN_INVALID_REQUEST` |
| Comparison dates (V12-08) | `?include_dates=1` on comparison POST and GET | `baseline_captured_at`, `current_captured_at` (UTC) | Read as not requested |
| Comparison goal marker (V12-08) | `?include_personalized=1` on comparison POST and GET | `context_used: ["goal"]` when the saved goal was sent | Read as not requested |

An opt-in changes the response only. It never widens what is sent to the provider; the stored grant decides that.

`captured_at` may be omitted on Pump Check create (V12-06). The server stamps UTC once, and a replay returns the first stored value.

## What the client may say was used

A v2 grant is permission, not use. Only these server members state use, and only for the result they belong to.

| Statement | Authority | Not used when |
| --- | --- | --- |
| The saved goal was used in this Pump Check | `personalized_analysis.context_used` contains `"goal"` | The member or entry is absent |
| The saved goal was used in this comparison | `pump_check_comparison.context_used` contains `"goal"` (requires `?include_personalized=1`) | The member is absent |
| Logged workouts contributed to this Weekly Check-in | `workout_evidence.status` is `limited` or `comparable_sets` | The status is `no_records`, or the member is absent |

- Both are stored with the result, so later consent, offer, goal or workout changes do not alter them.
- The goal value is never returned. The profile goal may have changed since, so a result note must not name one.
- Before submission only conditional wording is accurate ("can use"). Show it only when `granted_versions[purpose]` is the v2 version **and** `upgrade_disclosures` still lists that version. A v2 grant with the offer closed runs the legacy payload.

Details: `WS-E_FD4_PUMP_CHECK_GOAL_WIRE.md`, `WS-E_FD5_WEEKLY_WORKOUT_WIRE.md`.

## Comparison selection (V12-08, closed)

1. The picker uses `GET /api/v1/pump-checks` (owner only; ids and `captured_at`). The user selects or confirms the earlier photo. There is no minimum interval, so three-day and one-week pairs both work.
2. The client posts both ids to `/api/v1/pump-check-comparisons` with its own idempotency key. The server checks ownership, same body region, an earlier baseline and usable analyses.
3. #620 registers the `pump_check.comparison` disclosure and its `vision_comparison` binding, unlaunched. Until FD-1 is approved and the version is launched, the endpoint returns 403 `AI_CONSENT_DISCLOSURE_UNAVAILABLE` and nothing is sent. A `pump_check.analysis` grant does not open it.

Details: `WS-E_COMPARISON_WIRE.md`.

## Fixtures and evidence

- `WS-E_COMPOSED_WIRE_FIXTURES.json` holds responses the composed backend returned in `tests/test_v12_ws_e_composed_pg.py`. Native routes, consent, health permission, cohort gate, allowance ledger and provider admission are real there, on disposable PostgreSQL. Identity, storage, the provider SDK and the Gunicorn publication socket are not.
- This is not staging, production or real-model evidence.

## Merge order

1. #603, then #615 (WS-A).
2. #606, #608, #607 (independent of #615).
3. #611 after #608 and #615. #612 after #607 and #615.
4. #620 (after #615), then #609 last, in the same release. Never ship #620 without #609: #620 binds `vision_comparison`, and only #609 adds it to the provider taxonomy, so `tests/test_d1_launch_integration_pg.py` fails in its four `vision_comparison` cases on #620 alone.

Merging does not launch comparison. Launch still needs FD-1 and a founder GO. D-2 is decided (founder, 2026-12-18): a comparison spends the Pump Check allowance; see `docs/AI_ALLOWANCE_LEDGER.md`.

Conflicts found while composing, and their resolution in this branch:

| File | Resolution |
| --- | --- |
| `ai_input_budget.py`, `ai_model_policy.py`, `ai_allowances/execution.py`, two registry tests | Keep every new feature: `vision_goal`, `vision_comparison`, `coach_weekly_review_workouts` |
| `tests/test_finops01_provider_inventory.py` `CANONICAL` (the only #611 × #612 conflict) | Union of both sides: `coach_weekly_review_workouts` (#612) and `vision_goal` (#611), plus `vision_comparison` once #609 lands. Whichever of #611/#612 merges second takes this resolution |
| `mobile_pump_checks.py` (blueprint) | `_response` takes both `personalized` and `comparison` |
| `mobile_pump_check_comparisons/service.py` `_source_quality` | Keep #611's version (`provider_members` + `allow_coaching=True`). #609's version strips only `coaching_feedback` and would reject every goal-informed source photo |
