# WS-B handoff: mobile contracts and integration (V1.2)

## Baseline

- **Mobile source:** start from `60c1c660` (#248, v1.0.1 UX, tree `3806b08b`). It contains build 101127's source `57df5628`. Mobile `main` (`d95ec12d`, 11-19) is stale; do not branch from it.
- **Backend:** `v12/integration`. 101127 stays frozen, and the V1.2 backend keeps serving it unchanged (BOUNDARY §3).

Every member below is additive and optional. A V1.2 client must still handle a backend without it, because production serves `e4c865ff` until a separate founder decision.

## WS-A contracts (ready on branch `v12/ws-a/consent-capability-and-split`)

### V12-03: `GET /api/v1/ai-consent`

The status gains `disclosure_groups`:

```json
"disclosure_groups": [
  {"id": "training", "purposes": ["training.plan"]},
  {"id": "nutrition", "purposes": ["nutrition.plan", "qr_menu.analysis"]},
  {"id": "coach_weekly_checkin", "purposes": ["coach.conversation", "coach.weekly_checkin_review"]},
  {"id": "visual_progress", "purposes": ["pump_check.analysis"]}
]
```

- **Order:** the groups and the purposes inside each group come in display order.
- **Content:** a group lists only purposes that are present in `available_disclosures` at that moment. A group with no available purpose is omitted.
- **Context-only purposes (WS-C record 45 §7.1, R-1):** `coach.training_plan_edit` and `coach.nutrition_plan_access` are in no group, including the `other` fallback. They stay in `available_disclosures` unchanged; offer them only from the Coach permission card and Settings, never in onboarding.
- **Granting stays per purpose.** For each purpose the user selects, send the existing `POST /api/v1/ai-consent` `{action: "affirmative_grant", purpose, version, locale, text_digest, contract_digest, expected_generation, request_id}`, one after another. Take `expected_generation` from the previous answer. A 409 means re-read the status, then continue.
- **Withdrawal is unchanged:** `action: "revoke"` per purpose.
- **Group selection is UI state only.** Show every purpose's own text. A group toggle may select all of its purposes, but each purpose stays independently deselectable.
- **Account restrictions:** an account that cannot grant a purpose gets 403 `AI_CONSENT_PURPOSE_UNAVAILABLE_FOR_ACCOUNT` for it. Show that purpose as unavailable and continue with the others.

### V12-04: `POST /api/v1/coach/messages`

No wire change. `plan_effects.capability_request = {capability, purpose}` appears only when the model calls the `request_coach_capability` tool (Task 05; the earlier server fallback that read the user's text was removed). Without that call the turn is a normal Coach reply with no card. The existing card (#235) handles it.

### V12-10: `POST /api/v1/training/plans` (AI generation)

- **Request:** optional `bolunme`, one of `otomatik` (default when absent), `tum_vucut`, `itis_cekis`, `itis_cekis_bacak`, `ust_alt`, `bolgesel`.
- **Fingerprint:** absent and `otomatik` give an identical request fingerprint (101127 bodies are unchanged).
- **Refusal:** an unsupported split/day-count combination returns the existing 422 `TRAINING_PLAN_UNSUPPORTED_CONFIGURATION`.
- **Day-count rules:** see `training_generation/split_preference.py` `SPLIT_DAY_COUNTS`.
- **`GET /api/v1/training/preferences`:** follows when the generation wiring lands. Until then the client keeps the last chosen value locally.

## WS-D / WS-E contracts (pending their branches)

| Item | Endpoint | Expected delta |
|---|---|---|
| V12-01 | `POST`/`PATCH /api/v1/nutrition/logs`, `GET …/servings` | optional gram basis; fractional `quantity` |
| V12-02 | `POST /api/v1/nutrition/menu/analyze` | additive `quality`, `source_kind` |
| V12-06 | `POST /api/v1/pump-checks` | `captured_at` optional (client stops asking for a time) |
| V12-07 | Pump Check analysis | additive schema version 2 |
| V12-08 | Pump Check | optional `comparison` (blocked on the consent escalation) |
| V12-09 | `GET /api/v1/progress/check-ins/<id>/evaluation` | additive trend/recommendation members |

Additional UI/UX scope follows the founder/co-founder session on 2026-12-19.
