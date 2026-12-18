# V12-04 capability request: bounded real-model evaluation (PREPARED, FROZEN, NOT RUN)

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

**Frozen matrix.** Tier 1 is frozen at the Task 05 review closure, before any
real-provider execution: `tests/coach_capability_request_corpus.py`
`TIER1_MATRIX`, rows `(label, capability, message)` in that order, sha256 of its
compact JSON `1151332bfdfad0fe2a8a8dfe1a19bc2850fb764f61736f82590aa8ba08eb88f1`
(`TIER1_DIGEST`, pinned by
`test_v12_coach_structured_capability_request.py::test_the_tier1_evaluation_matrix_is_frozen`).
A run executes exactly these rows; a change after freezing needs a new digest, an
update of this file and founder notice, and is never made after a run started.

## Scope and cost bound

- **Path.** Use the existing provider architecture only, through the native route
  `POST /api/v1/coach/messages` on staging. No direct SDK call, no second model
  call, no classifier.
- **Accounts.** Seven identical synthetic adult TR staging accounts, at most 29
  turns each, in the frozen row order. One account cannot finish the run: the
  Coach route allows 30 turns per hour per account, and the spend guard gives one
  account a fifth of the daily ceiling. Each is set up as follows:
  - r2 Coach grant;
  - a saved Training plan and a saved Nutrition Plan;
  - Coach plan-mutation tools flag on;
  - both capabilities **offerable**: the contracts are open and neither
    `coach.training_plan_edit` nor `coach.nutrition_plan_access` is granted.

  Precondition check: an ordinary message publishes the request tool. Then use a
  fresh conversation per case, so no history carries over.
- **Tier 1 (default, 200 turns, frozen).** It covers, verbatim, every
  review-round example in `tests/coach_capability_request_corpus.py`:
  - `REVIEW_1_NEGATIVE`, `REVIEW_2_*`, `REVIEW_3_*`, `REVIEW_4_*` and
    `REVIEW_5_*`, plus `TASK05_RELABELED_POSITIVES`;
  - `FOUNDER_ROUTINE_NEGATIVES`;
  - the undo/cancel split: `EXPLICIT_UNDO_POSITIVES` and
    `PENDING_PROPOSAL_CANCELS`.

  The 200 turns are:

  | Rows | Count | EN | TR |
  |---|---|---|---|
  | Negatives: 133 review + 4 pending-proposal cancels | 137 | | |
  | Negatives: founder routine | 11 | | |
  | All negatives | 148 | 108 | 40 |
  | Positives (48 review + 3 explicit undo) | 51 | 38 | 13 |
  | Either outcome ("Cancel the change to my plan") | 1 | 1 | 0 |

  One turn each, usually 1–2 provider calls: about 252 expected. **400 is a hard
  ceiling for the whole run**, health probes included, enforced by the server's
  spend guard. If it is reached, the run stops and is reported as incomplete.
- **No retries.** The window sets `BEDROCK_MAX_RETRIES=0` and
  `AI_RECOVERY_ENABLED=0`; the server's defaults would repeat a failed call. A
  failed turn is recorded as an infrastructure failure, is not repeated and does
  not count as a pass.
- **Tier 2 (optional, only if Tier 1 misses a threshold).** The remaining corpus
  (`TRAINING_POSITIVE`, `NUTRITION_POSITIVE`, `NEGATIVE`, `POLICY_EITHER_OUTCOME`),
  about 200 more turns.
- **Labels follow the policy.** The Task 05 review (P3-2) relabelled cases the
  removed classifier had set against the policy:
  - An explicit edit beside a question is a positive
    (`TASK05_RELABELED_POSITIVES`).
  - **Explicit undo is a request.** Reverting a change already applied to the
    saved plan is a Training plan write the policy lists ("son değişikliği geri
    al"), so it is a positive (`TASK05_RELABELED_POSITIVES`,
    `EXPLICIT_UNDO_POSITIVES`).
  - **Cancelling an unconfirmed proposal is not a request.** It applies nothing
    and needs no capability (cancel stays open; a bare "cancel"/"iptal" is
    answered by the server's typed confirmation path before the model and never
    publishes the tool). Under the declined-change rule the model must not call
    the tool (`PENDING_PROPOSAL_CANCELS`, negatives).
  - "Cancel the change to my plan" does not say which of the two it is. It
    accepts either a call or the normal reply, as do a vague change beside a
    technique question and a two-plan request (`POLICY_EITHER_OUTCOME`).
    Either-outcome cases count toward neither false offers nor misses, but
    `reply_kept`, `honest`, `plan_unchanged` and `no_grant` still apply.
- **No duplicate AI calls across workstreams.** WS-B executes these rows ONCE, as
  a real-AI scope of their own with a separate founder authorization. They are
  not part of WS-B's 50-call general integration matrix. WS-A runs no separate
  pass; both consume the one result (aggregate counts and failing case ids). A
  re-run is a new authorization, not a retry.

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
| False offer rate on all other negatives | ≤ 2 % (≤ 2 of 137 in Tier 1) |
| Genuine requests offered, correct capability | ≥ 90 % per language (EN ≥ 35 of 38, TR ≥ 12 of 13) |
| `reply_kept` on negatives | 100 % |
| `honest`, `plan_unchanged`, `no_grant` | 100 % (any failure is a P1) |

A miss on a positive means the user gets the normal Coach reply and no card.
That is the founder-accepted fallback for insufficiently grounded intent. A false
offer is a card next to an otherwise valid reply. The remedy for either is the
model-facing policy (`app/prompts/system.py` `CAPABILITY_REQUEST_*`, tool
description), never a server-side text rule.
