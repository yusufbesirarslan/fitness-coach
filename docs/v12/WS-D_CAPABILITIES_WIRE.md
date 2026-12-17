# V1.2 Nutrition capability signal: mobile wire contract

`GET /api/v1/nutrition/capabilities` with the ordinary mobile bearer. No query, no body.

```json
{"contract_version": 1, "capabilities": ["food_portion_edit", "food_portion_gram", "menu_acquisition_v2"]}
```

| Name | When listed, the server accepts | Not listed: send |
|---|---|---|
| `food_portion_gram` | `portion` on `POST /api/v1/nutrition/logs` ([portions](WS-D_FOOD_PORTIONS_WIRE.md)) | The 101127 body, without `portion` |
| `food_portion_edit` | `{"operation":"set_portion",...}` on `PATCH /api/v1/nutrition/logs/<entry_token>` | `set_slot` only |
| `menu_acquisition_v2` | `acquisition_version: 2` on `POST /api/v1/nutrition/menu/analyze` ([menu](WS-D_QR_MENU_V2_WIRE.md)) | `{"url": ...}` only |

**Client rules**

- 404 (an older backend), any other failure, or a malformed body means no capability. Send the 101127 wire.
- Ignore unknown names. The list is sorted; do not depend on its order.
- The answer does not depend on the account or the locale. One successful read per app session is enough. Do not cache a failure: the route has the same sign-in and health-consent gate as the rest of Nutrition, so a read made before consent returns 403.
- Keep the existing error mapping. After a backend rollback a cached name can be out of date, and the older server then answers 400.

**What a name means**

- A name is listed only when the route's own request parser accepts the member and the server release gate is open: `FITX_FOOD_SEARCH_ENABLED` and the provider persistence permission for portions, the published QR disclosure for the menu.
- It is not an authorization. Consent, eligibility, allowance and provider checks still run on every request, with their existing errors.
- `food_portion_gram` does not mean that every food converts. Offer grams only for a serving whose `metric_mass` is not null.
- `menu_acquisition_v2` covers public web text. It says nothing about PDF or image menus, which stay closed.

No existing response changes, so build 101127 is unaffected. The food-locale header needs no capability: an older backend ignores it.

Fixtures: [`tests/fixtures/v12/nutrition_capabilities.json`](../../tests/fixtures/v12/nutrition_capabilities.json). They are the same in every locale.
