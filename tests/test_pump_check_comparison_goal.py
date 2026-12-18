"""Saved goal in a Pump Check comparison: projection, prompt, marker, claims."""
import json
from unittest.mock import Mock

import pytest

from app.models import PumpCheckComparison, User
from app.services import ai, ai_consent, health_consent
from app.services.mobile_pump_check_comparisons import analysis, profile_goal, service
from tests.test_pump_check_comparison_analysis import _valid
from tests.test_pump_check_comparison_lifecycle import (  # noqa: F401
    KEY, _command, counts, owner, pair)

IMAGE = (b"synthetic", "image/jpeg")
PHOTO = {"setting": "gym", "description": "", "capture_date": "2026-08-01"}


def _context(goal=None):
    context = {"body_region": "upper_body", "baseline": PHOTO, "current": PHOTO,
               "target_weight": 77.7}
    return context if goal is None else dict(context, goal=goal)


@pytest.fixture
def authority(monkeypatch):
    monkeypatch.setattr(ai_consent, "BINDINGS", {
        **ai_consent.BINDINGS, analysis.FEATURE: profile_goal.BINDING})
    monkeypatch.setattr(health_consent, "current_generation", lambda: 1)
    monkeypatch.setattr(ai_consent, "authorize_operation", Mock())
    return ai_consent.OperationAuthority(12, analysis.FEATURE, 1, analysis.DISCLOSURE_VERSION)


@pytest.fixture
def session(monkeypatch):
    session = Mock()
    session.query.return_value.filter.return_value.scalar.return_value = "kilo verme"
    monkeypatch.setattr(profile_goal, "db", Mock(session=session))
    return session


@pytest.mark.parametrize("stored,token", [
    ("kilo verme", "lose_weight"), ("kas kazanma", "build_muscle"),
    (None, None), ("lose_weight", None), ("free text goal", None)])
def test_projection_reads_only_the_owners_goal_as_a_closed_token(authority, session, stored, token):
    session.query.return_value.filter.return_value.scalar.return_value = stored
    assert profile_goal.load(12) is None  # no operation, no read
    session.query.assert_not_called()
    with ai_consent.operation_scope(authority):
        assert profile_goal.load(12) == token
        with pytest.raises(ai_consent.ConsentDenied):
            profile_goal.load(13)
    session.query.assert_called_once_with(User.goal)
    ai_consent.authorize_operation.assert_called_once_with(authority)


def test_projection_needs_health_permission_and_a_live_grant(authority, session, monkeypatch):
    with ai_consent.operation_scope(authority):
        monkeypatch.setattr(health_consent, "current_generation", lambda: None)
        with pytest.raises(health_consent.HealthConsentDenied):
            profile_goal.load(12)
        monkeypatch.setattr(health_consent, "current_generation", lambda: 1)
        ai_consent.authorize_operation.side_effect = ai_consent.ConsentDenied()
        with pytest.raises(ai_consent.ConsentDenied):
            profile_goal.load(12)
    session.query.assert_not_called()


@pytest.mark.parametrize("case", ["narrower_binding", "other_version"])
def test_a_disclosure_without_the_goal_still_compares_without_it(authority, session, monkeypatch, case):
    """FD-1 may publish a version without fitness_preferences: nothing is sent."""
    if case == "narrower_binding":
        monkeypatch.setitem(ai_consent.BINDINGS, analysis.FEATURE,
                            (analysis.PURPOSE, profile_goal.BINDING[1][:3]))
    else:
        authority = ai_consent.OperationAuthority(12, analysis.FEATURE, 1, "comparison-v2")
    send = Mock(return_value=json.dumps(_valid()))
    with ai_consent.operation_scope(authority):
        assert profile_goal.load(12) is None
        _, result = analysis.analyze_images(
            IMAGE, IMAGE, _context("lose_weight"), "comparable", provider=send)
    session.query.assert_not_called()
    assert "lose_weight" not in send.call_args.args[4]
    assert analysis.CONTEXT_USED_FIELD not in result


@pytest.mark.parametrize("language,name", [("en", "English"), ("tr", "Turkish")])
def test_prompt_marker_and_provider_feature_follow_the_authority(authority, monkeypatch, language, name):
    send = Mock(return_value=json.dumps(_valid()))
    monkeypatch.setattr(ai, "_bedrock_compare_images", send)

    def run(goal):
        with ai_consent.operation_scope(authority):
            return analysis.analyze_images(
                IMAGE, IMAGE, _context(goal), "comparable", language=language)[1]

    result = run("build_muscle")
    prompt = send.call_args.args[4]
    assert name in prompt and '"goal": "build_muscle"' in prompt
    assert "never name or repeat the goal" in prompt
    assert "target_weight" not in prompt and "77.7" not in prompt
    assert send.call_args.kwargs["feature"] == analysis.FEATURE
    assert result["context_used"] == ["goal"]
    for goal in (None, "free text goal"):
        result = run(goal)
        prompt = send.call_args.args[4]
        assert "goal" not in prompt and "context_used" not in result
    # The marker is the server's statement: the provider cannot write it, with
    # or without a saved goal, and cannot return the stored token.
    for goal, document in (("build_muscle", _valid(context_used=["goal"])),
                           (None, _valid(context_used=["goal"])),
                           ("build_muscle", _valid(summary="Goal build_muscle noted."))):
        send.return_value = json.dumps(document)
        with pytest.raises(analysis.InvalidComparisonAnalysis):
            run(goal)


@pytest.mark.parametrize("claim", [
    "You are closer to your goal.", "Image B shows progress toward your goal.",
    "You have almost reached your fitness goal.", "You are on track with your goal.",
    "You’ve hit your goal.", "Hedefine yaklaşmışsın.", "Hedefinize ulaştınız.",
    "Hedefine doğru ilerliyorsun.", "You look leaner.", "Muscle growth is visible.",
    "Yağ kaybetmişsin.", "Kilo vermişsin.", "Your goal is within reach.",
    "You are nearer to your goal.", "You are within reach of your goal.", "You moved closer to your target.",
    "Hedefinize daha yakınsınız.", "Hedefe yakınsın.", "Hedeften uzaksın.",
    "You are approaching your goal.", "Hedefine az kaldı.", "Amacına yaklaştın.",
    # A target that is not a framing noun is the goal (89109463 re-review P2-1).
    "You are closer to your target weight.", "You are on track for your target body.",
    "You're further from your target shape.", "You moved closer to the target.",
    "The target is within reach.", "Hedef kilona yakınsın.", "Hedef kiloya daha yakınsın.",
    "Hedeflediğin forma yakınsın.", "Hedefin kilona yakın.",
    "You are on track for your target muscle size.",
    "Your target muscle definition is within reach."])
def test_goal_progress_and_body_change_claims_are_refused(claim):
    with pytest.raises(analysis.InvalidComparisonAnalysis):
        analysis.parse_analysis(json.dumps(_valid(summary=claim)), "comparable")


@pytest.mark.parametrize("advice", [
    "To reach your goal, keep the same framing next time.",
    "For your goal, check shoulder definition in the same light.",
    "Move closer to the camera next time.",
    "Hedefine ulaşmak için aynı ışığı kullan.",
    "Hedefin için omuz hattını aynı ışıkta kontrol et.",
    "Hedef bölgeyi yakından çek.", "Target the upper chest next time.",
    # "target"/"hedef" is also the camera's target area: framing advice stays legal.
    "Move the camera closer to the target area next time.",
    "Hold the phone closer to your target muscle.",
    "Make sure you hit the target angle again.",
    "Hedef bölgeyi kameraya yakın tut.",
    "Kamerayı hedef bölgeye daha yakın konumlandır.",
    "Hedef bölge ışığa uzak kalmış.",
    "Move closer to your target area for the next check.",
    "Hedef alanı kameraya uzak kalmış, bir dahaki sefere yaklaş."])
def test_goal_framed_advice_stays_legal(advice):
    _, result = analysis.parse_analysis(
        json.dumps(_valid(next_check_guidance=advice)), "comparable")
    assert result["next_check_guidance"] == advice


def test_service_adds_the_goal_at_dispatch_and_publishes_only_the_marker(
        monkeypatch, owner, pair, counts):  # noqa: F811
    seen = []

    def analyze(baseline, current, context, cap, provider=None, *, language="tr"):
        seen.append(context)
        result = {key: value for key, value in _valid().items() if key != "comparability"}
        return "comparable", dict(result, context_used=["goal"])

    monkeypatch.setattr(service, "analyze_images", analyze)
    monkeypatch.setattr(service.profile_goal, "load", lambda user_id: "lose_weight")
    row, _ = service.create_or_replay(owner.id, KEY, _command())
    assert seen[0]["goal"] == "lose_weight"
    assert set(seen[0]) == {"body_region", "baseline", "current", "goal"}

    plain = service.serialize_comparison(row)
    assert "context_used" not in json.dumps(plain)
    assert service.serialize_comparison(row, personalized=True) == dict(plain, context_used=["goal"])
    assert "lose_weight" not in json.dumps(PumpCheckComparison.query.one().analysis)


def test_health_denial_at_dispatch_is_a_retryable_authorization_failure(
        monkeypatch, owner, pair, counts):  # noqa: F811
    def denied(user_id):
        raise health_consent.HealthConsentDenied()

    with monkeypatch.context() as closed:
        closed.setattr(service.profile_goal, "load", denied)
        with pytest.raises(health_consent.HealthConsentDenied):
            service.create_or_replay(owner.id, KEY, _command())
    row = PumpCheckComparison.query.one()
    assert (row.status, row.analysis_failure_kind) == ("failed", "authorization")
    assert counts["bedrock"] == 0
    assert service.create_or_replay(owner.id, KEY, _command())[0].status == "completed"


@pytest.mark.parametrize("named", [
    "Since your goal is to build muscle, check shoulder framing.",
    "For your muscle-building goal, check framing.", "Muscle gain needs matched light.",
    "Keep the lose weight plan in mind.", "Weight loss focus: same framing.",
    "Kas kazanma hedefin için aynı ışığı kullan.", "Kilo verme hedefin için aynı açıyı kullan.",
    "Zayıflama hedefin için aynı ışığı kullan.", "Goal BUILD-MUSCLE noted.",
    "Goal build\\u005fmuscle noted.",
    "Since your goal is to build lean muscle, check shoulder framing.",
    "Bulking hedefin için aynı ışığı kullan.",
    "Hedefin kilonu düşürmek olduğu için aynı açıyı kullan.",
    "Bu programla kas yapabilirsin.", "Kas yapacaksın, aynı ışığı kullan."])
@pytest.mark.parametrize("field", ["summary", "focus_areas", "next_check_guidance"])
def test_stored_text_never_names_the_saved_goal(authority, monkeypatch, named, field):
    """G-5: under a sent goal, parsed text naming it is refused, escapes included."""
    document = _valid(**{field: [named] if field == "focus_areas" else named})
    raw = json.dumps(document).replace("\\\\u005f", "\\u005f")
    monkeypatch.setattr(ai, "_bedrock_compare_images", Mock(return_value=raw))
    assert analysis._names_goal(named.replace("\\u005f", "_"))  # as the parser decodes it
    with ai_consent.operation_scope(authority):
        with pytest.raises(analysis.InvalidComparisonAnalysis):
            analysis.analyze_images(IMAGE, IMAGE, _context("build_muscle"), "comparable")
        # Without a sent goal the words are not a stored goal: only the
        # standing body-claim rules apply (weight wording stays refused).
        try:
            _, result = analysis.analyze_images(IMAGE, IMAGE, _context(None), "comparable")
        except analysis.InvalidComparisonAnalysis as exc:
            assert "body claim" in str(exc)
        else:
            assert "context_used" not in result


def test_observation_words_near_goal_names_stay_legal_with_a_goal(authority, monkeypatch):
    """G-5 refuses naming the goal, not ordinary observation ("kas yapısı")."""
    document = _valid(summary="Omuz kas yapısı benzer, kas yapıları net görünüyor.",
                      limitations=["The bulk of the shadow falls on the left shoulder."],
                      focus_areas=["Lose the weight belt next time for a clearer waistline view."],
                      next_check_guidance="Hold the phone closer to your target muscle.")
    monkeypatch.setattr(ai, "_bedrock_compare_images", Mock(return_value=json.dumps(document)))
    with ai_consent.operation_scope(authority):
        _, result = analysis.analyze_images(IMAGE, IMAGE, _context("build_muscle"), "comparable")
    assert result["context_used"] == ["goal"]
