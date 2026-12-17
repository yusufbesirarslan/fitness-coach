"""FD-5 projection of authorized completed workout checkpoints."""

from app.services.exercise_catalog import ExerciseIdentityInvalid, resolve_historical_exercise
from app.services.exercise_performance_history.models import ROW_EXCLUDED
from app.services.exercise_performance_history.queries import load_weekly_candidates
from app.services.exercise_performance_history.selection import classify, performed_sets
from app.timeutil import app_date_of

MAX_SESSIONS = 8
MAX_EXERCISES = 4
MAX_SETS = 5


def load(owner, saved_at):
    rows, scan_limit = load_weekly_candidates(owner, app_date_of(saved_at), saved_at)
    sessions = []
    sessions_truncated = scan_limit
    for row in rows:
        verdict = classify(row)
        if verdict.row_class == ROW_EXCLUDED or verdict.workout_date is None:
            continue
        if len(sessions) == MAX_SESSIONS:
            sessions_truncated = True
            break
        exercises = []
        exercises_truncated = False
        for entry in verdict.exercises:
            exercise_id = entry["exercise_id"]
            sets = performed_sets(verdict.exercises, exercise_id)
            if not sets:
                continue
            try:
                name = resolve_historical_exercise(exercise_id).canonical_name
            except ExerciseIdentityInvalid:
                continue
            if len(exercises) == MAX_EXERCISES:
                exercises_truncated = True
                break
            exercise = {
                "exercise": name,
                "sets": [{"weight_kg": item.weight_kg, "reps": item.reps}
                         for item in sets[:MAX_SETS]],
            }
            if len(sets) > MAX_SETS:
                exercise["sets_truncated"] = True
            exercises.append(exercise)
        session = {"day": verdict.workout_date.isoformat(), "exercises": exercises}
        if exercises_truncated:
            session["exercises_truncated"] = True
        sessions.append(session)
    result = {"sessions": sessions}
    if sessions_truncated:
        result["sessions_truncated"] = True
    return result


def compare_recorded_load(workouts):
    """Compare the heaviest recorded set at a matched rep count across two days."""
    by_exercise = {}
    for session in workouts["sessions"]:
        for exercise in session["exercises"]:
            for item in exercise["sets"]:
                if not item["reps"] or item["weight_kg"] is None:
                    continue
                key = (exercise["exercise"], item["reps"])
                loads = by_exercise.setdefault(key, {})
                date = session["day"]
                loads[date] = max(loads.get(date, 0), item["weight_kg"])
    for loads in by_exercise.values():
        days = sorted(loads, reverse=True)
        if len(days) >= 2:
            latest, previous = (loads[day] for day in days[:2])
            if latest > previous:
                return "higher"
            if latest < previous:
                return "lower"
            return "same"
    return None
