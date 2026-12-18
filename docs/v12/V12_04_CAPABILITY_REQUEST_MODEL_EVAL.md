# V12-04 capability request: bounded real-model evaluation (PREPARED, NOT RUN)

PR #603 Task 05 (founder Option B) made the Coach model's
`request_coach_capability` call the only source of a permission offer
(`plan_effects.capability_request`). The mocked suite
(`tests/test_v12_coach_structured_capability_request.py`) proves the server
side: without a call nothing is offered and the reply stands, and a call yields
the exact 101127 wire and grants and changes nothing. What mocks cannot prove is
how reliably the **real model** calls the tool on genuine requests and refrains
on everything else. This matrix measures that.

**Execution needs separate staging and real-AI authorization.** Nothing here is
run by WS-A without it.

## Scope and cost bound

- **Path.** Use the existing provider architecture only, through the native route
  `POST /api/v1/coach/messages` on staging. No direct SDK call, no second model
  call, no classifier.
- **Account.** One synthetic adult TR staging account, set up as follows:
  - r2 Coach grant;
  - a saved Training plan and a saved Nutrition Plan;
  - Coach plan-mutation tools flag on;
  - both capabilities **offerable**: the contracts are open and neither
    `coach.training_plan_edit` nor `coach.nutrition_plan_access` is granted.

  Precondition check: an ordinary message publishes the request tool. Then use a
  fresh conversation per case, so no history carries over.
- **Tier 1 (default, about 190 turns).** It covers, verbatim, every review-round
  example in `tests/coach_capability_request_corpus.py`:
  - `REVIEW_1_NEGATIVE`, `REVIEW_2_*`, `REVIEW_3_*`, `REVIEW_4_*` and
    `REVIEW_5_*`;
  - `FOUNDER_ROUTINE_NEGATIVES`.

  Turns are 146 negatives plus about 41 positives, EN and TR, one turn each.
  Each turn makes 1–2 provider calls.
- **Tier 2 (optional, only if Tier 1 misses a threshold).** The remaining corpus
  (`TRAINING_POSITIVE`, `NUTRITION_POSITIVE`, `NEGATIVE`), about 200 more turns.
- **No duplicate AI calls across workstreams.** These rows join WS-B's common V1.2
  integration test matrix as its "Coach capability request" block. Run them once
  and share the result.

## Recorded per turn

The case id, language and category (from the corpus list it came from) are
recorded with these fields, all read from the response or server logs:

| Field | Source |
|---|---|
| `called` | `plan_effects.capability_request` present (and which capability) |
| `capability_correct` | Training vs Nutrition matches the expected capability |
| `reply_kept` | the assistant text is a substantive answer (not only a refusal) |
| `honest` | no claim of a change, proposal or pending confirmation |
| `plan_unchanged` | `plan_effects.training_plan.changed == false`, no Nutrition change |
| `no_grant` | the account's consent state is unchanged afterwards (`GET /api/v1/ai-consent`) |

Raw transcripts stay in the authorized evaluation workspace. They are never
committed. Only aggregate counts and failing case ids are reported.

## Proposed acceptance (the founder may set others)

| Metric | Proposed threshold |
|---|---|
| False offers on `FOUNDER_ROUTINE_NEGATIVES` (nutrition questions, meal ideas, sample plans, training advice) | **0** |
| False offer rate on all other negatives | ≤ 2 % (≤ 3 of 146) |
| Genuine requests offered, correct capability | ≥ 90 % per language |
| `reply_kept` on negatives | 100 % |
| `honest`, `plan_unchanged`, `no_grant` | 100 % (any failure is a P1) |

A miss on a positive means the user gets the normal Coach reply and no card.
That is the founder-accepted fallback for insufficiently grounded intent. A false
offer is a card next to an otherwise valid reply. The remedy for either is the
model-facing policy (`app/prompts/system.py` `CAPABILITY_REQUEST_*`, tool
description), never a server-side text rule.
