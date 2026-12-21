"""Explicit synthetic authority for pre-existing layer-isolation tests.

These suites qualify payload minimization, budget/retry behavior and domain
transactions under an ALLOW decision; they do not qualify D1 consent. D1's
separate tests exercise the real authority, default deny and PostgreSQL fence.
Never imported by application code; no runtime allow-on-error or test flag.
"""
from contextlib import nullcontext
from dataclasses import replace


def allow_synthetic_authority(monkeypatch, app=None, *, memory=False):
    from app.services import ai_consent as consent
    from app.blueprints import ai_consent as routes
    from app import consent_publication
    monkeypatch.setattr(consent_publication, "protect_response", lambda response: response)
    coach = consent.POLICIES['d1-closure02-coach-candidate-r2']
    coach = replace(coach, version='synthetic-layer-test', nested_features=())
    monkeypatch.setattr(consent, 'POLICIES', {**consent.POLICIES, coach.version: coach})
    monkeypatch.setattr(consent, 'BINDINGS', {**consent.BINDINGS, **{
        f: ('synthetic.layer-test', ()) for f in
        ('summary', 'nutrition', 'menu_extract', 'menu_ocr', 'vision', 'health_probe', 'other')
    }})
    # This helper explicitly selects ALLOW for provider-layer tests only.
    # Real native-operation/path denial is covered by D1/PG qualification.
    monkeypatch.setattr(consent, 'NATIVE_OPERATION_FEATURES', frozenset())
    monkeypatch.setattr(consent, 'provider_binding', lambda owner, feature: consent.BINDINGS.get(feature))
    monkeypatch.setattr(consent, 'generation', lambda owner: 0)
    monkeypatch.setattr(consent, 'preflight', lambda *a, **kw: None)
    allow_operation_fences(monkeypatch)
    monkeypatch.setattr(consent, 'dispatch', lambda *a, **kw: nullcontext())
    monkeypatch.setattr(consent, 'stream_dispatch', lambda *a, **kw: nullcontext())
    if memory:
        monkeypatch.setattr(consent, 'memory_available', lambda owner: True)
    monkeypatch.setattr(routes, '_CLOSED_ENDPOINTS', frozenset())
    monkeypatch.setattr(routes, 'require_legacy_ai', lambda *a, **kw: None)
    if app is not None and memory:
        monkeypatch.setitem(app.config, 'AI_MEMORY_ENABLED', True)



def allow_operation_fences(monkeypatch):
    """LP21 operation fencing: ALLOW at operation capture, publication and the
    canonical-write fence. The provenance codec and dispatch stay real."""
    from app.services import ai_consent as consent
    monkeypatch.setattr(consent, 'begin_operation', lambda owner, feature, *a, **kw:
                        consent.OperationAuthority(owner, feature, 1, 'synthetic-layer-test'))
    monkeypatch.setattr(consent, 'authorize_operation', lambda *a, **kw: None)
    monkeypatch.setattr(consent, 'fence', lambda *a, **kw: None)


def open_browser_plan_saves(monkeypatch):
    """Lift only the two LP21 browser plan-save closures; ``None`` provenance
    passes the writer fence, any real authority is still fenced for real."""
    from app.services import ai_consent as consent
    from app.blueprints import ai_consent as routes
    aliases = {'training.save_training_plan', 'nutrition.save_nutrition_plan'}
    monkeypatch.setattr(routes, '_CLOSED_ENDPOINTS', routes._CLOSED_ENDPOINTS - aliases)
    real = consent.fence

    def fence(authority, owner, feature=None):
        if authority is None:
            return None
        return real(authority, owner, feature)
    monkeypatch.setattr(consent, 'fence', fence)


def assert_default_deny_at_sdk(app, make_user, monkeypatch, recipient):
    """Probe a previously admitted operation through the real final gate.

    SQLite cannot supply a distributed authority snapshot. Freeze only the
    earlier admission generation; dispatch must still deny on unavailable
    authority. This does not replace dispatch, state validation or policies.
    Real missing-grant/withdrawal/owner checks also run on PostgreSQL.
    """
    import pytest
    from unittest.mock import Mock
    from app.services import ai_consent as consent, ai_provider_call as calls
    from app.services import ai_spend_guard
    from app.blueprints import ai_consent as routes
    from app.models import AIConsentEvent, AIConsentState

    # Release A: the five core features plus the activated PD6 Weekly AI evaluation.
    assert set(consent.BINDINGS) == {"coach", "training_plan", "nutrition_plan", "vision", "menu_extract",
                                     "coach_weekly_review",
                                     # FD-4/FD-5 per-version bindings (record 43 C-4).
                                     "vision_goal", "coach_weekly_review_workouts",
                                     "vision_comparison"}
    assert routes._CLOSED_ENDPOINTS
    assert app.config["AI_MEMORY_ENABLED"] is False
    assert {p.purpose for p in consent.POLICIES.values()} == {"training.plan", "coach.conversation", "nutrition.plan", "pump_check.analysis", "qr_menu.analysis", "coach.weekly_checkin_review", "pump_check.comparison"}
    monkeypatch.setattr(consent, "generation", lambda owner: 0)
    sdk = Mock()
    for name in ("seam_owner_a", "seam_owner_b"):
        owner = make_user(name)
        assert consent.memory_available(owner.id) is False
        with ai_spend_guard.subject_scope(owner.id):
            with pytest.raises(consent.ConsentDenied):
                with calls.admit(feature="training_plan", provider=recipient,
                                 payload={"model": "synthetic", "max_tokens": 10,
                                          "messages": [{"role": "user", "content": "OWN"}]},
                                 gate=False, charge=False) as admission:
                    admission.create(sdk)
    sdk.assert_not_called()
    assert AIConsentState.query.count() == AIConsentEvent.query.count() == 0


def synthetic_authority(owner, feature='training_plan'):
    """The ALLOW-layer operation authority ``allow_operation_fences`` issues."""
    from app.services import ai_consent as consent
    return consent.OperationAuthority(owner, feature, 1, 'synthetic-layer-test')


def bound_candidate(owner, document_text, feature='training_plan'):
    """A staged AI candidate as production stages it (LP21 provenance envelope)."""
    from app.services import ai_consent as consent
    return consent.bind_candidate(synthetic_authority(owner, feature), document_text)


def publish_synthetic_texts(monkeypatch, policies):
    """Test-only exact EN/TR documents; no runtime registry population."""
    from dataclasses import replace
    from hashlib import sha256
    from app.services import ai_consent_disclosures as disclosures
    # Synthetic layer contracts select their own versions explicitly when needed.
    monkeypatch.setattr(disclosures, "LAUNCH_VERSIONS", {})
    texts = {"en": "SYNTHETIC approved fixture", "tr": "SENTETİK onaylı test"}
    digests = tuple((k, sha256(v.encode()).hexdigest()) for k, v in texts.items())
    qualified = {key: replace(policy, texts=digests) for key, policy in policies.items()}
    monkeypatch.setattr(disclosures, "PUBLISHED_TEXTS", {
        (p.version, locale): body for p in qualified.values() for locale, body in texts.items()})
    return qualified


def allow_capability_authority(monkeypatch):
    """#533 Coach capability authority: ALLOW capture and the writer fence.

    For pre-existing Coach Training/Nutrition WRITE suites that predate the
    separate capability grant. ``capture_capability`` answers a synthetic
    authority at the ACTIVE operation's owner and generation (outside an
    operation it still refuses), and the capability half of the writer fence
    answers ALLOW. Real capture, grant isolation, revoke staleness and fencing
    are qualified by ``tests/test_coach_capability_authority{,_pg}.py``.
    """
    from app.services import ai_consent as consent, coach_capabilities

    def capture(owner, capability):
        operation = consent.current_operation()
        spec = coach_capabilities.spec(capability)
        if operation is None or operation.feature != 'coach' or spec is None:
            raise consent.ConsentDenied('AI_CONSENT_PATH_UNAVAILABLE')
        if operation.owner != owner:
            raise consent.ConsentDenied()
        return consent.CapabilityAuthority(owner, capability, spec.purpose,
                                           'synthetic-capability', operation.generation)
    monkeypatch.setattr(consent, 'capture_capability', capture)
    monkeypatch.setattr(consent, '_fence_capabilities', lambda *a, **kw: None)
    monkeypatch.setattr(consent, 'authorize_capabilities', lambda *a, **kw: None)
