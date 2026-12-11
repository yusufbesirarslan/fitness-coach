"""C2 Coach Nutrition suite, re-run on a protected R6 actor under the reviewed
full-Coach profile (nutrition.plan grant, quote, Confirm/Cancel, stale and
revoked refusals, foreign ids, explicit undo)."""
from tests.r6_full_coach_profile_support import protected_full_coach_profile  # noqa: F401
from tests.test_adaptive_coach_c2_nutrition import *  # noqa: F401,F403
from tests.test_adaptive_coach_c2_nutrition import _pre_capability_suite  # noqa: F401
