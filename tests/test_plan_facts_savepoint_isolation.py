"""The Plan Nutrition card must not depend on when a response is collected.

A response that is never closed keeps its health authority open until garbage
collection. On the suite's ONE shared SQLite connection the late COMMIT erased
the savepoint of whichever read was running, and the card said "Today's intake
is temporarily unavailable". These tests force a collection inside every intake
read, so the outcome no longer depends on timing.
"""
import gc

import sqlalchemy as sa
from playwright.sync_api import expect

from app.extensions import db
from app.services import plan_facts
from test_training_execution_boundary import training_page  # noqa: F401
from test_ux3_pr4_nutrition_placement_browser import _seed


def _collect_inside_intake_read(monkeypatch):
    active, collected = [False], []
    real = plan_facts._read_today_nutrition

    def read(user_id):
        active[0] = True
        try:
            return real(user_id)
        finally:
            active[0] = False

    def collect(_conn, _cursor, statement, *_rest):
        if active[0] and statement.lstrip().upper().startswith("SELECT"):
            collected.append(gc.collect())

    monkeypatch.setattr(plan_facts, "_read_today_nutrition", read)
    sa.event.listen(db.engine, "before_cursor_execute", collect)
    return collected


def test_browser_harness_survives_collection_inside_the_intake_read(
    app, auth_user, training_page, monkeypatch,
):
    app.config["UIUX_PLAN_V2_ENABLED"] = True
    with app.app_context():
        _seed(auth_user.id)
    collected = _collect_inside_intake_read(monkeypatch)

    page, _traffic, _, _ = training_page
    for _ in range(2):
        page.goto("http://localhost/training")
        nutrition = page.locator('[data-plan-domain="nutrition"]')
        expect(nutrition).to_contain_text("525")
        nutrition.locator('a[href="/nutrition"]').click()
        expect(page.locator("#nut-day")).not_to_have_attribute(
            "data-intake-state", "loading")
    page.goto("http://localhost/training")
    expect(page.locator('[data-plan-domain="nutrition"]')).to_contain_text("525")
    assert len(collected) >= 3


def test_failed_intake_read_is_logged_without_user_data(
    app, auth_user, client, monkeypatch, caplog,
):
    with app.app_context():
        _seed(auth_user.id)

    def fail(_user_id):
        raise sa.exc.OperationalError(
            "SELECT private", {"owner": 987654}, RuntimeError("private detail"))

    monkeypatch.setattr(plan_facts, "_read_today_nutrition", fail)
    with caplog.at_level("WARNING", logger=plan_facts.__name__):
        with client.get("/training") as response:
            body = response.get_data(as_text=True)
    assert "525" not in body and response.status_code == 200
    lines = [r.getMessage() for r in caplog.records if r.name == plan_facts.__name__]
    assert lines == ["[PLAN FACTS] read failed read=nutrition_intake "
                     "error=OperationalError cause=RuntimeError"]
