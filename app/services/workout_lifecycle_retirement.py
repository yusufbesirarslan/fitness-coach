"""Retired native workout lifecycle routes (founder C4 Option B, 2026-12-23).

1.2.0 has exactly one way to record a workout: Complete Workout,
``POST /api/v1/training/workout-sessions/finish``, with optional logged sets.
The older native lifecycle (start a session, read the current or a referenced
session, resume, checkpoint, abandon, and the session-based
``<ref>/complete`` with its optional photo) has no caller in the 1.2.0 app and
is retired here:

* ``LIFECYCLE_ROUTES_AVAILABLE`` is a code constant. No environment variable,
  config key, flag, account property or request can open it.
* While it is False, every route in ``RETIRED_ENDPOINTS`` answers the same 404
  envelope as a switched-off session surface, BEFORE the authentication gate,
  health consent, eligibility, route throttles, body parsing or any product
  read or write. (The app-wide default limiter may still key the request.)
* Nothing else changes. The shared ``FITX_WORKOUT_SESSIONS_ENABLED`` switch,
  ``/finish``, the execution-capabilities read, Training Insight, Exercise
  History, Pump Check, Coach, account deletion, legacy-session reconciliation
  and every stored row stay as they are.

The service-layer commands stay in ``app.services.mobile_workout_sessions``:
reconciliation, history and the tests that seed legacy state use them, but no
route reaches them while the routes are retired (pinned by
``tests/test_c4_workout_lifecycle_retirement.py``).

Test hazard: suites that qualify the retired routes themselves opt in with
the test-only ``workout_lifecycle_reopened`` marker (``tests/conftest.py``).
Every other test runs against the shipped default.
"""

LIFECYCLE_ROUTES_AVAILABLE = False

RETIRED_ENDPOINTS = frozenset({
    "mobile_api.start_workout_session",
    "mobile_api.current_workout_session",
    "mobile_api.read_workout_session",
    "mobile_api.resume_workout_session",
    "mobile_api.checkpoint_workout_session",
    "mobile_api.abandon_workout_session",
    "mobile_api.complete_workout_session",
})


def available() -> bool:
    """True only when the code constant is exactly ``True``."""
    return LIFECYCLE_ROUTES_AVAILABLE is True
