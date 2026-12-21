#!/usr/bin/env python3
"""Tier 1 harness CLI.

  plan  --backend <checkout> [--scope B2 --heldout <dir>]   offline: digest, partition, balance
  run   --backend <checkout> --authorization <json> --runtime-report <json>
        --credentials <json> --usage-command "<argv>" --journal <dir> [--heldout <dir>] --execute

Scope B (20 Dec, consumed): frozen set, 7 accounts, ceiling 400.
Scope B2 (founder GO 21 Dec, this run only): WS-E held-out H1 first, then frozen
set v2, 12 accounts, one ledger with ceiling 650 incl. setup and the deploy
probe (`prior_attempts`), server caps checked against today's verified counters
(`counter_baseline`).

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

from tier1 import corpus, heldout, partition, preflight  # noqa: E402
from tier1.http_transport import HttpTransport  # noqa: E402
from tier1.ledger import Ledger  # noqa: E402
from tier1.runner import Runner, StopRun, acquire_single_execution  # noqa: E402
from tier1.usage import CommandUsageSource  # noqa: E402

RUNS_DIR = os.path.expanduser("~/outputs/axisai-v12-ws-b-mobile/tier1_runs")
CONSUMED_MARKER = os.path.join(RUNS_DIR, "SCOPE_B_CONSUMED")
CONSUMED_MARKERS = {preflight.SCOPE_ID: CONSUMED_MARKER,
                    preflight.SCOPE_B2_ID: os.path.join(RUNS_DIR, "SCOPE_B2_CONSUMED")}
ACCOUNTS = tuple(f"v12qa_t{i}" for i in range(1, 8))
SCOPE_ACCOUNTS = {scope: tuple(f"v12qa_t{i}" for i in range(1, spec["accounts"] + 1))
                  for scope, spec in preflight.SCOPES.items()}
SET_SPECS = {  # aggregate() arguments per set (founder GO 21 Dec: negatives limit 2)
    heldout.SET_NAME: {"expected_total": 126, "positives_min": None,
                       "negative_false_offers_max": 2},
    "V2": {"expected_total": 200, "negative_false_offers_max": 2},
}


def _sets(backend, heldout_dir, accounts):
    """Cases (H1 first when given) and one assignment; each set partitioned on its own."""
    frozen = corpus.load_cases(backend)
    for case in frozen:
        case["set"] = "V2"
        case["index"] += 1000  # execution order: every H1 row before the frozen set
    sets = [frozen]
    rows_sha = None
    if heldout_dir:
        h1, rows_sha = heldout.load_cases(heldout_dir)
        sets.insert(0, h1)
    assignment = {}
    for group in sets:
        assignment.update(partition.partition(group, accounts))
    return [c for group in sets for c in group], sets, assignment, rows_sha


def _plan(args):
    accounts = SCOPE_ACCOUNTS[preflight.SCOPE_B2_ID if args.scope == "B2" else preflight.SCOPE_ID]
    cases, sets, assignment, rows_sha = _sets(args.backend, args.heldout, accounts)
    out = {"digest": corpus.EXPECTED_DIGEST, "heldout_rows_sha256": rows_sha,
           "cases": len(cases),
           "sets": {group[0]["set"]: {
               "cases": len(group),
               "manifest": partition.manifest(group, assignment, accounts),
               "balance": partition.balance(group, assignment, accounts)} for group in sets},
           "turns_per_account": {a: sum(1 for v in assignment.values() if v == a)
                                 for a in accounts}}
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
    spec = preflight.SCOPES[auth["scope"]]
    accounts = SCOPE_ACCOUNTS[auth["scope"]]
    if tuple(auth["accounts"]) != accounts:
        return _refuse([f"authorization accounts differ from v12qa_t1..t{len(accounts)}"])
    if bool(args.heldout) != spec["heldout"]:
        return _refuse([f"--heldout is {'required' if spec['heldout'] else 'not allowed'} "
                        f"for {auth['scope']}"])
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
    cases, sets, assignment, rows_sha = _sets(args.backend, args.heldout, accounts)
    if spec["heldout"] and auth.get("heldout_rows_sha256") != rows_sha:
        return _refuse(["held-out rows file differs from the authorized sha256"])
    with open(args.credentials, encoding="utf-8") as handle:
        credentials = json.load(handle)
    transport = HttpTransport(auth["base_url"], {a: credentials[a] for a in accounts})
    # Everything that costs no provider call comes before the one-shot marker, so
    # a login limit, a missing account or a short allowance cannot consume Scope B.
    transport.login_all()
    before = {a: transport.equivalence(a) for a in accounts}
    missing = [a for a in accounts if not before[a]["nutrition_present"]]
    turns = {a: sum(1 for v in assignment.values() if v == a) for a in accounts}
    problems = preflight.check_allowances(
        {a: transport.allowances(a) for a in accounts}, turns, {a: 1 for a in missing})
    problems += preflight.check_equivalence(
        {a: {**state, "nutrition_present": True} for a, state in before.items()})
    if problems:
        return _refuse(problems)
    marker = CONSUMED_MARKERS[auth["scope"]]
    os.makedirs(os.path.dirname(marker), exist_ok=True)
    acquire_single_execution(args.journal, marker, auth["scope"])
    with open(os.path.join(args.journal, "manifest.json"), "w", encoding="utf-8") as handle:
        json.dump({group[0]["set"]: partition.manifest(group, assignment, accounts)
                   for group in sets}, handle, indent=1)
    ledger = Ledger(auth["ceiling"], os.path.join(args.journal, "ledger.jsonl"))
    if auth.get("prior_attempts"):
        # Calls made before the harness (the deploy health probe) count in the cap.
        ledger.charge_observed(auth["prior_attempts"], "prior:before_harness",
                               {"heavy": 0, "light": 0, "probe": auth["prior_attempts"]})
    light_room = (runtime["spend_limits"]["global/light/d"]
                  - (auth.get("counter_baseline") or {}).get("global/light/d", 0))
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
                    light_budget=light_room,
                    soft_error_texts=runtime["soft_error_texts"],
                    set_specs={g[0]["set"]: SET_SPECS[g[0]["set"]] for g in sets}
                    if spec["heldout"] else None)
    try:
        runner.seed_nutrition(missing, auth["nutrition_generation_request"])
        states = {a: transport.equivalence(a) for a in accounts}
        problems = preflight.check_equivalence(states)
        if problems:
            raise StopRun("accounts_not_equivalent:" + "; ".join(problems))
    except StopRun as stop:
        print(f"STOPPED before Tier 1: {stop.reason}; attempts={ledger.committed}", file=sys.stderr)
        return 3
    report, _ = runner.run()
    summary = {k: report.get(k) for k in ("verdict", "stop_reason", "attempts_committed",
                                          "ceiling", "scored")}
    if "sets" in report:
        summary["sets"] = {name: {k: r[k] for k in ("verdict", "scored", "attempts")}
                           for name, r in report["sets"].items()}
    print(json.dumps(summary, indent=1))
    return 0 if report["verdict"].startswith("PASS") else 1


def main(argv=None):
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("plan")
    p.add_argument("--backend", required=True)
    p.add_argument("--scope", choices=["B", "B2"], default="B")
    p.add_argument("--heldout")
    r = sub.add_parser("run")
    for name in ("--backend", "--authorization", "--runtime-report", "--credentials",
                 "--usage-command", "--journal"):
        r.add_argument(name, required=True)
    r.add_argument("--heldout")
    r.add_argument("--execute", action="store_true")
    args = parser.parse_args(argv)
    return _plan(args) if args.cmd == "plan" else _run(args)


if __name__ == "__main__":
    sys.exit(main())
