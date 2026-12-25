"""The server asks its own save question for a meal staged in this turn.

The model's prose may contain a save question, a false claim or nothing at
all; the user always gets exactly one question, it names the staged food and
weight, and only the next "yes"/"evet" saves it.

    python -m pytest tests/test_coach_meal_save_question.py -v
"""
import json

import pytest

from app.i18n import t
from app.models import MealLog, PendingAction
from app.services import ai_coach, fatsecret_boundary
from app.services.coach_memory_provenance import DisplayOnlyReply, display_kind
from tests.test_ai_coach import _ScriptedLLM, _llm_msg, _tool_call
from tests.test_ai_stream import (  # noqa: F401
    _FakeStream, _RaisingStream, _collect, _final, _text_block, _tool_use_block, bedrock_on,
)

pytestmark = pytest.mark.usefixtures("synthetic_ai_layer")

STAGE = "fetch_nutrition_and_stage_log"
QUESTION = {
    "en": ("Save this to your diary? mango, 150 g, about 90 kcal (AI estimate). "
           "Reply yes to save or no to cancel."),
    "tr": ("Bunu günlüğüne kaydedeyim mi? Mango (taze), 150 g, yaklaşık 90 kcal "
           "(yapay zekâ tahmini). Kaydetmek için evet, vazgeçmek için hayır yaz."),
}
ASSUMED = {
    "en": "I couldn't find a weight in grams or kilograms, so these values are for 100 g.",
    "tr": "Gram veya kilogram olarak bir miktar bulamadım; bu değerler 100 g için.",
}
NAME = {"en": "mango", "tr": "Mango (taze)"}
ASK = {"en": "I just ate 150 g of mango. Can you log it?",
       "tr": "150 g mango yedim, kaydeder misin?"}
YES = {"en": "yes", "tr": "evet"}
NO = {"en": "no", "tr": "hayır"}

FACTS = {"en": "150 g mango is about 90 kcal, with 1.2 g protein, 22 g carbs and 0.6 g fat.",
         "tr": "150 g mango yaklaşık 90 kcal: 1,2 g protein, 22 g karbonhidrat, 0,6 g yağ."}
ADVICE = {
    "en": ["", " It is a good snack after a workout.", " You could add some yogurt for protein.",
           " It is rich in vitamin C."],
    "tr": ["", " Antrenman sonrası iyi bir atıştırmalık.", " Protein için yanına yoğurt ekleyebilirsin.",
           " Meyve suyu yerine iyi bir seçim.", " C vitamini açısından zengin."],
}
OWN_QUESTIONS = {
    "en": ["Shall I log it?", "Can I log this for you?", "Would you like me to log it?",
           "Do you want me to save it to your diary?", "Would you like me to add it to your diary?",
           "Want me to log it?", "Should I save this meal?", "Please confirm and I will log it.",
           "Reply yes to log this meal.", "If you'd like, I can log it for you.",
           "Say “yes” and I’ll save it.", "**Shall I log it?**"],
    "tr": ["Günlüğüne kaydedeyim mi?", "Günlüğüne ekleyeyim mi?", "Kaydetmemi ister misin?",
           "Günlüğüne eklememi ister misin?", "Onaylıyor musun?",
           "Onaylarsan öğünü günlüğüne kaydederim.", "İstersen günlüğüne kaydedebilirim.",
           "Kaydetmem için \"evet\" yaz.", "**Kaydedeyim mi?**"],
}
FALSE_CLAIMS = {
    "en": ["I've logged it.", "I've added it to your diary.", "It has been saved.", "Logged!",
           "It's now in your diary.", "This meal was added to your diary.", "I’ve just saved this meal."],
    "tr": ["Günlüğüne kaydettim.", "Günlüğüne ekledim.", "Öğünün kaydedildi.", "Kaydedildi!"],
}
OWN_CASES = [(lang, advice, own) for lang in ("en", "tr")
             for advice in ADVICE[lang] for own in OWN_QUESTIONS[lang]]


@pytest.fixture(autouse=True)
def _meal_tool(monkeypatch):
    monkeypatch.setattr(ai_coach, "BEDROCK_ENABLED", False)
    monkeypatch.setattr(ai_coach, "_qualified_composite_tool", lambda user_id, name: True)
    monkeypatch.setattr(fatsecret_boundary, "independent_food_search", lambda query: [
        {"name": "Mango (taze)", "food_id": "1",
         "per_100g": {"calories": 60.0, "protein": 0.8, "carbs": 15.0, "fat": 0.4}}])


def _stage_call(query="150 g mango"):
    return _llm_msg(tool_calls=[_tool_call(STAGE, json.dumps({"food_query": query}))])


def _turn(app, monkeypatch, user, message, language, *replies):
    llm = _ScriptedLLM(list(replies))
    monkeypatch.setattr(ai_coach, "openai_client", llm)
    with app.test_request_context("/ask", method="POST"):
        reply = ai_coach._run_coach_conversation(
            user.id, message, "", client_history=[], language=language)
    return reply, llm


def _meals(user):
    return MealLog.query.filter_by(user_id=user.id).count()


def _waiting(user):
    return PendingAction.query.filter_by(user_id=user.id, action_type="log_meal").count()


def _nothing_copies(language):
    return [t(key, locale=language) for key in (
        "coach.confirm.nothing_changed", "coach.nutrition.nothing_changed",
        "coach.confirm.no_plan_change", "coach.nutrition.no_plan_change",
        "coach.confirm.no_plan_proposal", "coach.nutrition.no_proposal")]


@pytest.mark.parametrize("language, advice, own", OWN_CASES)
def test_the_user_sees_one_save_question_and_yes_saves_once(
        app, auth_user, monkeypatch, language, advice, own):
    reply, _ = _turn(app, monkeypatch, auth_user, ASK[language], language,
                     _stage_call(), _llm_msg(f"{FACTS[language]}{advice} {own}"))

    assert reply == f"{FACTS[language]}{advice}\n\n{QUESTION[language]}"
    assert (_meals(auth_user), _waiting(auth_user)) == (0, 1)

    answer, llm = _turn(app, monkeypatch, auth_user, YES[language], language)
    assert llm.calls == [] and NAME[language] in answer
    assert (_meals(auth_user), _waiting(auth_user)) == (1, 0)

    _turn(app, monkeypatch, auth_user, YES[language], language, _llm_msg("ok"))
    assert _meals(auth_user) == 1


@pytest.mark.parametrize("language", ["en", "tr"])
def test_the_question_is_added_when_the_model_wrote_none(
        app, auth_user, monkeypatch, language):
    reply, _ = _turn(app, monkeypatch, auth_user, ASK[language], language,
                     _stage_call(), _llm_msg(FACTS[language]))
    assert reply == f"{FACTS[language]}\n\n{QUESTION[language]}"
    _turn(app, monkeypatch, auth_user, NO[language], language)
    assert (_meals(auth_user), _waiting(auth_user)) == (0, 0)


@pytest.mark.parametrize("language, text, kept", [
    ("en", "That's about 90 kcal, 1.2 g protein and 0.6 g fat, shall I log it?",
     "That's about 90 kcal, 1.2 g protein and 0.6 g fat."),
    ("tr", "Bu yaklaşık 90 kcal ve 0,6 g yağ, günlüğüne kaydedeyim mi?",
     "Bu yaklaşık 90 kcal ve 0,6 g yağ."),
    ("en", "It fits. I've logged it: 90 kcal, shall I save it?", "It fits."),
    ("en", "- 90 kcal\n- 1.2 g protein\n\nShall I log it?", "- 90 kcal\n- 1.2 g protein"),
    ("en", "Your diary shows 900 kcal so far today, so it fits. Can I log it?",
     "Your diary shows 900 kcal so far today, so it fits."),
    ("en", "You've logged 900 kcal so far today. Can I log it?",
     "You've logged 900 kcal so far today."),
    ("tr", "Günlüğünde bugün 900 kcal var. Evet, mango iyi bir seçim. Kaydedeyim mi?",
     "Günlüğünde bugün 900 kcal var. Evet, mango iyi bir seçim."),
])
def test_values_next_to_the_models_question_are_kept(
        app, auth_user, monkeypatch, language, text, kept):
    reply, _ = _turn(app, monkeypatch, auth_user, ASK[language], language,
                     _stage_call(), _llm_msg(text))
    assert reply == f"{kept}\n\n{QUESTION[language]}"


@pytest.mark.parametrize("language, claim", [
    (lang, claim) for lang in FALSE_CLAIMS for claim in FALSE_CLAIMS[lang]])
def test_a_false_saved_claim_never_reaches_the_user(
        app, auth_user, monkeypatch, language, claim):
    reply, _ = _turn(app, monkeypatch, auth_user, ASK[language], language,
                     _stage_call(), _llm_msg(f"{FACTS[language]} {claim}"))
    assert claim not in reply
    assert reply.endswith(QUESTION[language]) and reply.count(QUESTION[language]) == 1
    assert _meals(auth_user) == 0


@pytest.mark.parametrize("claim", [
    "I've added squats to your Monday workout.",
    "I have updated your training plan.",
    "I prepared the plan change. Reply yes to change your workout plan.",
    "Pazartesi antrenmanına squat ekledim.",
])
def test_a_false_plan_claim_is_still_rejected_next_to_a_waiting_meal(
        app, auth_user, monkeypatch, claim):
    reply, _ = _turn(app, monkeypatch, auth_user, ASK["en"], "en",
                     _stage_call(), _llm_msg(f"{FACTS['en']} {claim}"))
    assert reply == QUESTION["en"]


def test_a_plan_offer_is_still_removed_next_to_a_waiting_meal(app, auth_user, monkeypatch):
    offer = "Would you like me to add squats to your Monday workout?"
    reply, _ = _turn(app, monkeypatch, auth_user, ASK["en"], "en",
                     _stage_call(), _llm_msg(f"{FACTS['en']} {offer}"))
    assert reply == f"{FACTS['en']}\n\n{QUESTION['en']}"


@pytest.mark.parametrize("language", ["en", "tr"])
@pytest.mark.parametrize("own", [0, 1, 4, 5])
def test_nothing_changed_copy_never_replaces_a_waiting_meal(
        app, auth_user, monkeypatch, language, own):
    text = f"{ADVICE[language][1]} {OWN_QUESTIONS[language][own]}"
    reply, _ = _turn(app, monkeypatch, auth_user, ASK[language], language,
                     _stage_call(), _llm_msg(text))
    assert reply.endswith(QUESTION[language])
    assert not any(copy in reply for copy in _nothing_copies(language))


def _question(language, food, grams, kcal):
    return t("coach.confirm.propose_meal", locale=language, food=food, grams=grams, kcal=kcal)


@pytest.mark.parametrize("language, query, food, grams, kcal, assumed", [
    ("en", "150 grams of mango", "mango", "150", "90", False),
    ("tr", "150 gram mango", "Mango (taze)", "150", "90", False),
    ("en", "0.5 kg mango", "mango", "500", "300", False),
    ("tr", "0,5 kg mango", "Mango (taze)", "500", "300", False),
    ("en", "12.5 g mango", "mango", "12.5", "8", False),
    ("tr", "12,5 g mango", "Mango (taze)", "12,5", "8", False),
    ("en", "100 g mango", "mango", "100", "60", False),
    ("en", "1 kilo mango", "mango", "1000", "600", False),
    ("tr", "yarım kilo mango", "Mango (taze)", "500", "300", False),
    ("en", "2 eggs", "2 eggs", "100", "60", True),
    ("tr", "2 yumurta", "Mango (taze)", "100", "60", True),
    ("en", "8 oz mango", "8 oz mango", "100", "60", True),
    ("tr", "200 ml mango suyu", "Mango (taze)", "100", "60", True),
])
def test_the_question_shows_the_staged_food_weight_and_calories(
        app, auth_user, monkeypatch, language, query, food, grams, kcal, assumed):
    reply, _ = _turn(app, monkeypatch, auth_user, query, language,
                     _stage_call(query), _llm_msg("Mango."))
    lead = f"{ASSUMED[language]}\n" if assumed else ""
    assert reply == f"Mango.\n\n{lead}{_question(language, food, grams, kcal)}"


@pytest.mark.parametrize("query, food", [
    ("150 g", "Mango (taze)"), ("2 eggs", "2 eggs"), ("1.5 kg chicken", "chicken"),
    ("chicken, 150 g", "chicken"), ("150 g of mango", "mango"), ("150g mango", "mango"),
    ("150 gramlık tavuk", "tavuk"), ("tavuğun 150 gramı", "Mango (taze)"),
    ("chicken (150 g)", "chicken"), ("chicken, 150 g, grilled", "chicken, grilled"),
    ("chicken breast 150 g grilled", "chicken breast grilled"),
    ("about 150 g of the mango", "mango"), ("mango: 150 g.", "mango"),
    ("150 g mango and 100 g yogurt", "Mango (taze)"), ("150 g - x", "Mango (taze)"),
    ("<b>mango</b> 150 g", "Mango (taze)"),
    ("150 g of", "Mango (taze)"), ("150g/5oz mango", "5oz mango"), ("150 g & mango", "mango"),
    ("1 kilo chicken", "chicken"), ("2 kilograms of rice", "rice"), ("yarım kilo tavuk", "tavuk"),
    ("tavuğun 1 kilogramı", "Mango (taze)"),
])
def test_question_answer_and_diary_use_the_same_food_name(
        app, auth_user, monkeypatch, query, food):
    reply, _ = _turn(app, monkeypatch, auth_user, query, "en",
                     _stage_call(query), _llm_msg("Fine."))
    assert f"Save this to your diary? {food}, " in reply
    answer, _ = _turn(app, monkeypatch, auth_user, "yes", "en")
    assert answer == t("coach.confirm.meal_logged", locale="en", food=food)
    assert MealLog.query.filter_by(user_id=auth_user.id).one().yemekler == food


@pytest.mark.parametrize("query", ["1.5 kg chicken", "4 kg chicken", "150 g chicken"])
def test_the_question_shows_the_calories_that_are_saved(app, auth_user, monkeypatch, query):
    monkeypatch.setattr(fatsecret_boundary, "independent_food_search", lambda q: [
        {"name": "Tavuk", "food_id": "1",
         "per_100g": {"calories": 165.0, "protein": 31.0, "carbs": 0.0, "fat": 3.6}}])
    reply, _ = _turn(app, monkeypatch, auth_user, query, "en",
                     _stage_call(query), _llm_msg("Fine."))
    _turn(app, monkeypatch, auth_user, "yes", "en")
    saved = MealLog.query.filter_by(user_id=auth_user.id).one().kalori
    assert f"about {round(saved)} kcal (AI estimate)" in reply


def test_an_internal_term_in_the_reply_still_leaves_the_question(app, auth_user, monkeypatch):
    monkeypatch.setitem(app.config, "AI_ADAPTIVE_PLAN_CONTEXT", True)
    reply, _ = _turn(app, monkeypatch, auth_user, ASK["en"], "en",
                     _stage_call(), _llm_msg("Mango fits week_focus."))
    assert reply == QUESTION["en"]


def test_the_last_staged_meal_is_the_one_named(app, auth_user, monkeypatch):
    reply, _ = _turn(app, monkeypatch, auth_user, "mango", "en",
                     _stage_call("a mango"), _stage_call("150 g mango"), _llm_msg("Mango."))
    assert reply == f"Mango.\n\n{QUESTION['en']}"
    assert _waiting(auth_user) == 1


def test_no_question_without_a_staged_meal(app, auth_user, monkeypatch):
    monkeypatch.setattr(fatsecret_boundary, "independent_food_search", lambda query: [])
    reply, _ = _turn(app, monkeypatch, auth_user, ASK["en"], "en",
                     _stage_call(), _llm_msg("Which kind of mango was it?"))
    assert reply == "Which kind of mango was it?"
    reply, _ = _turn(app, monkeypatch, auth_user, "Is mango healthy?", "en",
                     _llm_msg(FACTS["en"]))
    assert reply == FACTS["en"]


def test_the_same_turn_still_cannot_save(app, auth_user, monkeypatch):
    commit = _llm_msg(tool_calls=[_tool_call("confirm_and_commit_meal_log", "{}")])
    reply, _ = _turn(app, monkeypatch, auth_user, ASK["en"], "en",
                     _stage_call(), commit, _llm_msg("I've logged it."))
    assert reply == QUESTION["en"]
    assert (_meals(auth_user), _waiting(auth_user)) == (0, 1)


@pytest.mark.parametrize("word", ["Yes please", "ok", "sure", "log it", "evet kaydet"])
def test_the_accepted_words_are_not_widened(app, auth_user, monkeypatch, word):
    _turn(app, monkeypatch, auth_user, ASK["en"], "en", _stage_call(), _llm_msg("Mango."))
    reply, _ = _turn(app, monkeypatch, auth_user, word, "en")
    assert reply == t("coach.confirm.clarify", locale="en")
    assert (_meals(auth_user), _waiting(auth_user)) == (0, 1)


def test_a_failed_reply_after_staging_still_asks(app, auth_user, monkeypatch):
    class _FailsAfterTool(_ScriptedLLM):
        def __init__(self, responses):
            super().__init__(responses)
            first = self.chat.completions.create

            def create(**kwargs):
                if self.calls:
                    raise RuntimeError("provider down")
                return first(**kwargs)
            self.chat.completions.create = create

    monkeypatch.setattr(f"{__name__}._ScriptedLLM", _FailsAfterTool)
    reply, _ = _turn(app, monkeypatch, auth_user, ASK["en"], "en", _stage_call())
    assert reply == QUESTION["en"]


def test_a_shortened_reply_keeps_the_question_last(app, auth_user, monkeypatch):
    text = (FACTS["en"] + " Shall I log it?") * 2
    with app.test_request_context("/ask", method="POST"):
        ai_coach._begin_coach_turn(ASK["en"], user_id=auth_user.id, language="en")
        ai_coach._tool_fetch_nutrition_and_stage_log(auth_user.id, "150 g mango")
        reply = ai_coach.bounded_coach_reply(auth_user.id, "en", text)
        assert ai_coach.bounded_coach_reply(auth_user.id, "en", "", tool_call_cut=True) is None
        assert ai_coach._coach_tool_fallback("en") == QUESTION["en"]
    assert isinstance(reply, DisplayOnlyReply)
    assert reply.endswith(f"{t('coach.reply_shortened', locale='en')}\n\n{QUESTION['en']}")
    assert "Shall I log it?" not in reply


def test_the_reply_with_the_weight_is_never_model_memory(app, auth_user, monkeypatch):
    reply, llm = _turn(app, monkeypatch, auth_user, ASK["en"], "en",
                       _stage_call(), _llm_msg(FACTS["en"]))
    assert isinstance(reply, DisplayOnlyReply) and display_kind(reply) == "proposal"
    sent = json.loads(llm.calls[1]["messages"][-1]["content"])
    assert "serving_size" not in json.dumps(sent) and "150" not in json.dumps(sent)


def test_workout_logging_keeps_its_own_question(app, auth_user, monkeypatch):
    call = _llm_msg(tool_calls=[_tool_call(
        "stage_workout_log", '{"exercise_name": "Squat", "sets": 4, "reps": 8}')])
    reply, llm = _turn(app, monkeypatch, auth_user, "4x8 squat", "en", call)
    assert reply == t("coach.confirm.propose_workout", locale="en",
                      exercise="Squat", sets=4, reps=8)
    assert len(llm.calls) == 1


# ── Streaming ───────────────────────────────────────────────────────────────

def _meal_stream(chunks=("Let me check. ", "Shall I log it?")):
    return _FakeStream(list(chunks), _final(
        stop_reason="tool_use",
        content=[_tool_use_block(STAGE, "t1", {"food_query": "150 g mango"})]))


@pytest.mark.parametrize("own", OWN_QUESTIONS["en"][:9])
def test_streaming_shows_the_same_single_question(app, auth_user, bedrock_on, own):  # noqa: F811
    text = f"{FACTS['en']}{ADVICE['en'][1]} {own}"
    bedrock_on(_meal_stream(), _FakeStream([text], _final(content=[_text_block(text)])))
    with app.test_request_context("/ask/stream", method="POST"):
        events = _collect(auth_user.id, ASK["en"], language="en")
    expected = f"{FACTS['en']}{ADVICE['en'][1]}\n\n{QUESTION['en']}"
    assert "".join(e["text"] for e in events if e["type"] == "delta") == expected
    assert events[-1]["type"] == "done" and events[-1]["text"] == expected
    assert events[-1]["assistant_memory_eligible"] is False


def test_streaming_failure_after_staging_still_asks(app, auth_user, bedrock_on):  # noqa: F811
    bedrock_on(_meal_stream(), _RaisingStream())
    with app.test_request_context("/ask/stream", method="POST"):
        events = _collect(auth_user.id, ASK["en"], language="en")
    assert [e["type"] for e in events if e["type"] == "error"] == []
    assert events[-1]["text"] == QUESTION["en"]
