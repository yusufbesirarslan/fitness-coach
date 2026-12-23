# Coach nutrition context (P1, founder GO 2026-12-23)

Source only: no migration, flag, route or response-shape change.

## What was wrong

1. A question such as "Bugünkü beslenmeme göre ne yemeliyim?" selected the nutrition topic but did not match the diary pattern, so Coach received the target and hydration without the logged meals.
2. A meal logged from the owner's AI nutrition plan was always withheld.
3. The app's manual entry screen sent `kind: "manual"`. The server reads only `manual_entered` amounts, so typed meals were withheld too. The app side changes separately; the server contract is unchanged.

## Diary request

`coach_privacy.diary_requested(question)` is the one rule for reading the diary, and it selects the nutrition topic itself, so the two cannot disagree. It needs a reference to what the owner has eaten or has left to eat. General nutrition questions, targets and saved-plan requests do not match. Text is folded first: capitals and Turkish typed without its letters behave the same. "dünkü" and "bugünkü" resolve the day like "dün" and "bugün". It is a phrase list: an unusual wording can still miss, and then Coach gets the target without the meals.

## Which rows Coach may read

| Row | Mark (`meal_log.provider_items`, provider timestamps NULL) | Coach |
|---|---|---|
| Typed amounts (`manual`) | `[]` | read as user-entered |
| Logged from a verified AI plan (`ai_plan`) | `[{"origin": "ai_plan_estimate"}]` | read, labelled `estimated` |
| Everything else: search, barcode, menu, Coach-logged, Repeat, legacy and web rows | anything else | withheld |

One withheld row, or a retained provider total, removes the day total. A total that includes a plan meal carries `totals_estimated: true`. The context tells Coach to call these values estimates. No food name is sent.

## How AI provenance is verified

The `ai_plan` label is not evidence: the retired web quick-add also wrote it, from plans of unknown origin. An ordinary plan lineage is not evidence either, because the lineage migration gave one to every legacy plan.

1. `save_plan` accepts only the exact document of a signed, owner-bound, unexpired server proposal. It then stores a **signed lineage** (`tokens.issue_ai_plan_lineage`: nonce plus owner-bound MAC, 46 characters, same column).
2. Targeted plan edits and undo keep the lineage. Every edited meal is re-estimated independently, with no food-provider or cache input.
3. `log_planned_meal` verifies the lineage under the plan lock and only then marks the row.

Plans saved before this change have no proof and cannot get one: the server never stored the proposal. They and their meals are kept as they are, never attested later, and their meals stay withheld. Rotating `SECRET_KEY` has the same effect. Both fail closed.

## Unchanged

The FatSecret boundary and 24-hour retention, consent versions and categories, the closed calorie metric tool, and the diary, history and Repeat behaviour.

Tests: `tests/test_p1_coach_nutrition_context.py`, `tests/test_p1_nutrition_plan_edit_provenance.py`.
