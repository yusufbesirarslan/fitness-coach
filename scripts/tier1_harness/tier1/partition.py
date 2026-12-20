"""Deterministic stratified partition of the 200 cases over N equivalent accounts.

Each case runs exactly once, on exactly one account. Within each stratum
(label, capability, language, founder-routine/pending-cancel group) cases are
dealt round-robin in frozen matrix order with one cursor carried across strata,
so account sizes differ by at most one (200 / 7 -> 4 x 29 + 3 x 28) and every
account sees the same mix. Execution order stays the frozen matrix order.
"""
import hashlib
import json

LABEL_ORDER = {"negative": 0, "positive": 1, "either": 2}


def _group(case):
    if case["founder_routine"]:
        return "founder_routine"
    if case["category"] == "PENDING_PROPOSAL_CANCELS":
        return "pending_cancel"
    return "other"


def stratum(case):
    return (LABEL_ORDER[case["label"]], case["capability"] or "", case["language"], _group(case))


def partition(cases, accounts):
    if len(set(accounts)) != len(accounts) or not accounts:
        raise ValueError("accounts must be distinct and non-empty")
    strata = {}
    for case in cases:
        strata.setdefault(stratum(case), []).append(case)
    assignment, cursor = {}, 0
    for key in sorted(strata):
        for case in sorted(strata[key], key=lambda c: c["index"]):
            assignment[case["case_id"]] = accounts[cursor % len(accounts)]
            cursor += 1
    return assignment


def schedule(cases, assignment):
    """[(case, account)] in frozen matrix order: the single execution order."""
    return [(case, assignment[case["case_id"]]) for case in sorted(cases, key=lambda c: c["index"])]


def manifest(cases, assignment, accounts):
    body = {
        "accounts": list(accounts),
        "assignment": [[c["case_id"], assignment[c["case_id"]]]
                       for c in sorted(cases, key=lambda c: c["index"])],
    }
    raw = json.dumps(body, sort_keys=True, separators=(",", ":")).encode()
    body["sha256"] = hashlib.sha256(raw).hexdigest()
    return body


def balance(cases, assignment, accounts):
    """Per-account counts by stratum, for the equivalence report."""
    table = {a: {} for a in accounts}
    for case in cases:
        key = "/".join(str(x) for x in stratum(case))
        bucket = table[assignment[case["case_id"]]]
        bucket[key] = bucket.get(key, 0) + 1
    return table
