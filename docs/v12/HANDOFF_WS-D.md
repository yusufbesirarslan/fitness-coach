# WS-D handoff: V12-01 Food logging, V12-02 QR Menu v2

**Base:** `v12/integration`. **Branches:** `v12/ws-d/<topic>`. **PR target:** `v12/integration`.

Read `BOUNDARY.md` first. Your files are listed under WS-D in `IMPLEMENTATION_MAP.md`.

## V12-01 Food logging

**Reuse:**
- `app/services/mobile_log_food/parsing.py`: `parse_provider_quantity` is the ONLY quantity bounds policy (Decimal, positive, ≤1000).
- `commands.py` and `fingerprint.py` in the same package.
- `GET /api/v1/nutrition/foods/fatsecret/<food_id>/servings`.
- `PATCH /api/v1/nutrition/logs/<entry_token>`.
- `fatsecret.py` already reads `metric_serving_amount`.

**Deliver:**
1. Fractional serving quantities (0.25, 0.5, 1.5) end to end: parse, persist, read back, PATCH.
2. A gram basis where the chosen serving has a metric amount. Macros are recalculated server-side from the provider serving (never client macros). A serving without a metric amount refuses the gram basis with a typed 422.
3. PATCH changes the quantity or basis and recalculates the macros in the same transaction.
4. Persistence tests for both bases, plus a replay/idempotency test.

**Limits:**
- The current request body keeps its exact fingerprint (`fingerprint.py`); a new basis is an additive optional member.
- FatSecret retention rules (`provider_retention.py`, CLAUDE.md "FatSecret terms boundary") apply unchanged to new values.
- Egress screening (`fatsecret_egress_policy`) is unchanged.

## V12-02 QR Menu v2

**Reuse:**
- `menu_fetch.py`: `_validate_menu_url` and `_safe_requests_get` are the SSRF boundary. Every new fetch goes through them; no new HTTP client.
- `menu_remote.py`, `menu_extract.py`, `menu_ocr.py`, `menu_parse.py`.
- `menu_analysis.py` (the one canonical authority) and `mobile_menu.py` (DTO v1).
- Offline wire: `tests/menu_wire_support.py`.

**Deliver:**
1. An acquisition ladder with explicit, bounded steps: static HTML, then JSON-LD/structured data, then a linked PDF, then images through the existing OCR path, then one bounded dynamic-menu fallback. Each step has its own byte, page and time cap, and the total stays inside the current request budget.
2. An extraction quality score (item count, price/name coverage, duplicate ratio) and a closed `insufficient` outcome instead of a low-quality analysis.
3. Benchmark fixtures: about 20 real public restaurant menus captured offline into `tests/fixtures/menu_v2/`, with PII-free bytes and a source note. Report the per-step hit rate.

**Limits:**
- HTTPS only.
- No new purpose or category: `qr_menu.analysis` with external scope `public_https_menu_source` covers public menu pages only. A source that needs login or cookies is out of scope (escalate).
- Unknown nutrition stays `null`, never 0.
- LP15-C/D tokens and confirmation are unchanged.

**Evidence to return:** branch, head SHA, focused test count, benchmark table, and the wire delta for WS-B.
