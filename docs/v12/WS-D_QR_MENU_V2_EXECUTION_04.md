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

## Second pass: name-only lists and food-section tiles (holdouts 5 and 6)

**Rules added** (`541d8720`, `30d660ee`, `49ea2e88`):

- **Name-only lists.** Used only when nothing else grounded and no menu document was found. On a page that declares itself a menu (by title or address), a repeated list of short dish names is read when all of these hold:
  - at least 8 distinct names;
  - at least 80 % of the group are valid names;
  - no tile, price fragment or currency in any name;
  - digits in at most a third of the names;
  - at least 40 % of the names contain a food word from the PD8 vocabulary.
  
  Lists under a non-menu heading (staff, branches, contact) are skipped. If the vocabulary cannot load, the page is refused.
- **Food-section tiles.** On a declared menu page, a link whose text is a food-section tile (for example "Sıcak Kahveler") is followed like a menu link. Same origin and the 12 s linked-page budget still apply.
- **Never dishes:** cart and subtotal lines, bare units (`1 kg`), and names ending in an image or document file extension.
- **Name cleanup:**
  - List numbering (`01. `) is stripped.
  - A trailing blank-price dash (`Latte -`) is stripped, so its twin merges with the plain name.

**Holdout 5:** 24 unseen TR pages, frozen at `b0b71d95` before the name-only rule was run on it. Old `81907068` and new `541d8720` give the same result, 6 / 24 usable. A manual check finds 4 genuine:

| Page | Rows | Price | Description | Manual check |
|---|---:|---:|---:|---|
| Sushico | 160 (cap) | 100 % | 98 % | genuine |
| Çiğköftem | 17 | 0 % | 100 % | genuine |
| Ranchero | 8 | 0 % | 100 % | genuine (list numbers, now stripped) |
| Pizza Tomato | 8 | 100 % | 100 % | genuine |
| Kronotrop | 2 | | | false: both rows were cart lines. Refused since `30d660ee` |
| Tchibo | 24 | 100 % | 0 % | false: retail coffee products in a shop, not a menu (open) |

The name-only rule added no page here. Holdout 5 then informed the cart, list-number and tile rules, so it is no longer unseen.

**Holdout 6:** 18 unseen pages, mostly TR, frozen at `1eb6fc94` before the tile rule was run on it. One live run each: old `81907068` against new `30d660ee`, 3 workers.

| Measure | Old | New |
|---|---:|---:|
| Acquisition (usable) | 3 / 18 | **7 / 18** |
| Genuine menu after manual check | 3 / 18 | **7 / 18** |
| False pages | 0 | 0 |

| Page | Source | Rows | Price | Description | Manual check |
|---|---|---:|---:|---:|---|
| Chef Mezze | static | 68 | 0 % | 100 % | genuine (old and new) |
| Lokanta Maya | static | 31 | 100 % | 6 % | genuine (old and new) |
| Midpoint | static | 160 (cap) | 100 % | 0 % | genuine (old and new); may be truncated by the cap |
| Park Fora | name list | 79 | 0 % | 0 % | **new**, genuine. 1 false row (`Yoğurtlu Semizotu.jpg`, refused since `49ea2e88`). 6 names are short as published (`Atom`, `Acılı`, `Beyaz`, `Çoban`, `Çengelköy`, `Balık`), and sections are lost (77 of 79 rows show "Menu") |
| Kahve Dükkanı | tile → name list | 76 | 0 % | 0 % | **new**, genuine: 38 drinks, each listed twice (`Latte -` and `Latte`). Merged since `49ea2e88` |
| Burger Station | tile → name list | 21 | 0 % | 0 % | **new**, genuine; 11 of 21 keep the "Burgers" section |
| Gönül Kahvesi | name list | 154 | 0 % | 0 % | **new**, genuine. Short variant names (`SÜTLÜ`, `SADE`, `ÇİLEK`) appear without their parent (Türk kahvesi, ice-cream flavours). Two section labels are dish names (`CHAI TEA LATTE`) |

Over the 4 new pages, 1 row of 330 is false (0.3 %), and that row is now refused. Every new row has no price and no description. These rows can only help the user pick a dish. Nutrition still has to come from user confirmation, and nothing logs automatically.

The 11 failures on holdout 6:

| Family | Pages |
|---|---|
| Image menu (OCR scope closed) | 5 (Antiochia, Carl's Jr., Pizza Max, Bisquitte, and Park Fora before this pass) |
| PDF (PDF scope closed) | 3 (Ulus 29, Eataly, The North Shield) |
| No menu in the HTML (client-rendered or app-only) | 4 (Şampiyon Kokoreç, Etliekmek, KFC Türkiye, Magnolia Bakery) |

**Review corrections (WS-B, APPROVE_WITH_P2 on `81907068..bb8339ad`):**

- **P2-1.** Name lists are now read only inside the same landmark as the other rules (`main` unless it is nearly empty). They are never read from `nav`, `header`, `footer`, `aside` or `form` anywhere on the page. Before the fix, a food link list in a site header was read on a page titled "Menü".
- **P2-2.** Words shared by every name at the start or end of the list (a brand, as in "Kahve Dünyası Kadıköy" or "Kadıköy Simit Sarayı") no longer count toward the food check. Branch headings (`şubelerimiz`, `mağazalarımız`, `branches`, `locations`, `stores`) skip the list.
  - The cost: a list of flavour variants such as "Pizza Margarita", "Pizza Sucuklu" cannot be told apart from a branch list and is refused. "Tavuk Döner", "Et Döner" is still read.
  - Upper-case Turkish names are compared without case folding, so "İ" survives.
- **P3, recorded.** Name-only lists replace one older guarantee. `test_page_builder_stops_at_the_next_heading_or_link` used to assert that the page gives no dish names at all. Now it asserts only that no row gets a description: the page's headings can be read as a name-only list.

**Re-check correction (WS-B, APPROVE_WITH_P2 on `bb8339ad..793e767f`):**

- **P2, fixed.** `793e767f` added the branch words to `NON_MENU_SECTION`. That pattern also guards priced rows: section headings, ancestor `id`/`class` hints and linked-page hints. So a priced menu under "Şube Menüsü", or inside `<body class="page locations">` or `<div id="stores">`, was refused (`NO_GROUNDED_MENU_ITEMS`; 9/9 at `bb8339ad`). The branch words now live in a separate `BRANCH_SECTION`, used only by the name-only heading check, and `NON_MENU_SECTION` is back to its `bb8339ad` form. `test_branch_words_never_refuse_a_priced_menu` covers all three shapes; it fails on `793e767f` and passes now.
- **P3, recorded.** When `<main>` is nearly empty, a side `div` can still be read through the whole-page fallback once nav, header, footer, aside and form are removed. `["Pide", "Pide Kaşarlı", …]` is refused, because removing the shared start leaves the bare "Pide" empty. This is the same fail-closed cost as the "Pizza" case.
- **Found on the way, not changed.** `FOOD_CONTEXT` has `menü`, `menüler` and `menümüz` but not the possessive `menüsü`. So price *lines* (not cards) under a heading such as "Şube Menüsü" or "Kahvaltı Menüsü" were never read, at `bb8339ad` either. Widening it is a parser change that needs holdout 7.

After these corrections holdout 6 still gives 7 / 18 usable and genuine. Park Fora gives 78 rows (the file-name row is gone), and Kahve Dükkanı gives 38 (the dash twins merged). No row changes on the 174 saved bodies.

The two dash and file-name fixes were found on holdout 6, so holdout 6 is no longer unseen either. The next acceptance measurement needs a new frozen holdout 7. Offline, on 174 saved page bodies, the second pass loses no row on any page.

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
- Name-only lists are read only as a last resort, with no price, description or section in most cases (second pass).
- Retail shop pages can still pass as menus (Tchibo on holdout 5).
- A PDF needing a cold text worker can fall back to no text on a heavily loaded host, because of the 4 s worker bound. This only applies under the closed PDF scope.
- Partial menus come back without a completeness warning (The House about 51 %, Hopdoddy).
- Drink lists can be read as dishes (Mikla).
- P3-2 from execution 03 is unchanged: a text page with a literal `%PDF-` in its first bytes is refused.
- Price lines under a possessive heading ("Kahvaltı Menüsü") get no menu context; cards and other rules are unaffected.
- Holdouts 4, 5 and 6 have now been viewed. The next acceptance measurement needs holdout 7.
