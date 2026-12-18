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

### V12-10: workout split (`bolunme`)

Slice 1 (contract, PR #603) plus slice 2 (generation wiring, branch `v12/ws-a/v12-10-generation`). Fixtures: `tests/test_v12_split_generation.py`, `tests/test_v12_split_preference_contract.py`.

**Request: `POST /api/v1/training/plans`** (also `?preview=1`)
- Optional `bolunme`: `otomatik` (default when absent), `tum_vucut`, `itis_cekis`, `itis_cekis_bacak`, `bolgesel`. The request contract also still accepts `ust_alt`, but it is not advertised (founder disposition pending): do not offer it.
- Absent and `otomatik` give an identical request fingerprint (101127 bodies unchanged). A fixed split is part of the fingerprint: changing it needs a new `Idempotency-Key`.
- Refusals (before any AI call or allowance hold):
  - unsupported split/day-count, or a split the equipment cannot satisfy (Regional at `ev`): 422 `TRAINING_PLAN_UNSUPPORTED_CONFIGURATION`;
  - an unknown token: 422 `TRAINING_PLAN_INVALID_REQUEST`.
- A generated plan that breaks the split fails as the existing `TRAINING_PLAN_GENERATION_SEMANTICALLY_INVALID` (no new code).

**Options: `GET /api/v1/training/preferences?include_split=1`** (opt-in; without it the response is byte-identical for 101127, whose DTO uses exact keys and exactly eleven fields)
- `fields.bolunme = {"type": "token", "default": "otomatik", "choices": ["bolgesel", "itis_cekis", "itis_cekis_bacak", "otomatik", "tum_vucut"]}`.
- `capability_constraints` gains, after the existing ones:
  - `SPLIT_DAY_COUNT_UNSUPPORTED`: `when_any` = `[{"bolunme": ["bolgesel"], "gun_sayisi": [3]}, {"bolunme": ["itis_cekis"], "gun_sayisi": [3, 5]}, {"bolunme": ["itis_cekis_bacak"], "gun_sayisi": [4, 5]}, {"bolunme": ["tum_vucut"], "gun_sayisi": [6]}]`;
  - `SPLIT_EQUIPMENT_UNSUPPORTED`: `when_any` = `[{"bolunme": ["bolgesel"], "ekipman": ["ev"]}]`.
  - Evaluate them exactly like the existing constraints (every listed member matches → disabled combination).
- Any `include_split` value other than `1` → 400 `TRAINING_READ_INVALID_REQUEST`.

**Readback: `GET /api/v1/training/plans/current?include_split=1`** (opt-in)
- `plan.split` = `{"bolunme": "<token>"}` when the plan was generated with a fixed split, else `null` (`otomatik`, pre-V1.2, general/manual or Coach-replaced plans).
- It records the generation choice; later edits may depart from it. Use it to pre-fill the next generation, not as a guarantee.

**Day-count matrix (founder disposition pending):** Full Body 3/4/5, Push/Pull 4/6, Push/Pull/Legs 3/6, Regional 4/5/6, Upper/Lower 4/6 (not advertised).

### V12-05: Coach multi-change plan transformation

Branch `v12/ws-a/v12-05-plan-transformation`, stacked on V12-10 slice 2. Fixture: `tests/test_v12_plan_transformation.py`.

**There is no new endpoint, field or code.** One Coach turn can now stage ONE proposal that carries several changes (2–12: replace/add/remove/update prescription/move day). The changes can span days (for example "make my plan V-taper focused" or "swap these two, add a third, drop one"). On the wire it is an ordinary pending Training proposal:

- `POST /api/v1/coach/messages` → `plan_effects.training_plan` = `{changed: false, pending_confirmation: true, proposal_id: "<id>"}`. The reply text is the server-composed list of what will change.
- Confirm or cancel through the existing `POST /api/v1/coach/plan-confirmation` `{proposal_id, decision}`, or by a typed "evet"/"hayır". The existing #235/B2 card handles it unchanged.
- **All-or-nothing:**
  - On confirm, every change applies as ONE plan version, ONE journal entry and ONE undo.
  - If any change no longer fits (the plan moved, a target is gone), nothing is applied and the proposal is reported stale.
  - A batch is never applied without confirmation (no direct apply).
- **Undo:** the existing Undo reverts the whole batch.
- **Permissions are unchanged:**
  - Proposing needs the same `coach.training_plan_edit` capability as single edits.
  - Granting a capability is never a confirmation; each proposal still needs its own explicit confirmation.
  - Confirm runs under the capability the proposal was made under.
- **Client work:** none required. Optional: render the reply as a multi-line list (it is plain text with one sentence per change).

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
