"""Run an existing Coach product suite on a PROTECTED R6 actor.

The fixture latches the real load-time profile (``latch_coach_profile`` with
the loaded flag True and the reviewed source profile), so the plan tools are
reached only through the protected-actor branch of
``executor.plan_mutation_tools_enabled``: latched profile AND loaded flag.
The suites keep their own flag settings; a suite that turns the flag off
closes the protected guard too.
"""
import pytest

_KEYS = ("r6_coach_containment", "r6_coach_plan_tools")
_ABSENT = object()


@pytest.fixture(autouse=True)
def protected_full_coach_profile(app):
    from app.services import r6_runtime_admission as admission
    from app.services.coach_plan_tools import FLAG_KEY

    saved = {key: app.extensions.get(key, _ABSENT) for key in _KEYS}
    flag = app.config.get(FLAG_KEY, _ABSENT)
    app.config[FLAG_KEY] = True
    admission.latch_coach_profile(app)
    if flag is _ABSENT:
        app.config.pop(FLAG_KEY)
    else:
        app.config[FLAG_KEY] = flag
    assert app.extensions["r6_coach_containment"] is True
    assert app.extensions["r6_coach_plan_tools"] is True
    yield
    for key, value in saved.items():
        if value is _ABSENT:
            app.extensions.pop(key, None)
        else:
            app.extensions[key] = value
