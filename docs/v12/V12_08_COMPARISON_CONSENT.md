# V12-08 Pump Check comparison consent foundation (WS-A: W8-1, W8-2 registry, W8-9)

Source: WS-C 41_ (V12_08 disposition, W8 table), as amended by 42_ (the FD-4 goal), with the pins in 47_. This is a draft branch on #615. It contains no migration, no flag, no wire change and no activation.

## Registered (W8-1)
- `ai_consent.POLICIES["v12-pump-check-comparison-v1"]`:
  - purpose `pump_check.comparison`, a separate purpose (`pump_check.analysis` is not re-versioned, so nobody is re-prompted);
  - categories `fitness_image`, `fitness_context`, `personal_free_text`, `fitness_preferences`;
  - recipients: the same Bedrock pair as Pump Check analysis;
  - text sha256 EN `f69c69eb…cc` and TR `d51c4771…7d`, the `42_texts` files byte for byte.
- `BINDINGS["vision_comparison"] = ("pump_check.comparison", <same four categories>)`. It is in `NATIVE_OPERATION_FEATURES`, so it is admitted only under an original logical-operation authority.

## Still closed (FD-1, founder)
- The purpose is not in `LAUNCH_VERSIONS`. As a result:
  - `available_disclosures()` never lists it;
  - `_offered_policy` returns None;
  - `mutate` refuses a grant with 403 `AI_CONSENT_DISCLOSURE_UNAVAILABLE`.
- `mobile_api.create_pump_check_comparison` stays in `_CLOSED_ENDPOINTS`, and `ai_launch.NATIVE_ENDPOINTS` has no mapping for it.

## W8-2 (registry side) and W8-3
- An analysis grant never authorizes `vision_comparison`, and a comparison grant never authorizes `vision` or `vision_goal`. Both cases fail with `AI_CONSENT_REQUIRED`.
- The route gate (health processing scope, then cohort, then the comparison grant, then the independent operation, then the finalize fence, with a typed 403) is WS-E #609 `compare_confirmed`. The end-to-end W8-2 dispatch test belongs in the combined tree with #609.

## W8-9 grouping and 101127
- `DISCLOSURE_GROUPS` `visual_progress` = (`pump_check.analysis`, `pump_check.comparison`). This is presentation only, and the projection shows only offered purposes.
- 101127 rendering (WS-B source check of 57df5628): `AiConsentDto.decode` skips any purpose it does not know, ignores extra scope keys, and never reads `disclosure_groups`. Onboarding and Settings render a static list of known purposes.
- So 101127 never shows comparison, even after activation. It also cannot grant or withdraw it. Whether activation waits for V1.2 to be the served build is part of the founder's FD-1 decision.

## Activation, not in this branch
1. Founder FD-1.
2. Publish Privacy §5/§10 and the landing-page edits (41_).
3. `LAUNCH_VERSIONS["pump_check.comparison"] = "v12-pump-check-comparison-v1"`.
4. Map `mobile_api.create_pump_check_comparison` to `vision_comparison` in `ai_launch.NATIVE_ENDPOINTS`, and remove it from `_CLOSED_ENDPOINTS`.
5. Merge WS-E #609 in the same release, along with WS-B W8-10.

## WS-E W8-2 evidence and open FD-1 point (2026-12-18)
- WS-E ran #620 `0ff1c1b2` + #609 `5fede3be` in a scratch tree, against the real route and admission. With only a `pump_check.analysis` grant, `POST /api/v1/pump-check-comparisons` was refused in three configurations:
  - as shipped: 403 `AI_CONSENT_DISCLOSURE_UNAVAILABLE`;
  - with the native mapping added: 403 `AI_CONSENT_DISCLOSURE_UNAVAILABLE`;
  - with the mapping plus `LAUNCH_VERSIONS`: 403 `AI_CONSENT_REQUIRED`.

  The provider was never called. 360 unit tests and 35 PG tests passed on that tree.
- **Superseded (#609 `b2f6d572`):** this point said #609 sends no goal, so `fitness_preferences` was disclosed but unused. That is no longer true. #609 `7b247e63` adds the saved fitness goal to the comparison under G-1..G-5 (record 42, W8-5 amended). That is option (a) of the two options this section listed. Commits `89109463`..`b2f6d572` refuse results that name the saved goal or claim a target. `fitness_preferences` is therefore used, and `v12-pump-check-comparison-v1` keeps its four categories. Its text, hashes and pins are unchanged.
- **Still open: FD-1 itself.** Activation, `LAUNCH_VERSIONS` and the 101127 question above remain the founder's decision. This note records only what the code does. It does not claim that FD-1 or option (a) is approved.
