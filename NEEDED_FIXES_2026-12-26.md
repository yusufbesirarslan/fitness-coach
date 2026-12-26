# FitX / AxisAI — Needed Fixes (Triage Report)

**Date:** 2026-12-26
**Scope:** 3 parallel read-only deep-dive audits — (1) Security, (2) Backend correctness / data-integrity / concurrency, (3) Architecture / reliability / structure.
**Commit reviewed:** `0f84938` on `claude/amazing-dijkstra-heatb3` (merge of #658, coach meal weight-units).
**Method:** Adversarial trace of attack surfaces and high-risk flows, concentrated on the just-merged v1.2.0 release work (Coach nutrition context + diary provenance, Coach meal weight-unit parsing, nutrition macro targets / day view, workout-lifecycle retirement, product analytics, consent, split preference/generation, streak-of-zero fix). Every claim below was re-verified against the source (cited `file:line`) by the orchestrator, not just transcribed from the sub-audits. Items marked Fixed/Resolved in `NEEDED_FIXES.md`, `NEEDED_FIXES_2026-08-02.md`, `NEEDED_FIXES_2026-08-14.md`, `TRIAGE_FINDINGS_2026-10-01.md`, `SEC001`/`SEC005` were treated as out of scope and spot-checked for regressions (none found).

---

## Headline

**The codebase remains mature and defensively engineered. No Critical, High, or Medium *security* or *correctness* issues were found.** All three auditors independently reported the same signal that the prior triage rounds did: single-authority service decomposition, AST-enforced architecture gates, fail-closed boot invariants, centralized provider admission with wall-clock budgets, and a genuinely-enforced CI/migration regime.

The findings are:

- **1 Low correctness** item (cosmetic Coach meal naming on English turns).
- **2 Medium structural** items — maintainability drift, *not* outage exposure: tracked god-modules that are **growing** rather than shrinking, plus new large concentrations in the safety-critical `coach_plan_tools/` area that aren't on the tracked-debt register.
- **3 Low structural / hygiene** items (repo-root clutter, dead-but-registered flags, `CLAUDE.md` scale).
- **0 security findings above Informational** (2 informational notes recorded for completeness; neither is a vulnerability).

Two reliability items from the last audit (`NEEDED_FIXES.md` #1 thread-reserve, #4 AI-turn wall-clock budget) are confirmed **closed**.

| # | Severity | Area | Type | File / metric | Confidence |
|---|----------|------|------|---------------|------------|
| 1 | Medium | God-modules regressed | Structure | `ai_coach.py` 1810 L (was 1199); `social.py` 1228 L (was 1033) | Confirmed |
| 2 | Medium | New untracked oversized concentrations | Structure | `coach_plan_tools/` 7729 L; `coach_confirmation.py` 1624 L; `ai_consent.py` (service) 1324 L; `models.py` 2768 L / 90 classes | Confirmed |
| 3 | Low | Coach English meal name can be a messy model string | Correctness (cosmetic) | `ai_coach.py:291`, `_food_words` 159–181 | Confirmed |
| 4 | Low | Committed handoff artifacts at repo root | Hygiene | 4× `axisai-*/` dirs + 5 `*.md` handoffs | Confirmed |
| 5 | Low | Dead-but-registered feature flags | Flag sprawl | `UIUX_TODAY_V2_ENABLED`, `UIUX_NAV_V2_ENABLED` | Confirmed |
| 6 | Low | `CLAUDE.md` scale / drift risk | Doc maintainability | 269 KB single file | Confirmed |
| — | Info | Service-module proliferation | Scale signal | 382 `.py` under `app/services` | Confirmed |
| — | Info | Two security notes (not vulns) | Security | `nutrition_native/tokens.py:164`; `s3_helper.py:308` | Confirmed |

---

## Finding detail & remediation

### #1 — God-modules regressed (Medium, Structure)

`NEEDED_FIXES.md` #6/#7 recorded `ai_coach.py` at **1199 L** and `social.py` at **1033 L** as accepted-open debt. They are now **1810 L (+51 %)** and **1228 L (+19 %)**. The accepted-debt status was premised on them being *stable*; continued growth erodes that premise. `ai_coach.py` mixes prompt assembly, both provider loops (`_run_coach_conversation_*`), tool dispatch, retirement gates, XP fields, and nutrition macro helpers.

**Remediation:** extract the provider-loop / tool-dispatch halves of `ai_coach.py` into a `coach_runtime` module (or into `coach_plan_tools/`), and split `social.py` along its documented 3 domains (chat / feed / pump-check+moderation). Low outage risk, rising change-risk. No behavior change intended — pure extraction behind the existing re-export surface.

### #2 — New oversized concentrations not on the tracked-debt register (Medium, Structure)

The `coach_plan_tools/` subsystem is **7729 L** across the package (`executor.py` 1344, `grounding.py` 1301, `nutrition.py` 889, `clarifications.py` 796) — the single largest functional area, and the one carrying the most safety-critical invariants (AI write authority over user plans). `coach_confirmation.py` (1624 L), the `ai_consent.py` **service** (1324 L — distinct from the 102 L blueprint), and `models.py` (2768 L / 90 model classes in one file) are comparable in size to the tracked god-modules but absent from any tracked-debt register.

**Remediation:** add these to the tracked-debt register so growth is *visible* and reviewable. `models.py` is declarative and low-risk, but splitting it by domain (user / nutrition / training / analytics) would cut the merge-conflict surface. `grounding.py` and `executor.py` deserve the most ongoing review attention given their authority role.

### #3 — Coach English meal name can be a messy model string (Low, Correctness — cosmetic)

In `_tool_fetch_nutrition_and_stage_log` the stored name is
`"food_name": (_food_words(food_query) or top.get("name") or food_query)[:200]` (`ai_coach.py:291`).
On an English turn (`g._coach_turn_language == "en"`), `_food_words` (`ai_coach.py:159–181`) strips the weight token and lead words from the model-supplied `food_query` and returns the remainder as the saved `yemekler` text. If the model passes a *phrase* rather than a bare food (e.g. `"how many calories in 300g of chicken"`), the saved meal name becomes `"how many calories in of chicken"` instead of the FatSecret canonical name.

**Impact:** display/quality only. Macros are unaffected — they come from `per_100g` of the matched food and are clamped at commit (`clamp_serving_macros`, `ai_coach.py:426`). Bounded because `food_query` is constructed by the model (the tool argument), not taken raw from the user message. Rated Low/Speculative.

**Remediation:** prefer `top.get("name")` (the FatSecret canonical name) for the stored name and keep the asked phrase elsewhere, or only apply `_food_words` when the result is a short token run.

### #4 — Committed handoff artifacts at repo root (Low, Hygiene)

`git ls-files` shows 4 `axisai-*/` directories (each a lone `INTEGRATION.md` / `REMEDIATION.md` / `IMPLEMENTATION.md`) plus `NEEDED_FIXES_2026-08-02.md`, `NEEDED_FIXES_2026-08-14.md`, `SEC001`, `SEC005`, `TRIAGE_FINDINGS_2026-10-01.md` — all git-tracked, none referenced by `app/` or `tests/`. These read as per-task handoff/scratch outputs accidentally committed (CLAUDE.md elsewhere points handoffs at `~/outputs/`). They add noise to every `ls`/tree and blur what is live.

**Remediation:** move historical handoffs under `docs/` (or delete), and relocate the `axisai-*` directories out of the repo root. (This very report follows the existing `NEEDED_FIXES_<date>.md` root convention; consider a `docs/triage/` home for all of them.)

### #5 — Dead-but-registered feature flags (Low, Flag sprawl)

`UIUX_TODAY_V2_ENABLED` (`feature_flags.py:465`) and `UIUX_NAV_V2_ENABLED` (`:552`) remain in `ROLLOUT_FLAGS` with explicit comments that toggling them restores nothing (rollback is `git revert`). This is deliberate and well-commented, so it's noise rather than risk — but an operator seeing them in `/health`'s `flags` block may assume they are live levers. `UIUX_PLAN_V2_ENABLED` is the clean precedent (removed from the inventory; only a dead comment remains at `training.py:214`).

**Remediation:** follow the `UIUX_PLAN_V2` precedent and retire the two remaining dead flags from the inventory.

### #6 — `CLAUDE.md` scale (Low, Doc maintainability)

269 KB of canonical project memory in one file. Its migration-head and PG-CI claims were cross-checked against reality this round and **held** (reassuring). The density is itself the risk: each feature appends another mega-paragraph and consistency is enforced only by hand.

**Remediation:** consider splitting into per-subsystem docs under `docs/` with `CLAUDE.md` as an index, and/or pruning shipped-and-stable entries. Not urgent.

### Informational (no fix required)

- **Service proliferation:** 382 `.py` files under `app/services` (472 in `app/`). This is the *cost* of the codebase's genuine strength — the "one canonical authority per concern" discipline that has repeatedly prevented the duplicated-logic bugs earlier triage caught. Flagged only as an onboarding/navigation signal.
- **Token API ergonomics:** `nutrition_native/tokens.py:164` — `verify_payload` default `max_length=1024`; all live callers pass explicit bounds, so this is an availability footgun for a hypothetical future caller, not a security issue.
- **S3 avatar presign:** `s3_helper.py:308` / `models.py:298` — `User.presigned_avatar` presigns without `expected_user_id`. Correct by design (avatars are cross-user visible; the key is the row's own), noted only because the ownership guard other presign sites use is intentionally absent here.

---

## Verified healthy (audited this round, no finding)

**Security (all sound):**
- **Auth/session:** `mobile_auth_middleware.py` is the one live gate; principal cached per-request on `request.environ`, `g.mobile_*` deleted at `before_request` and only re-bound on a verified principal. Of 102 mobile routes, only the 10 legitimately pre-auth endpoints lack `@require_mobile_auth`; no data-reading route is unauthenticated. Health-consent boundary is default-deny (the new weight-history route is correctly *not* SAFE-exempt).
- **Authorization / IDOR:** every traced query scopes server-side to `g.mobile_user.id`; no route trusts a request-supplied user id. Pump-check comparisons, menu confirmation, Coach diary, analytics consent, and weight-history all owner-scoped with layered re-validation.
- **Injection:** no `eval`/`exec`/`pickle`/`yaml.load`/`render_template_string` on user data; the few f-string SQL sites use code-constant identifiers + bound params; subprocess calls use `sys.executable` + fixed path + stdin.
- **SSRF:** `menu_remote.py` is best-in-class — positive public-IP allowlist, scheme/port/userinfo validation, resolve-all-IPs-public, a pinned adapter that re-verifies the connected peer equals the resolved IP (no DNS-rebinding window), per-hop re-validation, https→http downgrade block, `trust_env=False`.
- **Secrets / PII in logs:** invariant holds in every area checked (support, S3, weight-history, password-recovery all log ids/event/error-type only).
- **Feature-flag gates:** workout-lifecycle retirement and legacy-web retirement answer 404 before auth via outermost decorators / DB-free `before_request`; analytics & subscription surfaces 404-before-auth while off.
- **S3:** server-selected bucket, segment-equality ownership, strict deletion-key grammar, `expected_user_id` on all live presign/download callers, SSE-S3.
- **HMAC tokens:** per-domain `SECRET_KEY` subkeys, owner bound through the MAC (never in payload), constant-time compare, MAC verified before JSON parse; AI-plan-lineage provenance is unforgeable and self-only even in the forged case.

**Correctness (recently-merged work, all clean):**
- Coach weight parsing (`_GRAMS_RE`/`_extract_grams`): kg→×1000, "yarım"→0.5, 0<val≤5000 cap, over-cap discloses `meal_weight_assumed`; `"0,5 kg"` now correctly 500 g; no false matches on ordinary words.
- Displayed-vs-saved kcal parity: the save question and the commit path use the same `clamp_serving_macros(...)` and the same payload keys.
- Save-question flow blocking vs streaming parity; `DisplayOnlyReply` not replayed to the model.
- Nutrition diary provenance (lineage mint/verify slice widths match; legacy 43-char lineages fail the MAC; read under the plan `FOR UPDATE` lock); `estimated`/`totals_estimated` and "withheld row removes the day total" rules correct.
- Diary-request domain gating: `context_operations` explicitly calls `diary_requested()` and adds the `nutrition` domain (not a bug).
- Macro targets / day view: present iff `target.state == available`; unrounded grams; ratios sum to 1.0; unknown stays `null`, never 0.
- Streak-of-zero fix: `_is_first_plan_day` strictly conservative; every unreadable schedule stays `("unavailable", None)`.
- Split preference/generation fails closed on unknown IDs / unsupported day counts; `drop_misplaced_exercises` never adds/moves and can't weaken equipment/injury/youth rules.
- Workout-lifecycle retirement: `@_retired_lifecycle` outermost on all seven routes; `available()` a hard `False` constant.
- Lock-ordering spot-checks (`save_plan`→`replace_nutrition_plan`, `log_planned_meal`): owner lock → plan row `FOR UPDATE` → commit; no network/crypto held across a lock edge; no new cycle.

**Architecture / reliability (improved since last audit):**
- Migrations: single head intact (82 revisions, head `8cd4850fe042`; the apparent extra heads are consumed by merge migration `f8a9b0c1d2e3`). CLAUDE.md head/count claims consistent with `migrations/`.
- PG-concurrency CI guard holds: all 93 `*_pg.py` modules are `pg_concurrency`-marked **and** in `ci.yml`; `test_triage_2026_10_04_fixes.py` enforces `marked ⊆ CI`. Zero unregistered.
- AI-turn wall-clock budget **FIXED** (prior #4): both coach loops honor a 90 s `deadline` << gunicorn `timeout=300`.
- Previously-ungated AI callers **FIXED**: `food_search` now behind `blocking_concurrency_slot`; `respond_suggestion` is DB-only. Provider gating centralized through `ai_provider_call.admit()` + AST-pinned; wearable routes slot-wrapped.
- Capacity invariants fail-closed at boot (`enforce_gate_invariants`): thread-reserve, single-worker, DB-pool-vs-threads.
- Boot/migration fail-fast; `analyze_gym_photo` cleanly retired; all 49 blueprints registered; no unreferenced service modules; the large test-skip surface is dominated by legitimate env gates, not vacuity.

---

## Suggested order of work

1. **#3** (Coach English meal name) — the only user-visible correctness item; small, local fix in `ai_coach.py`.
2. **#5** (retire the two dead flags) and **#4** (relocate root handoff artifacts) — cheap hygiene, reduces operator/reader confusion.
3. **#1 / #2** (god-module extraction + extend the tracked-debt register) — no behavior change, scheduled refactor; do the two worst-growing modules (`ai_coach.py`, `coach_plan_tools/executor.py`+`grounding.py`) first.
4. **#6** (`CLAUDE.md` split) — opportunistic.

No item here blocks a release. Nothing found points to a silent-failure or outage vector.
