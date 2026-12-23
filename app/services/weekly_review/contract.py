"""V1 provider-selected evidence and actions rendered as localized plain text."""
import json

from .workouts import compare_recorded_load

VERSION = 1
MAX_OUTPUT_TOKENS = 520
INSTRUCTIONS = (
    "Select a short weekly fitness review using only the supplied data. Return one JSON object "
    "with exactly language, summary, changes, and next_week_actions. Copy the language tag. "
    "Summary is an array with one or two distinct keys from evidence.recorded, ordered by "
    "what matters most for the upcoming week. Changes is an array of zero to three distinct "
    "keys from evidence.changes. Include only meaningful changes. Next_week_actions is an "
    "array of one or two distinct keys from suggested_actions, in priority order. Prioritize "
    "concrete, sustainable habits relevant to the current evidence and longitudinal trends. Use only supplied keys. "
    "No explanatory prose, additional keys, plans or diagnoses."
)

WORKOUT_INSTRUCTIONS = (
    " Use completed workout records only. An empty or partial history gives no evidence "
    "of missed sessions. When comparable logged sets support it, prioritize checking how "
    "load changes at the same rep count before recommending another increase."
)

_LABELS = {
    "en": {
        "weight_kg": "Weight",
        "training_intensity": "Training intensity",
        "fatigue": "Fatigue",
        "sleep_quality": "Sleep quality",
        "nutrition_adherence": "Nutrition adherence",
        "progressive_overload": "Progressive overload",
    },
    "tr": {
        "weight_kg": "Kilo",
        "training_intensity": "Antrenman yoğunluğu",
        "fatigue": "Yorgunluk",
        "sleep_quality": "Uyku kalitesi",
        "nutrition_adherence": "Beslenme planına uyum",
        "progressive_overload": "Kademeli yük artışı",
    },
}
_VALUES = {
    "en": {"yes": "Yes", "partly": "Partly", "partial": "Partial", "no": "No",
           "not_applicable": "Not applicable"},
    "tr": {"yes": "Evet", "partly": "Kısmen", "partial": "Kısmen", "no": "Hayır",
           "not_applicable": "Uygulanamaz"},
}
_ACTIONS = {
    "bedtime": ("Choose a regular bedtime you can keep on most days.",
                "Çoğu gün sürdürebileceğin düzenli bir uyku saati seç."),
    "recovery": ("Pick a day for lighter activity and check how rested you feel afterward.",
                 "Daha hafif hareket edeceğin bir gün seç ve sonrasında ne kadar dinlenmiş hissettiğine bak."),
    "training_log": ("Record the sets and reps in one workout to give yourself a point of comparison.",
                     "Karşılaştırma yapabilmek için bir antrenmandaki setleri ve tekrarları kaydet."),
    "nutrition_routine": ("Choose one meal you can plan ahead on a busy day.",
                          "Yoğun bir günde önceden planlayabileceğin bir öğün seç."),
    "weigh_in_routine": ("If you track weight again, use similar conditions and look at the longer trend.",
                         "Tekrar tartılırsan benzer koşulları seç ve uzun vadeli değişime bak."),
}
_ACTIONS.update({
    "sleep_wind_down": ("Set a reminder to start winding down before your planned bedtime.",
                        "Planladığın uyku saatinden önce gevşemeye başlamak için hatırlatıcı kur."),
    "repeat_working_load": ("Repeat the load on one lift and record whether you can match the reps.",
                            "Bir harekette aynı ağırlığı kullan ve tekrar sayısını koruyup koruyamadığını kaydet."),
    "plan_backup_meal": ("Pick one backup meal for the day when your routine is hardest to follow.",
                         "Düzenine uymanın en zor olduğu gün için bir yedek öğün seç."),
})

_WORKOUT_ACTIONS = {
    "compare_recorded_load": (
        "Compare the load at the same rep count on a lift you logged on two days. "
        "Keep the load steady if you cannot repeat the reps with good form.",
        "İki farklı günde kaydettiğin bir harekette aynı tekrar sayısında kullandığın "
        "ağırlığı karşılaştır. Tekrarları düzgün formla tamamlayamıyorsan ağırlığı sabit tut.",
    ),
    "record_working_set": (
        "Pick one exercise you logged and record its working weight and reps again on your next session.",
        "Kaydettiğin bir hareketi seç ve bir sonraki antrenmanda çalışma ağırlığını ve tekrar sayısını yeniden kaydet.",
    ),
}
_ACTIONS.update(_WORKOUT_ACTIONS)

_ACTION_METRICS = {
    "compare_recorded_load": ("progressive_overload", "training_intensity"),
    "record_working_set": ("progressive_overload", "training_intensity"),
    "bedtime": ("sleep_quality",),
    "sleep_wind_down": ("sleep_quality",),
    "recovery": ("fatigue", "training_intensity"),
    "training_log": ("progressive_overload", "training_intensity"),
    "repeat_working_load": ("progressive_overload",),
    "nutrition_routine": ("nutrition_adherence",),
    "plan_backup_meal": ("nutrition_adherence",),
    "weigh_in_routine": ("weight_kg",),
}



class InvalidReview(ValueError):
    """The provider returned an unusable review."""


def suggested_actions(evidence):
    recorded = evidence["recorded"]
    actions = {"bedtime": _ACTIONS["bedtime"][0], "training_log": _ACTIONS["training_log"][0]}
    if recorded.get("fatigue", 0) >= 3 or recorded.get("training_intensity", 0) >= 4:
        actions["recovery"] = _ACTIONS["recovery"][0]
    if recorded.get("nutrition_adherence", {}).get("value") not in (None, "not_applicable"):
        actions["nutrition_routine"] = _ACTIONS["nutrition_routine"][0]
    if "weight_kg" in recorded:
        actions["weigh_in_routine"] = _ACTIONS["weigh_in_routine"][0]
    workout_action = _workout_action(evidence.get("workouts"))
    if workout_action is not None:
        actions[workout_action] = _WORKOUT_ACTIONS[workout_action][0]
    if "longitudinal" not in evidence:
        return actions
    trajectories = evidence["longitudinal"]["trends"]
    if recorded.get("sleep_quality", 5) <= 2 or _direction(trajectories, "sleep_quality") == "decreasing":
        actions["sleep_wind_down"] = _ACTIONS["sleep_wind_down"][0]
    if recorded.get("progressive_overload") in ("no", "partial"):
        actions["repeat_working_load"] = _ACTIONS["repeat_working_load"][0]
    adherence = recorded.get("nutrition_adherence", {}).get("value")
    if adherence in ("no", "partly", 1, 2):
        actions["plan_backup_meal"] = _ACTIONS["plan_backup_meal"][0]
    return actions


def provider_evidence(evidence):
    """The evidence the provider sees: trajectories as directions only.

    The model selects keys; it never renders a trajectory point, so it gets
    each series' scale, direction and point count. The full points stay in
    ``evidence`` for ``validate``, which renders the stored ``longitudinal``
    member deterministically. Sending every point pushed a full 12-week
    window past the ``coach_weekly_review`` input budget, so the review was
    refused before dispatch.
    """
    if "longitudinal" not in evidence:
        return evidence
    longitudinal = evidence["longitudinal"]
    return {**evidence, "longitudinal": {
        "window_weeks": longitudinal["window_weeks"],
        "previous_check_in_day": longitudinal["previous_check_in_day"],
        "trends": {
            metric: [{"scale": item["scale"], "direction": item["direction"],
                      "count": len(item["points"])} for item in series]
            for metric, series in longitudinal["trends"].items()
        },
    }}


LONGITUDINAL_FIELD = "longitudinal"


def legacy_projection(value):
    """The evaluation exactly as build 101127 parses it (``_hasKeys``)."""
    if not isinstance(value, dict):
        return value
    return {key: item for key, item in value.items()
            if key not in {LONGITUDINAL_FIELD, "workout_evidence"}}


def _workout_action(workouts):
    if workouts is None or not any(item["exercises"] for item in workouts["sessions"]):
        return None
    if compare_recorded_load(workouts) is not None:
        return "compare_recorded_load"
    return "record_working_set"


def _workout_response(workouts, actions, translation):
    direction = compare_recorded_load(workouts)
    if direction is not None:
        status = "comparable_sets"
        messages = {
            "higher": ("For one logged exercise, your latest comparable set used more weight at the same rep count.",
                       "Kaydettiğin bir harekette son karşılaştırılabilir sette aynı tekrar sayısında daha fazla ağırlık kullandın."),
            "lower": ("For one logged exercise, your latest comparable set used less weight at the same rep count.",
                      "Kaydettiğin bir harekette son karşılaştırılabilir sette aynı tekrar sayısında daha az ağırlık kullandın."),
            "same": ("For one logged exercise, your comparable sets used the same weight at the same rep count.",
                     "Kaydettiğin bir harekette karşılaştırılabilir setlerde aynı tekrar sayısında aynı ağırlığı kullandın."),
        }[direction]
    elif workouts["sessions"]:
        status = "limited"
        messages = ("Completed workouts were recorded. Comparable set data is limited.",
                    "Tamamlanan antrenmanlar kaydedildi. Karşılaştırılabilir set verisi sınırlı.")
    else:
        status = "no_records"
        messages = ("No completed workouts were available in the review window.",
                    "Değerlendirme döneminde tamamlanmış antrenman kaydı bulunamadı.")
    return {"version": 1, "status": status, "load_direction": direction,
            "summary": messages[translation],
            "recommendations": [
                {"action": action, "text": _WORKOUT_ACTIONS[action][translation]}
                for action in actions if action in _WORKOUT_ACTIONS
            ]}


def _direction(trajectories, metric):
    series = trajectories.get(metric)
    return series[0]["direction"] if series else None


def _object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise InvalidReview()
        result[key] = value
    return result


def _selection(value, allowed, min_count, max_count):
    if not isinstance(value, list) or not min_count <= len(value) <= max_count:
        raise InvalidReview()
    seen = set()
    for key in value:
        if not isinstance(key, str) or key not in allowed or key in seen:
            raise InvalidReview()
        seen.add(key)
    return value


def _display(language, value, metric):
    if isinstance(value, dict):
        return _display(language, value["value"], metric)
    if isinstance(value, str):
        return _VALUES[language][value]
    if metric == "weight_kg":
        number = f"{value:.2f}".rstrip("0").rstrip(".")
        if language == "tr":
            number = number.replace(".", ",")
        return f"{number} kg"
    return f"{value}/5"


def _observed(language, evidence, metric):
    label = _LABELS[language][metric]
    value = _display(language, evidence["recorded"][metric], metric)
    # One short summary can highlight two observations without inventing a
    # narrative about causes, risk, or comparable history.
    return f"{label}: {value}"


def _change(language, evidence, metric):
    label = _LABELS[language][metric]
    change = evidence["changes"][metric]
    if metric == "weight_kg":
        delta = change["delta"]
        amount = _display(language, abs(delta), metric)
        sign = "+" if delta > 0 else "−"
        suffix = {"en": "since the previous recorded day", "tr": "önceki kayıt gününe göre"}
        return f"{label}: {sign}{amount} ({suffix[language]})"
    before = _display(language, change["before"], metric)
    after = _display(language, change["after"], metric)
    return f"{label}: {before} → {after}"


def validate(raw, language, evidence):
    if not isinstance(raw, str) or len(raw) > 2048:
        raise InvalidReview()
    try:
        value = json.loads(raw, object_pairs_hook=_object)
    except (ValueError, RecursionError):
        raise InvalidReview() from None
    if (not isinstance(value, dict)
            or set(value) != {"language", "summary", "changes", "next_week_actions"}
            or language not in _LABELS or value["language"] != language):
        raise InvalidReview()
    summary = _selection(value["summary"], evidence["recorded"], 1, 2)
    changes = _selection(value["changes"], evidence["changes"], 0, 3)
    actions = _selection(value["next_week_actions"], suggested_actions(evidence), 1, 2)
    translation = 1 if language == "tr" else 0
    result = {
        "language": language,
        "summary": ". ".join(_observed(language, evidence, metric) for metric in summary) + ".",
        "changes": [_change(language, evidence, metric) for metric in changes],
        "next_week_actions": [_ACTIONS[action][translation] for action in actions],
    }

    if "longitudinal" in evidence:
        longitudinal = evidence["longitudinal"]
        result["longitudinal"] = {
            "version": 1,
            **longitudinal,
            "recommendations": [
                {"action": action, "text": _ACTIONS[action][translation],
                 "metrics": [metric for metric in _ACTION_METRICS[action]
                             if metric in longitudinal["trends"] and metric in evidence["recorded"]]}
                for action in actions
                if any(metric in longitudinal["trends"] and metric in evidence["recorded"]
                       for metric in _ACTION_METRICS[action])
            ],
        }
    if "workouts" in evidence:
        result["workout_evidence"] = _workout_response(evidence["workouts"], actions, translation)
    return result
