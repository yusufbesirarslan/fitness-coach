"""Coach never prepares a change that takes a saved plan below the minimum."""
import json

import pytest

from app.extensions import db
from app.models import NutritionPlanEditOperation as Operation
from app.models import NutritionPlanMutationRecord as Record
from app.services import coach_confirmation, nutrition_plan_store
from app.services.coach_plan_tools import nutrition
from tests.test_adaptive_coach_c2_nutrition import (  # noqa: F401  (fixtures)
    DOCUMENT, REPLACE, Turn, _answer, _plan, _pre_capability_suite, _proposal, alice,
    bearer, bob, c2, mobile, no_real_provider,
)


def _save(rig, dinner, gender):
    """Breakfast 400 kcal + ``dinner``; the synthetic estimate makes breakfast 450."""
    row = nutrition_plan_store.newest_plan(rig["owner"])
    row.plan_data = json.dumps(dict(
        DOCUMENT, aksam=dict(DOCUMENT["aksam"], kalori=dinner), toplam_kalori=400 + dinner))
    rig["user"].gender = gender
    db.session.commit()


def _change(rig, breakfast):
    rig["estimate"] = dict(rig["estimate"], kalori=breakfast)
    with Turn(rig, "please change it") as turn:
        result, _ = turn.call(nutrition.REPLACE_TOOL, REPLACE)
        reply = coach_confirmation._nutrition_reply([result], "en", rig["owner"])
        reply_tr = coach_confirmation._nutrition_reply([result], "tr", rig["owner"])
    return result, reply, reply_tr


@pytest.mark.parametrize("gender, minimum", [("female", 1200), ("male", 1500), (None, 1500)])
@pytest.mark.parametrize("above, allowed", [(1, True), (0, True), (-1, False)])
def test_the_minimum_itself_is_allowed_and_one_kcal_less_is_not(
        c2, gender, minimum, above, allowed):
    _save(c2, 1000, gender)
    row = nutrition_plan_store.newest_plan(c2["owner"])
    row.plan_data = json.dumps(dict(json.loads(row.plan_data),
                                    kahvalti=dict(DOCUMENT["kahvalti"], kalori=800)))
    db.session.commit()  # 1,800 kcal before the change
    before = _plan(c2["owner"])
    result, reply, reply_tr = _change(c2, minimum - 1000 + above)
    assert (result["status"] == "confirmation_required") is allowed, result
    assert _plan(c2["owner"]) == before and Record.query.count() == 0
    if not allowed:
        assert result["error"] == "BELOW_MINIMUM" and _proposal(c2["owner"]) is None
        assert ("below %d kcal a day" % minimum) in reply
        assert ("günde %d kcal altında" % minimum) in reply_tr
        operation = Operation.query.filter_by(user_id=c2["owner"]).one()
        assert (operation.status, operation.failure_code) == ("failed", "below_minimum")


def test_a_plan_already_below_the_minimum_can_be_raised_but_not_lowered(c2):
    _save(c2, 600, "male")  # 1,000 kcal: an older saved plan
    result, _, _ = _change(c2, 399)
    assert result["error"] == "BELOW_MINIMUM"
    result, _, _ = _change(c2, 500)
    assert result["status"] == "confirmation_required"


def test_an_unknown_day_total_refuses_nothing(c2):
    row = nutrition_plan_store.newest_plan(c2["owner"])
    dinner = {"yemekler": ["Rice - 100 g"]}
    row.plan_data = json.dumps({**{k: v for k, v in DOCUMENT.items()
                                   if not k.startswith("toplam_")}, "aksam": dinner})
    db.session.commit()
    result, _, _ = _change(c2, 100)
    assert result["status"] == "confirmation_required"


def test_undo_restores_a_plan_below_the_minimum(c2, alice, bearer, mobile):  # noqa: F811
    _save(c2, 600, "male")
    before = json.loads(_plan(c2["owner"])[0])
    result, _, _ = _change(c2, 900)
    assert result["status"] == "confirmation_required"
    assert _answer(mobile, bearer(alice), _proposal(c2["owner"]).public_id).status_code == 200
    with Turn(c2, "undo my last nutrition change") as turn:
        undone, _ = turn.call(nutrition.UNDO_TOOL, {})
    assert undone["status"] == "applied"
    assert json.loads(_plan(c2["owner"])[0]) == before
