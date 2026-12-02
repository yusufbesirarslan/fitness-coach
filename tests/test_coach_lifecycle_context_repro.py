"""Deterministic reproduction of #547 F-RBR-01 / F-RBR-02 (r5 real-Bedrock retest).

Exact request evidence (r5, frozen #583 291febf1):
* D1 same-chat FAIL ``eccb5b3266fc``/``d64806554dcc``: two confirms returned
  ``outcome=applied``, the next READ carried two proposal placeholders and no
  outcome; the model said both changes were still pending and the reply guard
  replaced a correct grounded answer.
* Fresh-chat control ``f2a34e7065e4``/``98654c2c587a``: same plan/question, PASS.
* Training hedge ``387c46ef8900``/``ff37e1042fb3``.
* Tool provenance ``2a63ad57f1a3`` (read ran) -> ``5c5f939f5e1c`` (history has
  no trace of it; the model claimed it never read the plan).

This module drives the same shapes through the real native routes with a
scripted provider. It prints the provider input it captured
(``AXQA_REPRO_DUMP`` = output path) and asserts the CORRECT behaviour, so on
the frozen base it fails exactly where the r5 run failed.
"""
import json
import os

import pytest

from app.extensions import db
from app.i18n import t
from app.models import NutritionPlan, TrainingPlan

from coach_lifecycle_support import (  # noqa: F401  (fixtures)
    NUTRITION_READ, REMOVE, TRAINING_READ, bedrock, contents, end, latest_proposal,
    lifecycle, new_chat, resolve, send, use,
)
from test_mobile_coach_api import alice, bearer, mobile  # noqa: F401

DUMP = os.environ.get("AXQA_REPRO_DUMP")


def _dump(name, calls):
    if DUMP:
        with open(DUMP, "a", encoding="utf-8") as handle:
            handle.write(json.dumps({"case": name, "requests": calls}, ensure_ascii=False) + "\n")


D1_REPLY_TRUTHFUL = "Akşam yemeğinde Rice - 100 g var, 200 kcal. Günlük toplam 1450 kcal."
#: The r5 D1 answer: correct numbers, then the false pending sentence.
D1_REPLY_R5 = ("Akşam yemeğinde Rice - 100 g var, 200 kcal. Günlük toplam 900 kcal. "
               "Daha önce hazırlanan kahvaltı ve öğle değişikliklerinin ikisi de onayını bekliyordu.")


@pytest.mark.usefixtures("synthetic_ai_layer")
def test_repro_training_confirm_then_same_chat_read(mobile, bearer, alice, bedrock, lifecycle):
    headers = bearer(alice)
    chat = new_chat(mobile, headers)
    proposal_turn = bedrock.turn(use(REMOVE, {"day": "Pazartesi", "exercise": "Shoulder Press"}))
    send(mobile, headers, "Pazartesi Shoulder Press'i çıkar", chat)
    assert len(proposal_turn()) == 1
    proposal = latest_proposal(alice.id)
    assert proposal.status == "pending"

    before = len(bedrock.calls)
    answer = resolve(mobile, headers, proposal.public_id, "confirm", chat)
    assert answer.status_code == 200, answer.get_json()
    assert len(bedrock.calls) == before  # native confirm: 0 provider calls
    assert latest_proposal(alice.id).status == "applied"
    plan = json.loads(TrainingPlan.query.filter_by(user_id=alice.id).one().plan_data)
    monday = next(d for d in plan["program"] if d["gun"] == "Pazartesi")
    assert [e["isim"] for e in monday["egzersizler"]] == ["Bench Press"]

    read_turn = bedrock.turn(use(TRAINING_READ), end("Pazartesi: Bench Press 3x8-12."))
    send(mobile, headers, "Pazartesi programımda ne var?", chat)
    calls = read_turn()
    _dump("training_confirm_then_read", calls)
    history = " | ".join(contents(calls[0]))
    # F-RBR-01: the proposal placeholder reaches the model ...
    assert "Confirm/Cancel" in history
    # ... and so must the authenticated outcome of that proposal.
    assert ("Training plan change with Confirm/Cancel buttons. Server record: the user "
            "confirmed it and it was applied.") in history, history


@pytest.mark.usefixtures("synthetic_ai_layer")
def test_repro_nutrition_two_confirms_then_same_chat_read(mobile, bearer, alice, bedrock, lifecycle):
    headers = bearer(alice)
    chat = new_chat(mobile, headers)
    for message, args in (
            ("Kahvaltıya 2 dilim ekmek ekle", {"meal": "kahvalti", "item": "Ekmek - 2 dilim"}),
            ("Bulgur yerine kinoa 300g", {"meal": "ogle", "item": "Bulgur - 150 g",
                                          "replacement": "Kinoa - 300 g"})):
        name = (coach_tool("add") if "replacement" not in args else coach_tool("replace"))
        turn = bedrock.turn(use(name, args))
        body = send(mobile, headers, message, chat)
        assert len(turn()) >= 1, body
        proposal = latest_proposal(alice.id)
        assert proposal.status == "pending", body
        before = len(bedrock.calls)
        answer = resolve(mobile, headers, proposal.public_id, "confirm", chat)
        assert answer.status_code == 200, answer.get_json()
        assert len(bedrock.calls) == before
        assert latest_proposal(alice.id).status == "applied"
    saved = NutritionPlan.query.filter_by(user_id=alice.id).order_by(NutritionPlan.id.desc()).first()
    assert "Kinoa - 300 g" in saved.plan_data and "Ekmek - 2 dilim" in saved.plan_data

    # Same-chat D1 READ. The scripted reply is the TRUTHFUL answer a model
    # gives once it knows both changes were applied (the r5 model answered the
    # numbers correctly and only added the false pending sentence).
    read_turn = bedrock.turn(use(NUTRITION_READ), end(D1_REPLY_TRUTHFUL))
    body = send(mobile, headers, "Akşam yemeğimde ne var ve toplam kaç kalori?", chat)
    calls = read_turn()
    _dump("nutrition_two_confirms_then_read", calls)
    history = " | ".join(contents(calls[0]))
    assert history.count("Confirm/Cancel") == 2, history
    # F-RBR-01: both authenticated outcomes now reach the model.
    assert history.count("Nutrition plan change with Confirm/Cancel buttons. Server record: "
                         "the user confirmed it and it was applied.") == 2, history
    shown = body["messages"][-1]["text"]
    _dump("nutrition_two_confirms_then_read.shown", [{"shown": shown}])
    assert shown == D1_REPLY_TRUTHFUL


@pytest.mark.usefixtures("synthetic_ai_layer")
def test_repro_prior_read_has_no_provenance(mobile, bearer, alice, bedrock, lifecycle):
    headers = bearer(alice)
    chat = new_chat(mobile, headers)
    first = bedrock.turn(use(TRAINING_READ), end("Bugün Pazartesi: Bench Press ve Shoulder Press."))
    send(mobile, headers, "Bugünkü antrenmanım ne?", chat)
    assert first()[1]["messages"][-1]["content"][0]["type"] == "tool_result"
    second = bedrock.turn(end("Cuma: Squat 5x5."))
    send(mobile, headers, "Cuma günü Squat kaç set?", chat)
    calls = second()
    _dump("prior_read_no_provenance", calls)
    history = " | ".join(contents(calls[0]))
    # F-RBR-02: the earlier turn arrives as plain text with no read fact.
    assert "read" in history.lower() and "training plan" in history.lower(), history


def coach_tool(kind):
    from app.services.coach_plan_tools import nutrition
    return {"add": nutrition.ADD_TOOL, "replace": nutrition.REPLACE_TOOL}[kind]
