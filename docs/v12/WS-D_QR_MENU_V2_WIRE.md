# V12-02 mobile wire contract

Send JSON `{"url":"https://restaurant.example/menu","acquisition_version":2}` to `POST /api/v1/nutrition/menu/analyze`. Omission (or version 1) uses the existing acquisition contract. The AI consent, review and explicit `POST /api/v1/nutrition/menu/log` confirmation flow continue to apply.

Success extends `menu_analysis` (still `contract_version: 1`) with:

- `source_kind` is one of `static_html`, `structured`, `pdf`, or `dynamic`.
- `quality` contains `status: "usable"`, `score` (0–1 extraction heuristic), `item_count` (distinct names acquired before the canonical analysis item cap), and `name_coverage`, `price_coverage`, `description_coverage`, and `duplicate_ratio` (0–1). The score measures available source evidence and does not estimate nutritional reliability or total menu completeness.
- Each candidate adds `price: string | null` in source format and may populate the existing nullable `description`. Neither field authorizes logging or establishes portion mass. Missing or incomplete nutrition uses `nutrition.status: "unknown"` and null values, with no confirmation token for that candidate. An explicitly estimated zero is a valid value.

Insufficient source evidence returns HTTP 422 `MENU_INSUFFICIENT_DATA` with the existing error envelope. Keep existing mappings for refusal, timeout and media limits. This response has no candidates or confirmation tokens. Public menu images and scans needing OCR remain outside the active QR image-processing disclosure.

V2 stays inside the existing HTTPS, redirect, peer-IP, byte, work and deadline boundary. It reads visible HTML and inline structured data, tries up to two explicitly linked PDFs, and at most one public dynamic request (same-origin menu link or advertised JSON, or one WordPress REST page). PDF text extraction is local, terminates after six pages or four seconds, and sends only extracted food information to the existing analysis authority.
