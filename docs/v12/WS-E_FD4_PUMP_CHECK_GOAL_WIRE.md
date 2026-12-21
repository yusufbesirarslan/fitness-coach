# FD-4 Pump Check goal

Pump Check keeps the request and response shapes from V12-07. Clients continue to send the image, body region, setting and optional description. Use `?include_personalized=1` on create or detail requests to receive `personalized_analysis`. Build 101127 omits the query parameter and receives the exact legacy object. There is no request or response field for the profile goal. An analysis under v1 or an absent stored goal has no goal in its provider context.

WS-A selects the server feature at the existing Pump Check admission and at operation capture from the effective grant. Allowance capture uses the atomic `ai_consent.begin_selected_operation(owner, "vision", recipient, model)` interface. The projection rechecks through `ai_launch.select_operation_feature(owner, "vision")`. The only expanded operation is `vision_goal`, part of `pump_check.analysis` at `v12-pump-check-analysis-v2`, with the added `fitness_preferences` category. If the selector is absent, admission remains on the legacy scope. Record 43 requires an active version-specific switch before selecting v2. The projection rechecks that decision before reading or sending the stored goal.

## What the client may say about the goal

The grant is permission, not use. "Uses your goal" must never be derived from `granted_versions`, `upgrade_disclosures` or the profile.

With `?include_personalized=1`, a result whose prompt carried the saved goal says so itself:

```json
"personalized_analysis": {
  "version": "pump-check-analysis/v2",
  "coaching_feedback": ["..."],
  "context_used": ["goal"]
}
```

- `context_used` is written by the server when it builds the prompt, stored with the result, and identical on create, replay and detail. The provider cannot set it.
- It is absent when the goal was not sent: v1 grant, offer closed, no saved or recognised goal, or a result from before FD-4. Absent means not used.
- It names the kind of context only. The goal value is neither stored with the result nor returned (record 42 G-5). The current profile goal may differ from the one used, so a result note must not name a goal.
- Ignore unknown entries in the list.
- Without the opt-in, 101127 receives the exact legacy object.

Before submission there is no operation yet, so any note must be conditional ("can use your saved goal"). Show it only when `granted_versions["pump_check.analysis"]` is the v2 version, `upgrade_disclosures` still lists that version, and the profile has a goal.

Use `upgrade_disclosures` for the offer and the shown locale/digest for acceptance. Dismissing the offer creates no request and the existing analysis still works.

| Fixture | `context_used` | Mobile behavior |
| --- | --- | --- |
| v1 grant, offer closed or open | absent | Existing flow; optional v2 offer while open |
| v2 grant, offer closed | absent | Existing flow, no goal note |
| v2 grant, offer open, no goal | absent | Existing flow, no goal note |
| v2 grant, offer open, goal saved | `["goal"]` | Goal note on this result |
| Grant withdrawn later | unchanged on stored results | The stored result keeps its own note |

## Copied goal token (staging 12-20)

The prompt tells the model not to repeat the stored goal. If it still copies `lose_weight` or `build_muscle` into its reply, the analysis is no longer refused as a whole:

- a list item (observations, strengths, focus_areas, limitations, coaching_feedback) that carries the token is dropped; coaching left empty is removed, like absent coaching;
- in `summary` or `next_check_guidance` the token is replaced by a neutral "your goal" (TR "hedefin"). Natural words are not used, because any weight-loss wording is refused by the body-claim checks;
- every other check then runs as before, so an unsafe item still fails the analysis;
- the log names only the fixed rule and field (`[PUMP CHECK] goal token removed rule=stored goal token field=<field> action=item_dropped|replaced`), never model text.

The wire contract is unchanged. Only operations under the v2 goal grant are affected.
