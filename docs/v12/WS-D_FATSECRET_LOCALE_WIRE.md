# V12-11 mobile wire contract

Send `X-AxisAI-Food-Locale: tr` or `X-AxisAI-Food-Locale: en` from the selected app language for nutrition search (typed and concept), FatSecret serving detail, barcode (when available), provider log POST, log PATCH and diary and history GETs. Absence preserves the wire used by 101127. Unsupported or duplicate values return 400 `INVALID_FOOD_LOCALE`. Use the same header when Today fetches `/api/v1/nutrition/diary/today` for its nutrition card and meals. The separate workout `/api/v1/today` endpoint does not carry the nutrition ledger.

The response adds `display_name` and `display_name_locale` on FatSecret search results and food detail, and on identifiable provider diary meals. On those meals it also adds `localized_description`, which includes the quantity and, when available in the existing ledger value, the provider serving label. The original `name` / `description` remain for compatibility. This header is presentation context and is excluded from command fingerprints and diary revisions.

**Original-name fallback (WS-C 46_ P-5).** `display_name` is never null while a name is retained:

| Case | `display_name` | `display_name_locale` |
|---|---|---|
| Exact PD8 label for the requested locale | the label | the requested locale |
| Requested locale is the name's own language | the original name | that language |
| No exact label (brand, variant, name outside the vocabulary) | the original provider name, unchanged | its origin, `en` for US FatSecret |
| Historical row without name provenance, name outside the vocabulary | the stored name, unchanged | the language whose PD8 spelling it matches, else `null` (unknown, never guessed) |
| Expired or never-retained name (retention) | `null` | `null` |

Render `display_name` as is, with attribution, in both locales. Do not show an untranslated badge, warning or gap state, and do not compare `display_name_locale` with the app language to decide styling. A `null` `display_name` happens only after provider retention; then show the existing neutral `description` / `name`. The fallback is an availability safeguard, not TR/EN parity: coverage is measured as the share of names whose `display_name_locale` equals the requested locale.

Example for a supported generic match:

```json
{"provider":"fatsecret","food_id":"123","name":"Chicken","display_name":"Tavuk","display_name_locale":"tr"}
```

US identity, serving labels, serving IDs, metric amounts, nutrition and attribution remain provider facts. PD8-approved exact names and labels provide Turkish display coverage. Branded names and generic records outside exact vocabulary coverage show their original name under the fallback above; they count as untranslated in coverage. Complete coverage needs confirmation of the account's US/Turkish localization entitlement and a same-ID, same-serving comparison against US/English, or an approved first-party localization catalog. Historical rows without known name provenance use exact vocabulary matches when available, and otherwise show the stored name. Only expired or never-retained names are null. The diary path makes no new provider call and does not recover or extend retained raw names.

Vocabulary v2 (Execution 03) changed no wire shape. Vocabulary v3 (Continuation 04, independent PD8 review corrections) changes none either. `resolution.vocabulary_version` is 3. Records that already exist are projected at read time with the active vocabulary. Nothing stored is rewritten, and IDs, servings and nutrition are untouched. v2 (`0061d661…`) and v1 stay pinned in `RETAINED`, so a rollback is one line.

**Mobile mirror (WS-B).** Mirror `app/services/food_search_assets/vocabulary_v3.json`, SHA-256 `90db2f67e535dbb4f5f9b5853860bc7a9367bc1af262eae5107e8ecc2a3b54f2`, byte for byte, and regenerate the golden and wire fixtures. v3 also adds one lookup rule for `vocabulary_version >= 3`. The rule is applied only when the exact key misses and the final-plural fold (`plural_fold`, unchanged) hits an alias key `K` with the query `K + suffix`. Accept the hit only if `suffix` is a plural of the alias's own language:

- `s` when some English alias normalizes to `K`;
- `s` also when `K` is the normalized English label or search term of the active entry that owns `K` (the entry's own English name, stored only as a Turkish alias because both languages spell it the same: `pizza`, `latte`, `bagel`), provided `plural_fold(K + "s") == K` and `K + "s"` is not within one OSA edit (`osa_distance(K + "s", A, 1) <= 1`) of any alias key `A` owned by a different active entry. This is the F-01 correction of the PD8 v3 review: `bagels`, `pizzas`, `lattes`, `burritos`, `cheesecakes`, `protein shakes` and the other own-name plurals resolve again; `bries` (one edit from `fries`) stays a suggestion;
- for a Turkish alias that normalizes to `K`, take the last vowel of its unfolded lower-case spelling. A vowel in `a ı o u â û` allows `lar`; a vowel in `e i ö ü î` allows `ler`.

Otherwise the outcome is `none` with suggestions, as for any other miss. If the fold hits the singular claim of an authored plural alias, it is still accepted. For example, `bananas`, `bagels`, `elmalar` and `sütler` resolve, while `sütlar`, `bries`, `cins`, `ginler`, `adanas` and `susis` do not. Pinned by `tests/test_v12_vocabulary_v3_remediation.py::test_generated_plurals_follow_the_alias_language_from_v3` and `::test_own_english_name_plurals_resolve_again`, and by the golden file. The v1 and v2 pins keep their recorded behaviour.

**Typo suggestions (F-04, all versions).** In `suggest`, the edit-distance pass (reached only when no alias equals, starts with or contains the query as a word) skips every alias key whose first character differs from the query key's first character. `şanti` no longer suggests Mantı and `toast cheese` no longer suggests goat cheese; every misspelling in the qualification corpora keeps its first letter and its suggestion. The exact, prefix and word-containment ranks are unchanged.

**Vocabulary v4 (focused re-review of v3, F-01 loan-word plurals, F-02, F-03, F-05).** `app/services/food_search_assets/vocabulary_v4.json`, SHA-256 `ad7df271f215ffdb35976949919ccac452dbf029a0f1ce1edf56de5a943da128`, `vocabulary_version` 4, `validate(v4, previous=v3) == []`. No wire shape or lookup-rule change. `RETAINED = (V4, V3, V2, V1)`, so rollback to the approved v3 is one line. Exactly 35 resolutions change against v3 (34 `none` → a concept or choice, plus `fıstıklı`/`cevizli baklava` moving from plain baklava to their own concepts); no new one-edit neighbour pair. Changed entries: `prepared.hamburger`, `poultry.chicken_nuggets`, `meat.beef_steak`, `bread.tortilla`, `sports.mass_gainer` (explicit English plurals), `prepared.blt` (label `BLT sandviç (domuz pastırması, marul, domates)`), `sweet.baklava` (only `baklava`; refine to both fillings), `prepared.chicken_wrap` (`tavuk dürüm`, `tavuk dürümü`, the wording of its own similar label). New IDs (`since: 4`): `sweet.baklava_pistachio`, `sweet.baklava_walnut`, `prepared.pasta_tomato_sauce_generic`, `sweet.chocolate_sauce_generic`, `sweet.chocolate_wafer`, `fruit.peach_juice_generic`, `fish.fried_fish`, `veg.roasted_peppers_generic`, `condiment.thyme`, `choice.cold_coffee`, `choice.kekik`. Needs a focused content review of exactly these entries before it is used. Pinned by `tests/test_v12_vocabulary_v4_focused_review.py`.

Brand tokens added in v3: `aperol`, `craisins`, `frappuccino`, `jelibon`, `jell`, `jello`. With `jell`, `Jell-O`, which folds to `jell o`, is answered as a brand query. Retired routes (`drink.raki`, `prepared.kids_meal`, `drink.aperol_spritz`) never resolve. Do not log or display them as current concepts. New IDs: `drink.raki_spirit`, `drink.coconut_milk_canned`, `choice.coconut_milk`, `choice.jelly`, `regional.cocuk_menusu`, `regional.salgam_ambiguous`.
