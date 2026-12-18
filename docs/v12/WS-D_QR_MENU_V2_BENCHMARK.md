# QR Menu V2 public-source benchmark

On 2026-12-17 the V2 acquisition code attempted 20 public restaurant and café URLs. Requests used the credential-free HTTPS fetch boundary and the normal acquisition limits. The run measured acquisition and field coverage only. It made no model calls and did not test restaurant-menu completeness, estimate accuracy, or restaurant consent. The offline manifest retains only a two-item factual excerpt for a successful source and bounded outcome metadata for a failure. Full public HTML/PDF bodies are excluded from the repository. Synthetic wire tests separately replay security and processing failures.

| Acquisition source | Successful URLs |
|---|---:|
| Visible HTML | 4 |
| Structured data | 1 |
| Text PDF | 2 |
| Bounded dynamic | 0 |
| Image/OCR | 0 |
| Total | 7/20 |

| Failure | URLs |
|---|---:|
| `HTTP 404` | 1 |
| `HTTP 405` | 1 |
| `MENU_BODY_LIMIT` | 1 |
| `MENU_PARSE_LIMIT` | 4 |
| `NO_GROUNDED_MENU_ITEMS` | 5 |
| `PDF_TEXT_UNREADABLE` | 1 |

| Public source | Source type | Items | Price coverage | Description coverage | Duplicate ratio |
|---|---|---:|---:|---:|---:|
| [gramercy](https://www.gramercytavern.com/tavern-menu/) | static_html | 44 | 66% | 86% | 31% |
| [dishoom](https://www.dishoom.com/menu/all-day-main/) | structured | 57 | 100% | 100% | 0% |
| [pastis](https://pastisnyc.com/) | static_html | 101 | 100% | 57% | 55% |
| [union-square](https://www.unionsquarecafe.com/menu/restaurant-week-2026/) | static_html | 22 | 14% | 96% | 4% |
| [cafe-central](https://cafecentral.wien/wp-content/uploads/cafe-central-speisekarte.pdf) | pdf | 30 | 100% | 0% | 0% |
| [wolseley](https://www.thewolseleypiccadilly.com/wp-content/uploads/2026/10/00728-wolseley-og-winter-2026-all-day-kcals.pdf) | pdf | 67 | 100% | 0% | 3% |
| [balthazar](https://balthazarny.com/menus/dinner-menu/) | static_html | 38 | 100% | 5% | 0% |

The live sample included two independently hosted public text PDFs. Linked PDF redirects, same-origin dynamic retrieval, price-less structured menu items, and an image path denied by the current scope are also exercised by the offline wire tests. Generic HTML rows require a menu context. The offline tests reject opening-hour and gift-card rows and verify that a partial estimate cannot produce a logging token. The PDF parser drops merged multi-price rows and leaves descriptions absent when the text cannot be safely associated with one item. The existing consent scope excludes image/OCR dispatch and the V2 source response stays insufficient for scans that need OCR.

[Public source observations](../../tests/fixtures/menu_v2/public_sources.json) · [Wire contract](WS-D_QR_MENU_V2_WIRE.md)
