# Rate Limiting & Abuse Control (Sprint 4 WS7)

Six different things bound AI use, and none of them is the bill:

| Control | Unit | Where |
|---|---|---|
| Rate limit | requests per route per window | Flask-Limiter |
| Concurrency limit | simultaneous provider calls | `ai_gate` permits |
| Provider-call ceiling | admitted physical provider attempts per account/global window | `ai_spend_guard` |
| Input-token ceiling | upper-bound input tokens per attempt, per feature | `ai_input_budget` |
| Estimated cost | list price × provider-reported tokens, per attempt | `[AI-USAGE]` log events |
| Actual billed cost | what AWS / OpenAI invoice | Cost Explorer / OpenAI billing |

The ceilings bound the maximum; the usage events measure what happened; only
the invoices are the bill.

Four layers protect the AI paths, from cheapest to most specific. All are
per-user (keyed by user id when authenticated, else client IP).

| Layer | Where | Limit / trigger | Response |
|---|---|---|---|
| Sustained rate | `AI_RATELIMIT` | 30 / hour on `/ask*` | 429 |
| Burst | `AI_BURST_RATELIMIT` | 5 / minute on `/ask*` | 429 |
| Weekly quota | `premium.reserve_ai_quota` | `FREE_WEEKLY_AI_CHATS` (free tier; premium unlimited) | 402 `premium_required` |
| Failure cooldown | `ai_recovery` | `AI_FAILURE_THRESHOLD` consecutive AI failures | 429 + `Retry-After` |

Flask-Limiter (`_user_or_ip_key`) enforces the sustained + burst limits;
`in_memory_fallback_enabled` keeps them working (process-local) if Redis is down.

## Weekly quota

Per-user weekly counter in `User.user_metadata` JSON, Istanbul ISO-week key, with
`SELECT FOR UPDATE`. `/ask*` reserves one chat up front and **refunds** it when the
provider returns a friendly error-fallback (so a failed reply doesn't cost the
user). Premium users are unlimited. Kill switch: `AI_CHAT_QUOTA_ENABLED=0`.

## Failure cooldown (WS9/WS7)

Per-user consecutive AI failures are counted in Redis (`ai:failstreak:<uid>`). When
the streak reaches `AI_FAILURE_THRESHOLD` (default 3), a cooldown key
(`ai:cooldown:<uid>`, NX + EX) is armed for `AI_FAILURE_COOLDOWN_SECONDS` (default
60). While it's set, `/ask*` returns **429 + `Retry-After`** — checked **before**
reserving quota, so a cooling-down user spends no weekly right. The first success
clears the streak.

- Purpose: when a provider is genuinely down, stop replaying expensive tool loops
  for a user who keeps retrying.
- Redis-less (local/test): the cooldown is a **no-op** (fail-open — never blocks).
- Failures are recorded on error-fallbacks and on unhandled pipeline exceptions,
  both for `/ask` and `/ask/stream`.

## Ordering in `/ask*`

```
auth → rate limit (sustained) → burst limit → cooldown check (429 before quota)
     → quota reserve (402 if exhausted) → pipeline
     → on success: clear failure streak
     → on error-fallback / exception: record failure + refund quota
```

## Recovery retry vs. provider-attempt retry

Two retry layers, and every physical provider attempt in either is charged:

- **Provider attempt** (`app/services/ai_provider_call.py`). Both SDK clients
  are built with `max_retries=0`, so one SDK call is one HTTP attempt. The
  provider door retries connection errors and 408/409/429/5xx itself, up to
  `BEDROCK_MAX_RETRIES` (1) / `OPENAI_MAX_RETRIES` (2) extra attempts, and
  charges the spend guard before EACH retry. **One spend-guard unit = one
  physical provider attempt.** Timeouts are not retried at this layer (a
  timed-out request may already be generating billed output); a streaming
  call is one attempt (a stream is not replayable).
- **Recovery ladder** (`ai_recovery.call_with_recovery`, heavy chat only)
  retries `TransientAIError` (rate-limit / timeout / connection) with bounded
  jittered backoff (`AI_RETRY_ATTEMPTS`, default 2). Each of its attempts is a
  fresh admission (input check + charge). On exhaustion, `_heavy_chat` falls
  to the other provider, then to a **last-good** cached response, then to the
  friendly error. See [AI_ARCHITECTURE.md](AI_ARCHITECTURE.md).

Maximum physical attempts for one `_heavy_chat` call: 2 × (1+1) Bedrock + 2 ×
(1+2) OpenAI = 10, all counted. A spend or input-budget refusal is never
retried and never falls back.

## Spend guard (Phase 2 P2-C)

Rate limits count per route and per hour, and premium has no weekly quota, so
they do not bound spend. `app/services/ai_spend_guard.py` charges every
**physical provider attempt**. Heavy calls have shared user minute/hour/day
ceilings across routes. The effective user hour/day allowance is the smaller
of its configured ceiling and one fifth of the matching global ceiling. With
the verified production heavy ceilings (100/hour, 300/day), the existing
200/user/day setting therefore yields 20/user/hour and 60/user/day. The
minute default is 5, matching the existing Coach burst allowance. Training
and nutrition plan generation, menu extraction, and vision also have a daily
feature ceiling of one third of the effective user day (20 in production).
Each retry, tool round, summary job and fan-out call spends a separate attempt.

- Enforced inside `ai_gate.model_concurrency_slot` after the capacity permit
  and **before** the provider call; every provider call reaches the slot
  through `ai_provider_call.admit()` (menu OCR: `gate=False`, still charged).
  Tool-loop rounds, recovery retries, provider-attempt retries and fan-out
  batches are each a real paid attempt and each count. The deep-health
  Bedrock probe is the only uncharged call (1 output token, fixed prompt,
  cached; refusing it could fail a deploy) — it still passes the input check
  and emits a usage event.
- Refusal raises `AISpendLimitExceeded` (a `BlockingConcurrencyLimit`): every
  existing capacity handler answers with its localized busy/soft-error state.
  No OpenAI fallback, no recovery retry, no provider call to explain it; the
  message names no threshold. Log line `[AI-SPEND] provider call refused
  scope=... class=... user=...` + metric `FitX/Runtime AiSpendGuardRejections`
  (Scope × Class, 4 series max).
- Redis MULTI/EXEC INCR (+EXPIRE NX), admit only if every post-increment
  count is within its limit, compensate on refusal → concurrent callers can
  never over-admit. A configured Redis outage now refuses provider attempts;
  intentional Redis-less local/test runs use process-local counters. This
  trades temporary AI availability for a bounded shared budget during an
  infrastructure failure.
- Not a billing kill switch for calls already made, and not a product quota:
  defaults sit far above observed use and do not change entitlement.
- Light launch bridge: while direct OpenAI gpt-4o-mini is the light provider,
  the light defaults are 100/day per account and 500/day in total (was
  400/5,000). These are emergency ceilings on light-provider **attempts**: not
  a subscription quota, a usage promise, a billing quota or an RPM limit.
  Premium does not bypass them; a premium account keeps its entitlement and
  gets the busy state while a ceiling is reached.
- A call ceiling alone is not a dollar ceiling. It becomes one together with
  the hard input budget below: every counted attempt has a bounded maximum
  input and output, so calls × per-attempt maximum is a real bound.

### Runtime limits and protected shares (capacity draft, default OFF)

Owner: `app/services/ai_capacity_policy.py`. With the shipped defaults nothing
changes: no extra Redis read, no extra counter.

**Runtime limits** (`AI_SPEND_RUNTIME_LIMITS_ENABLED=1`). One Redis document
(`ai:limits:v1`) holds the global ceilings and the shares; every web and worker
process reads it before each charge, so a change applies with the next call.

| Requirement | How |
|---|---|
| Validation | closed keys, whole numbers; checked when written and when read; one wrong value → the whole document is ignored |
| Hard upper bounds | `AI_SPEND_RUNTIME_MAX_HEAVY_PER_DAY` / `_HEAVY_PER_HOUR` / `_LIGHT_PER_DAY`, never above 7,500 / 2,500 / 7,500 in code. Unset → a runtime value can only LOWER the configured ceiling |
| No open-ended raise | a value above the configured ceiling needs an end time, at most 48 h; nothing raises a limit by itself |
| Access | `flask ai-limits show|set|reset|history` on the server only; no HTTP route |
| Audit | last 200 changes in Redis plus one log line per process and version (`[AI-LIMITS] event=applied`) |
| Rollback | `flask ai-limits reset` → configured values; an expired, invalid or missing document does the same |
| Redis unreadable | the call is refused, like an unreadable counter |

Redis runs `allkeys-lru` and writes to disk every 60 s: a lost document means
the CONFIGURED ceilings. Keep those at the level that is safe without anyone
watching.

**Protected shares** (`AI_SPEND_PLAN_SHARE_PERCENT`, `AI_SPEND_COACH_SHARE_PERCENT`,
together at most 80). Part of the global hour and day ceiling is kept for first
plans, part for the Coach of accounts older than 24 h.

- Plans: kept only as far as the day's verified sign-ups can still need
  (`AI_SPEND_PLAN_CALLS_PER_SIGNUP`, default 3, today's count projected to the
  whole day by the pace so far), at most the share. A day without sign-ups
  keeps nothing back. Every plan generation counts, not only the first plan.
- Coach: the day's share is given back as the usual traffic of the day passes
  (`USUAL_DAY`, an ASSUMED curve; measure it before switching the shares on).
  An hour keeps only 1.25 times what Coach usually needs in that hour.
- A new account's Coach messages, photos and menus use the flexible rest.
- A share is a floor, not a cap: a lane may use the whole flexible rest, and the
  ceiling itself never moves. Refusals look like a full global ceiling, plus the
  log line `refused to keep a protected share` and metric `AiShareRefusals`.
- Lane counters and sign-up counts are read in the same MULTI/EXEC as the
  call's own increments; a refused call is taken back from all of them.

### Own-window Retry-After on the native Coach 503 (#547 F-CQA-05)

A spend refusal ends a Coach turn as the soft fallback, which the native
route answers as 503 `COACH_UNAVAILABLE` (retryable). That code, status, body
and enum are unchanged. When the refusal came from one of the ACCOUNT's own
heavy windows (`scope == "user"`: minute, hour or UTC day), the guard knows
the exact reopening instant of that fixed bucket, so `AISpendLimitExceeded`
carries `retry_after` = whole seconds until every exceeded window has rolled
over (the latest boundary decides) and the route adds `Retry-After`. The
admit functions report EVERY exceeded entry (the reported scope is still the
first one, global first); if ANY exceeded entry is global, expensive-feature
or backend (Redis unavailable), there is no header. Identity refusals and
plain provider failures send none either: their reopening is not knowable per
account and is never guessed. Within one request, any such unknowable refusal
suppresses the header for the rest of that request. The fact travels in the request's own WSGI
environ (`ai_spend_guard.user_retry_after`); threads without a request
context record nothing. No ceiling value changed: production-effective caps
remain unread (AWS out of scope) and the QA observation of about 8 Coach
edits per hour at source defaults is NOT a verified production capacity; a
separately authorized production readback plus real-provider capacity
qualification is still required.

### Coach turn admission (2026-11-24)

A Coach turn is a tool loop. The real Sonnet 5.5 E2E (isolated runtime,
2026-11-24) measured 1–3 physical heavy attempts per user message: no tool
(1), read or Training proposal (R1 + R2 = 2), Nutrition proposal (R1 + R2 +
estimator = 3). With per-attempt admission only, a turn was admitted at R1
and refused at R2/R3 by the user minute ceiling after the earlier rounds had
been paid for: a 503 with no reply and wasted tokens (observed at 8/min).

`AI_SPEND_COACH_TURN_RESERVE` (default 3, range 1..10) makes the turn's
FIRST attempt (`feature == "coach"`, `tool_round == 1`, armed in
`ai_provider_call._admit`, consumed by that attempt's own charge) admissible
only while every heavy ceiling — user minute/hour/day and global — still has
room for that many attempts (`count + reserve - 1 <= limit`, never below 1,
so an empty window always admits a turn).

- Every attempt is still charged exactly once to every window; the opener is
  only held to a lower threshold. No call is uncharged, no ceiling is raised,
  Redis outage still refuses (fail closed).
- Later rounds, the estimator, and the opener's own transient retries are
  ordinary per-attempt charges: a turn longer than the reserve, or two turns
  of one owner racing, can still be refused mid-turn (bounded, accountable).
- The opener is a threshold, not a reservation: other accounts' traffic on
  the global hour/day windows can still refuse R2/R3 after the opener passed.
- The opener checks only the keys its own `coach` charge plans. The
  Nutrition estimator also hits the `nutrition_plan` expensive-feature daily
  key (`daily // 3`), which the opener does not see, so a user who exhausted
  that key can still be refused at the estimator mid-turn (known residual).
- A fallback loop (OpenAI under legacy routing, Haiku under claude55) starts
  again at `tool_round == 1`, so its opener applies the reserve to the light
  ceilings too (user light day 100 → 98 effective for that opener).
- Trade-off, pinned in `tests/test_ai_spend_coach_turn_admission.py`: at
  the 10/min default (#547 F-RB-06) a run of one-attempt turns gets 8 per
  minute; three-attempt turns get 3 per minute (the 4th opener is refused
  before any spend). At the former 5/min, three-attempt turns got 1 per
  minute, so a normal second message in the same clock minute was refused.
- `AI_SPEND_COACH_TURN_RESERVE=1` restores per-attempt admission exactly.

Limit policy: the source minute default is 10 (#547 F-RB-06 founder source
GO, 2026-12-02; was 5). With the unchanged reserve of 3 it admits three
three-attempt Coach turns in one clock minute; the hour default (20) still
bounds an account to about six such turns per hour, and the day, global,
expensive-feature, monetary and physical budgets are unchanged. An explicit
`AI_SPEND_USER_HEAVY_PER_MINUTE` in a deployed environment overrides this
default (deployed values are not read or changed by this source change).
A pre-dispatch refusal by the account's OWN windows reaches native Coach as
429 `COACH_RATE_LIMITED` + exact `Retry-After` (docs/MOBILE_COACH.md).

## Hard input budget (Phase 2 closeout)

`app/services/ai_input_budget.py` (policy) + `app/services/ai_provider_call.py`
(enforcement). Every paid call goes through one door:

```
final request kwargs → deep copy → hard input/output/image check (+ reduction,
re-count) → capacity permit → spend-guard charge → provider attempt
```

- **What is counted.** A deterministic UPPER bound, not an estimate:
  UTF-8 bytes of the JSON-serialized payload (system, messages, tools, tool
  results; image data excluded) + 1,024 fixed overhead + a per-image ceiling
  (Sonnet 4.5: 1,600; gpt-4o-mini high/auto detail: 48,169, low: 2,833).
  Byte-level BPE never yields more tokens than bytes of text; the fixed
  overhead covers role markers and the hidden tool-use prompt. Calibrated
  against Bedrock CountTokens on the production model (2026-09-23): worst
  text ratio 1.00 token/byte (spaced digits), a tool_result call ~300 tokens
  above its byte count, a 5000×5000 image 1,568 tokens. Ordinary Turkish text
  is over-counted ~2× — the price of never undercounting. Every usage event
  logs the bound next to the provider-reported count; `bound_violation:true`
  would mark an undercount.
- **Where.** At the last trustworthy point: `admit()` receives the final
  kwargs, deep-copies them, checks the copy, and the SDK is called with that
  copy. The only argument a caller can add afterwards is the transport
  `timeout` (anything else is a `TypeError`). The streaming producer thread
  and every tool-loop round are admitted separately, so a large tool result
  is re-checked before the next round.
- **Reduction.** Only the coach has droppable content: the oldest history,
  two messages at a time (`history_reducer`). System/security instructions,
  tool schemas, the current request and this turn's tool calls/results are
  never dropped. After reduction the payload is re-counted; if it still does
  not fit, it is refused. No model is called to summarize.
- **Refusal.** `AIInputBudgetExceeded`, a subclass of `AISpendLimitExceeded`:
  the existing localized busy/soft-error handling applies, the provider is
  never called, there is no fallback and no retry, no spend budget or permit
  is consumed, and the free quota is refunded exactly as for a spend refusal.
  The message names no threshold. Log line `[AI-BUDGET]
  input_budget_exceeded provider=... model=... feature=...`, a usage event with
  `outcome=input_budget_rejected`, and `FitX/Runtime AiInputBudgetRejections`
  (dimension `Class` only: 2 series max).
- **Output** is capped per feature too: a call asking for more than the
  feature's `max_tokens` ceiling is refused (a code defect), never clamped.

| Feature | Provider | Input budget | Output cap | Images |
|---|---|---|---|---|
| coach (tool loop, stream, feedback) | Bedrock → OpenAI | 64,000 | 2,048 | 0 |
| training_plan (generate + repair) | Bedrock → OpenAI | 32,000 | 7,000 | 0 |
| nutrition_plan | Bedrock → OpenAI | 32,000 | 2,000 | 0 |
| nutrition (estimates, macro batches, meal review) | both | 16,000 | 4,000 | 0 |
| menu_extract | Bedrock → OpenAI | 64,000 | 5,000 | 0 |
| menu_ocr (per image / scanned-PDF page) | OpenAI | 56,000 | 4,000 | 1 |
| vision (validation, pump-check analysis/compare) | Bedrock | 12,000 | 1,200 | 2 |
| summary | OpenAI | 16,000 | 500 | 0 |
| health_probe (uncharged) | Bedrock | 2,048 | 1 | 0 |
| other | both | 16,000 | 2,000 | 0 |

Coach 2,048 (#547 FD-4 / F-RB-01, was 700) is a per-round CEILING that
includes thinking, not a target length: the Coach prompt asks for concise
answers, the tool loops request exactly this budget (capped by
`BEDROCK_MAX_TOKENS`; `AI_OUTPUT_BUDGET_COACH=700` restores the old ceiling
without a code change), and a round that still stops at `max_tokens` is
never continued or retried: it is published shortened to its last complete
sentence with a localized marker only when that text is coherent, most of
the answer and passes the reply guard; otherwise the turn ends in the
existing soft error (503 `COACH_UNAVAILABLE`, or `COACH_REPLY_INCOMPLETE`
after a committed change), allowance released. A cut tool call is never
dispatched. The one-shot Coach plan comment (700) and check-in feedback (400)
keep their own requests. The premium physical Coach vector
(`ai_allowances/physical.py`) moves its OUTPUT component 7,000 → 16,384
(8 attempts × 2,048) so it cannot silently cap a turn at three rounds; its
dollar component (873,000,000 nUSD) is unchanged.

Scanned-PDF OCR is capped at `AI_MENU_OCR_MAX_PAGES` (5) pages per upload.
Budgets are env-overridable (`AI_INPUT_BUDGET_<FEATURE>`,
`AI_OUTPUT_BUDGET_<FEATURE>`); a non-positive or non-integer value fails boot.
There is no "0 = unlimited".

Evidence for the budgets: AWS/Bedrock `InputTokenCount`, 2026-07-25..09-23,
~150 non-probe calls (small sample): max 19,795 tokens (a coach turn), p95
over the last 15 days ~15.8K–18.5K, non-coach calls ~1.7–2K. The coach
budget (64K bound units) is ~1.5× the largest observed coach call converted
to bound units (19,795 × 2.09 measured coach ratio ≈ 41K).

### Worst-case exposure (per attempt × production ceilings)

List prices verified 2026-09-23: Sonnet 4.5 **global** profile $3.00 input /
$15.00 output per 1M tokens (cache write $3.75, read $0.30); gpt-4o-mini $0.15
/ $0.60. Max $ per attempt = input budget × input price + output cap × output
price (cache writes, coach only, stay below the menu_extract figure).

| | Max $ / attempt | Hour | Day | 3 days | Redis-degraded day |
|---|---|---|---|---|---|
| Heavy (menu_extract worst: 64K in + 5K out) | $0.267 | 100 → $26.70 | 300 → $80.10 | $240.30 | ≤2× → $160.20 |
| Light (menu_extract fallback: 64K in + 5K out) | $0.0126 | no hourly cap | 500 → $6.30 | $18.90 | ≤3× → $18.90 |

(Production env: heavy 100/hour, 300/day; light code default 500/day, was
5,000 → $63.00/day. Per account: 100 → $1.26/day, was 400 → $5.04.)
Before the input budget the heavy absolute was $0.72/call and $1,080/day at
the 1,500/day default. Per-attempt maxima for the other features: coach
$0.2227 (64K in + 2,048 out; $0.2025 at the former 700), training_plan $0.201, nutrition_plan $0.126, nutrition $0.108,
vision $0.054. Bedrock spend draws on AWS credits; OpenAI spend does not.

## Usage telemetry

One `[AI-USAGE] {json}` line per physical provider attempt and per local
refusal, written to stdout by the dedicated `fitx.ai_usage` logger, so it
lands in `/axisai/app` (30-day retention) with the web/worker service label.
No CloudWatch custom metric per user or feature.

Fields: `event, ts, request_id, provider (bedrock|openai), model (normalized:
claude-sonnet-4-5|gpt-4o-mini|other), feature (fixed taxonomy), subject_id
(internal account id or null), outcome (success|provider_error|timeout|
client_disconnect|guard_rejected|input_budget_rejected), attempt, tool_round,
usage_source (provider|estimated), input_tokens, output_tokens,
cache_write_tokens, cache_read_tokens, image_units, input_bound, output_cap`,
and for attempted calls with known pricing `estimated_cost_usd,
pricing_version, pricing_model`. Never prompt or response text, email, IP or
credentials. `usage_source=estimated` (timeouts, errors, abandoned streams)
carries the input UPPER bound and no output figure — never a claimed zero.
`estimated_cost_usd` is list-price arithmetic, not a bill.

Logs Insights over `/axisai/app`. Events arrive as docker json-file lines, so
the event is the `log` field; the key order is fixed, so one regex `parse`
extracts it. Every query starts with this prefix (PAID = attempts that reached
a provider):

```
filter log like /^\[AI-USAGE\]/
| parse log /"request_id":(?<rid>"[^"]*"|null),"provider":"(?<provider>[a-z]+)","model":"(?<model>[a-z0-9-]+)","feature":"(?<feature>[a-z_]+)","subject_id":(?<subject>[0-9]+|null),"outcome":"(?<outcome>[a-z_]+)","attempt":(?<attempt>[0-9]+|null),"tool_round":(?<round>[0-9]+|null),"usage_source":(?<src>"[a-z]+"|null),"input_tokens":(?<inp>[0-9]+|null),"output_tokens":(?<outp>[0-9]+|null),"cache_write_tokens":(?<cw>[0-9]+|null),"cache_read_tokens":(?<cr>[0-9]+|null)/
| parse log /"estimated_cost_usd":(?<usd>[0-9.e-]+)/
```

```
# 1-2 usage by provider (set the time range to "today")
<prefix> | filter outcome in ["success","provider_error","timeout","client_disconnect"]
| stats sum(inp) as input_tokens_total, sum(outp) as output_tokens_total,
        sum(usd) as cost_usd, count(*) as attempts by provider
# 3, 5, 10 tokens / distribution / estimated COGS per feature
<prefix> | filter outcome in [...PAID...]
| stats sum(inp) as input_tokens_total, sum(outp) as output_tokens_total,
        pct(inp, 50) as in_p50, pct(inp, 95) as in_p95, pct(inp, 99) as in_p99,
        max(inp) as in_max, sum(usd) as cost_usd by feature | sort input_tokens_total desc
# 4 accounts by paid attempts
<prefix> | filter outcome in [...PAID...] | filter subject != "null"
| stats count(*) as attempts, sum(usd) as cost_usd by subject | sort attempts desc | limit 10
# 6-7 timeouts and refusals before the provider
<prefix> | stats count(*) as n by outcome, provider
# 8-9 COGS per active / paying user: cost_usd ÷ the account count for the
#     window (accounts_with_ai here; premium count from the database)
<prefix> | filter outcome in [...PAID...]
| stats sum(usd) as cost_usd, count_distinct(subject) as accounts_with_ai
```

Distribution percentiles use provider-reported tokens where present; filter
`src = '"provider"'` to exclude estimated upper bounds.

## Env vars

```
AI_SPEND_GUARD_ENABLED=1
# production (2026-09-23): AI_SPEND_GLOBAL_HEAVY_PER_HOUR=100, ..._PER_DAY=300
AI_SPEND_USER_HEAVY_PER_DAY=200
AI_SPEND_USER_HEAVY_PER_HOUR=20
AI_SPEND_USER_HEAVY_PER_MINUTE=10   # #547 F-RB-06 (was 5)
AI_SPEND_USER_LIGHT_PER_DAY=100
AI_SPEND_GLOBAL_HEAVY_PER_HOUR=300
AI_SPEND_GLOBAL_HEAVY_PER_DAY=1500
AI_SPEND_GLOBAL_LIGHT_PER_DAY=500    # 0 disables that one ceiling
AI_SPEND_COACH_TURN_RESERVE=3        # Coach turn admission; 1 = per-attempt only
AI_INPUT_BUDGET_<FEATURE>=<int>     # see the input budget table; must be > 0
AI_OUTPUT_BUDGET_<FEATURE>=<int>
AI_MENU_OCR_MAX_PAGES=5
BEDROCK_MAX_RETRIES=1                # provider-door retries (SDK retries are 0)
OPENAI_MAX_RETRIES=2
AI_RATELIMIT=30 per hour          # (config constant)
AI_BURST_RATELIMIT=5 per minute
AI_FAILURE_THRESHOLD=3
AI_FAILURE_COOLDOWN_SECONDS=60
AI_CHAT_QUOTA_ENABLED=1
FREE_WEEKLY_AI_CHATS=200
```

## FINOPS-01 qualification and schema evolution

The authoritative methodology, caller inventory, time boundary, token/cache semantics, safe offline reconciliation and quantified UNATTRIBUTED residuals are in [AI_UNIT_ECONOMICS.md](AI_UNIT_ECONOMICS.md). Current code appends schema_version=2, bounded billing_profile, generated admission_id, validated existing RQ job_id, and a telemetry-only fallback boolean; legacy ordered-prefix queries above remain compatible. Model recognition is exact: newer/unknown Claude versions do not inherit old pricing. Geographic/direct Bedrock classes remain unpriced until their prices are independently verified.

Physical attempts are not product actions. Use existing server request/job correlation; aggregate tool rounds, retries and fallback separately without treating them as new actions. Estimated failure input bounds and unknown output must not enter provider-reported token reconciliation as actual usage. Known-component estimates are incomplete COGS; unknown/priceless users and actions cannot receive zero-cost or complete-cost statistics. No custom metrics or serving-budget changes are introduced.
