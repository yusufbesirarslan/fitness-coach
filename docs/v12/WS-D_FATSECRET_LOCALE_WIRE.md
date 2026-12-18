# V12-11 mobile wire contract

Send `X-AxisAI-Food-Locale: tr` or `X-AxisAI-Food-Locale: en` from the selected app language for nutrition search (typed and concept), FatSecret serving detail, barcode (when available), provider log POST, log PATCH and diary and history GETs. Absence preserves the wire used by 101127. Unsupported or duplicate values return 400 `INVALID_FOOD_LOCALE`. Use the same header when Today fetches `/api/v1/nutrition/diary/today` for its nutrition card and meals. The separate workout `/api/v1/today` endpoint does not carry the nutrition ledger.

The response adds `display_name` and `display_name_locale` on FatSecret search results and food detail, and on identifiable provider diary meals. On those meals it also adds `localized_description`, which includes the quantity and, when available in the existing ledger value, the provider serving label. A null localized name and locale indicate a translation gap. Continue to show the item. Use locale-specific unavailable copy and make the original source name available separately. The original `name` / `description` remain for compatibility. This header is presentation context and is excluded from command fingerprints and diary revisions.

Example for a supported generic match:

```json
{"provider":"fatsecret","food_id":"123","name":"Chicken","display_name":"Tavuk","display_name_locale":"tr"}
```

US identity, serving labels, serving IDs, metric amounts, nutrition and attribution remain provider facts. PD8-approved exact names and labels provide Turkish display coverage. Branded names and generic records outside exact vocabulary coverage can return null for Turkish. Complete coverage needs confirmation of the account's US/Turkish localization entitlement and a same-ID, same-serving comparison against US/English, or an approved first-party localization catalog. Historical rows without known name provenance use exact vocabulary matches when available. An English display name is absent for a historical Turkish-only label when its original provider English name is unavailable. Expired historic names may also be unavailable. The diary path makes no new provider call and does not recover or extend retained raw names.

Vocabulary v2 (Execution 03) changes no wire shape. The `resolution` member carries `vocabulary_version: 2`, and more queries resolve to `concept`, `regional` or exact display names. Records that already exist are projected at read time with the active vocabulary. Nothing stored is rewritten, and IDs, servings and nutrition are untouched. The mobile mirror must update to the v2 JSON and SHA-256 (`0061d661…`) for local autocomplete. Until it does, server resolution of `q` is already on v2.
