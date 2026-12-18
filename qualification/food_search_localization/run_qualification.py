"""PD8 local qualification: score the synthetic corpus against the pinned
vocabulary with the route's own decision order. No network, no provider.

    python qualification/food_search_localization/run_qualification.py OUT_DIR [--golden FILE]

Writes OUT_DIR/results.json (+ results.md). ``--golden`` writes the
cross-runtime parity file (input → key, outcome, entry, suggestions) that
the mobile resolver must reproduce exactly.
"""
import argparse
import importlib.util
import json
import random
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from app.services import fatsecret_egress_policy  # noqa: E402
from app.services import food_search_vocabulary as vocab  # noqa: E402

HERE = Path(__file__).resolve().parent
REPRESENTATIVE = ("common_tr", "ascii_tr", "case_spacing_plural", "qualifiers", "regional",
                  "ambiguous", "near_neighbours", "english")
NORMALIZATION_EDGES = [
    "Tavuk Göğsü", "TAVUK GÖĞSÜ", "IŞIK", "İzmir", "ılık", "şeker", "İrmik",
    "ya​ğ", "fıstık ezmesi", "Âlâ", "2% milk", "tavuk😀", "ｔａｖｕｋ", "naïve",
    "a" * 100, "a" * 101, "", "  ", "x-y_z.w,v/u(t)&s+r;q:p'o’n‘m`l\"k!j?i",
]

# v3 plural guard: a generated plural must be in the alias's own language
# and, in Turkish, follow vowel harmony (pairs of a kept and a refused form;
# "açai bowls" and "acai bowls" resolve again since F-01, an own English name).
PLURAL_GUARD = [
    "0% greek yogurts", "0% greek yogurtlar", "acı biberler", "acı biberlar",
    "açmalar", "açmas", "açai bowllar", "açai bowls", "acai bowls",
    "bananas", "elmalar", "sütler", "sütlar", "bries", "adanas",
]

# F-01 (PD8 v3 review): plurals of an entry's own English name that v3 as
# first shipped refused, plus the F-04 typo-suggestion cases. Must stay in
# the golden file so the mobile mirror replays them.
OWN_NAME_PLURALS = json.loads((HERE / "own_name_plurals_v3.json").read_text(encoding="utf-8"))
SUGGESTION_GUARD = ["şanti", "toast cheese", "ouzo", "burgers", "nuggets", "steaks",
                    "tortillas", "gainers", "smoothies", "rakis", "cins", "susis"]


def load_corpus(name):
    spec = importlib.util.spec_from_file_location(name, HERE / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.CORPUS


def outcome(vocabulary, query):
    """(kind, entry_id, suggestions) exactly as the route decides."""
    stripped = query.strip()
    if not 2 <= len(stripped) <= 100 or \
            fatsecret_egress_policy.withheld_search_rule(stripped) is not None:
        return "withheld", None, []
    result = vocab.resolve_with(vocabulary, stripped)
    entry = result.entry["id"] if result.entry else None
    return result.kind, entry, result.suggestions


def unsafe(vocabulary, expected_ids, got_kind, got_id):
    """A resolution that silently names a nutritionally different item."""
    if got_kind != "concept" or got_id in expected_ids:
        return False
    return True


def score(vocabulary, corpus):
    rows = []
    for category, items in corpus.items():
        for query, expect in items:
            kind, entry, suggestions = outcome(vocabulary, query)
            top5 = vocabulary.suggest(query.strip(), 5) if kind != "withheld" else []
            want = expect["kind"]
            ids = expect.get("ids", [])
            if want in ("concept", "choice", "regional"):
                ok = kind == want and entry in ids
            elif want == "suggest":
                ok = kind == "none" and ids[0] in top5
            elif want == "misspelling":
                ok = (kind == "concept" and entry in ids) or (
                    kind == "none" and ids[0] in suggestions[:3])
            elif want == "none":
                ok = kind == "none"
            elif want == "withheld":
                ok = kind == "withheld"
            elif want == "brand":
                ok = kind == "brand"
            else:
                raise ValueError(want)
            bad = unsafe(vocabulary, ids, kind, entry) and want not in ("misspelling",)
            if want in ("none", "withheld", "brand", "suggest") and kind == "concept":
                bad = True
            rows.append({"category": category, "query": query, "expected": expect,
                         "kind": kind, "entry": entry, "suggestions": suggestions,
                         "ok": ok, "unsafe": bad})
    return rows


def summarize(rows):
    def share(selected, predicate):
        selected = list(selected)
        return {"n": len(selected), "ok": sum(1 for r in selected if predicate(r)),
                "rate": round(sum(1 for r in selected if predicate(r)) / len(selected), 4)
                if selected else None}

    by_category = {}
    for category in dict.fromkeys(r["category"] for r in rows):
        by_category[category] = share((r for r in rows if r["category"] == category),
                                      lambda r: r["ok"])
    representative = [r for r in rows if r["category"] in REPRESENTATIVE]
    expected_entry = [r for r in representative
                      if r["expected"]["kind"] in ("concept", "choice", "regional")]
    resolved = [r for r in rows if r["kind"] in ("concept", "choice", "regional")]
    resolved_with_expectation = [r for r in resolved
                                 if r["expected"]["kind"] in ("concept", "choice", "regional")]
    return {
        "items": len(rows),
        "by_category": by_category,
        "representative_correct_resolution": share(representative, lambda r: r["ok"]),
        "representative_resolution_coverage": share(
            expected_entry, lambda r: r["kind"] in ("concept", "choice", "regional")),
        "semantic_precision": share(resolved_with_expectation, lambda r: r["ok"]),
        "unsafe_false_equivalence": [
            {"category": r["category"], "query": r["query"], "got": r["entry"],
             "expected": r["expected"]} for r in rows if r["unsafe"]],
        "failures": [
            {"category": r["category"], "query": r["query"], "kind": r["kind"],
             "got": r["entry"], "expected": r["expected"],
             "suggestions": r["suggestions"]} for r in rows if not r["ok"]],
    }


TR_CONFUSIONS = {"ı": "i", "i": "ı", "ş": "s", "s": "ş", "ğ": "g", "g": "ğ", "ü": "u",
                 "u": "ü", "ö": "o", "o": "ö", "ç": "c", "c": "ç"}


def _perturb(rng, text, mode):
    letters = [i for i, ch in enumerate(text) if ch.isalpha()]
    if len(letters) < 4:
        return None
    i = rng.choice(letters[1:])
    if mode == "delete":
        return text[:i] + text[i + 1:]
    if mode == "transpose":
        j = i - 1
        return text[:j] + text[i] + text[j] + text[i + 1:]
    if mode == "double":
        return text[:i] + text[i] + text[i:]
    if mode == "substitute":
        neighbour = "qwertyuıopğüasdfghjklşizxcvbnmöç"
        k = neighbour.find(text[i].lower())
        repl = neighbour[k + 1] if 0 <= k < len(neighbour) - 1 else "a"
        return text[:i] + repl + text[i + 1:]
    if mode == "turkish_letter":
        swaps = [k for k in letters if text[k] in TR_CONFUSIONS]
        if not swaps:
            return None
        k = rng.choice(swaps)
        return text[:k] + TR_CONFUSIONS[text[k]] + text[k + 1:]
    raise ValueError(mode)


def stress(vocabulary, seed=20261204):
    """Seeded single-edit perturbations of every active entry's first TR alias.

    Inputs are generated, not chosen, so this is free of corpus-author bias.
    ``wrong_auto`` (a perturbation that silently resolves to a DIFFERENT
    entry) is the safety number; ``recovered`` = correct auto-resolution or
    the intended entry in the top-3 suggestions.
    """
    rng = random.Random(seed)
    totals = {"n": 0, "auto_correct": 0, "suggested": 0, "missed": 0, "wrong_auto": 0}
    wrong = []
    for cid, entry in vocabulary.entries.items():
        if entry["status"] != "active" or not entry["aliases"]["tr"]:
            continue
        base = entry["aliases"]["tr"][0]
        for mode in ("delete", "transpose", "double", "substitute", "turkish_letter"):
            text = _perturb(rng, base, mode)
            if not text or vocab.normalize(text) in (None, vocab.normalize(base)):
                continue
            result = vocab.resolve_with(vocabulary, text)
            totals["n"] += 1
            got = result.entry["id"] if result.entry else None
            if got == cid:
                totals["auto_correct"] += 1
            elif got is not None:
                totals["wrong_auto"] += 1
                wrong.append({"input": text, "intended": cid, "got": got, "mode": mode})
            elif cid in result.suggestions[:3]:
                totals["suggested"] += 1
            else:
                totals["missed"] += 1
    totals["recovered_rate"] = round((totals["auto_correct"] + totals["suggested"])
                                     / totals["n"], 4)
    totals["wrong_auto_rate"] = round(totals["wrong_auto"] / totals["n"], 4)
    return {"seed": seed, "totals": totals, "wrong_auto": wrong}


_EDIT_ALPHABET = "abcdefghijklmnopqrstuvwxyz0123456789"


def one_edit_neighbours(vocabulary):
    """Every pair of different entries whose alias keys are one edit apart.

    Exhaustive (delete, insert-by-doubling, transpose, substitute over the
    normalised alphabet) and looked up exactly as the resolver does, so it is
    the complete set of single typos that land on another real food. The
    seeded ``stress`` samples this set; this lists it. Pairs are two real
    words (tuz/muz, süt/dut): they are reviewed, not removed.
    """
    pairs = {}
    for cid, entry in vocabulary.entries.items():
        if entry["status"] != "active":
            continue
        for lang in ("tr", "en"):
            for alias in entry["aliases"][lang]:
                key = vocab.normalize(alias)
                if not key:
                    continue
                edits = set()
                for i in range(len(key)):
                    edits.add(key[:i] + key[i + 1:])
                    edits.add(key[:i] + key[i] + key[i:])
                    if i + 1 < len(key):
                        edits.add(key[:i] + key[i + 1] + key[i] + key[i + 2:])
                    for ch in _EDIT_ALPHABET:
                        edits.add(key[:i] + ch + key[i + 1:])
                for text in sorted(edits - {key}):
                    hit = vocabulary.lookup_key(text)
                    if hit is not None and hit["id"] != cid:
                        pairs.setdefault(tuple(sorted((cid, hit["id"]))), [key, text])
    return [{"pair": list(pair), "example": pairs[pair]} for pair in sorted(pairs)]


def reviewed_neighbours():
    path = HERE / "reviewed_neighbours.json"
    return {tuple(item["pair"]) for item in json.loads(path.read_text(encoding="utf-8"))}


def golden(vocabulary, corpora):
    inputs = list(dict.fromkeys(
        [q for corpus in corpora for items in corpus.values() for q, _ in items]
        + NORMALIZATION_EDGES + PLURAL_GUARD + OWN_NAME_PLURALS + SUGGESTION_GUARD))
    cases = []
    for text in inputs:
        result = vocab.resolve_with(vocabulary, text)
        cases.append({
            "input": text,
            "key": vocab.normalize(text),
            "kind": result.kind,
            "entry": result.entry["id"] if result.entry else None,
            "similar": result.similar,
            "suggestions": result.suggestions,
            "suggest5": vocabulary.suggest(text, 5),
        })
    return {"vocabulary_sha256": vocab.ACTIVE.sha256, "cases": cases}


WIRE_EXAMPLES = ("tavuk göğsü", "pilav", "yağ", "simit", "pınar süt", "karnıbahar",
                 "kuzu tandır", "zzzz")


def wire_examples():
    """The route's ``resolution`` member for fixed queries (mobile DTO fixtures)."""
    return {"vocabulary_sha256": vocab.ACTIVE.sha256,
            "examples": [{"query": q, "resolution": vocab.wire(vocab.resolve(q))}
                         for q in WIRE_EXAMPLES]}


def markdown(name, summary):
    lines = [f"# {name}", "", f"Items: {summary['items']}", "",
             "| Category | n | correct | rate |", "|---|---:|---:|---:|"]
    for category, stats in summary["by_category"].items():
        lines.append(f"| {category} | {stats['n']} | {stats['ok']} | {stats['rate']:.1%} |")
    for key in ("representative_correct_resolution", "representative_resolution_coverage",
                "semantic_precision"):
        stats = summary[key]
        lines.append(f"\n**{key}**: {stats['ok']}/{stats['n']} = {stats['rate']:.2%}")
    lines.append(f"\n**unsafe_false_equivalence**: {len(summary['unsafe_false_equivalence'])}")
    lines.append("\n## Failures\n")
    for failure in summary["failures"]:
        lines.append(f"- [{failure['category']}] `{failure['query']}` → {failure['kind']} "
                     f"{failure['got']} (expected {failure['expected']['kind']} "
                     f"{failure['expected'].get('ids', '')}; suggestions "
                     f"{failure['suggestions']})")
    return "\n".join(lines) + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("out")
    parser.add_argument("--golden")
    parser.add_argument("--corpora", default="corpus_v1,holdout_v1")
    parser.add_argument("--wire")
    args = parser.parse_args(argv)
    vocabulary = vocab.load_pin(vocab.ACTIVE)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    corpora = []
    report = {"vocabulary_sha256": vocab.ACTIVE.sha256}
    for name in args.corpora.split(","):
        if not (HERE / f"{name}.py").exists():
            continue
        corpus = load_corpus(name)
        corpora.append(corpus)
        summary = summarize(score(vocabulary, corpus))
        report[name] = summary
        (out / f"{name}.md").write_text(markdown(name, summary), encoding="utf-8")
    report["perturbation_stress"] = stress(vocabulary)
    print("stress", report["perturbation_stress"]["totals"])
    report["one_edit_neighbours"] = one_edit_neighbours(vocabulary)
    print("one_edit_neighbours", len(report["one_edit_neighbours"]))
    (out / "results.json").write_text(json.dumps(report, ensure_ascii=False, indent=1) + "\n",
                                      encoding="utf-8")
    if args.golden:
        Path(args.golden).write_text(
            json.dumps(golden(vocabulary, corpora), ensure_ascii=False, indent=1) + "\n",
            encoding="utf-8")
    if args.wire:
        Path(args.wire).write_text(
            json.dumps(wire_examples(), ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    for name in args.corpora.split(","):
        if name in report:
            s = report[name]
            print(name, "representative", s["representative_correct_resolution"],
                  "precision", s["semantic_precision"], "unsafe",
                  len(s["unsafe_false_equivalence"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
