# QR Menu V2 reliability evidence

## Public benchmark

The paired run compares the original V2 source at `ddfc246a0044a28964c04e4bb1dfb2a3d0a66fbe` with the Execution 02 source at `75cbf34931e5496f7c19041bf3ea0a7cff5b37e9`. The same credential-free fetch and public URLs were used. The reference was run with PDF and OCR disabled to align with the current disclosure. The archived original benchmark observed 7/20 including two PDFs before this boundary correction. The original benchmark remains available as a record of that run. [Original public benchmark](WS-D_QR_MENU_V2_BENCHMARK.md) · [Paired per-URL outcomes](../../tests/fixtures/menu_v2/public_sources_execution_02.json)

The original 20 URLs were retained. The 10 diagnostic URLs include Turkish café and restaurant QR pages and English menus whose HTML was examined while implementing the change. Eight additional regression URLs check structured-versus-visible selection and network/access failures. The eight availability URLs keep broken, throttled and PDF-only examples in the denominator. Eight independently located Turkish and English food menus were held out until the new extraction rules were set. The holdout was used for assessment and then rerun after dropping incomplete price sentences and modifiers. No source-specific adapter was tuned on these holdout URLs.

| Cohort | URLs | Reference raw | Reference with known false-only results removed | Current usable |
| --- | ---: | ---: | ---: | ---: |
| Original | 20 | 5 | 5 | 5 |
| Diagnostic | 10 | 1 | 1 | 6 |
| Structured/access regression | 8 | 2 | 2 | 2 |
| Availability | 8 | 1 | 0 | 1 |
| Holdout | 8 | 3 | 2 | 3 |
| **Total** | **54** | **12** | **10** | **17** |

The current 17 usable sources consisted of 12 static HTML pages, 4 structured menus and 1 public dynamic data file. Of 37 unresolved outcomes, 11 had no grounded menu items, 11 required PDF consent, 2 were classified as requiring OCR, 10 returned HTTP failures, 2 exceeded the byte limit and 1 timed out. HTML structural rejections declined from 7 to 0 without increasing the number of admitted DOM nodes, depth, body or request limits. Several recovered HTML shells led to sources still outside the approved disclosure. Raw public outcomes may vary with transient upstream responses.

## Completeness, false items and extraction quality

- The Turkish Wenu coffee category provides a full small reference. The new parser found all 12 displayed items with prices, with 0 false items out of 12. The reference parser found 0/12. The result is for that category URL only. [Wenu coffee category](https://kurucesme.wenu.cafe/kategori/42/)
- The holdout VQ Bloomsbury moved from a structural rejection to 27 acquired names and complete price coverage among those names. A five-item spot check of its day-menu breakfast section matched 0/5. Full English and Eggs Benedict are examples of meals the extractor still misses. VQ's acquisition success is partial and does not establish menu completeness. [VQ Bloomsbury](https://vqrestaurants.com/bloomsbury/)
- The first assessment found five false rows across two pages whose output consisted solely of incomplete priced phrases. Pizza Pilgrims had 3/3 and The Milk Tree had 2/2. The corrected parser rejects those price fragments and produces no candidates for these pages. A cohort-wide false-item rate was not measured. The holdout VQ also exposed one add-on modifier that was removed from the final result.
- Ceku retained 103 acquired names. Its price coverage increased from 0% to 100% and description coverage from 0% to 38.8%. MECAN produced 53 items via one same-origin static data file. The 160-item cap was reached on larger menus, so those counts are lower bounds on source size. On the original 20, Dishoom stayed at 57 items with full price and description coverage. Gramercy and Union Square lost some displayed price strings under stricter value validation. A quality score remains a source-evidence heuristic and does not establish reference recall or nutrition accuracy. [Ceku](https://cekucoffee.com/) · [MECAN](https://www.mecan1953.com/) · [Dishoom](https://www.dishoom.com/menu/all-day-main/)

## Analysis, logging and consent

The public benchmark measured acquisition and extraction only. Its pages were not sent for model inference, OCR or meal logging. In the controlled application test, a routed HTTPS menu produced grounded candidates through the canonical analyzer and a synthetic nutrition estimator. Analysis wrote zero meals. A false confirmation wrote zero meals. Explicit confirmation produced a single canonical meal with the signed nutrition and replay returned the same meal. An unknown or partial estimate issued no logging proof.

Legacy and missing grants cannot authorize PDF body retrieval or decoding, including direct, linked, redirected and opaque URLs returning PDF media. The guarded text PDF worker was exercised with a synthetic purpose-scope stub. Scanned PDF and image OCR require a new approved QR disclosure and processor binding. The dormant OCR adapter was tested for denial without dispatch. No policy registration or launch binding was added. Static menu script fallback parses only a bounded data initializer and makes one same-origin public request without following asset links or executing code.

Acceptance remains open for real-world completeness, stronger variety in Turkish holdouts, usable PDF and OCR coverage after a qualified disclosure, and authorized real analysis and confirmation evidence.
