"""Founder 12-22 retired-feature cleanup: no hidden gamification rewards.

XP, levels, quests, challenges and the activity feed have no surface in the
app. ``gamification.REWARDS_AVAILABLE`` is a code constant (False); while it
is False no reward, quest, challenge-progress or activity row is written,
and stored rows are left untouched.
"""
from app.extensions import db
from app.models import Activity, DailyQuest, User, UserChallengeProgress, UserQuestProgress
from app.services import challenges, gamification
from tests.test_g4_cardio_sessions import post
from tests.test_mobile_workout_sessions_api import (  # noqa: F401  (fixtures)
    FIXED_DAY, FIXED_NOW, SESSIONS_PATH, as_mobile, owner, plan, sessions_enabled,
    workout_ref,
)


def test_the_switch_is_a_closed_code_constant():
    assert gamification.REWARDS_AVAILABLE is False


def test_reward_helpers_write_nothing_and_keep_stored_rows(app, owner):
    stored = db.session.get(User, owner.id)   # owner is a plain namespace
    stored.rank_points, stored.weekly_xp = 120, 30
    db.session.add(Activity(user_id=owner.id, activity_type="workout_completed", content="kept"))
    db.session.add(DailyQuest(title="Daily Login", points_reward=10, quest_type="login",
                              is_active=True))
    db.session.commit()
    assert gamification.award_xp(owner.id, 50) == 120
    gamification.log_activity(owner.id, "level_up", "x")
    assert gamification._claim_quest(owner.id, "login") is None
    challenges.record_event(owner.id, "xp_earned", 50)
    db.session.commit()
    user = db.session.get(User, owner.id)
    assert (user.rank_points, user.weekly_xp) == (120, 30)
    assert [a.content for a in Activity.query.filter_by(user_id=owner.id)] == ["kept"]
    assert UserQuestProgress.query.count() == 0
    assert UserChallengeProgress.query.count() == 0


def test_complete_workout_grants_no_xp_quest_or_activity(client, owner, as_mobile, workout_ref):
    db.session.add(DailyQuest(title="Workout", points_reward=25, quest_type="workout_logged",
                              is_active=True))
    db.session.commit()
    before = db.session.get(User, owner.id).rank_points or 0
    db.session.remove()
    headers = as_mobile(owner)
    result = post(client, f"{SESSIONS_PATH}/finish",
                  {**headers, "Idempotency-Key": f"finish:{FIXED_DAY}:{workout_ref}"},
                  when=FIXED_NOW, json={"workout_ref": workout_ref, "workout_date": FIXED_DAY})
    assert result.status_code == 200, result.json
    assert (db.session.get(User, owner.id).rank_points or 0) == before
    assert Activity.query.filter_by(user_id=owner.id).count() == 0
    assert UserQuestProgress.query.filter_by(user_id=owner.id).count() == 0
    assert UserChallengeProgress.query.filter_by(user_id=owner.id).count() == 0
