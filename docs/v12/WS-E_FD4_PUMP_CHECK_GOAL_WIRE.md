# FD-4 Pump Check goal

Pump Check keeps the request and response shapes from V12-07. Clients continue to send the image, body region, setting and optional description. Use `?include_personalized=1` on create or detail requests to receive `personalized_analysis`. Build 101127 omits the query parameter and receives the exact legacy object. There is no request or response field for the profile goal. An analysis under v1 or an absent stored goal has no goal in its provider context.

WS-A selects the server feature at the existing Pump Check admission and at operation capture from the effective grant. Allowance capture uses the atomic `ai_consent.begin_selected_operation(owner, "vision", recipient, model)` interface. The projection rechecks through `ai_launch.select_operation_feature(owner, "vision")`. The only expanded operation is `vision_goal`, part of `pump_check.analysis` at `v12-pump-check-analysis-v2`, with the added `fitness_preferences` category. If the selector is absent, admission remains on the legacy scope. Record 43 requires an active version-specific switch before selecting v2. The projection rechecks that decision before reading or sending the stored goal.

WS-B can show the goal disclosure note from record 42 using the effective v2 grant. Use `upgrade_disclosures` for the offer and the shown locale/digest for acceptance. Dismissing the offer creates no request and the existing analysis still works.

| Fixture | Mobile behavior |
| --- | --- |
| Switch off, v1 grant | Existing Pump Check flow and schema |
| Switch on, v1 grant, v2 offer available | Existing flow plus optional v2 offer |
| Selected v2 grant, goal absent | Existing flow and the v2 disclosure note |
| Selected v2 grant, goal present | Existing schema with goal-informed coaching and the v2 disclosure note |
