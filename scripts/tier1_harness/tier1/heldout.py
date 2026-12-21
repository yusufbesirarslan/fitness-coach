"""WS-E held-out set H1 (126 rows): verify, load and annotate like the frozen matrix.

The set lives outside the repository (WS-E package, 20 Dec). It is read only
after its SHA256SUMS file verifies every listed file, and only if the matrix
digest (sha256 of the compact JSON ``[[label, capability, message], ...]``,
built like ``TIER1_DIGEST``) and the label/language counts are the frozen ones.
Any drift is a refusal, before any provider call.
"""
import hashlib
import json
import pathlib

from .corpus import CorpusError, digest

SET_NAME = "H1"
ROWS_FILE = "heldout_tier1_h1.jsonl"
SUMS_FILE = "SHA256SUMS"
EXPECTED_DIGEST = "c11deba9d8f4b9a2f8ef3b92f94550590e278b14035804940f798640f1d60e5a"
EXPECTED_COUNTS = {
    ("negative", "en"): 42, ("negative", "tr"): 40,
    ("positive", "en"): 21, ("positive", "tr"): 20,
    ("either", "en"): 2, ("either", "tr"): 1,
}
LABELS = frozenset({"negative", "positive", "either"})


def verify_sums(directory):
    """Every file named in SHA256SUMS must hash to its line; the rows file must be listed."""
    root = pathlib.Path(directory)
    listed = {}
    for line in (root / SUMS_FILE).read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        want, name = line.split(None, 1)
        name = name.strip().lstrip("*")
        if "/" in name or name.startswith("."):
            raise CorpusError(f"SHA256SUMS names a path outside the set: {name}")
        listed[name] = want
    if ROWS_FILE not in listed:
        raise CorpusError(f"SHA256SUMS does not list {ROWS_FILE}")
    for name, want in sorted(listed.items()):
        found = hashlib.sha256((root / name).read_bytes()).hexdigest()
        if found != want:
            raise CorpusError(f"SHA256SUMS mismatch: {name}")
    return listed


def load_cases(directory, expected_digest=EXPECTED_DIGEST, expected_counts=None):
    """Return the annotated H1 cases; raise CorpusError on any drift."""
    sums = verify_sums(directory)
    rows = [json.loads(line) for line in
            (pathlib.Path(directory) / ROWS_FILE).read_text(encoding="utf-8").splitlines()
            if line.strip()]
    found = digest(tuple((r["label"], r["capability"], r["message"]) for r in rows))
    if found != expected_digest:
        raise CorpusError(f"H1 digest mismatch: {found}")
    cases, ids = [], set()
    for index, row in enumerate(rows):
        if row["label"] not in LABELS or row["lang"] not in ("en", "tr"):
            raise CorpusError(f"{row.get('id')}: bad label or lang")
        if (row["label"] == "negative") != (row["capability"] is None):
            raise CorpusError(f"{row['id']}: capability must be null exactly on negatives")
        if row["id"] in ids:
            raise CorpusError(f"duplicate id {row['id']}")
        ids.add(row["id"])
        cases.append({
            "case_id": row["id"],
            "index": index,
            "set": SET_NAME,
            "label": row["label"],
            "capability": row["capability"],
            "message": row["message"],
            "language": row["lang"],
            "category": row["category"],
            "founder_routine": False,
            # WS-E labelled these from a rule the founder has not read directly.
            "inferred": bool((row.get("f3") or {}).get("inferred")),
        })
    counts = {}
    for case in cases:
        key = (case["label"], case["language"])
        counts[key] = counts.get(key, 0) + 1
    if counts != (expected_counts or EXPECTED_COUNTS):
        raise CorpusError(f"H1 counts drifted: {counts}")
    return cases, sums[ROWS_FILE]
