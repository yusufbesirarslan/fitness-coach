# Pump Check comparison handoff

WS-B can offer an owner-history picker using the existing Pump Check history IDs and capture dates. With a confirmed baseline, V1.2 can send multipart `compare_with=<baseline Pump Check ID>` on creation, or POST the following to `/api/v1/pump-check-comparisons` for two saved photos, with its own Idempotency-Key.

```json
{"baseline_pump_check_id":"AAAAAAAAAAAAAAAAAAAAAAAA","current_pump_check_id":"BBBBBBBBBBBBBBBBBBBBBBBB"}
```

The standalone response contains `pump_check_comparison`. A follow-up initiated from creation adds `comparison` alongside `pump_check`. The follow-up may return `{"status":"unavailable","code":"AI_CONSENT_DISCLOSURE_UNAVAILABLE"}` while closed. An admitted follow-up returns `{"status":"completed","result":{...}}` when complete. The result adds `baseline_captured_at` and `current_captured_at` as UTC timestamps, alongside the existing comparison IDs, status, comparability and analysis. An analyzing result can be fetched by comparison ID. Omission of `compare_with` keeps the single-photo response and command fingerprint. The follow-up has a separate ledger from capture. Use the standalone request with its own key to confirm a different pair.

## WS-A and WS-C integration

W8-1/2/3/7/9 use `vision_comparison`, `pump_check.comparison`, and `v12-pump-check-comparison-v1`. Register the exact approved EN/TR text and hashes, categories and Bedrock model in the disclosure policy. The operation opens only when WS-A publishes the purpose and maps the standalone POST to `vision_comparison` in native admission. Keep the existing closed-endpoint guard and absent native mapping through founder approval. The comparison route takes the health processing scope, checks cohort and the comparison grant, opens independent D1 authority and fences finalization. Source-photo, account and health erasure retain the existing lifecycle paths. The commercial allowance extension still needs its configured policy disposition.

Mobile activation needs the contextual consent sheet, a confirmed baseline ID and date, and the 101127 disclosure visibility check. Consent at capture time and a minimum interval are unnecessary.
