#!/usr/bin/env python3
"""Tier 1 harness CLI.

  plan  --backend <checkout>                      offline: digest, partition, balance
  run   --backend <checkout> --authorization <json> --runtime-report <json>
        --credentials <json> --usage-command "<argv>" --journal <dir> --execute

`run` performs real provider calls on staging. It refuses unless every one of
these holds: --execute given; the authorization is Scope B for this candidate,
today's UTC date and an open window; the backend checkout HEAD is the
candidate; the runtime report (fresh, <= 15 min) shows the authorized revision,
retries 0, recovery off, Redis-backed spend guard with the authorized limits;
the single-execution lock and consumed marker do not exist; all 7 accounts are
equivalent. Only WS-B runs it, once.
"""
import argparse
import json
import os
import shlex
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from tier1 import corpus, partition, preflight  # noqa: E402
from tier1.http_transport import HttpTransport  # noqa: E402
from tier1.ledger import Ledger  # noqa: E402
from tier1.runner import Runner, StopRun, acquire_single_execution  # noqa: E402
from tier1.usage import CommandUsageSource  # noqa: E402

CONSUMED_MARKER = os.path.expanduser(
    "~/outputs/axisai-v12-ws-b-mobile/tier1_runs/SCOPE_B_CONSUMED")
ACCOUNTS = tuple(f"v12qa_t{i}" for i in range(1, 8))


def _plan(args):
    cases = corpus.load_cases(args.backend)
    assignment = partition.partition(cases, ACCOUNTS)
    out = {"digest": corpus.EXPECTED_DIGEST, "cases": len(cases),
           "manifest": partition.manifest(cases, assignment, ACCOUNTS),
           "balance": partition.balance(cases, assignment, ACCOUNTS)}
    json.dump(out, sys.stdout, indent=1, ensure_ascii=False)
    print()
    return 0


def _refuse(problems):
    for p in problems:
        print(f"REFUSED: {p}", file=sys.stderr)
    return 2


def _run(args):
    if not args.execute:
        return _refuse(["--execute not given (real provider calls need it)"])
    with open(args.authorization, encoding="utf-8") as handle:
        auth = json.load(handle)
    problems = preflight.check_authorization(auth)
    if problems:
        return _refuse(problems)
    if tuple(auth["accounts"]) != ACCOUNTS:
        return _refuse(["authorization accounts differ from v12qa_t1..t7"])
    head = subprocess.run(["git", "-C", args.backend, "rev-parse", "HEAD"],
                          capture_output=True, text=True).stdout.strip()
    if head != auth["candidate_sha"]:
        return _refuse([f"backend checkout HEAD {head} is not the candidate"])
    if time.time() - os.path.getmtime(args.runtime_report) > 900:
        return _refuse(["runtime report older than 15 minutes"])
    with open(args.runtime_report, encoding="utf-8") as handle:
        runtime = json.load(handle)
    problems = preflight.check_runtime(runtime, auth)
    if problems:
        return _refuse(problems)
    cases = corpus.load_cases(args.backend)
    assignment = partition.partition(cases, ACCOUNTS)
    with open(args.credentials, encoding="utf-8") as handle:
        credentials = json.load(handle)
    transport = HttpTransport(auth["base_url"], {a: credentials[a] for a in ACCOUNTS})
    # Everything that costs no provider call comes before the one-shot marker, so
    # a login limit, a missing account or a short allowance cannot consume Scope B.
    transport.login_all()
    before = {a: transport.equivalence(a) for a in ACCOUNTS}
    missing = [a for a in ACCOUNTS if not before[a]["nutrition_present"]]
    turns = {a: sum(1 for v in assignment.values() if v == a) for a in ACCOUNTS}
    problems = preflight.check_allowances(
        {a: transport.allowances(a) for a in ACCOUNTS}, turns, {a: 1 for a in missing})
    problems += preflight.check_equivalence(
        {a: {**state, "nutrition_present": True} for a, state in before.items()})
    if problems:
        return _refuse(problems)
    os.makedirs(os.path.dirname(CONSUMED_MARKER), exist_ok=True)
    acquire_single_execution(args.journal, CONSUMED_MARKER, preflight.SCOPE_ID)
    with open(os.path.join(args.journal, "manifest.json"), "w", encoding="utf-8") as handle:
        json.dump(partition.manifest(cases, assignment, ACCOUNTS), handle, indent=1)
    ledger = Ledger(auth["ceiling"], os.path.join(args.journal, "ledger.jsonl"))
    usage = CommandUsageSource(shlex.split(args.usage_command), since=time.time() - 120)
    end = auth["window_end_utc"].replace("Z", "+00:00")
    import datetime
    deadline = datetime.datetime.fromisoformat(end).timestamp()
    runner = Runner(cases=cases, assignment=assignment, transport=transport, usage=usage,
                    ledger=ledger, journal_dir=args.journal, deadline=deadline,
                    # >= 30 s per account: worst case 2 turns x 5 attempts fits the
                    # server's real-time per-user 10/min heavy window incl. the
                    # Coach turn reserve (dry-run finding 2026-12-18).
                    min_account_gap=30.0, min_global_gap=5.0,
                    light_budget=runtime["spend_limits"]["global/light/d"],
                    soft_error_texts=runtime["soft_error_texts"])
    try:
        runner.seed_nutrition(missing, auth["nutrition_generation_request"])
        states = {a: transport.equivalence(a) for a in ACCOUNTS}
        problems = preflight.check_equivalence(states)
        if problems:
            raise StopRun("accounts_not_equivalent:" + "; ".join(problems))
    except StopRun as stop:
        print(f"STOPPED before Tier 1: {stop.reason}; attempts={ledger.committed}", file=sys.stderr)
        return 3
    report, _ = runner.run()
    print(json.dumps({k: report[k] for k in ("verdict", "stop_reason", "attempts_committed",
                                              "ceiling", "scored")}, indent=1))
    return 0 if report["verdict"].startswith("PASS") else 1


def main(argv=None):
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("plan")
    p.add_argument("--backend", required=True)
    r = sub.add_parser("run")
    for name in ("--backend", "--authorization", "--runtime-report", "--credentials",
                 "--usage-command", "--journal"):
        r.add_argument(name, required=True)
    r.add_argument("--execute", action="store_true")
    args = parser.parse_args(argv)
    return _plan(args) if args.cmd == "plan" else _run(args)


if __name__ == "__main__":
    sys.exit(main())
