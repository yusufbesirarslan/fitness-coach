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

`vocabulary_v2.json` (SHA-256 `d3f031de90885218fb960305a6c266a6edd7db45d3132159db5aba79c2a69eac`) is now `ACTIVE`. `RETAINED = (V2, V1)` keeps a one-line rollback to v1. Source: `scripts/food_search_vocabulary_authoring/author_vocabulary_v2.py`. It is v1 byte-for-byte plus 361 entries with `since: 2`, written by AxisAI by food group: 308 exact concepts, 43 similar concepts and 10 regional entries. The new entries carry 1,074 aliases. The file contains no provider records, IDs, result names, nutrition or machine translation. `check --previous vocabulary_v1.json` passes: no ID was removed, kind and qualifiers are unchanged, no similar entry became exact, and no protected regional token appears in an exact alias. The authoring build drops any alias that v1 already owns, so those phrases resolve exactly as before. It also drops any new entry that only duplicated an existing concept. Every such drop is printed, not silent.

| Measure | v1 | v2 |
|---|---:|---:|
| Active entries (exact / similar / regional / choice) | 456 (354 / 36 / 51 / 15) | 817 (662 / 79 / 61 / 15) |
| Exact concepts whose English label gives the TR display name | 354 / 354 | 656 / 662 |
| Exact concepts whose search expression gives the TR display name | 345 / 354 | 649 / 662 |
| Logging scenarios, TR phrase resolves (193 pairs, 9 scenarios) | 81 | 184 |
| Logging scenarios, EN phrase resolves | 80 | 185 |
| Logging scenarios, TR and EN reach the same concept ID (parity) | 76 / 193 | 178 / 193 |
| v1 dev corpus representative / holdout representative | 1.0 / 1.0 | 1.0 / 1.0 |
| Unsafe false equivalences, typo stress wrong auto-resolutions | 0, 0 | 0, 0 |

The six exact labels that do not resolve to themselves use non-ASCII English spellings (Gruyère, Éclair, Crème caramel, Frappé, Rosé, Açaí), which the fold cannot normalise. Each also carries an ASCII alias that resolves. The scenario set (`qualification/food_search_localization/scenarios_v2.py`, commit `c9ca5811`) was committed before v2 and has not been edited since. It is not an independent holdout, because the same author wrote both the scenarios and the vocabulary. The scenario parity therefore measures intended coverage, not unbiased generalisation. The v1 corpus and holdout, which this author did not write, stay at 1.0 with every `unmatched` and `sensitive_malicious` case unchanged. Phrases that those corpora pin as unmatched (for example `kısır`, `tavuk sote`, `sebzeli omlet`, `pad thai`, `caesar salad`) were deliberately not authored.

Remaining scenario gaps (15 pairs): `çilek reçeli` / strawberry jam, `barbunya` / pinto beans, `gravyer` / gruyere cheese, `filtre kahve` / filter coffee, `ihlamur çayı` / linden tea, and `tavuk but` / chicken thigh and `pirinç pilavı` / cooked rice (both sides resolve, but to different v1 concepts). Also `lor`, `şalgam` (protected regional names), `kuru yemiş`, `çizburger`, `çin böreği`, `köri` (TR form unresolved), and `patates salatası` / `sezar salata` (`potato salad` and `caesar salad` are pinned unmatched in the v1 corpus). They stay visible gaps: closing them would need either a v1 alias change, which compatibility forbids, or tuning against the scenario file.

Every v2 row still needs bilingual review by the PD8 owner before release (`kekik` → Oregano and the `similar` rows in particular). Entitlement is unchanged by this work: `US/tr` provider localization remains unproven, and v2 does not replace a provider-localized catalog. The mobile mirror (`docs/food-search-vocabulary/`, `emit-dart`) must move to v2 in WS-B. The wire shape is unchanged, and `vocabulary_version` becomes 2.

## Permitted next evidence and coverage strategy

1. Have the account owner supply the applicable written account entitlement, including whether `US/tr` is available without changing the regional catalog. Preserve the existing no-paid-tier and no-new-egress instructions unless the founder changes them. A future specifically authorized staging comparison should use the existing approved US query pathway and fetch the same US IDs in both languages. Compare the sets of food and serving IDs, grams, and all four macros, stratified across exact generics, close preparation/brand variants and common products. Record match and gap counts and request outcomes. Retain only approved facts and eligible IDs.
2. If provider localization remains unavailable, extend the independently authored PD8 vocabulary in a separate reviewed source revision. Start with common foods across the existing PD8 food groups and known gaps in cut, preparation, packaging and fat-level qualifiers. Use bilingual domain reviewers, source and rights notes for each entry, exact qualifiers, collision validation, and an independent held-out vocabulary and user-journey test. Use approved first-party linguistic sources and manufacturer-provided localized names where permission and identity provenance are established. Keep provider results out of the authoring dataset. Do not derive provider-name translations, infer loose equivalence, or attach localized names to IDs without rights and a verified identity match.
3. Report coverage over an authorized, stratified provider result sample independently of vocabulary self-coverage. When a manufacturer has no authorized localized name or a historical record has only expired/unknown name data, the present explicit-gap contract applies. Full parity requires rights and coverage for these classes or an explicit founder acceptance change. No request or response shape change is needed for Web or WS-B to consume the improved exact matches.
