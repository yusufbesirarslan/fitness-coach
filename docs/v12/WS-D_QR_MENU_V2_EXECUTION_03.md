# WS-D QR Menu V2, execution 03

Date: 2026-12-18. Before: `a00bd9dc`. Holdout frozen at `d26e35f1`. Machine-readable counts: `tests/fixtures/menu_v2/public_sources_execution_03.json`.
Scope: live public pages through the guarded fetcher, PDF and OCR scopes closed. No model call, analysis or meal logging was made on live pages.

## Usable acquisition rate

| Cohort | Role | Before | After |
|---|---|---|---|
| original (20) | tuned | 5 | 9 |
| diagnostic (10) | tuned | 6 | 6 |
| regression (8) | tuned | 2 | 3 |
| availability (8) | tuned | 1 | 2 |
| holdout1 (8) | old holdout, now viewed | 3 | 4 |
| holdout2 (19) | first run 4, then viewed | 4 | 10 |
| **holdout3 (21)** | **unseen at the freeze** | **2** | **9** |
| all (94) | | 23 | 43 |

Only holdout3 estimates unseen pages. Its first frozen run reported 11/21. A manual audit found that two of those were category tiles ("Breakfast", "Desserts"), not dishes, so the honest frozen result is 9/21. The index-tile rule written afterwards refuses both pages. Pages were chosen by address and by answering 200 with HTML; nothing was read before the run. The sample is small, partly well-known chains, and not a random sample of scanned QR codes.

## Correctness (manual, holdout3)

| | Frozen run | Current |
|---|---|---|
| Rows | 713 | 639 |
| False rows | 25 (3.5 %) | 1 (0.2 %) |
| Price stated | | 31 % |
| Description stated | | 61 % |

The current column was measured after viewing these pages, so it is not an unseen figure. Several pages (itsu, Coffy, Tacombi, Hopdoddy, Tortilla, Mowgli, Migros) state no price in their HTML; none is invented. All 43 usable pages: 3,034 rows, price 63 %, description 57 %.

## Completeness (distinct dish headings on the page)

| Page | Extracted |
|---|---|
| Coffy (TR) | 32 / 32 |
| Migros restaurant page (TR) | 72 / 72 |
| Bundobust | 39 / 39 |
| Tacombi | 72 / 74 |
| Zizzi | 160 / 307, stopped by the 160-item cap |
| Tortilla | 4 / 8 formats |
| Hopdoddy | **8 / 84** |

VQ breakfast (original founder case): 27 rows before, 122 now; breakfast section 17 / 17, including both Full English prices. VQ was used for tuning and is not holdout evidence.

## What changed

- Dish cards from labelled prices, calories, bare currency cells and repeated menu-item markup. One unambiguous name is required.
- Index pages follow up to four same-origin menu pages. Category tiles are never dishes.
- Published page state as a fallback, food facts required. A bare integer price (minor units) states no price.
- Suppliers, add-ons, slogans, sizes, continuations and placeholders are refused.
- Document signatures are refused under any text content type. The delta review found that a PDF header starting at offsets 1020–1023 escaped the 1024-byte cut. That is fixed: the sniff now reads `SIGNATURE_WINDOW + 4` bytes, with tests for offsets 1019–1023 and for the chunked wire.
- Streamed page-state pushes are decoded only when they are a JSON string literal. No structure is decoded there.
- WS-B non-author review of `a00bd9dc..8a27f8a7`: APPROVE_WITH_P3. Its P3-1 is fixed. `MENU_PAGES_SECONDS` used to be checked only before a linked page started, so with 5 s per page the phase could run to about 17 s, past the documented 12 s. Each page now gets `min(5 s, what is left of the phase)`, and none starts with less than 0.5 s left (`test_linked_pages_get_only_what_is_left_of_the_phase`). Its P3-2 is a recorded residual, not changed: a text page with the literal `%PDF-` in its first 1028 bytes is refused. This fails closed and is rare.
- Residual (P3, not changed): on a page whose address or title says menu and that shows no visible items, records whose only food fact is `nutrition*` or `ingredients` count as dishes. A recipe site can therefore contribute rows. Any change to this rule needs a re-benchmark.

## Remaining gaps

51 of 94 pages give no menu: 20 have no readable dishes (mostly script-only pages), 18 need the closed PDF or OCR scope, 10 refuse the connection, 3 exceed the 1.5 MB page limit. Partial menus such as Hopdoddy are returned without a completeness warning. Founder acceptance needs a real analysis and logging run, which this task does not authorize.
