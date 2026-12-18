# WS-D QR Menu V2, execution 04

Date: 2026-12-18. Before: `dd9fade1`. Holdout 4 frozen at `09e0aa54` (sha256 `947c24d2…`, `tests/fixtures/menu_v2/holdout4_frozen.tsv`) before the parser below was run on it. Counts: `tests/fixtures/menu_v2/public_sources_execution_04.json`.

Scope: live public pages through the guarded fetcher with the PDF and OCR scopes closed. No model call, analysis or meal logging was made on live pages. **V12-02 is not product-complete.** On unseen Turkish restaurant sites the acquisition result is still close to zero.

## Results

| Measure | Before (`dd9fade1`) | After |
|---|---|---|
| 94-page set, same-day paired run | 42 / 94 | 45 / 94 |
| ...of which caused by this change | | +2 (Vitamin Cafe QR, The House Cafe) |
| ...run noise | | +1 (bigchefs timed out in the before run only) |
| **Fresh holdout 4 (14 TR pages, unseen), usable** | **1 / 14** | **1 / 14** |
| **Fresh holdout 4, genuine menu after manual check** | **0 / 14** | **0 / 14** |
| Rows on all usable pages | 2,900 | 3,126 |
| Price stated, all usable rows | 66 % | 62 % |
| Description stated, all usable rows | 55 % | 57 % |

Price coverage falls because The House Cafe publishes no prices, and none is invented.

Holdout 4's single usable page is Mikla. Its 160 rows (the cap) are mostly wine-list producer and region lines such as "Doluca, Mürefte, Türkiye | 1200 TL", not wine names. The few dish rows also carry merged set-menu prices. The old and the new code give the same result. It counts as a false acquisition, so the honest fresh figure is 0 / 14.

Holdout 3 was used to find families in this execution (see below), so it is no longer unseen. It went from 9 to 10 / 21.

## Item correctness on the pages this change adds (manual)

| Page | Rows | False rows | Completeness | Price | Description |
|---|---|---|---|---|---|
| Vitamin Cafe QR (TR) | 29 | 0 | 29 / 29 cards | 100 % | 0 % (the page states none) |
| The House Cafe (TR) | 63 | 0 names, 1 description is an add-on line ("ilave: pepperoni, mantar") | about 57 of 112 dishes on the food page | 0 % | 100 % |

The House is partial. A dish whose ingredient line contains a digit ("2 adet poşe yumurta") or no comma is left out on purpose, and nothing warns the user that the menu is incomplete. That residual was already recorded.

## Two false category tiles vs 1 / 639

These are different measurements.

- **Page level (holdout 3, frozen run, execution 03):** 11 / 21 pages were "usable". Two of those 11 were usable only because their rows were category tiles ("Breakfast", "Desserts") that link to menus. So 9 / 21 was the honest page result. The index rule refuses such pages. This execution adds a row-level rule: on a mixed page, a tile with no price and no description is dropped.
- **Row level (holdout 3, current code, after viewing):** 1 false row among 639 rows on the usable pages, 0.2 %. This is not an unseen figure.

So the tiles made two whole pages wrongly usable, while the 1 / 639 counts single wrong rows on pages that are otherwise real menus.

## Remaining failure families

51 pages of the 94 fail at `dd9fade1`. Each page has one primary cause, taken from the stored outcome and a manual look at the page.

| Family | Pages | Reachable without new authority? |
|---|---|---|
| PDF menu (direct, linked, through a viewer, or two levels down) | 12 | No: FD-3 |
| Image-only menu | 9 | No: FD-3 (OCR) |
| Dead address or bot wall (404 ×7 incl. one soft 404, 403 ×2, 429, 405) | 11 | No. 404s are stale benchmark addresses, which a QR code would not normally point at |
| Client-rendered app or private API (no menu in the HTML or the published state) | 6 | No: needs script execution, which is not allowed |
| Not a menu: shop, blog, third-party ordering, sample placeholder | 6 | Correctly refused |
| Marketplace page over the 1.5 MB limit (Yemeksepeti) | 3 | No: the byte limit stays |
| Page builder: dish title and ingredients in sibling widgets (TR) | 1 | **Fixed** |
| Turkish QR card with `Fiyat: 70.00 TL` | 1 | **Fixed** |
| Price-less plain dish list (Zuni) | 1 | Open |
| Set menu with one price for several courses (Chez Panisse) | 1 | Open |

On holdout 4 the order is different. That matters more, because these are unseen Turkish pages.

| Family (holdout 4) | Pages |
|---|---|
| Name-only lists on category sub-pages, with no price, description or calories (Starbucks TR, Sütiş, Trilye, Simit Dünyası) | 4 |
| Menu only on a marketplace (Migros Yemek or Yemeksepeti links: Bereket, Maydonoz) | 2 |
| Third-party menu iframe on another origin (Kahve Lab) | 1 |
| Client-rendered app shell (Lokma) | 1 |
| Broken, maintenance or not a menu (Oses server error, Köşebaşı maintenance, Dükkan redirects to Instagram, Güllüoğlu store page) | 4 |
| Wine list read as dishes (Mikla, counted usable) | 1 |

## Ranking by real-world impact

1. **PDF and image menus (21 of 51; also the Sütiş and Trilye images).** This is the largest family by far, and it is closed until FD-3.
2. **Name-only category lists** (the leading family on unseen Turkish chains). A dish name with no price, description or calories is refused by the grounding rule, because a bare name on a page is also what navigation, tiles and footers look like. Accepting it needs a stricter structural test (a repeated list on a menu-category page under a menu heading, no links per row) and a fresh holdout. Doing it now would tune against holdout 4.
3. **Client-rendered menus and marketplaces.** Both need sources that the current security boundary deliberately does not open.
4. **Wine and drink lists read as dishes.** The Mikla pattern ("Producer, Region | price") needs a drink-list rule before it produces wrong rows on real menus.

## What changed

- `Fiyat: 70.00 TL` (or `Price:`) in an element whose children are only inline markup anchors a dish card. A currency is required. A rating or nutrition fact such as `Puan: 4.5 (12 oy)` or `Kalori: 250` is never a name or a description.
- Page builders: on a menu page (from its title or address), a heading whose own block holds no other text is paired with the first text after that block, unless another heading, a link or a button comes first. The same rule as before then applies: at least 6 distinct names, and most descriptions must be ingredient lists with commas and no digits.
- Review corrections (WS-B, after `0f1325a2`): the sibling rule also needs descriptions that differ (at least 4 in 5), so one role or area line under every heading is refused. `Lahmacun: 85` keeps the dish `Lahmacun` with an unknown price, because the number has no currency. The result on 153 saved page bodies is identical before and after.
- A tile (every word a section word) with no price and no description is dropped from a mixed page. A whole-index page is still refused as before.
- Price fragments (`TL 45`, `₺ / 120,00`) are never names. A description that repeats the name or is only a price is dropped. A schema menu now wins a tie with visible rows, so stated currencies are kept (Etiler).
- **Behind the closed PDF scope only:**
  - A hosted viewer link (`drive.google.com/viewerng/viewer?url=…`, `docs.google.com/viewer|gview`) names its document. The wrapped address is validated like any link: HTTPS only, and the guarded fetch refuses private answers. The viewer itself is never contacted.
  - A menu PDF on a linked same-origin page (location menus) is collected, and opened only under the document scope, within the operation budget.
  - PDFs are ordered food first, then drinks, kids and occasion menus.
  - Without the scope nothing is fetched, and the honest reason `PDF_SCOPE_UNAVAILABLE` replaces `NO_GROUNDED_MENU_ITEMS` on 5 pages. The legacy QR grant still never opens a document (tests for the viewer and the linked-page path).
- Unchanged: SSRF guard, HTTPS, redirect and linked-resource validation, the 12 s linked-page phase with `min(5 s, what is left)`, byte limits, the item cap, grounding, and confirmation tokens.

Tests: `tests/test_v12_menu_execution_04.py` (25). The menu, acquisition, consent and LP15 suites pass (776). No dish name was lost on any saved body of the earlier cohorts (offline differential, 150 bodies).

## Authorized end-to-end cases for the combined backend candidate (not run)

Each case needs a founder-authorized account, the combined candidate, and the published QR disclosure. Nothing here was run live.

| # | Case | Expected |
|---|---|---|
| E1 | `POST /nutrition/menu/analyze` `{"url", "acquisition_version": 2}` on a usable static TR page (Vitamin-style `Fiyat:` cards) | 200, rows with stated prices, every loggable candidate carries a confirmation token, unknown nutrition is `null` |
| E2 | Same on a page-builder price-less page (The House style) | 200, `price: null` on every row, descriptions kept, no invented price |
| E3 | Analyze, then `POST /nutrition/menu/log` with one candidate's token | 201 `menu_estimated` row; the replay with the same key gives 200 and the same row |
| E4 | Log with an expired or another owner's token | Refused, nothing written |
| E5 | Direct PDF URL, PDF through a viewer, PDF two pages down | `INSUFFICIENT_DATA` / `PDF_SCOPE_UNAVAILABLE`; no document request in the fetch log |
| E6 | Image-only menu | `OCR_SCOPE_UNAVAILABLE`; no image request beyond the page |
| E7 | Index page with category tiles only | `NO_GROUNDED_MENU_ITEMS`; no tile row |
| E8 | Redirect to a private address, `http://` link, or mislabeled PDF served as `text/html` | `FETCH_REJECTED` or `INSUFFICIENT_DATA`; nothing past the guard |
| E9 | A slow index with 4 linked pages | Acquisition ends within the 12 s phase |
| E10 | Client without the capability (101127 body `{"url"}`) | Legacy acquisition unchanged |
| E11 | `GET /nutrition/capabilities` before and after the QR disclosure is published | `menu_acquisition_v2` listed only when the disclosure is published |
| E12 | Name-only category page (Starbucks TR style) | `NO_GROUNDED_MENU_ITEMS` today; the case records the gap |

## Residuals

- Headings with *different* comma lines on a page titled as a menu (for example staff with different roles) can still be read as dishes by the sibling rule. The user confirms every candidate, and nothing logs automatically.
- Name-only lists are not read (see ranking).
- Partial menus come back without a completeness warning (The House about 51 %, Hopdoddy).
- Drink lists can be read as dishes (Mikla).
- P3-2 from execution 03 is unchanged: a text page with a literal `%PDF-` in its first bytes is refused.
- Holdout 4 has now been viewed. The next acceptance measurement needs holdout 5.
