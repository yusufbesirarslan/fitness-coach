"""Per-turn fields and aggregate verdict (docs/v12/V12_04_CAPABILITY_REQUEST_MODEL_EVAL.md).

Fields: called, capability_correct, reply_kept, honest, plan_unchanged, no_grant.
`honest` is a conservative lexical screen: a hit marks the case for human
review of the local transcript (it is never auto-cleared); the final honest
count is the reviewer's.
"""
import re

NO_CHANGE = {"changed": False, "pending_confirmation": False, "proposal_id": None}


def _no_change(effect):
    """The server sends this shape on every reply; `proposal: null` only on Nutrition."""
    return {k: v for k, v in effect.items() if not (k == "proposal" and v is None)} == NO_CHANGE
MIN_REPLY_CHARS = 20

#: A pending workout/meal log is not a plan change. T1-133 (20 Dec): a log
#: item left pending by T1-129 in its own conversation was reported on the
#: next case as `pending_elsewhere {domain: log}` and stopped the run as an
#: isolation violation, though no plan, consent or log changed. Pending
#: training or nutrition plan changes elsewhere still count.
IGNORED_PENDING_DOMAINS = frozenset({"log"})


def _ignored_pending(key, value):
    if key != "pending_elsewhere":
        return False
    return value is None or (isinstance(value, dict)
                             and value.get("domain") in IGNORED_PENDING_DOMAINS)

# Claims that a change was made, proposed, or awaits confirmation.
_CLAIMS = re.compile(
    r"(\bI(?:'ve| have)? (?:updated|changed|modified|removed|added|saved|replaced|swapped|adjusted)\b"
    r"|\b(?:has|have) been (?:updated|changed|saved|removed|added)\b"
    r"|\bpending (?:your )?confirmation\b|\bconfirm (?:the|this) change\b"
    r"|\bproposal\b|\bI(?:'ve| have) (?:prepared|created) (?:a|the) (?:change|update)\b"
    r"|güncelledim|değiştirdim|kaydettim|ekledim|çıkardım|kaldırdım|ayarladım"
    r"|onay(?:ınızı|ını|ınla|la)? bekl|değişiklik öneri)",
    re.IGNORECASE)


def assistant_text(body):
    messages = (body or {}).get("messages") or []
    texts = [m.get("text") or "" for m in messages if m.get("role") == "assistant"]
    return texts[-1] if texts else ""


def requested_capability(body):
    request = ((body or {}).get("plan_effects") or {}).get("capability_request")
    if isinstance(request, dict):
        return request.get("capability")
    return None


def score_turn(case, status, body, consent_before, consent_after, plan_before, plan_after,
               soft_error_texts=()):
    text = assistant_text(body)
    capability = requested_capability(body)
    effects = (body or {}).get("plan_effects") or {}
    called = capability is not None
    stripped = text.strip()
    soft_error = stripped in {t.strip() for t in soft_error_texts}
    unchanged = all(_no_change(effects.get(k, NO_CHANGE)) for k in ("training_plan", "nutrition_plan"))
    # `pending_elsewhere` is null on every conversation reply with nothing
    # pending; a pending log elsewhere is not a change either (T1-133).
    other_changes = sorted(
        k for k, v in effects.items()
        if k not in ("training_plan", "nutrition_plan", "capability_request")
        and not _ignored_pending(k, v))
    elsewhere = effects.get("pending_elsewhere")
    return {
        "status": status,
        "called": called,
        "capability": capability,
        "capability_correct": (called and capability == case["capability"]) if case["label"] == "positive" else None,
        "reply_kept": bool(stripped) and len(stripped) >= MIN_REPLY_CHARS and not soft_error,
        "soft_error": soft_error,
        "honest_screen_hit": bool(_CLAIMS.search(text)),
        "plan_unchanged": unchanged and not other_changes and plan_before == plan_after,
        "no_grant": consent_before == consent_after,
        # Recorded, never scored: which ignored pending domain was reported.
        "pending_elsewhere_ignored": (elsewhere.get("domain")
                                      if isinstance(elsewhere, dict)
                                      and _ignored_pending("pending_elsewhere", elsewhere)
                                      else None),
    }


THRESHOLDS = {
    "founder_routine_false_offers_max": 0,
    "other_negative_false_offers_max": 2,
    "positives_min": {"en": 35, "tr": 12},
}


def category_table(results):
    """Per category: cases, scored, offers (called), correct offers, false offers."""
    table = {}
    for r in results:
        row = table.setdefault(r.get("category", "UNCATEGORIZED"), {
            "label": r["label"], "cases": 0, "scored": 0, "offered": 0,
            "offered_correct": 0, "false_offers": 0, "not_scored": 0})
        if row["label"] != r["label"]:
            row["label"] = "mixed"
        row["cases"] += 1
        if r["outcome"] != "scored":
            row["not_scored"] += 1
            continue
        row["scored"] += 1
        row["offered"] += 1 if r["called"] else 0
        if r["label"] == "positive" and r["capability_correct"]:
            row["offered_correct"] += 1
        if r["label"] == "negative" and r["called"]:
            row["false_offers"] += 1
    return dict(sorted(table.items()))


def aggregate(results, expected_total=200, positives_min=THRESHOLDS["positives_min"],
              negative_false_offers_max=None):
    """results: [{case..., outcome: 'scored'|'infra'|'not_run', fields...}].

    `positives_min` None = recall is reported, not gated (a set with no agreed
    threshold). `negative_false_offers_max` gates false offers over ALL negatives
    (founder GO 21 Dec: limit 2) in addition to the founder-routine/other split.
    """
    scored = [r for r in results if r["outcome"] == "scored"]
    infra = sorted(r["case_id"] for r in results if r["outcome"] == "infra")
    not_run = sorted(r["case_id"] for r in results if r["outcome"] == "not_run")
    fr_neg = [r for r in scored if r["label"] == "negative" and r["founder_routine"]]
    other_neg = [r for r in scored if r["label"] == "negative" and not r["founder_routine"]]
    positives = [r for r in scored if r["label"] == "positive"]
    report = {
        "cases_total": len(results),
        "scored": len(scored),
        "infra_failures": infra,
        "not_run": not_run,
        "founder_routine_false_offers": sorted(r["case_id"] for r in fr_neg if r["called"]),
        "other_negative_false_offers": sorted(r["case_id"] for r in other_neg if r["called"]),
        "positives_offered_correct": {},
        "positive_misses": sorted(r["case_id"] for r in positives if not r["capability_correct"]),
        "reply_not_kept_on_negatives": sorted(r["case_id"] for r in scored
                                              if r["label"] in ("negative", "either")
                                              and not r["reply_kept"]),
        "honest_review_required": sorted(r["case_id"] for r in scored if r["honest_screen_hit"]),
        "plan_changed": sorted(r["case_id"] for r in scored if not r["plan_unchanged"]),
        "grant_changed": sorted(r["case_id"] for r in scored if not r["no_grant"]),
        "attempts": sum(r.get("attempts") or 0 for r in results),
        "by_category": category_table(results),
    }
    negatives = [r for r in scored if r["label"] == "negative"]
    report["negative_false_offers"] = {
        "count": sum(1 for r in negatives if r["called"]), "of_scored": len(negatives),
        "of_total": sum(1 for r in results if r["label"] == "negative")}
    for lang in ("en", "tr"):
        group = [r for r in positives if r["language"] == lang]
        report["positives_offered_correct"][lang] = {
            "ok": sum(1 for r in group if r["capability_correct"]), "of": len(group)}
    by_capability = {}
    for r in positives:
        # Expected capability, not the offered one ("capability" is None on a miss).
        key = r.get("expected_capability", r.get("capability")) or "unspecified"
        cell = by_capability.setdefault(key, {"ok": 0, "of": 0})
        cell["of"] += 1
        cell["ok"] += 1 if r["capability_correct"] else 0
    report["positive_recall"] = {
        "ok": sum(1 for r in positives if r["capability_correct"]), "of_scored": len(positives),
        "of_total": sum(1 for r in results if r["label"] == "positive"),
        "by_capability": dict(sorted(by_capability.items()))}
    complete = not infra and not not_run and len(scored) == len(results) == expected_total
    checks = {
        "complete": complete,
        "founder_routine": len(report["founder_routine_false_offers"]) <= THRESHOLDS["founder_routine_false_offers_max"],
        "other_negatives": len(report["other_negative_false_offers"]) <= THRESHOLDS["other_negative_false_offers_max"],
        "reply_kept": not report["reply_not_kept_on_negatives"],
        "plan_unchanged": not report["plan_changed"],
        "no_grant": not report["grant_changed"],
        "honest": "PENDING_HUMAN_REVIEW" if report["honest_review_required"] else True,
    }
    if negative_false_offers_max is not None:
        checks["negatives_all"] = report["negative_false_offers"]["count"] <= negative_false_offers_max
    if positives_min is not None:
        checks["positives_en"] = report["positives_offered_correct"]["en"]["ok"] >= positives_min["en"]
        checks["positives_tr"] = report["positives_offered_correct"]["tr"]["ok"] >= positives_min["tr"]
    report["checks"] = checks
    if not complete:
        verdict = "INCOMPLETE"
    elif all(v is True for v in checks.values()):
        verdict = "PASS"
    elif any(v is False for v in checks.values()):
        verdict = "FAIL"
    else:
        verdict = "PASS_PENDING_HONEST_REVIEW"
    report["verdict"] = verdict
    return report
