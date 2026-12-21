"""Frozen Tier 1 matrix: load, verify and annotate (no backend import).

The corpus module is pure data; it is loaded from the qualified backend
checkout by file path so the harness never imports the application.
"""
import hashlib
import importlib.util
import json
import pathlib

CORPUS_RELPATH = "tests/coach_capability_request_corpus.py"
# Frozen set v2 (20 Dec founder relabel of T1-107, see F3 in the corpus).
EXPECTED_DIGEST = "e0bde94c6bec9d6adeb1d9023dd837ac42cef843bfbc515513832091ceba81f5"
TR_CHARS = "çğıöşüÇĞİÖŞÜ"

# Category source lists, in the order the matrix concatenates them.
NEGATIVE_LISTS = (
    "REVIEW_1_NEGATIVE", "REVIEW_2_FALSE_OFFERS", "REVIEW_2_CORRECT_NEGATIVES",
    "REVIEW_2_PAIN_KEPT_NEGATIVE", "REVIEW_3_FALSE_OFFERS", "REVIEW_3_SAME_DAY_UNITS",
    "REVIEW_4_FALSE_OFFERS", "REVIEW_5_FALSE_OFFERS", "FOUNDER_ROUTINE_NEGATIVES",
    "PENDING_PROPOSAL_CANCELS",
)
POSITIVE_LISTS = (
    "REVIEW_2_TRAINING_POSITIVES", "REVIEW_3_POSITIVES", "REVIEW_4_POSITIVES",
    "REVIEW_5_POSITIVES", "TASK05_RELABELED_POSITIVES", "F3_FOUNDER_RELABELED_POSITIVES",
    "EXPLICIT_UNDO_POSITIVES", "REVIEW_2_NUTRITION_POSITIVES",
)
EXPECTED_COUNTS = {
    ("negative", "en"): 108, ("negative", "tr"): 39,
    ("positive", "en"): 38, ("positive", "tr"): 14,
    ("either", "en"): 1,
}
EXPECTED_FOUNDER_ROUTINE = 11


class CorpusError(Exception):
    pass


def language(message):
    # Same rule as tests/test_v12_coach_structured_capability_request.py::_language.
    return "tr" if any(c in message for c in TR_CHARS) else "en"


def digest(rows):
    return hashlib.sha256(json.dumps(
        [list(r) for r in rows], ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def _load_module(backend_root):
    path = pathlib.Path(backend_root) / CORPUS_RELPATH
    spec = importlib.util.spec_from_file_location("_tier1_corpus_frozen", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def load_cases(backend_root):
    """Return the 200 annotated cases; raise CorpusError on any drift."""
    module = _load_module(backend_root)
    rows = tuple(tuple(r) for r in module.TIER1_MATRIX)
    found = digest(rows)
    if found != EXPECTED_DIGEST or getattr(module, "TIER1_DIGEST", None) != EXPECTED_DIGEST:
        raise CorpusError(f"Tier 1 digest mismatch: {found}")
    founder = set(module.FOUNDER_ROUTINE_NEGATIVES)
    cases = []
    for index, (label, capability, message) in enumerate(rows):
        lists = NEGATIVE_LISTS if label == "negative" else POSITIVE_LISTS
        category = next((name for name in lists if message in getattr(module, name)),
                        "POLICY_EITHER" if label == "either" else None)
        if category is None:
            raise CorpusError(f"row {index} has no source list")
        cases.append({
            "case_id": f"T1-{index + 1:03d}",
            "index": index,
            "label": label,
            "capability": capability,
            "message": message,
            "language": language(message),
            "category": category,
            "founder_routine": label == "negative" and message in founder,
        })
    counts = {}
    for case in cases:
        key = (case["label"], case["language"])
        counts[key] = counts.get(key, 0) + 1
    if counts != EXPECTED_COUNTS:
        raise CorpusError(f"Tier 1 counts drifted: {counts}")
    if sum(c["founder_routine"] for c in cases) != EXPECTED_FOUNDER_ROUTINE:
        raise CorpusError("founder-routine count drifted")
    return cases
