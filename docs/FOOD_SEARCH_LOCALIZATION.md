# Food Search localization (PD8): Turkish/English search contract

Status: source only, local branch, not integrated. No migration, no flag, no
new vendor, no new infrastructure. The FatSecret US dataset, Option A egress
policy, ID validation, the 22 h/24 h retention rules and attribution are
unchanged.

## 1. What it does

A Turkish user types a food name the way they normally write it ("tavuk
göğsü", "tavuk gogsu", "TAVUK GÖĞSÜ", "yumurtalar"). AxisAI resolves the
**whole query** against an AxisAI-authored bilingual vocabulary. If it
recognises the query, the **existing** provider search runs with an
**approved English search term** owned by AxisAI ("chicken breast"). If it
does not, the unchanged Option A free-text path runs, exactly as before.

| Outcome    | Provider call                   | Shown to the user |
|------------|---------------------------------|-------------------|
| `concept`  | yes, with the approved term     | "Searched “chicken breast” for Tavuk göğsü"; a *Similar* badge and note when `match = similar`; refinement chips (raw/cooked, skin, fat, sugar) |
| `choice`   | **no**                          | "“Yağ” can mean different foods. Choose one:" plus option chips |
| `regional` | **no**                          | "Simit has no exact equivalent in this database." Similar foods are labelled *not exact*; manual entry is offered |
| `brand`    | **no**                          | "Branded products aren't searched in this database." Generic similar food if the rest of the query is one; manual entry |
| `none`     | **no** (FD-3 vocabulary-only egress) | the existing no-results copy and manual logging; "Did you mean" chips if a near alias exists (a tap searches that concept) |

Unambiguous searches are never asked to confirm. The automatic search and its
350 ms debounce are unchanged. Local autocomplete is immediate and offline.

## 2. Components

| Where | What |
|---|---|
| `app/services/food_search_assets/vocabulary_v{1,2}.json` | The vocabulary artifacts (canonical JSON, SHA-256 pinned; `ACTIVE` = v2, v1 retained for rollback) |
| `app/services/food_search_vocabulary.py` | Normalisation, validation, lookup, suggestions, resolution, loader (pin + canonical form + validation), wire projection |
| `app/blueprints/mobile_nutrition.py` | `POST /api/v1/nutrition/foods/search` with body `{"q"}` (F5; `GET ?q=` is refused): `q` is resolved by the server; `GET ?concept=<id>`; additive `resolution` member |
| `scripts/food_search_vocabulary.py` | `check`, `digest`, `stats`, `canonicalize`, `emit-dart` |
| `scripts/food_search_vocabulary_authoring/author_vocabulary_v{1,2}.py` | The human-edited sources. Each reproduces its pinned JSON byte for byte (tested); v2 = v1 + `since: 2` entries |
| `qualification/food_search_localization/` | Corpus (dev + holdout), runner, cross-runtime golden, wire fixtures |
| mobile `docs/food-search-vocabulary/` | Byte-identical mirror, golden and wire fixtures |
| mobile `lib/features/nutrition/data/food_search_vocabulary_data.g.dart` + `food_search_vocabulary_codec.dart`; `domain/food_search_vocabulary.dart` | Generated const and its decoder (data layer); the Dart resolver (domain, golden parity) |

## 3. Vocabulary schema (`schema_version` 1)

```json
{
 "schema": "axisai.food_search_vocabulary",
 "schema_version": 1,
 "vocabulary_version": 1,
 "normalization": "axisai-fold-1",
 "provenance": "...independently authored...",
 "entries": [
  {"id": "poultry.chicken_breast", "kind": "concept", "status": "active", "since": 1,
   "group": "poultry", "label": {"tr": "Tavuk göğsü", "en": "Chicken breast"},
   "search_term": "chicken breast", "match": "exact", "qualifiers": {"state": "unspecified"},
   "refine": ["poultry.chicken_breast_raw", "..."],
   "aliases": {"tr": ["tavuk göğsü", "..."], "en": ["chicken breast", "..."]}},
  {"id": "choice.oil", "kind": "choice", "options": ["oil.olive_oil", "..."], "...": "..."},
  {"id": "regional.simit", "kind": "regional", "similar": ["bread.sesame_bagel"], "...": "..."}
 ],
 "brand_tokens": ["ulker", "pinar", "..."]
}
```

* **IDs** are stable and canonical (`[a-z]+(\.[a-z0-9_]+){1,3}`, at most 64
  characters). They are never reused or removed: retire an entry with
  `status: "retired"`.
* **Kinds**: `concept` has a `search_term`. `choice` and `regional` never do
  and are never searched. `choice` carries Turkish aliases only, so generic
  English words keep the free-text path.
* **`match`**: `exact` means the concept *is* the food. `similar` means a
  nutritionally comparable stand-in and is always labelled as such.
* **`qualifiers`** is a map over a closed vocabulary: `state` (unspecified,
  raw, dry, cooked, boiled, grilled, fried, baked, roasted, smoked, dried,
  canned), `skin` (skinless, skin_on), `fat` (unspecified, whole, reduced,
  low, nonfat, lean, regular, in_water, in_oil), `sugar` (sweetened,
  unsweetened) and `preparation` (breaded). Qualifiers are immutable after
  release.
* **`search_term`**: plain ASCII, `[a-z0-9][a-z0-9 %'-]{1,58}[a-z0-9]`, and
  it must pass `fatsecret_egress_policy.withheld_search_rule`.
* **Provenance**: there are no numbers except schema, vocabulary and `since`
  versions; there are no provider IDs, provider result names or nutrition
  values. A test enforces this structurally.

## 4. Normalisation `axisai-fold-1`, shared by both runtimes

1. Reject input longer than 100 code points.
2. Turkish fold: İ/I/ı→i, ç→c, ğ→g, ö→o, ş→s, ü→u, plus â/î/û. ASCII is
   lowercased.
3. Drop combining marks U+0300–036F and invisible format characters.
4. Turn listed separators (space, NBSP, `-_.,/()&+;:'’‘\`"!?`) into a space.
5. Keep only `[a-z0-9%]`. **Any other character makes the query unresolvable**
   (None), so it can never match: emoji, full-width letters, `<`, `=`, `@` and
   so on.
6. Collapse spaces.

**Lookup** tries the exact alias key first, then exactly one variant: a
final-token plural fold (`-lar`/`-ler` when the token is longer than 5;
`-s`, but not `-ss`, when it is longer than 3). There is **no word-order
folding**, because "milk chocolate" is not "chocolate milk". Fuzzy matching
(optimal string alignment distance 1, or 2 for keys of length 8 or more) is
used **only for suggestions and never auto-resolves**.

## 5. Validation: CI and the loader run the same `validate()`

* schema, IDs, labels, kinds, statuses, `match` and qualifier vocabularies;
* the search term regex plus the egress screen;
* references (`refine`, `options`, `similar`) must name **active concepts**;
* **alias collisions**: no normalised alias may map to two entries, and no
  plural variant may shadow a different entry;
* **regional protection**: an `exact` concept may not carry a protected
  regional token or phrase (simit, börek, labne, beyaz peynir, kaşar, sucuk
  and so on);
* brand tokens must normalise to themselves;
* **compatibility with the previous version**: no ID removed; `kind`,
  `qualifiers` and `since` unchanged; `similar` never becomes `exact`;
  `vocabulary_version` increases.

## 6. Backend authority and the privacy boundary

* **The server resolves `q` itself.** The mobile vocabulary only powers
  instant autocomplete. Vocabulary updates therefore take effect for every
  installed binary when the backend deploys, with no App Store build.
* `?concept=<id>` (a chip tap) is validated syntactically, must name an
  active concept, and is refused alongside `q`. An invalid or unknown ID
  returns 400 `INVALID_FOOD_CONCEPT` with no provider call.
* **Order** is unchanged up to the new step: release gate (404 before auth) →
  auth → length → Option A `withheld_search_rule` (withheld returns
  `{"foods": []}` with no resolution) → **resolve** → provider call.
* **No fragment forwarding.** The outbound `search_expression` is only ever
  the approved `search_term` of the resolved concept (FD-3 vocabulary-only
  egress). `none`, `choice`, `regional` and `brand` make **no** provider
  call, and an unavailable vocabulary fails closed. A seeded property test
  over 150 generated queries enforces this.
* **Logs**: nothing new carries query text. An unavailable vocabulary logs
  `food_search_vocabulary event=unavailable error_type=…`.
* **Analytics and support**: no unmatched-query collection. The optional
  "Suggest a missing food" entry is user-initiated, hidden unless the Support
  MVP passes a callback, and never prefilled with the query.
* **Egress**: under FD-3 vocabulary-only egress the user's text never reaches
  FatSecret on any path; only AxisAI-authored terms do. The text still
  reaches AxisAI's server, where it is matched in memory and not stored.

## 7. Integrity, failure and rollback

* Load once: the SHA-256 must equal `ACTIVE.sha256`, the bytes must equal
  `canonical_bytes` and `validate()` must pass. **Any failure disables
  resolution** (fail closed to Option A): `q` behaves exactly as before PD8,
  and `?concept=` returns 400.
* **Rollback** is a code-review change: point `ACTIVE` at a pin kept in
  `RETAINED`, whose file stays in `food_search_assets/`. Old IDs remain valid
  because IDs are never removed. A mobile client holding a concept the
  server no longer has receives 400 and shows "This food can't be searched
  right now…" with manual entry.

## 8. Expansion procedure (off the launch critical path)

The launch seed is not a limit. Adding concepts never touches the resolver,
the route or the FatSecret transport.

1. Edit the authoring source,
   `scripts/food_search_vocabulary_authoring/author_vocabulary_v<N>.py`
   (AxisAI-written aliases only: no scraping, no provider names or values, no
   Turkish brand as an exact concept). Emit the JSON with it.
2. Bump `vocabulary_version` and set `since` on new entries.
3. Run `python scripts/food_search_vocabulary.py check NEW.json --previous OLD.json`,
   which runs collisions, regional protection and compatibility.
4. Add the file to `food_search_assets/`, add its `Pin` to `RETAINED` and
   point `ACTIVE` at it.
5. Regenerate the golden and wire fixtures (`run_qualification.py OUT
   --golden … --wire …`). Re-score the dev corpus; the holdout is scored
   once and reported separately. The runner also lists every pair of
   foods one typo apart (`one_edit_neighbours`). A new pair fails the tests
   until a reviewer adds it to
   `qualification/food_search_localization/reviewed_neighbours.json`
   (two real foods are kept, not removed).
   From vocabulary v3 the final-plural fold accepts only a plural of the
   alias's own language (English `s`; Turkish `lar`/`ler` by the vowel
   harmony of the unfolded spelling), so mixed forms such as `cins` or
   `sütlar` give suggestions instead of a silent pick. An entry's own
   English label or search term also takes `s` (`pizzas`, `bagels`) unless
   that plural is one edit from another food (`bries`/`fries`)
   (`GUARDED_VARIANTS_SINCE`; earlier pins keep their behaviour).
   Independent review: replay the reviewer's frozen holdout with
   `replay_independent_holdout.py`; changed rows go back to the reviewer.
6. Mobile: copy the JSON and golden into `docs/food-search-vocabulary/`,
   then run `emit-dart`. Mobile autocomplete updates with the next binary,
   but server resolution is already live without one.

**Future delivery without a binary (designed, not built)**:
`GET /api/v1/nutrition/foods/vocabulary` with `ETag = sha256` and
`If-None-Match`. The client would verify the digest and the same `parse()`
before swapping its in-memory copy, and keep the bundled one on any failure.
This is not needed for launch, because the server already resolves `q`.

## 9. Qualification: synthetic, mocked provider, not extrapolated

Runner: `python qualification/food_search_localization/run_qualification.py OUT_DIR`.
The *representative* categories are common TR, ASCII, case/spacing/plural,
qualifiers, regional, ambiguous, near neighbours and English.

| Set | Items | Representative correct | Coverage | Semantic precision | Unsafe false equivalences |
|---|---:|---:|---:|---:|---:|
| Dev, first scoring | 476 | 376/377 (99.73 %) | — | — | 0 |
| Dev, final | 476 | 377/377 (100 %) | 372/372 | 372/372 | 0 |
| Holdout (scored once, never tuned) | 155 | 131/131 (100 %) | 129/129 | 130/130 | 0 |

**Generated typo stress** (seeded; a single edit applied to the first
Turkish alias of every active entry): 1,767 inputs. 7 auto-resolve
correctly, 1,739 offer the intended entry in the top 3 suggestions, 21 are
missed, and **0 silently resolve to a different food**. Recovery is
98.81 %.

The one first-pass failure was `yoğurt (sade)`. It was fixed by adding the
alias "yoğurt sade".

**Limits of these numbers**: the dev corpus, the holdout and the vocabulary
share one author. The holdout was written before the first scoring and
never used for tuning, but it is not independent user data. Real coverage
of real Turkish queries is unmeasured and will be lower. Use the
real-provider smoke matrix (§11) and, after launch, only user-initiated
missing-food reports.

## 10. Known regional limitations

These 51 regional entries are never mapped to an exact provider food:
Simit, Börek, Poğaça, Labne, Beyaz peynir, Kaşar peyniri, Lor peyniri,
Tulum peyniri, Çeçil, Kaymak, Ayran, Sucuk, Pastırma, Döner, Köfte, Kebap,
Lahmacun, Pide, Bazlama, Gözleme, Mantı, Menemen, Cacık, Dolma, Kuru fasulye
yemeği, Ezogelin, Tarhana, Pekmez, Biber salçası, Turşu, Leblebi,
Tahin-pekmez, Kumpir, Kokoreç, Salep, Boza, Şalgam, Türk kahvesi, Erişte,
Bisküvi, Künefe, Aşure, Katmer, Yufka, Çiğ köfte, İçli köfte, Helva, Midye
dolma, Hamsi tava, Zeytinyağlı sebze yemeği, Karnıyarık.

Some carry *similar, not exact* concepts, for example simit → sesame bagel.
Turkish brands (28 tokens) are never searched. Home dishes outside the
vocabulary (kuzu tandır, kısır, mücver…) get the no-results copy and manual
entry (FD-3 vocabulary-only egress).

## 11. Real-provider smoke matrix: planned, needs a separate GO

Run against staging FatSecret with explicit GO and spend approval. This is
not part of this delivery, and the accepted 21/21 evidence is untouched.
One request per row; record only the HTTP status and result count, never
names or values.

| # | Input | Expect |
|---|---|---|
| S1 | `tavuk göğsü` | concept `chicken breast`, at least 1 result |
| S2 | `yulaf ezmesi` | `rolled oats`, at least 1 |
| S3 | `fıstık ezmesi` | `peanut butter`, at least 1 |
| S4 | `tam buğday ekmeği` | `whole wheat bread`, at least 1 |
| S5 | `haşlanmış yumurta` | `boiled egg`, at least 1 |
| S6 | `pişmiş pirinç` | `cooked white rice`, at least 1 |
| S7 | `pilav` | similar `rice pilaf`, at least 1 |
| S8 | `?concept=poultry.chicken_breast_raw` | at least 1 |
| S9 | `simit` | regional, **0 provider calls** |
| S10 | `yağ` | choice, **0 provider calls** |
| S11 | `banana` | concept, results unchanged from the 21/21 baseline |
| S12 | `kuzu tandır` | none: **0 provider calls** (FD-3 vocabulary-only egress) |

## 12. Wire

The additive `resolution` member (older clients ignore it):

```json
{"foods": [...], "resolution": {"vocabulary_version": 1, "kind": "concept",
  "concept": {"id": "...", "kind": "concept", "label": {"tr": "...", "en": "..."},
              "match": "exact", "search_term": "chicken breast"},
  "refine": [{"id": "...", "kind": "concept", "label": {...}, "match": "exact"}]}}
```

* `choice`: `entry` + `options`
* `regional`: `entry` + `similar`
* `brand`: `similar`
* `none`: `suggestions`

The mobile parser ignores unknown kinds or shapes, and treats an unknown
`match` as `similar`. Provider `foods` are byte-identical to before.

### Brand-suggestion foods keep the provider name (A1-7, v5+)

The results of a brand composite tap (`?concept=branded.…`) are shown with
FatSecret's names verbatim. A food the user then opens or logs **from that
result list** keeps that name everywhere, instead of the PD8 label of a plain
food with the same English name (e.g. a branded "Chicken Breast" is never
shown as "Tavuk göğsü"). The client sends the composite ID it tapped:

* `GET /nutrition/foods/fatsecret/<food_id>/servings?concept=<id>`: the
  detail's `display_name` is the provider name.
* `POST /nutrition/logs`, `provider_backed` body, optional `"concept": "<id>"`.
  The diary entry stores `name_verbatim: true` on its provider component.
  Today, the diary, history, the log reply, the edit reply and a Repeat copy
  then show the provider name.

Rules:

* Only an **active** brand composite has this effect. A plain concept, an
  unknown ID, or any ID while v5 is not loaded changes nothing.
* A malformed ID is refused: servings returns 400 `INVALID_FOOD_CONCEPT`, and
  logging returns 400 `INVALID_LOG_FOOD_COMMAND`. Neither makes a provider call.
* A brand suggestion is always a `search` log; with `barcode` it is refused.
* The ID is display provenance only:
  * it is never sent to FatSecret, which receives the food ID alone;
  * it is never logged;
  * it is not part of the LogFood fingerprint (v1 unchanged), so a replay
    with or without it returns the same entry.
* Foods opened any other way are relabelled exactly as before. Extending
  verbatim names to every branded food is a separate founder decision.

Tests: `tests/test_v12_food_search_brand_display.py`.
