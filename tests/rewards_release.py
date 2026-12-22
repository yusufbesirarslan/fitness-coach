"""Reward expectations that follow the configuration under test.

Founder 12-22: hidden XP and every other reward write are retired in the
release (``gamification.REWARDS_AVAILABLE = False``). Completion, session and
fence tests must prove their real invariants (exactly one claim, marker,
session terminalization, Pump Check) in that release configuration, not with
the dormant reward machinery switched back on. Their reward expectations
therefore go through :func:`reward`: the legacy value while rewards are
available, the retired value (no XP, no activity row) otherwise.
"""


def reward(value, retired=None):
    """``value`` while rewards are available, else ``retired``.

    ``retired`` defaults to the empty value of ``value``'s type: 0 for a
    number, an empty list for a list.
    """
    from app.services import gamification
    if gamification.REWARDS_AVAILABLE:
        return value
    if retired is not None:
        return retired
    return type(value)()
