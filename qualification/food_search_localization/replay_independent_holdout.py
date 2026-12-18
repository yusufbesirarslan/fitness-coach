"""Replay the independent PD8 reviewer's frozen 66-query holdout unchanged.

The holdout (``independent_review_v2/HOLDOUT_FROZEN.tsv``, SHA-256 pinned
below) and the reviewer's baseline classification of vocabulary v2 are copied
verbatim from the review package. This script does not adjudicate: it resolves
every query offline against a pinned vocabulary and compares the observable
outcome with the baseline row. A changed outcome is reported for the
reviewer's re-adjudication; it is never scored as a pass by the author.

    python qualification/food_search_localization/replay_independent_holdout.py OUT_DIR
"""
import csv
import hashlib
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]))

from app.services import fatsecret_egress_policy  # noqa: E402
from app.services import food_search_vocabulary as vocab  # noqa: E402

REVIEW = HERE / "independent_review_v2"
FROZEN_SHA256 = "ace38af0238b16e30772dae7899810d3c00d848b47e5a637e062e20b271656c7"


def frozen():
    data = (REVIEW / "HOLDOUT_FROZEN.tsv").read_bytes()
    if hashlib.sha256(data).hexdigest() != FROZEN_SHA256:
        raise SystemExit("holdout digest changed")
    rows = list(csv.DictReader(data.decode("utf-8").splitlines(), delimiter="\t"))
    return rows


def baseline():
    with (REVIEW / "HOLDOUT_BASELINE.csv").open(encoding="utf-8-sig") as handle:
        return {row["query"]: row for row in csv.DictReader(handle)}


def observe(vocabulary, query):
    """The outcome a client sees for ``query`` (no provider call)."""
    if fatsecret_egress_policy.withheld_search_rule(query) is not None:
        return {"kind": "withheld"}
    found = vocab.resolve_with(vocabulary, query.strip())
    out = {"kind": found.kind}
    if found.entry is not None:
        out["id"] = found.entry["id"]
        out["label_tr"] = found.entry["label"]["tr"]
        out["label_en"] = found.entry["label"]["en"]
        if found.kind == "concept":
            out["match"] = found.entry["match"]
            out["term"] = found.entry["search_term"]
    if found.suggestions:
        out["suggestions"] = list(found.suggestions)
    if found.similar:
        out["similar"] = list(found.similar)
    return out


def _baseline_outcome(row):
    out = {"kind": row["kind"]}
    if row["concept_id"]:
        out["id"] = row["concept_id"]
    if row["term"]:
        out["term"] = row["term"]
    return out


def replay(pin):
    vocabulary = vocab.load_pin(pin)
    base = baseline()
    rows = []
    for item in frozen():
        query = item["query"]
        before = base[query]
        now = observe(vocabulary, query)
        same = all(now.get(key) == value for key, value in _baseline_outcome(before).items()) \
            and (now.get("suggestions") or []) == [s for s in before["suggestions"].split(" | ") if s]
        rows.append({"category": item["category"], "query": query,
                     "expected_intent": item["expected_intent"],
                     "baseline_evaluation": before["evaluation"],
                     "baseline": _baseline_outcome(before), "observed": now,
                     "changed": not same})
    return {"vocabulary_version": vocabulary.version, "vocabulary_sha256": pin.sha256,
            "holdout_sha256": FROZEN_SHA256, "rows": rows}


def summary(report):
    counts = {}
    for row in report["rows"]:
        key = (row["baseline_evaluation"], "changed" if row["changed"] else "unchanged")
        counts[key] = counts.get(key, 0) + 1
    return {f"{a} / {b}": n for (a, b), n in sorted(counts.items())}


def markdown(report):
    lines = [f"# Independent holdout replay: vocabulary v{report['vocabulary_version']}", "",
             f"Vocabulary `{report['vocabulary_sha256']}`; holdout `{report['holdout_sha256']}`.",
             "Offline resolver only: no provider call, no ranking or availability claim.",
             "A changed row needs the reviewer's adjudication.", "",
             "| Category | Query | Baseline | Observed now | Changed |", "|---|---|---|---|---|"]
    for row in report["rows"]:
        obs = row["observed"]
        shown = obs["kind"] + (f" {obs['id']}" if "id" in obs else "") + (
            f" `{obs['term']}`" if "term" in obs else "") + (
            f" suggest {', '.join(obs['suggestions'])}" if "suggestions" in obs else "")
        lines.append(f"| {row['category']} | {row['query']} | {row['baseline_evaluation']} | "
                     f"{shown} | {'yes' if row['changed'] else ''} |")
    lines += ["", "## Counts", ""] + [f"- {k}: {v}" for k, v in summary(report).items()]
    return "\n".join(lines) + "\n"


def main(argv=None):
    out = Path((argv or sys.argv[1:])[0])
    out.mkdir(parents=True, exist_ok=True)
    for pin in (vocab.V2, vocab.ACTIVE):
        report = replay(pin)
        name = f"independent_holdout_v{report['vocabulary_version']}"
        (out / f"{name}.json").write_text(json.dumps(report, ensure_ascii=False, indent=1) + "\n",
                                          encoding="utf-8")
        (out / f"{name}.md").write_text(markdown(report), encoding="utf-8")
        print(name, summary(report))


if __name__ == "__main__":
    main()
