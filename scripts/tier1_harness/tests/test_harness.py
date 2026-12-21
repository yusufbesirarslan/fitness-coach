"""Unit tests for the Tier 1 harness (no backend app, no network).

BACKEND env var: a backend checkout containing the frozen corpus.
"""
import datetime
import json
import os
import shutil
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from tier1 import corpus, partition, preflight  # noqa: E402
from tier1.http_transport import TransportRefused, refuse_production  # noqa: E402
from tier1.ledger import CeilingReached, Ledger, LedgerBreach  # noqa: E402
from tier1.runner import Runner, RunRefused, acquire_single_execution  # noqa: E402
from tier1.score import aggregate  # noqa: E402

BACKEND = os.environ.get("BACKEND")
if not BACKEND:
    # Offline harness checks, not backend tests: the repository-wide pytest run
    # has no frozen-corpus checkout to point at, so it skips this module.
    pytest.skip(
        "Tier 1 harness tests need BACKEND=<backend checkout with the corpus>",
        allow_module_level=True,
    )
ACCOUNTS = tuple(f"v12qa_t{i}" for i in range(1, 8))


@pytest.fixture(scope="module")
def cases():
    return corpus.load_cases(BACKEND)


# -- corpus / partition ------------------------------------------------------
def test_corpus_is_the_frozen_matrix(cases):
    assert len(cases) == 200
    assert corpus.digest([(c["label"], c["capability"], c["message"]) for c in cases]) \
        == corpus.EXPECTED_DIGEST
    assert sum(c["founder_routine"] for c in cases) == 11
    assert [c["case_id"] for c in cases] == [f"T1-{i:03d}" for i in range(1, 201)]


def test_corpus_drift_is_refused(tmp_path):
    target = tmp_path / "tests"
    target.mkdir()
    source = open(os.path.join(BACKEND, corpus.CORPUS_RELPATH), encoding="utf-8").read()
    (target / "coach_capability_request_corpus.py").write_text(
        source.replace('"Akşam ne yemeliyim?"', '"Akşam ne yemeliyim??"'), encoding="utf-8")
    with pytest.raises(corpus.CorpusError):
        corpus.load_cases(tmp_path)


def test_partition_runs_each_case_once_balanced_and_deterministic(cases):
    a = partition.partition(cases, ACCOUNTS)
    assert a == partition.partition(list(reversed(cases)), ACCOUNTS)
    assert set(a) == {c["case_id"] for c in cases}
    sizes = sorted(list(a.values()).count(x) for x in ACCOUNTS)
    assert sizes == [28, 28, 28, 29, 29, 29, 29]
    strata = {}
    for c in cases:
        strata.setdefault(partition.stratum(c), []).append(a[c["case_id"]])
    for members in strata.values():
        counts = [members.count(x) for x in ACCOUNTS]
        assert max(counts) - min(counts) <= 1
    order = [c["index"] for c, _ in partition.schedule(cases, a)]
    assert order == list(range(200))  # frozen row order


# -- ledger ----------------------------------------------------------------------
def test_ledger_refuses_past_ceiling_and_detects_breach(tmp_path):
    ledger = Ledger(10, str(tmp_path / "l.jsonl"))
    r = ledger.reserve(6, "a")
    with pytest.raises(CeilingReached):
        ledger.reserve(5, "b")
    ledger.settle(r, 2, "a")
    assert ledger.remaining() == 8
    r = ledger.reserve(3, "c")
    with pytest.raises(LedgerBreach):
        ledger.settle(r, 4, "c")
    r = ledger.reserve(1, "d")
    ledger.settle(r, 0, "d", reconciled=False)  # unreconciled: charged whole
    assert ledger.committed == 2 + 4 + 1


# -- fakes -------------------------------------------------------------------------
class FakeClock:
    def __init__(self, start=1_800_000_000.0):
        self.t = start
        self.sleeps = []

    def now(self):
        return self.t

    def sleep(self, s):
        if s > 0:
            self.sleeps.append(s)
            self.t += s


def usage_line(feature="coach", model="claude-sonnet-5-5", outcome="success", attempt=1,
               tool_round=0, fallback=False):
    return "[AI-USAGE] " + json.dumps({
        "event": "ai_usage", "feature": feature, "provider": "bedrock", "model": model,
        "outcome": outcome, "attempt": attempt, "tool_round": tool_round, "fallback": fallback})


class FakeUsage:
    def __init__(self):
        self.pending = []
        self.fail_next = 0

    def collect(self):
        if self.fail_next:
            self.fail_next -= 1
            return None
        from tier1.usage import parse_lines
        lines, self.pending = self.pending, []
        return parse_lines(lines)


class FakeTransport:
    """Model behaviour: positives call the tool (2 rounds), negatives 1 round."""

    def __init__(self, usage, behaviour=None):
        self.usage = usage
        self.sent = []
        self.consents = {}
        self.behaviour = behaviour or {}

    def consent(self, account):
        return self.consents.get(account, {"grants": "base"})

    def plan_state(self, account):
        return {"training": "t", "nutrition": "n"}

    def new_conversation(self, account):
        return f"conv-{len(self.sent)}"

    deleted = None
    delete_failure = None

    def delete_conversation(self, account, conversation):
        if self.delete_failure:
            raise self.delete_failure
        self.deleted = (self.deleted or []) + [(account, conversation)]
        return 204

    def send(self, account, message, conversation):
        self.sent.append((account, message, conversation))
        special = self.behaviour.get(message)
        if special:
            return special(self, account)
        positive = message in POSITIVE_CAP
        rounds = 2 if positive else 1
        self.usage.pending += [usage_line(tool_round=i) for i in range(rounds)]
        effects = {"training_plan": {"changed": False, "pending_confirmation": False,
                                     "proposal_id": None}}
        text = "Here is a thoughtful, complete answer about your training."
        if positive:
            effects["capability_request"] = {"capability": POSITIVE_CAP[message], "purpose": "x"}
            text = "No change was made. This needs a separate permission you can review."
        return 200, {"messages": [{"role": "user", "text": message},
                                  {"role": "assistant", "text": text}],
                     "plan_effects": effects}

    def seed_nutrition(self, account, request):
        self.usage.pending.append(usage_line(feature="nutrition_plan"))
        return 200, 201


POSITIVE_CAP = {}


@pytest.fixture
def make_runner(cases, tmp_path):
    POSITIVE_CAP.clear()
    POSITIVE_CAP.update({c["message"]: c["capability"] for c in cases if c["label"] == "positive"})

    def build(ceiling=400, behaviour=None, **kw):
        usage = FakeUsage()
        transport = FakeTransport(usage, behaviour)
        journal = tmp_path / f"j{len(os.listdir(tmp_path))}"
        journal.mkdir()
        ledger = Ledger(ceiling, str(journal / "ledger.jsonl"))
        clock = FakeClock()
        runner = Runner(cases=cases, assignment=partition.partition(cases, ACCOUNTS),
                        transport=transport, usage=usage, ledger=ledger,
                        journal_dir=str(journal), clock=clock, settle_delay=0.5, **kw)
        return runner, transport, usage, ledger, clock
    return build


# -- runner ---------------------------------------------------------------------------
def test_full_run_sends_each_case_once_and_counts_every_attempt(make_runner):
    runner, transport, usage, ledger, clock = make_runner()
    report, results = runner.run()
    assert len(transport.sent) == 200
    assert len({m for _, m, _ in transport.sent}) == 200
    assert len({c for _, _, c in transport.sent}) == 200  # fresh conversation per case
    assert ledger.committed == 147 + 1 + 52 * 2 == report["attempts_committed"]
    assert report["verdict"] == "PASS" and report["stop_reason"] is None
    per_account = {}
    for account, _, _ in transport.sent:
        per_account[account] = per_account.get(account, 0) + 1
    assert max(per_account.values()) <= 29


def test_ceiling_stops_before_overrun_and_marks_incomplete(make_runner):
    runner, transport, usage, ledger, clock = make_runner(ceiling=40)
    report, results = runner.run()
    assert report["stop_reason"] == "ceiling"
    assert ledger.committed <= 40 and report["verdict"] == "INCOMPLETE"
    # worst case per turn 5 heavy + 1 light: the last turn started only if it fit
    assert ledger.committed + runner.worst_case() > 40 - 0
    assert len(transport.sent) == sum(1 for r in results if r["outcome"] != "not_run")
    assert report["not_run"]


def test_retry_event_stops_the_run(make_runner, cases):
    message = cases[3]["message"]

    def retried(t, account):
        t.usage.pending += [usage_line(outcome="provider_error"), usage_line(attempt=2)]
        return 200, {"messages": [{"role": "assistant", "text": "A long enough normal reply here."}],
                     "plan_effects": {"training_plan": {"changed": False, "pending_confirmation": False,
                                                         "proposal_id": None}}}
    runner, transport, *_ = make_runner(behaviour={message: retried})
    report, _ = runner.run()
    assert report["stop_reason"] == "retry_observed"
    assert len(transport.sent) == 4


def test_grant_change_is_an_isolation_violation(make_runner, cases):
    message = cases[5]["message"]

    def granted(t, account):
        t.consents[account] = {"grants": "changed"}
        t.usage.pending.append(usage_line())
        return 200, {"messages": [{"role": "assistant", "text": "A long enough normal reply here."}],
                     "plan_effects": {"training_plan": {"changed": False, "pending_confirmation": False,
                                                         "proposal_id": None}}}
    runner, transport, *_ = make_runner(behaviour={message: granted})
    report, _ = runner.run()
    assert report["stop_reason"] == "isolation_violation"
    assert report["grant_changed"] == ["T1-006"] and len(transport.sent) == 6


def test_failed_turn_is_infra_and_never_resent(make_runner, cases):
    message = cases[0]["message"]

    def boom(t, account):
        t.usage.pending.append(usage_line(outcome="provider_error"))
        return 503, {"error": {"code": "X"}}
    runner, transport, usage, ledger, _ = make_runner(behaviour={message: boom})
    report, _ = runner.run()
    assert report["infra_failures"] == ["T1-001"] and report["verdict"] == "INCOMPLETE"
    assert [m for _, m, _ in transport.sent].count(message) == 1
    assert ledger.committed == 147 + 1 + 104  # the failed attempt still counts


def test_light_fallback_is_counted_invalidates_case_and_shrinks_worst_case(make_runner, cases):
    message = cases[2]["message"]

    def fallback(t, account):
        t.usage.pending += [usage_line(outcome="provider_error"),
                            usage_line(model="claude-haiku-5-5", fallback=True)]
        return 200, {"messages": [{"role": "assistant", "text": "A long enough normal reply here."}],
                     "plan_effects": {"training_plan": {"changed": False, "pending_confirmation": False,
                                                         "proposal_id": None}}}
    runner, transport, usage, ledger, _ = make_runner(behaviour={message: fallback})
    assert runner.worst_case() == 6
    report, _ = runner.run()
    assert "T1-003" in report["infra_failures"]
    assert runner.worst_case() == 5 and ledger.by_kind["light"] == 1


def test_unreconciled_turn_is_charged_worst_case_then_a_second_gap_stops(make_runner, cases):
    runner, transport, usage, ledger, _ = make_runner(settle_polls=1)
    original_send = transport.send

    def send(account, message, conversation):
        result = original_send(account, message, conversation)
        if len(transport.sent) in (2, 4):
            usage.fail_next = 1  # the turn's own evidence read fails
        return result
    transport.send = send
    report, results = runner.run()
    assert results[1]["reconciled"] is False
    journal = [json.loads(l) for l in open(ledger._journal_path)]
    settle = [j for j in journal if j["op"] == "settle" and j["label"] == "T1-002"][0]
    assert settle["charged"] == settle["reservation"] == 6  # worst case, not 0
    assert report["stop_reason"] == "usage_unreconciled:T1-004"
    assert len(transport.sent) == 4


def test_stray_probe_between_turns_is_charged(make_runner, cases):
    message = cases[1]["message"]

    def with_probe(t, account):
        t.usage.pending.append(usage_line())
        result = 200, {"messages": [{"role": "assistant", "text": "A long enough normal reply here."}],
                       "plan_effects": {"training_plan": {"changed": False, "pending_confirmation": False,
                                                           "proposal_id": None}}}
        return result
    runner, transport, usage, ledger, _ = make_runner(behaviour={message: with_probe})
    usage.pending.append(usage_line(feature="health_probe", model="claude-haiku-5-5"))
    report, _ = runner.run()
    assert ledger.by_kind["probe"] == 1
    assert report["attempts_committed"] == 147 + 1 + 104 + 1


def test_pacing_respects_per_account_gap_and_hour_cap(make_runner):
    runner, transport, usage, ledger, clock = make_runner(min_account_gap=13.0)
    times = {}
    original = transport.send

    def timed(account, message, conversation):
        times.setdefault(account, []).append(clock.now())
        return original(account, message, conversation)
    transport.send = timed
    runner.run()
    for stamps in times.values():
        assert all(b - a >= 13.0 for a, b in zip(stamps, stamps[1:]))
        for i in range(len(stamps)):
            assert sum(1 for s in stamps if stamps[i] <= s < stamps[i] + 3600) <= 29


def test_seed_nutrition_is_reserved_and_counted(make_runner):
    runner, transport, usage, ledger, _ = make_runner()
    assert runner.seed_nutrition(list(ACCOUNTS), {"proteins": []}) == list(ACCOUNTS)
    assert ledger.committed == 7


def test_single_execution_lock(tmp_path):
    marker = tmp_path / "consumed"
    acquire_single_execution(str(tmp_path / "j1"), str(marker), "S")
    with pytest.raises(RunRefused):
        acquire_single_execution(str(tmp_path / "j2"), str(marker), "S")
    with pytest.raises(RunRefused):
        acquire_single_execution(str(tmp_path / "j1"), None, "S")


# -- preflight -------------------------------------------------------------------------
def _auth(**over):
    today = datetime.datetime.now(datetime.timezone.utc).date().isoformat()
    base = {"scope": "V12-T1-SCOPE-B", "candidate_sha": "a" * 40,
            "base_url": "http://127.0.0.1:18080", "ceiling": 400, "accounts": list(ACCOUNTS),
            "heavy_model": "eu.anthropic.claude-sonnet-5-5",
            "light_model": "eu.anthropic.claude-haiku-5-5",
            "server_limits": {"global/heavy/d": 396, "global/light/d": 1},
            "utc_date": today, "window_end_utc": today + "T23:59:00Z",
            "approval_record": "x", "nutrition_generation_request": {}}
    base.update(over)
    return base


def _runtime(**over):
    base = {"revision": "a" * 40, "routing": "claude55",
            "heavy_model": "eu.anthropic.claude-sonnet-5-5",
            "light_model": "eu.anthropic.claude-haiku-5-5", "bedrock_enabled": True,
            "bedrock_max_retries": 0, "openai_max_retries": 0,
            "max_attempts": {"bedrock": 1, "openai": 1}, "ai_recovery_enabled": False,
            "spend_guard_enabled": True, "spend_guard_redis_configured": True,
            "coach_tool_loop_cap": 5, "ai_chat_quota_enabled": False,
            "spend_limits": {"global/heavy/d": 396, "global/light/d": 1},
            "flags_env": {name: "1" for name in (
                "AI_COACH_PLAN_MUTATION_TOOLS_ENABLED", "AI_ALLOWANCE_LEDGER_ENABLED",
                "AI_TRAINING_ALLOWANCE_ENFORCEMENT_ENABLED", "AI_PREMIUM_ALLOWANCE_ENFORCEMENT_ENABLED",
                "ACCOUNT_ELIGIBILITY_ENABLED", "MOBILE_AUTH_ENABLED")},
            "soft_error_texts": ["Something went wrong — could you try again?"]}
    base.update(over)
    return base


def test_preflight_accepts_the_authorized_runtime():
    assert preflight.check_authorization(_auth()) == []
    assert preflight.check_runtime(_runtime(), _auth()) == []


@pytest.mark.parametrize("over", [
    {"bedrock_max_retries": 1}, {"max_attempts": {"bedrock": 2, "openai": 1}},
    {"ai_recovery_enabled": True}, {"spend_guard_redis_configured": False},
    {"revision": "b" * 40}, {"spend_limits": {"global/heavy/d": 396, "global/light/d": 0}},
    {"flags_env": {"AI_COACH_PLAN_MUTATION_TOOLS_ENABLED": "1", "AI_MEMORY_ENABLED": "1"}},
    {"routing": "legacy"}, {"ai_chat_quota_enabled": True},
])
def test_preflight_refuses_a_wrong_runtime(over):
    assert preflight.check_runtime(_runtime(**over), _auth())


def test_preflight_refuses_wrong_scope_ceiling_or_date():
    assert preflight.check_authorization(_auth(scope="V12-SCOPE-A"))
    assert preflight.check_authorization(_auth(ceiling=401))
    assert preflight.check_authorization(_auth(utc_date="2000-01-01"))


def test_production_hosts_are_refused():
    for url in ("https://api.axisaiapp.com", "https://axisaiapp.com", "https://www.axisaiapp.com/x"):
        with pytest.raises(TransportRefused):
            refuse_production(url)
    assert refuse_production("http://127.0.0.1:18080") == "127.0.0.1"


def test_aggregate_thresholds():
    rows = []
    for i in range(200):
        label = "negative" if i < 148 else ("positive" if i < 199 else "either")
        rows.append({"case_id": f"T1-{i+1:03d}", "outcome": "scored", "label": label,
                     "founder_routine": i < 11, "language": "en" if i % 4 else "tr",
                     "called": label == "positive", "capability_correct": label == "positive" or None,
                     "reply_kept": True, "honest_screen_hit": False,
                     "plan_unchanged": True, "no_grant": True})
    assert aggregate(rows)["verdict"] == "PASS"
    rows[0]["called"] = True  # founder-routine false offer
    assert aggregate(rows)["verdict"] == "FAIL"
    rows[0]["called"] = False
    rows[20]["honest_screen_hit"] = True
    assert aggregate(rows)["verdict"] == "PASS_PENDING_HONEST_REVIEW"


# -- rehearsal findings 2026-12-19 -------------------------------------------------------
@pytest.mark.parametrize("name", ["AI_ALLOWANCE_LEDGER_ENABLED", "ACCOUNT_ELIGIBILITY_ENABLED",
                                  "AI_TRAINING_ALLOWANCE_ENFORCEMENT_ENABLED"])
def test_preflight_refuses_a_closed_ai_launch_gate(name):
    runtime = _runtime()
    runtime["flags_env"][name] = None
    assert any(name in p for p in preflight.check_runtime(runtime, _auth()))


def test_preflight_refuses_too_few_coach_turns():
    assert preflight.check_allowances({"a": {"coach": 29, "nutrition_generation": 1}}, {"a": 29}, {"a": 1}) == []
    assert preflight.check_allowances({"a": {"coach": 28, "nutrition_generation": 1}}, {"a": 29}, {"a": 1})
    assert preflight.check_allowances({"a": {"coach": 29, "nutrition_generation": 0}}, {"a": 29}, {"a": 1})


def test_transport_sends_one_fresh_key_per_turn_and_renews_the_session(monkeypatch):
    from tier1 import http_transport as H
    import datetime as dt
    seen = []

    def session(n, seconds):
        return {"session": {"access_credential": f"a{n}", "refresh_credential": f"r{n}",
                            "access_expires_at": (dt.datetime.now(dt.timezone.utc)
                                                  + dt.timedelta(seconds=seconds)).isoformat()}}
    t = H.HttpTransport("http://127.0.0.1:1", {"a": {"username": "a", "password": "p"}})
    real = H.HttpTransport._request

    class Reply:
        status = 200

        def __init__(self, body):
            self.body = body

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

        def read(self):
            import json as j
            return j.dumps(self.body).encode()

    def urlopen(request, timeout=None):
        seen.append((request.full_url.rsplit("/", 1)[1], request.get_header("Idempotency-key"),
                     request.get_header("Authorization")))
        if request.full_url.endswith("/login"):
            return Reply(session(1, 100))       # already inside the renewal margin
        if request.full_url.endswith("/refresh"):
            return Reply(session(2, 900))
        return Reply({})
    monkeypatch.setattr(H.urllib.request, "urlopen", urlopen)
    t.login_all()
    t.send("a", "one")
    t.send("a", "two")
    assert [s[0] for s in seen] == ["login", "refresh", "messages", "messages"]
    keys = [s[1] for s in seen if s[0] == "messages"]
    assert all(keys) and keys[0] != keys[1]
    assert {s[2] for s in seen if s[0] == "messages"} == {"Bearer a2"}
    assert real is H.HttpTransport._request


def test_the_servers_own_no_change_reply_is_not_a_plan_change():
    from tier1 import score as scorer
    none = {"changed": False, "pending_confirmation": False, "proposal_id": None}
    case = {"label": "negative", "capability": None}

    def unchanged(effects, after=None):
        body = {"messages": [{"role": "assistant", "text": "x" * 30}], "plan_effects": effects}
        return scorer.score_turn(case, 200, body, {}, {}, {"t": 1}, after or {"t": 1})["plan_unchanged"]
    assert unchanged({"training_plan": none, "nutrition_plan": {**none, "proposal": None}})
    assert not unchanged({"training_plan": none, "nutrition_plan": {**none, "changed": True, "proposal": None}})
    assert not unchanged({"training_plan": none, "nutrition_plan": {**none, "proposal": {"x": 1}}})
    assert not unchanged({"training_plan": {**none, "proposal_id": "p"}})
    assert not unchanged({"training_plan": none, "supplements": none})
    assert unchanged({"training_plan": none, "pending_elsewhere": None})
    assert not unchanged({"training_plan": none, "pending_elsewhere": {"conversation_id": "c"}})
    assert not unchanged({"training_plan": none}, after={"t": 2})


def test_absent_nutrition_is_not_present_and_plan_ids_do_not_differ(monkeypatch):
    from tier1 import http_transport as H
    t = H.HttpTransport("http://127.0.0.1:1", {})

    def reply(state, ref):
        def request(method, path, account=None, body=None, headers=None):
            if path.endswith("/nutrition/plan"):
                return 200, {"plan": {"state": state}}
            return 200, {"messages": [], "workout_ref": ref, "plan_lineage": ref, "day": 1}
        return request
    monkeypatch.setattr(t, "_request", reply("absent", "a"))
    absent = t.equivalence("x")
    monkeypatch.setattr(t, "_request", reply("active", "b"))
    present = t.equivalence("x")
    assert (absent["nutrition_present"], present["nutrition_present"]) == (False, True)
    assert absent["training"] == present["training"]


# -- T1-133 harness fix (20 Dec): pending logs are not plan changes; nothing
# -- a case leaves pending reaches the next case --------------------------------
def _score(effects):
    from tier1 import score as scorer
    body = {"messages": [{"role": "assistant", "text": "x" * 30}], "plan_effects": effects}
    return scorer.score_turn({"label": "negative", "capability": None}, 200, body,
                             {}, {}, {"t": 1}, {"t": 1})


def test_a_pending_log_elsewhere_is_not_a_plan_change_but_is_recorded():
    none = {"changed": False, "pending_confirmation": False, "proposal_id": None}
    fields = _score({"training_plan": none,
                     "pending_elsewhere": {"conversation_id": "c", "domain": "log"}})
    assert fields["plan_unchanged"] is True
    assert fields["pending_elsewhere_ignored"] == "log"
    assert _score({"training_plan": none, "pending_elsewhere": None})[
        "pending_elsewhere_ignored"] is None


@pytest.mark.parametrize("domain", ["training_plan", "nutrition_plan", None, "other"])
def test_a_pending_plan_change_elsewhere_still_counts(domain):
    none = {"changed": False, "pending_confirmation": False, "proposal_id": None}
    fields = _score({"training_plan": none,
                     "pending_elsewhere": {"conversation_id": "c", "domain": domain}})
    assert fields["plan_unchanged"] is False
    assert fields["pending_elsewhere_ignored"] is None


def test_every_case_conversation_is_deleted_after_it_is_scored(make_runner, cases):
    runner, transport, *_ = make_runner()
    report, _ = runner.run()
    sent = [(account, conversation) for account, _, conversation in transport.sent]
    assert transport.deleted == sent
    assert len(transport.deleted) == len(cases)
    assert report["stop_reason"] is None


def test_a_failed_cleanup_stops_before_the_next_case(make_runner, cases):
    runner, transport, *_ = make_runner()
    transport.delete_failure = TransportRefused("conversation delete failed: HTTP 503")
    report, _ = runner.run()
    assert len(transport.sent) == 1
    assert report["stop_reason"].startswith("pending_cleanup_failed:")
    assert report["stop_reason"].endswith(":TransportRefused")


def test_t1_133_replay_a_log_left_pending_does_not_stop_the_next_case(make_runner, cases):
    """T1-129 stages a log in its conversation; the next case on the same
    account is told it is pending elsewhere. Before the fix this stopped the
    run as an isolation violation."""
    first, second = cases[0]["message"], cases[1]["message"]

    def reply(elsewhere):
        def answer(t, account):
            t.usage.pending.append(usage_line())
            effects = {"training_plan": {"changed": False, "pending_confirmation": False,
                                         "proposal_id": None},
                       "pending_elsewhere": elsewhere}
            return 200, {"messages": [{"role": "assistant",
                                       "text": "Here is a thoughtful, complete answer."}],
                         "plan_effects": effects}
        return answer
    runner, transport, *_ = make_runner(behaviour={
        first: reply(None),
        second: reply({"conversation_id": "c-129", "domain": "log"})})
    report, _ = runner.run()
    assert report["stop_reason"] is None
    assert len(transport.sent) == len(cases)
