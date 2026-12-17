# FD-5 Weekly Check-in workout evidence

The existing review endpoint and outer contract version are unchanged. Use `?include_longitudinal=1` on the evaluation GET for the additive fields. A completed evaluation under the expanded grant can have an additive `workout_evidence` object alongside `longitudinal`. A v1 evaluation omits the new object. Its absence on an older evaluation does not change the current grant.

```json
{
  "version": 1,
  "status": "comparable_sets",
  "load_direction": "higher",
  "summary": "For one logged exercise, your latest comparable set used more weight at the same rep count.",
  "recommendations": [
    {
      "action": "compare_recorded_load",
      "text": "Compare the load at the same rep count on a lift you logged on two days. Keep the load steady if you cannot repeat the reps with good form."
    }
  ]
}
```

`status` is `comparable_sets`, `limited`, or `no_records`. `load_direction` is `higher`, `lower`, `same`, or null. The localized summary and action text follow the evaluation's `language`. `recommendations` may be empty. Action IDs are `compare_recorded_load` and `record_working_set`. Action text also stays in the existing `next_week_actions` list for older clients. Clients displaying both lists can avoid showing the identical action text twice.

WS-A selects `coach_weekly_review_workouts` from the effective grant and switch using `ai_consent.begin_selected_operation(owner, "coach_weekly_review", recipient, model)` at capture. Worker checks use `ai_launch.select_operation_feature(owner, "coach_weekly_review")`. The binding is `coach.weekly_checkin_review` at `d1-pd6-weekly-checkin-review-v2`. The route is Bedrock EU Sonnet 5.5. See WS-C record 43 §10 for the final EN and TR pins. WS-B can show the workout disclosure note using the effective v2 grant and can show the non-forcing offer from `upgrade_disclosures`.

The provider receives up to eight completed sessions within 84 Istanbul dates, as of the check-in timestamp. The projection includes at most four exercises per session and five performed sets per exercise. The provider receives recorded dates, canonical names, repetitions and weight. The response contains only the localized assessment and directions. WS-C's W-9 confirmation excludes scheduled counts, so mobile does not display a completed or missed count from this evaluation.
