"""Native Coach lifecycle suite (real routes, pipeline, scripted Bedrock tool
loop, proposal store, confirmation executor), re-run on a protected R6 actor
under the reviewed full-Coach profile: propose -> Confirm/Cancel -> undo via
Coach conversation -> replay, for Training and Nutrition."""
from tests.r6_full_coach_profile_support import protected_full_coach_profile  # noqa: F401
from tests.test_coach_lifecycle_context import *  # noqa: F401,F403
