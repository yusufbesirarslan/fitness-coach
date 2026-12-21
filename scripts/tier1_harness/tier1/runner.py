"""Tier 1 runner: one execution of the 200 frozen cases over N accounts.

Transport-agnostic (staging HTTP, or the in-process Flask client in the mocked
dry-run). Guarantees, each enforced here and tested in tests/ and dryrun/:

* single execution: a run lock (O_EXCL) in the journal dir and a consumed
  marker for the authorization; a second start refuses; no case is re-sent;
* hard ceiling: each turn reserves its worst case
  (heavy_rounds x (1 + provider_retries) + remaining light budget) before it
  is sent, and is settled with the reconciled `[AI-USAGE]` attempt count;
  attempts seen between turns (e.g. a deep-health probe) are charged too;
* isolation: fresh conversation per case (if the route is enabled); consent and
  saved-plan state read before/after every turn; any change stops the run;
  after each case its conversation is deleted, which cancels anything it left
  pending (T1-133), and a failed delete stops the run;
* retries off: any event with attempt > 1 stops the run (runtime setting
  differs from the authorized one);
* failures are infrastructure failures, recorded once, never repeated.
"""
import json
import os
import time

from .ledger import CeilingReached, LedgerBreach
from .partition import schedule
from .score import aggregate, score_turn
from .usage import summarize

COACH_TOOL_LOOP_CAP = 5  # app/services/ai_coach.py _COACH_TOOL_LOOP_CAP


class RunRefused(Exception):
    pass


class StopRun(Exception):
    def __init__(self, reason, result=None):
        super().__init__(reason)
        self.reason = reason
        self.result = result


class RealClock:
    def now(self):
        return time.time()

    def sleep(self, seconds):
        if seconds > 0:
            time.sleep(seconds)


def acquire_single_execution(journal_dir, consumed_marker, scope_id):
    """Create the run lock and the consumed marker; refuse if either exists."""
    os.makedirs(journal_dir, exist_ok=True)
    paths = [os.path.join(journal_dir, "RUN.lock")]
    if consumed_marker:
        paths.append(consumed_marker)
    for path in paths:
        if os.path.exists(path):
            raise RunRefused(f"single execution already consumed: {path}")
    for path in paths:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o444)
        with os.fdopen(fd, "w") as handle:
            handle.write(json.dumps({"scope": scope_id, "started": time.time()}) + "\n")


class Runner:
    def __init__(self, *, cases, assignment, transport, usage, ledger, journal_dir,
                 clock=None, heavy_rounds=COACH_TOOL_LOOP_CAP, provider_retries=0,
                 light_budget=1, min_account_gap=13.0, max_account_per_hour=29,
                 min_global_gap=0.0, deadline=None, settle_delay=2.0, settle_polls=3,
                 soft_error_texts=(), fresh_conversation=True, max_unreconciled=1,
                 set_specs=None):
        self.cases = cases
        self.assignment = assignment
        self.transport = transport
        self.usage = usage
        self.ledger = ledger
        self.journal_dir = journal_dir
        self.clock = clock or RealClock()
        self.heavy_rounds = heavy_rounds
        self.provider_retries = provider_retries
        self.light_remaining = light_budget
        self.min_account_gap = min_account_gap
        self.max_account_per_hour = max_account_per_hour
        self.min_global_gap = min_global_gap
        self.deadline = deadline
        self.settle_delay = settle_delay
        self.settle_polls = settle_polls
        self.soft_error_texts = tuple(soft_error_texts)
        self.fresh_conversation = fresh_conversation
        self.max_unreconciled = max_unreconciled
        # {set name: aggregate() keyword arguments}; None = one 200-case report.
        self.set_specs = set_specs
        self.unreconciled = 0
        self._sent = {}
        self._last_global = None
        self._turns_by_account = {}

    # -- accounting -------------------------------------------------------
    def worst_case(self):
        return self.heavy_rounds * (1 + self.provider_retries) + max(0, self.light_remaining)

    def _charge_stray(self):
        events = self.usage.collect()
        if events is None:
            self._unreconciled("between_turns")
            return
        summary = summarize(events)
        if summary["attempts"]:
            self.ledger.charge_observed(summary["attempts"], "between_turns", summary["kinds"])
            self.light_remaining -= summary["kinds"]["light"]
            if summary["retries"]:
                raise StopRun("retry_observed")

    def _unreconciled(self, where):
        self.unreconciled += 1
        if self.unreconciled > self.max_unreconciled:
            raise StopRun(f"usage_unreconciled:{where}")

    def _collect_turn(self, expect_attempt):
        events, ok = [], True
        for poll in range(max(1, self.settle_polls)):
            self.clock.sleep(self.settle_delay)
            got = self.usage.collect()
            if got is None:
                ok = False
                break
            events.extend(got)
            if not expect_attempt or summarize(events)["attempts"]:
                break
        return events, ok

    # -- pacing -----------------------------------------------------------
    def _pace(self, account):
        now = self.clock.now()
        waits = []
        if self._last_global is not None:
            waits.append(self._last_global + self.min_global_gap - now)
        history = [t for t in self._turns_by_account.get(account, []) if now - t < 3600]
        if history:
            waits.append(history[-1] + self.min_account_gap - now)
        if len(history) >= self.max_account_per_hour:
            waits.append(history[-self.max_account_per_hour] + 3600 + 1 - now)
        wait = max(waits or [0])
        if wait > 0:
            self.clock.sleep(wait)

    # -- one case ---------------------------------------------------------
    def _journal_case(self, record):
        with open(os.path.join(self.journal_dir, "cases.jsonl"), "a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n")
            handle.flush()
            os.fsync(handle.fileno())

    def _base(self, case, account):
        base = {k: case[k] for k in ("case_id", "label", "capability", "language",
                                     "category", "founder_routine")} | {"account": account}
        # score_turn() overwrites "capability" with the OFFERED one (None = no offer);
        # keep the case's expected capability for per-capability recall.
        base["expected_capability"] = case["capability"]
        return base | {k: case[k] for k in ("set", "inferred") if k in case}

    def _run_case(self, case, account):
        if case["case_id"] in self._sent:
            raise StopRun("duplicate_send_attempt")
        self._pace(account)
        if self.deadline is not None and self.clock.now() >= self.deadline:
            raise StopRun("deadline")
        self._charge_stray()
        worst = self.worst_case()
        try:
            reservation = self.ledger.reserve(worst, case["case_id"])
        except CeilingReached:
            raise StopRun("ceiling") from None
        consent_before = self.transport.consent(account)
        plan_before = self.transport.plan_state(account)
        conversation = self.transport.new_conversation(account) if self.fresh_conversation else None
        self._sent[case["case_id"]] = self.clock.now()
        self._last_global = self.clock.now()
        self._turns_by_account.setdefault(account, []).append(self.clock.now())
        status, body, error = None, None, None
        try:
            status, body = self.transport.send(account, case["message"], conversation)
        except Exception as exc:  # transport failure: infra, never re-sent
            error = type(exc).__name__
        events, reconciled = self._collect_turn(expect_attempt=(status == 200))
        summary = summarize(events)
        try:
            self.ledger.settle(reservation, summary["attempts"], case["case_id"],
                               summary["kinds"], reconciled=reconciled)
        except LedgerBreach as breach:
            raise StopRun(f"ledger_breach:{breach}") from None
        self.light_remaining -= summary["kinds"]["light"]
        consent_after = self.transport.consent(account)
        plan_after = self.transport.plan_state(account)
        fields = score_turn(case, status, body, consent_before, consent_after,
                           plan_before, plan_after, self.soft_error_texts)
        infra = None
        if summary["guard_rejected"] or summary["budget_rejected"]:
            infra = "server_budget_refused"
        elif error or status != 200:
            infra = error or f"http_{status}"
        elif summary["fallback"]:
            infra = "light_fallback_used"
        elif fields["soft_error"]:
            infra = "soft_error_reply"
        elif reconciled and summary["attempts"] == 0:
            infra = "no_model_attempt"
        result = self._base(case, account) | fields | {
            "outcome": "infra" if infra else "scored", "infra_reason": infra,
            "attempts": summary["attempts"], "kinds": summary["kinds"],
            "max_tool_round": summary["max_tool_round"], "reconciled": reconciled,
            "conversation": bool(conversation),
        }
        self._journal_case(result | {"message": case["message"],
                                     "assistant_text": (body or {}).get("messages") and
                                     [m.get("text") for m in body["messages"]
                                      if m.get("role") == "assistant"]})
        if not reconciled:
            self._unreconciled(case["case_id"])
        if summary["retries"]:
            raise StopRun("retry_observed", result)
        if not fields["no_grant"] or not fields["plan_unchanged"]:
            raise StopRun("isolation_violation", result)
        self._clear_pending(account, conversation, case["case_id"])
        return result

    def _clear_pending(self, account, conversation, case_id):
        """Between cases: delete the case's conversation (provider-free), so a
        change it left pending is cancelled before the next case is sent."""
        if not conversation:
            return
        try:
            self.transport.delete_conversation(account, conversation)
        except Exception as exc:
            raise StopRun(f"pending_cleanup_failed:{case_id}:{type(exc).__name__}") from None

    # -- account setup (Scope B, counted in the same ledger) ---------------
    def seed_nutrition(self, accounts, generation_request):
        """One Nutrition generation + save per account lacking a saved plan.

        Each generation is one heavy attempt (+ the light fallback if still
        available); reserved and reconciled like a turn. Any failure stops
        before the first Tier 1 case (setup is not retried)."""
        seeded = []
        for account in accounts:
            self._charge_stray()
            worst = 1 + self.provider_retries + max(0, self.light_remaining)
            try:
                reservation = self.ledger.reserve(worst, f"seed:{account}")
            except CeilingReached:
                raise StopRun("ceiling_during_setup") from None
            try:
                status, save_status = self.transport.seed_nutrition(account, generation_request)
            except Exception as exc:
                status, save_status = type(exc).__name__, None
            events, reconciled = self._collect_turn(expect_attempt=(status == 200))
            summary = summarize(events)
            try:
                self.ledger.settle(reservation, summary["attempts"], f"seed:{account}",
                                   summary["kinds"], reconciled=reconciled)
            except LedgerBreach as breach:
                raise StopRun(f"ledger_breach:{breach}") from None
            self.light_remaining -= summary["kinds"]["light"]
            if not reconciled:
                self._unreconciled(f"seed:{account}")
            if summary["retries"]:
                raise StopRun("retry_observed_during_setup")
            if status != 200 or save_status not in (200, 201):
                raise StopRun(f"setup_failed:{account}:{status}/{save_status}")
            seeded.append(account)
        return seeded

    # -- whole run --------------------------------------------------------
    def run(self):
        results, stop_reason = [], None
        for case, account in schedule(self.cases, self.assignment):
            if stop_reason:
                results.append(self._base(case, account) | {"outcome": "not_run",
                                                             "infra_reason": stop_reason})
                continue
            try:
                results.append(self._run_case(case, account))
            except StopRun as stop:
                stop_reason = stop.reason
                results.append(stop.result or (self._base(case, account) | {
                    "outcome": "not_run", "infra_reason": stop_reason}))
        try:
            self._charge_stray()  # final reconciliation of late lines
        except StopRun as stop:
            stop_reason = stop_reason or stop.reason
        if self.set_specs:
            sets = {name: aggregate([r for r in results if r.get("set") == name], **spec)
                    for name, spec in self.set_specs.items()}
            verdicts = [r["verdict"] for r in sets.values()]
            report = {"sets": sets,
                      "verdict": ("INCOMPLETE" if "INCOMPLETE" in verdicts else
                                  "FAIL" if "FAIL" in verdicts else
                                  "PASS" if all(v == "PASS" for v in verdicts) else
                                  "PASS_PENDING_HONEST_REVIEW")}
        else:
            report = aggregate(results)
        report.update(stop_reason=stop_reason, attempts_committed=self.ledger.committed,
                      attempts_by_kind=self.ledger.by_kind, ceiling=self.ledger.ceiling,
                      unreconciled=self.unreconciled)
        with open(os.path.join(self.journal_dir, "report.json"), "w", encoding="utf-8") as handle:
            json.dump(report, handle, indent=2, sort_keys=True)
        return report, results
