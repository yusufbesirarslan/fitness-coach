"""B2 native Confirm/Cancel suite, re-run on a protected R6 actor under the
reviewed full-Coach profile (confirm once, cancel + stale 409, replay, wrong
owner, superseded, withdrawn permission, missing authority/capability)."""
from tests.r6_full_coach_profile_support import protected_full_coach_profile  # noqa: F401
from tests.test_adaptive_coach_b2 import *  # noqa: F401,F403
from tests.test_adaptive_coach_b2 import _pre_capability_suite  # noqa: F401
