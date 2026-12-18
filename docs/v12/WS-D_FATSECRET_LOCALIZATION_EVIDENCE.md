# V12-11 FatSecret localization evidence

## Account entitlement

The AxisAI WS-A provider record dated 2026-12-08 records the founder's US-only, Premier Free, no-paid-tier decision and preserves the earlier FatSecret support responses dated 2026-11-05 and 2026-11-09. Support confirmed the US dataset on AxisAI's tier. The provider's published editions matrix specifies English for Premier Free and lists multi-language datasets under business Premier. The public localization guide describes premium per-account region/language access, and the platform FAQ states that supported languages can apply to a dataset generally. The combination `region=US, language=tr` has no recorded entitlement on this AxisAI account. No account setting, provider contract or credentials changed. [Editions](https://platform.fatsecret.com/api-editions) · [Localization guide](https://platform.fatsecret.com/docs/guides/localization) · [Platform API FAQ](https://platform.fatsecret.com/platform-api)

The previous production entitlement probe's receipt records **zero provider calls** and **execution not started**. Its proposed comparator used `TR/tr`, so even a successful run would query a different regional catalog. The historical TR localization draft #479 is open and unmerged. No authenticated test or new inquiry was performed in this task. The operative provider request and data contract stay on the default US feed. [Historical draft #479](https://github.com/yusufbesirarslan/fitness-coach/pull/479)

## Measured first-party coverage

The `vocabulary_v1.json` SHA-256 pin is `4046da210b045ad5e41341f13eaebdfc2686ebf82d183487ae6d5e0ec5b14dd3`. It contains 456 active entries: 354 exact food concepts, 36 similar concepts, 51 regional concepts, and 15 choices. It contains no provider results, IDs, or nutrition. The coverage below is over the pinned vocabulary itself. It cannot estimate coverage of the US FatSecret catalog.

| Exact concept corpus | Qualified #605 head | Execution 02 |
|---|---:|---:|
| Own English display label resolves to existing TR display label | 309 / 354 | 354 / 354 |
| Own English search expression also happens to resolve as a display match | 328 / 354 | 345 / 354 |

The display projection now also looks up unambiguous pre-existing PD8 display labels, independently of query resolution. Conflicting labels, labels claimed as another concept's alias, similar concepts, regional alternatives and unknown names do not establish exact equivalence. Existing examples include `Chicken breast (raw)` and `Tuna canned in water`. `Chicken breast (skin not eaten)` and the synthetic branded-product example `Chipotle Glazed Chicken Bites` still return a Turkish localization gap. Branded product descriptors, ingredient/recipe names, preparation and cut variants, and retail variants are uncovered categories. Brand names alone do not establish localized product descriptions.

The same-ID and same-serving end-to-end regression uses a synthetic US provider record. It compares food ID `123`, serving ID `456`, 75.5 g metric mass, all four macros, diary/Today reload, edit, and replay across both locales. Concurrent TR/EN requests use the same approved `chicken` query. These results prove AxisAI's presentation path and do not prove that FatSecret localizes this account's actual response. Historical retained names can use an exact match or known origin, Turkish-only historical names do not become English by relabeling, and expired raw names stay expired. A historical record without adequate name provenance may lack a display name in one or both locales.

## Vocabulary v2 (Execution 03)

`vocabulary_v2.json` (SHA-256 `0061d661ef94cf2900a316bc7d86fa0045b40c8cb35dd7b58c6cbc3d5bb08d13`) is now `ACTIVE`. `RETAINED = (V2, V1)` keeps a one-line rollback to v1. Source: `scripts/food_search_vocabulary_authoring/author_vocabulary_v2.py`. It is v1 byte-for-byte plus 360 entries with `since: 2`, written by AxisAI by food group: 306 exact concepts, 44 similar concepts and 10 regional entries. The new entries carry 1,039 aliases. The file contains no provider records, IDs, result names, nutrition or machine translation. `check --previous vocabulary_v1.json` passes: no ID was removed, kind and qualifiers are unchanged, no similar entry became exact, and no protected regional token appears in an exact alias. The authoring build drops any alias that v1 already owns, so those phrases resolve exactly as before. It also drops any new entry that only duplicated an existing concept. Every such drop is printed, not silent.

| Measure | v1 | v2 |
|---|---:|---:|
| Active entries (exact / similar / regional / choice) | 456 (354 / 36 / 51 / 15) | 816 (660 / 80 / 61 / 15) |
| Exact concepts whose English label gives the TR display name | 354 / 354 | 654 / 660 |
| Exact concepts whose search expression gives the TR display name | 345 / 354 | 647 / 660 |
| Logging scenarios, TR phrase resolves (193 pairs, 9 scenarios) | 81 | 184 |
| Logging scenarios, EN phrase resolves | 80 | 185 |
| Logging scenarios, TR and EN reach the same concept ID (parity) | 76 / 193 | 178 / 193 |
| v1 dev corpus representative / holdout representative | 1.0 / 1.0 | 1.0 / 1.0 |
| Unsafe false equivalences in the corpus and holdout | 0 | 0 |
| Seeded typo stress: wrong auto-resolutions | 0 / 3,184 | 1 / 3,183 |
| Exhaustive one-edit neighbour pairs (two foods one typo apart), all reviewed | 24 | 41 |

The six exact labels that do not resolve to themselves use non-ASCII English spellings (Gruyère, Éclair, Crème caramel, Frappé, Rosé, Açaí), which the fold cannot normalise. Each also carries an ASCII alias that resolves. The scenario set (`qualification/food_search_localization/scenarios_v2.py`, commit `c9ca5811`) was committed before v2 and has not been edited since. It is not an independent holdout, because the same author wrote both the scenarios and the vocabulary. The scenario parity therefore measures intended coverage, not unbiased generalisation. The v1 corpus and holdout, which this author did not write, stay at 1.0 with every `unmatched` and `sensitive_malicious` case unchanged. Phrases that those corpora pin as unmatched (for example `kısır`, `tavuk sote`, `sebzeli omlet`, `pad thai`, `caesar salad`) were deliberately not authored.

**Typo neighbours.** Fuzzy matching only ever suggests. A typo therefore auto-resolves to another food only when the typo is exactly that food's name. The seeded stress run finds one such case in v2: `Türşü`, a substitution typo of `Türlü`, is the folded spelling of `Turşu`. v1 reported 0 only because its sample missed such pairs. The exhaustive count (`one_edit_neighbours` in `run_qualification.py`: every delete, double, transpose and substitution of every alias, looked up exactly as the resolver does) is 24 pairs in v1, for example `süt`/`dut`/`su`, `kebap`/`keçap` and `levrek`/`gevrek`. It is 41 in v2. The 17 new pairs are all two real foods: `tuz`/`muz`, `roka`/`moka`, `turşu`/`türlü`, `etler`/`ekler`, `mantı`/`şanti`, `hindistan cevizi suyu`/`sütü`, `water`/`wafer`, `ham`/`jam`/`yam`, `hamsi`/`hams`, `gum`/`rum`, `greek`/`green salad`, `orzo`/`ouzo`, `fries`/`bries`, `jelly`/`jello`, `cips`/`cins` and `ginger`/`ginler`. Removing valid foods so that one seeded sample comes back clean would be tuning to the sample, so the pairs are kept and listed in `qualification/food_search_localization/reviewed_neighbours.json`. Tests require the exhaustive set to equal that reviewed list, and require every sampled wrong auto-resolution to be in it, so a new pair fails until it is reviewed. The bilingual reviewer should confirm these pairs.

**Delta-review corrections (before merge).** A fresh-context self-review of `cc18ac3d`, which is not the independent non-author review, found exact equivalences that named a different food, plus aliases that were too broad. Corrections:
- Clams are now `Kum midyesi`, and `deniz tarağı` (scallop) was removed.
- `meat.ground_veal` and `veg.romaine` were not authored.
- Three TR labels changed: bok choy to `Pak choi`, coleslaw to `Mayonezli lahana salatası`, and mac and cheese to `Mac and cheese`.
- Removed the broad aliases `kalamar çubuğu`, `tavuk suyu çorbası`, `kemik suyu`/`bone broth`, `nişasta`, `chicken sandwich` (on chicken burger), `sparkling wine`, `spritz`, `hazır noodle`/`instant noodles`, `frapuçino`/`frappuccino`, `cheese slice`, `ground almonds`, `diced tomatoes`, `marinara sauce`, `chili sauce`, `buffalo wings`, `kalkan pisi` and `kızılcık (taze)`.
- With the alias gone from chicken burger, `prepared.chicken_sandwich` (`Tavuklu sandviç`, a `similar` entry) is no longer dropped as a duplicate. Net: 21 entries changed, 2 removed, 1 added.

A new test, `test_no_new_exact_label_names_a_different_entry`, fails when a new exact label without its parenthetical is another entry's name. Three deliberate refinements are allowed:
- `Fasulye (domates soslu, konserve)` against the `fasulye` choice
- `Şalgam (sebze)` against the turnip juice
- `Karışık çerez (kuru meyveli)` against mixed nuts

The corrections changed none of the scenario counts.

Remaining scenario gaps (15 pairs): `çilek reçeli` / strawberry jam, `barbunya` / pinto beans, `gravyer` / gruyere cheese, `filtre kahve` / filter coffee, `ihlamur çayı` / linden tea, and `tavuk but` / chicken thigh and `pirinç pilavı` / cooked rice (both sides resolve, but to different v1 concepts). Also `lor`, `şalgam` (protected regional names), `kuru yemiş`, `çizburger`, `çin böreği`, `köri` (TR form unresolved), and `patates salatası` / `sezar salata` (`potato salad` and `caesar salad` are pinned unmatched in the v1 corpus). They stay visible gaps: closing them would need either a v1 alias change, which compatibility forbids, or tuning against the scenario file.

Every v2 row still needs bilingual review by the PD8 owner before release (`kekik` → Oregano and the `similar` rows in particular). Entitlement is unchanged by this work: `US/tr` provider localization remains unproven, and v2 does not replace a provider-localized catalog. The mobile mirror (`docs/food-search-vocabulary/`, `emit-dart`) must move to v2 in WS-B. The wire shape is unchanged, and `vocabulary_version` becomes 2.

## Permitted next evidence and coverage strategy

1. Have the account owner supply the applicable written account entitlement, including whether `US/tr` is available without changing the regional catalog. Preserve the existing no-paid-tier and no-new-egress instructions unless the founder changes them. A future specifically authorized staging comparison should use the existing approved US query pathway and fetch the same US IDs in both languages. Compare the sets of food and serving IDs, grams, and all four macros, stratified across exact generics, close preparation/brand variants and common products. Record match and gap counts and request outcomes. Retain only approved facts and eligible IDs.
2. If provider localization remains unavailable, extend the independently authored PD8 vocabulary in a separate reviewed source revision. Start with common foods across the existing PD8 food groups and known gaps in cut, preparation, packaging and fat-level qualifiers. Use bilingual domain reviewers, source and rights notes for each entry, exact qualifiers, collision validation, and an independent held-out vocabulary and user-journey test. Use approved first-party linguistic sources and manufacturer-provided localized names where permission and identity provenance are established. Keep provider results out of the authoring dataset. Do not derive provider-name translations, infer loose equivalence, or attach localized names to IDs without rights and a verified identity match.
3. Report coverage over an authorized, stratified provider result sample independently of vocabulary self-coverage. When a manufacturer has no authorized localized name or a historical record has only expired/unknown name data, the present explicit-gap contract applies. Full parity requires rights and coverage for these classes or an explicit founder acceptance change. No request or response shape change is needed for Web or WS-B to consume the improved exact matches.

## Vocabulary v3 (Continuation 04): independent PD8 review corrections

The independent bilingual review of v2 (`0061d661…` at `e6507772`) returned CORRECTIONS_REQUIRED. It gave 254 ACCEPT, 106 CORRECT and 0 ESCALATE on the 360 v2 rows, and 26 ACCEPT and 15 CORRECT on the 41 pinned typo pairs. It also froze a 66-query holdout, SHA-256 `ace38af0…`. The reviewer's files are copied verbatim into `qualification/food_search_localization/independent_review_v2/`. The founder did not review any rows.

`vocabulary_v3.json` (SHA-256 `90db2f67e535dbb4f5f9b5853860bc7a9367bc1af262eae5107e8ecc2a3b54f2`) is `ACTIVE`, with `RETAINED = (V3, V2, V1)`. v2 is not edited or replaced. Source: `scripts/food_search_vocabulary_authoring/author_vocabulary_v3.py`. It is the pinned v2 file plus reviewed patches, and `validate(v3, previous=v2)` passes.

**Entry corrections.** All 106 are applied, one patch per reviewer row:

- 102 of the 106 reviewed entries changed labels, search expressions or aliases in place (the other four are the three retired entries and `veg.turnip`, below).
- Three routes that needed another kind were retired and replaced by new IDs, never repurposed:
  - Rakı became the faithful `drink.raki_spirit`, searched as `raki`. Ouzo and anise liqueur are no longer equivalences.
  - Kids meal became the regional `regional.cocuk_menusu`, which has no provider expression.
  - Aperol Spritz became a brand query.
- Coconut milk became a choice between the beverage and canned coconut milk.
- For `veg.turnip`, the reviewer's qualified alias `şalgam kökü` cannot be added. The v1 invariant bars the protected token `şalgam` from exact concepts. The collision is removed instead: bare `şalgam` now opens `regional.salgam_ambiguous`, which names both foods and offers the turnip, and `şalgam suyu` stays the drink.

The 254 accepted rows are byte-identical.

**Typo-collision corrections.** These cover all 15 CORRECT pairs:

- Data changes (v1 entries, narrowly scoped):
  - `keçap` is removed.
  - `craisins` and `jello` become brand tokens.
  - `yam` is removed from sweet potato, which closes two pairs.
  - Bare `halva` opens the helva regional entry, and tahini halva needs its qualifier.
  - `jelly` is a choice between jam and gelatin dessert.
  - `şanti` and `ouzo` are gone through their entry findings.
- One lookup rule, from v3 on: a generated plural must belong to the alias's own language, as specified in the wire doc. This removes `bries`, `sütlar`, `cins`, `ginler`, `adanas` and `susis`. As first shipped (416eb59b) it also suppressed 78 natural English plurals of an entry's own name (`bagels`, `pizzas`, `lattes`…), because a name spelled the same in both languages is stored only as a Turkish alias; the earlier claim that natural plurals were not suppressed was wrong (independent review F-01). The F-01 correction accepts `s` on the entry's own English label or search term unless that plural is one edit from another food; see the wire doc.
- `hams`/`hamsi` follows the reviewer's fix: both names are kept and ham is labelled pork (`Domuz jambonu`).
- Consequences:
  - The accepted pair yam/yağ disappears, because `yam` was removed.
  - Two accepted pairs are re-keyed to the new choice and regional IDs, with the same spellings.
- The v1 holdout row `şalgam` now accepts the ambiguity route. This follows the reviewer's finding and is not tuning.

| Measure | v2 | v3 |
|---|---:|---:|
| Active entries (exact / similar / regional / choice) | 816 (660 / 80 / 61 / 15) | 819 (661 / 78 / 63 / 17), 3 retired |
| Active aliases | 2,817 | 2,737 |
| Exact concepts whose English label gives the TR display name | 654 / 660 | 655 / 661 |
| v1 dev corpus / v1 holdout representative | 1.0 / 1.0 | 1.0 / 1.0 (377/377, 131/131) |
| Unsafe false equivalences, corpus and holdout | 0 | 0 |
| Seeded typo stress: wrong auto-resolutions | 1 / 3,183 | 0 / 3,187 |
| Exhaustive one-edit neighbour pairs, all reviewed | 41 | 26 |
| Author scenarios: TR / EN / parity (not acceptance evidence) | 184 / 185 / 178 | 172 / 176 / 166 |

The author-written scenarios drop because v3 removes broad aliases the reviewer judged unsafe, for example `chicken sandwich`, `curry`, `sashimi`, `wok` and `et kavurma`. That is the intended trade: none of those phrases may silently pick one food. The scenarios share the vocabulary author, so they are not acceptance evidence for either version.

**Independent frozen holdout replay.** Run `qualification/food_search_localization/replay_independent_holdout.py`, offline, with no provider call.

| Reviewer's v2 classification | Rows | v3 outcome |
|---|---:|---|
| UNSAFE_OR_AMBIGUOUS_MAPPING | 20 | All 20 changed: none keeps its v2 concept and search expression |
| INTENT_COVERED | 28 | All 28 unchanged |
| SUGGESTION_ONLY | 3 | All 3 unchanged |
| BRAND_QUERY_PRESERVED | 5 | 3 unchanged; `Starbucks Frappuccino` and `Jell-O` are now explicit brand outcomes (still no generic rewrite) |
| COVERAGE_GAP | 9 | 4 now resolve (`tavuk döner dürüm`, `salmon sashimi`, `su teresi`, `clam`); `tost` only changed its suggestion list and still does not resolve; 4 unchanged |
| AMBIGUITY_PRESERVED | 1 | Still unresolved (`köri`), with suggestions only |

Every changed row needs the reviewer's re-adjudication. The author does not score it as a pass. Because the reviewer's findings shaped v3, this holdout is no longer blind. A fresh independent holdout is required for the generalisation assessment and has been requested from the reviewer.

**Original-name fallback (P-5).** A name with no exact label is now returned unchanged as `display_name`, with its origin language, and is never null. Examples are `Chipotle Glazed Chicken Bites` and `Chicken breast (skin not eaten)`. This is an availability safeguard. TR/EN parity is still measured only by exact labels.

Not claimed: provider recall, ranking, serving availability, or real-provider/end-to-end localization parity. All results above are offline vocabulary results. `US/tr` entitlement remains unproven.
