# WS-E handoff: V12-06 to V12-09 (Pump Check and Weekly Check-in)

**Base:** `v12/integration`. **Branches:** `v12/ws-e/<topic>`. **PR target:** `v12/integration`.

Read `BOUNDARY.md` first. Your files are listed under WS-E in `IMPLEMENTATION_MAP.md`.

## V12-06 Pump Check timestamp (quick win, merge first)

**Where:** `app/blueprints/mobile_pump_checks.py:69` reads the `captured_at` form field, and `app/services/mobile_pump_checks/service.py` `parse_captured_at` requires it.

**Deliver:**
- If the field is absent, `captured_at` is the server's UTC time at submission, taken once inside the request.
- A supplied value keeps today's validation, and a replay keeps its stored value.
- The idempotency fingerprint for a request that supplies the field is unchanged.
- An absent-field request has a stable fingerprint: the replay returns the first stored row and never re-stamps it.

**Tests:** absent field, supplied field (unchanged), replay of an absent-field request, and history ordering.

## V12-07 Pump Check analysis v2

**Reuse:**
- `mobile_pump_checks/analysis.py`: `PROMPT_BODY`, schema v1, `parse_analysis` and `_plain_text` with the Turkish twins (`_TR_*`).
- `docs/PUMP_CHECK_RESPONSE_QUALITY.md`.

**Deliver:**
- Longer personalized commentary grounded in the photo, the user's goal and the authorized context. Use only the `pump_check.analysis` categories: `fitness_image`, `fitness_context`, `personal_free_text`.
- Schema v2 behind an additive version member, with v1 kept for 101127.
- The validator keeps refusing body-fat and weight numbers, medical claims and norm comparisons.

**Body-fat estimation** is a separate evaluation track: no endpoint and no number in any response. Return a short evaluation design (dataset, metric, acceptance bar) instead.

**Real-model check:** use the existing out-of-repo A/B harness pattern, staging only.

**101127 wire (WS-A compat fix on `v12/ws-a/v12-07-legacy-compat`).** Build 101127 parses `pump_check` and `pump_check.analysis` with `exactKeys`, so `personalized_analysis` is published only to a client that sends `?include_personalized=1` on `POST /api/v1/pump-checks` or `GET /api/v1/pump-checks/<id>`. The value must be exactly one `1`; anything else is `400 INVALID_PUMP_CHECK_REQUEST` before any upload, analysis or row. The opt-in is a read projection and is not part of the idempotency fingerprint. `analysis` never carries `coaching_feedback`, and the history list never carries either member. Stored coaching does not make a check non-comparable: the comparison source gate parses with `allow_coaching=True`. Tests: `tests/test_mobile_pump_check_api.py` (`LEGACY_PUMP_CHECK_KEYS`).

## V12-08 Pump Check historical comparison

**Escalation before implementation.** `mobile_api.create_pump_check_comparison` is in `_CLOSED_ENDPOINTS` (`app/blueprints/ai_consent.py`) and absent from `ai_launch.NATIVE_ENDPOINTS`, so comparisons are refused today. Opening the endpoint under the `vision` binding (`pump_check.analysis`) sends two of the user's photos in one call. The founder/WS-C must confirm that the published `pump_check.analysis` text covers this. If it does not, a new disclosure version is needed (BOUNDARY §4).

**Reuse:**
- `mobile_pump_check_comparisons/{service,analysis,identity}.py`.
- `mobile_pump_checks/history.py` for the owner-only keyset read.

**Deliver:**
- Comparable-image selection: same owner only, an earlier Pump Check whose photo is still stored, with analysis consent held when both photos were taken. Use a pose/angle match where metadata exists, otherwise the nearest earlier photo at least 7 days old.
- Run the comparison inside the regular Pump Check flow.
- Longitudinal observations go through the existing comparison validator.
- A migration only if the link cannot be derived (one head, BOUNDARY §5).

## V12-09 Weekly Check-in v2

**Reuse:**
- `weekly_review/evidence.py` (`load`: current, previous FULL row, weight day), `contract.py` and `provider.py`.
- `mobile_weekly_checkin/history.py` (`build_history`) and `progress_history.fetch_qualifying_checkins`.

**Deliver:**
- Evidence gains trend windows over the last N stored FULL check-ins: the value series and a direction per metric.
- An absent window is absent, never imputed.
- Recommendations are keyed to the evidence keys, and the contract validator refuses any key not in the evidence.

**Limits:**
- Same purpose (`coach.weekly_checkin_review`) and categories (`body_metrics`, `recovery_ratings`, `fitness_checkin`). No nutrition or training data enters unless a new disclosure exists.

**101127 wire (WS-A compat fix on `v12/ws-a/v12-09-legacy-compat`).** Build 101127 parses the evaluation with `_hasKeys` (exactly `language`, `summary`, `changes`, `next_week_actions`), so `GET /api/v1/progress/check-ins/<id>/evaluation` returns the stored `longitudinal` member only with `include_longitudinal=1` (exactly one `1`, any `contract_version`; anything else is `400 CHECKIN_INVALID_REQUEST`). Stored reviews are never rewritten. **Input budget:** the provider gets each trajectory as `{scale, direction, count}` (`contract.provider_evidence`), never the points; the full points are still rendered by `validate` from the server's evidence. With every point, about four earlier check-ins exceeded the `coach_weekly_review` input budget (4096) and the review was refused before dispatch (`tests/test_weekly_review_pg.py::test_six_istanbul_weeks_allow_only_five_durable_admissions` failed on `425746cc`). Tests: `tests/test_weekly_review.py` (`LEGACY_EVALUATION_KEYS`, full-window budget) and `tests/test_weekly_review_pg.py::test_101127_evaluation_read_is_exact_and_longitudinal_is_opt_in`.

**Evidence to return:** branch, head SHA, focused test count, wire delta for WS-B, and the V12-08 escalation answer.
