# Pump Check comparison handoff

WS-B can offer an owner-history picker using the existing Pump Check history IDs and capture dates. With a confirmed baseline, V1.2 can send multipart `compare_with=<baseline Pump Check ID>` on creation, or POST the following to `/api/v1/pump-check-comparisons` for two saved photos, with its own Idempotency-Key.

```json
{"baseline_pump_check_id":"AAAAAAAAAAAAAAAAAAAAAAAA","current_pump_check_id":"BBBBBBBBBBBBBBBBBBBBBBBB"}
```

The standalone response contains `pump_check_comparison`. Creation adds `comparison` alongside `pump_check` when the client supplied `compare_with`. While closed, it returns `{"status":"unavailable","code":"AI_CONSENT_DISCLOSURE_UNAVAILABLE"}`. After registration, it returns `status: "selection_received"` and both IDs. WS-B submits those IDs to the standalone endpoint using its own key and handles any contextual permission response there. This keeps capture and comparison publication under their respective authorities. Request `?include_dates=1` on comparison POST or GET to receive `baseline_captured_at` and `current_captured_at` in UTC alongside the existing result. An invalid or identical baseline returns `INVALID_PUMP_CHECK_COMPARISON` in the preview and the valid single-photo submission is still saved. An analyzing result can be fetched by comparison ID. Omission of `compare_with` keeps the single-photo response and command fingerprint. To confirm a different pair, submit a new standalone request with its own key.

## Saved fitness goal (WS-C 42, G-1 to G-5)

There is no request field for the goal. The server reads the saved goal at dispatch and adds one closed token (`build_muscle` or `lose_weight`) to the provider context. It does so only under a live `vision_comparison` operation whose disclosure is `v12-pump-check-comparison-v1` with all four approved categories, `fitness_preferences` included. No other profile value is sent, target weight included.

- With no saved or recognised goal, or under a disclosure without `fitness_preferences`, the same comparison runs without it.
- Request `?include_personalized=1` on comparison POST or GET to receive `context_used: ["goal"]` beside the other comparison members when the goal was sent. Absent means not used. Never derive it from the grant or the profile.
- The goal value is never stored, returned or logged. A completed pair keeps its result when the goal changes later, so a result note must not name a goal.
- Ignore unknown entries in the list. Without the opt-in the response is unchanged.
- Claims of progress toward a goal are refused, like weight, body-fat and muscle-gain claims.
- When a goal was sent, a result that names it is refused, whether it gives the token in any spelling (a JSON escape included) or the EN/TR phrasing (build muscle, lose weight, kas kazanma, kilo verme). The check runs on the parsed text, so no goal can be stored in the result prose.

This does not approve FD-1. The comparison stays closed until its disclosure is published and the purpose is launched.

## WS-A and WS-C integration

W8-1/2/3/7/9 use `vision_comparison`, `pump_check.comparison`, and `v12-pump-check-comparison-v1`. Register the exact approved EN/TR text and hashes, categories and Bedrock model in the disclosure policy. The operation opens only when WS-A publishes the purpose and maps the standalone POST to `vision_comparison` in native admission. Keep the existing closed-endpoint guard and absent native mapping through founder approval. The comparison route takes the health processing scope, checks cohort and the comparison grant, opens independent D1 authority and fences finalization. Source-photo, account and health erasure retain the existing lifecycle paths. The commercial allowance extension still needs its configured policy disposition.

Mobile activation needs the contextual consent sheet, a confirmed baseline ID and date, and the 101127 disclosure visibility check. Consent at capture time and a minimum interval are unnecessary.
