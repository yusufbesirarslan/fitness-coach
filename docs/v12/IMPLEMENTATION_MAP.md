# V1.2 implementation map

Paths are relative to the repo root at the branch point `b713eee1`. "Reuse" names what already exists in the source.

## Scope to source

| Item | WS | Reuse (existing source) | Change | Wire (WS-B) |
|---|---|---|---|---|
| V12-01 Food logging | D | `mobile_log_food/{parsing,commands,fingerprint,service}.py` (`parse_provider_quantity`, Decimal, bound 1000); `GET /nutrition/foods/fatsecret/<id>/servings`; `PATCH /nutrition/logs/<token>` | Fractional and gram amounts on the existing `quantity` (serving basis plus optional gram basis where the provider gives `metric_serving_amount`); macro recalculation on PATCH; persistence round-trip tests. The fingerprint stays the same for current bodies. | `POST`/`PATCH /api/v1/nutrition/logs` gain an optional `portion` basis; servings response gains gram metadata |
| V12-02 QR menu v2 | D | `menu_fetch.py` (`_safe_requests_get`, `_validate_menu_url`), `menu_remote.py`, `menu_extract.py`, `menu_ocr.py`, `menu_parse.py`, `menu_analysis.py`, `mobile_menu.py`; offline wire `tests/menu_wire_support.py` | Acquisition ladder: static HTML, JSON-LD/structured data, PDF, image OCR, bounded dynamic fallback. Add an extraction quality score and benchmark fixtures from real restaurant menus. SSRF and size/time limits stay in `menu_fetch`. | `POST /api/v1/nutrition/menu/analyze`: additive `quality`/`source_kind`; DTO v1 keys unchanged |
| V12-03 Unified onboarding consent | A | `ai_consent.status`/`mutate` (one purpose per POST, `expected_generation`), `ai_consent_disclosures.available_disclosures` | Server-owned `disclosure_groups` (Training, Nutrition, Coach & Weekly Check-in, Visual Progress) in the consent status. Grants stay per purpose. **Done on WS-A branch.** | `GET /api/v1/ai-consent` gains additive `disclosure_groups` |
| V12-04 Coach permission request | A | `coach_plan_tools/capability_request.py` (`offerable`, `requested_this_turn`, `turn_effect`), `coach_confirmation.ground_provider_reply` | An offer comes only from the model's `request_coach_capability` call; intent quality lives in the model-facing policy (`system.CAPABILITY_REQUEST_*`, tool description). The server fallback was removed in Task 05 (founder Option B). **Done on WS-A branch.** | none; existing `plan_effects.capability_request` |
| V12-05 Coach full plan transformation | A | `plan_mutation/{commands,service,journal,fingerprint}.py`, `coach_plan_tools/{executor,proposals}.py`, `plan_confirmation`, `training_generation/service.py`, `training_plan_replacement` | Batch command (list of existing commands) applied atomically under one proposal, one confirmation, revision check (`lineage_id`/`mutation_version`), journal undo. Whole-plan generation proposal goes through the replacement-proposal path. | `plan_effects.training_plan` gains a batch summary (additive) |
| V12-06 Pump Check timestamp | E | `mobile_pump_checks/service.py` `parse_captured_at` (required now) | Omitted `captured_at` → server time at submission; idempotency fingerprint unchanged when the field is supplied | `POST /api/v1/pump-checks`: `captured_at` optional |
| V12-07 Pump Check analysis v2 | E | `mobile_pump_checks/analysis.py` (PROMPT_BODY, schema v1, validator `_plain_text` with TR twins), `vision_images.py` | Longer personalized commentary grounded in goals and authorized context, under the `pump_check.analysis` categories only (`fitness_image`, `fitness_context`, `personal_free_text`). The validator keeps refusing body-fat numbers. Body-fat estimation is a separate evaluation track and is not exposed. | analysis schema v2 behind an additive version field |
| V12-08 Pump Check comparison | E | `mobile_pump_check_comparisons/{service,analysis,identity}.py`, `POST /api/v1/pump-check-comparisons` | Select a comparable prior image (owner-only, same pose/angle metadata, consent at both capture times), call the comparison in the regular flow, and produce longitudinal observations | Pump Check response gains optional `comparison` ref |
| V12-09 Weekly check-in v2 | E | `weekly_review/{evidence,contract,provider}.py`, `mobile_weekly_checkin/history.py` (`build_history`), `progress_history` | Evidence adds recent trend windows from actual stored check-ins; missing history stays absent (never invented); recommendations keyed to evidence | `GET /progress/check-ins/<id>/evaluation`: additive fields |
| V12-10 Split preference | A | `training_generation/preference_contract.py`, `models.TrainingPreferences`, `mobile_training_generation/contract.py`, `prompt_builder.py`, `semantic_validator.py` | `bolunme` preference (otomatik, tum_vucut, itis_cekis, itis_cekis_bacak, ust_alt, bolgesel), per-day role pattern, prompt directive and split validation. **Contract done on WS-A branch; generation wiring next.** | `POST /api/v1/training/plans`: optional `bolunme`; `GET /training/preferences` reports it |

## Shared-file ownership

| File / area | Owner | Others |
|---|---|---|
| `ai_consent.py`, `ai_consent_disclosures.py`, `coach_capabilities.py`, `ai_launch.py` (`NATIVE_ENDPOINTS`, allowance extensions) | WS-A | Review-only. A new purpose, category or text is a founder/WS-C decision (BOUNDARY §4). |
| `ai_coach.py`, `coach_confirmation.py`, `coach_plan_tools/*`, `plan_mutation/*`, `training_generation/*`, `mobile_training_generation/*`, `general_training_plan/*` | WS-A | |
| `mobile_log_food/*`, `nutrition_native/*`, `blueprints/mobile_nutrition.py`, `fatsecret*`, `menu_*.py`, `mobile_menu.py` | WS-D | |
| `mobile_pump_checks/*`, `mobile_pump_check_comparisons/*`, `pump_checks.py`, `vision_images.py`, `weekly_review/*`, `mobile_weekly_checkin/*`, `weekly_checkin/*` | WS-E | |
| `locales/en.json`, `locales/tr.json` | shared | Add keys only under your own namespace (`coach.*`/`consent.*`/`training.*` A, `nutrition.*`/`menu.*` D, `pump_check.*`/`checkin.*` E). Never edit another workstream's key. |
| `migrations/versions/` | shared | One head (BOUNDARY §5). Expected migrations: V12-08 (comparison link, if not derivable) and V12-05 (none expected; journal reuse). |
| `app/blueprints/mobile_api.py`, feature-gate, Sprint 12/13 path inventories | shared | Each new route path is added by exact path in the PR that adds the route. |
| `app/models.py` | shared | Owner review on any model you do not own. |
| `CLAUDE.md` | shared | Append one entry per merged slice. |

## API dependencies and order

1. **WS-A contracts first**, because WS-B consumes them: `disclosure_groups` (V12-03) and `bolunme` (V12-10) are on the WS-A branch now. V12-05 batch effects come after.
2. **WS-D and WS-E are independent** of WS-A apart from the shared files above. V12-06 is a quick win that can merge first.
3. **V12-07 depends on V12-03** only for presentation: the purpose and categories are unchanged. V12-08 reuses comparison consent as it exists.
4. **WS-B** targets the additive wire members above. Every new member is optional, so 101127 keeps working (BOUNDARY §3).
