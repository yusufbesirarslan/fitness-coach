"""Bounded trajectories of recorded answers from full weekly check-ins."""

import math

from app.services.weekly_checkin.queries import WINDOW_WEEKS
from app.services.weekly_checkin.models import recorded_nutrition_adherence
from app.timeutil import app_date_of

_ORDER = {"no": 0, "partial": 1, "partly": 1, "yes": 2}


def recorded_weight(row):
    value = row.weight
    return value if value is not None and math.isfinite(value) and value > 0 else None


def _series(scale, points):
    direction = "insufficient"
    if len(points) > 1:
        values = [_ORDER.get(point["value"], point["value"]) for point in points]
        first, last = values[0], values[-1]
        if values == sorted(values):
            direction = "increasing" if first < last else "stable"
        elif values == sorted(values, reverse=True):
            direction = "decreasing"
        else:
            direction = "variable"
    return {"scale": scale, "points": points, "direction": direction}


def build(current, prior, metrics):
    readers = {**metrics, "weight_kg": recorded_weight}
    samples = {}
    for row in (*reversed(prior), current):
        day = app_date_of(row.created_at).isoformat()
        for metric, read in readers.items():
            value = read(row)
            if value is not None:
                samples.setdefault(metric, {}).setdefault(None, []).append(
                    {"day": day, "value": value})
        nutrition = recorded_nutrition_adherence(row)
        if nutrition.scale and (type(nutrition.value) is int or nutrition.value in _ORDER):
            samples.setdefault("nutrition_adherence", {}).setdefault(nutrition.scale, []).append(
                {"day": day, "value": nutrition.value})

    return {
        "window_weeks": WINDOW_WEEKS,
        "previous_check_in_day": app_date_of(prior[0].created_at).isoformat() if prior else None,
        "trends": {
            metric: [_series(scale, points) for scale, points in series.items()]
            for metric, series in samples.items()
        },
    }
