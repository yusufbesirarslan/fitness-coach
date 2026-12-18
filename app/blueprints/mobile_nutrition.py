"""Mobile-authenticated nutrition contract, attached to the `/api/v1` blueprint.

Registered on the existing `mobile_api` blueprint rather than a second one, so
the versioned surface, the `Cache-Control: no-store` policy, the throttling
handler and the error envelope stay single-sourced — and so the approved-route
gate in tests/test_mobile_auth_feature_gate.py keeps covering every `/api/v1`
route there is instead of quietly stopping at the auth ones.

The web nutrition routes are untouched. They are unreachable from the app for a
structural reason, not an oversight: `@require_auth` resolves a Flask-Login
cookie plus a `cognito_sid` session value and answers a browser, and a native
client has neither. Bolting `@require_mobile_auth` onto them would also have
published their ambiguities — `DD.MM` days, no entry identity, naive timestamps,
fabricated zeroes — as the mobile contract. This is an adapter over the same
canonical ledger instead.
"""
from flask import current_app, g, jsonify, request

from app.blueprints.mobile_api import bp, mobile_error
from app.extensions import db
from app.mobile_auth_middleware import require_mobile_auth
from app.observability import current_request_id
from app.services import food_display_locale, mobile_nutrition
from app.services import (fatsecret_egress_policy, food_search_vocabulary,
                          mobile_food_discovery)
from app.services.barcode import normalize_barcode
from app.services.provider_food_snapshot import UnsupportedPortionConversion
from app.services import meal_idempotency, mobile_log_food
from app.services import mobile_diary_mutation
from app.timeutil import day_key


@bp.get("/nutrition/diary/today")
@require_mobile_auth
@food_display_locale.read_locale
def nutrition_diary_today():
    """The canonical diary day for the authenticated mobile user.

    The user comes from the verified Bearer credential (`g.mobile_user`) and
    from nowhere else — there is no account parameter to tamper with, so there
    is no cross-user read to defend against downstream.
    """
    try:
        payload = mobile_nutrition.build_diary_day(
            g.mobile_user.id, current_app.config["SECRET_KEY"],
            **({"locale": g.food_display_locale} if g.food_display_locale else {}))
    except Exception as error:
        # Fail closed with a nutrition-shaped error instead of falling through
        # to the blueprint's auth-flavoured handler: a storage fault here is not
        # an authentication outcome, and a client that read it as one would
        # discard a perfectly good session and send the user back to login.
        # The log line carries a type name and a request id — never a meal,
        # a macro, a target or an account identifier.
        try:
            db.session.rollback()
        except Exception:
            pass
        current_app.logger.error(
            "mobile_nutrition event=diary_read_failed error_type=%s "
            "request_id=%s", type(error).__name__, current_request_id())
        return mobile_error(
            "NUTRITION_TEMPORARILY_UNAVAILABLE",
            "Nutrition data is temporarily unavailable.", 503, True)
    return jsonify(payload)


def _discovery_failure(error):
    current_app.logger.error(
        "mobile_nutrition event=food_discovery_failed error_type=%s request_id=%s",
        type(error).__name__, current_request_id())
    return mobile_error(
        "FOOD_PROVIDER_UNAVAILABLE",
        "Food discovery is temporarily unavailable.", 503, True)


def _invalid_concept():
    return mobile_error("INVALID_FOOD_CONCEPT", "Invalid food concept.", 400, False)


def _concept_search(concept_id):
    """Search one AxisAI concept chosen by the user (PD8).

    The provider receives only the concept's AxisAI-authored search term;
    nothing from the request but the validated identifier is used.
    """
    if "q" in request.args or not food_search_vocabulary.valid_concept_id(concept_id):
        return _invalid_concept()
    entry = food_search_vocabulary.concept(concept_id)
    if entry is None:
        return _invalid_concept()
    resolution = food_search_vocabulary.Resolution("concept", entry, [], [])
    try:
        foods = mobile_food_discovery.search(entry["search_term"])
        foods = [dict(food, **food_display_locale.name_fields(
            food["name"], g.food_display_locale)) for food in foods]
    except Exception as error:
        return _discovery_failure(error)
    return jsonify({"foods": foods,
                    "resolution": food_search_vocabulary.wire(resolution)})


# F5: a JSON body of one small string; anything larger is not a food query.
MAX_SEARCH_BODY_BYTES = 1024


def _invalid_query():
    return mobile_error("INVALID_FOOD_QUERY", "Invalid food query.", 400, False)


def _body_query():
    """The typed text of a ``POST`` search: exactly ``{"q": "<text>"}``, else ``None``.

    F5: typed text travels only in the request body. nginx writes the raw
    request line (path and query string) into every request-bound error-log
    entry and that cannot be configured, so a query string is never accepted
    for free text; the body is never logged by nginx, Gunicorn, the app or
    Sentry (``max_request_body_size="never"``).
    """
    if request.args or request.content_length is None or \
            request.content_length > MAX_SEARCH_BODY_BYTES:
        return None
    body = request.get_json(silent=True)
    if not isinstance(body, dict) or set(body) != {"q"} or type(body["q"]) is not str:
        return None
    return body["q"]


@bp.route("/nutrition/foods/search", methods=["GET", "POST"])
@require_mobile_auth
@food_display_locale.read_locale
def nutrition_food_search():
    if request.method == "GET":
        # Only an AxisAI concept identifier may be in the URL. Typed text in
        # ``?q=`` is refused (F5) so no client can put it back in a URL.
        concept_id = request.args.get("concept")
        if concept_id is not None:
            return _concept_search(concept_id)
        return _invalid_query()
    raw_query = _body_query()
    if raw_query is None:
        return _invalid_query()
    query = raw_query.strip()
    if not 2 <= len(query) <= fatsecret_egress_policy.MAX_QUERY_CHARS:
        return _invalid_query()
    # Screen the submitted text so that trimming cannot hide control characters.
    rule = fatsecret_egress_policy.withheld_search_rule(raw_query)
    if rule is not None:
        # Egress policy: no FatSecret request. The existing empty answer, so
        # every shipped client shows its no-match copy and manual logging.
        # Rule label only: never the query or any part of it.
        current_app.logger.info(
            "mobile_nutrition event=food_query_withheld rule=%s request_id=%s",
            rule, current_request_id())
        return jsonify({"foods": []})
    # PD8 whole-query vocabulary resolution (FD-3 vocabulary-only egress).
    # Only a recognised concept reaches the provider, and only with its
    # AxisAI-authored search term. Every other outcome (choice, regional,
    # brand, and ``none`` with its "did you mean" suggestions) answers locally:
    # the user's text never leaves AxisAI. An unavailable vocabulary resolves
    # to ``none`` and therefore also fails closed. Outcome kind only in logs.
    resolution = food_search_vocabulary.resolve(query)
    current_app.logger.info(
        "mobile_nutrition event=food_query_resolved kind=%s request_id=%s",
        resolution.kind, current_request_id())
    if resolution.kind != "concept":
        return jsonify({"foods": [],
                        "resolution": food_search_vocabulary.wire(resolution)})
    try:
        foods = mobile_food_discovery.search(resolution.entry["search_term"])
        foods = [dict(food, **food_display_locale.name_fields(
            food["name"], g.food_display_locale)) for food in foods]
    except Exception as error:
        return _discovery_failure(error)
    return jsonify({"foods": foods,
                    "resolution": food_search_vocabulary.wire(resolution)})


@bp.get("/nutrition/foods/fatsecret/<food_id>/servings")
@require_mobile_auth
@food_display_locale.read_locale
def nutrition_food_servings(food_id):
    if not food_id or len(food_id) > 128:
        return mobile_error("INVALID_FOOD_ID", "Invalid food identifier.", 400, False)
    try:
        food = mobile_food_discovery.servings(food_id)
    except Exception as error:
        return _discovery_failure(error)
    if not food:
        return mobile_error("FOOD_NOT_FOUND", "Food was not found.", 404, False)
    return jsonify({"food": dict(food, **food_display_locale.name_fields(
        food["name"], g.food_display_locale))})


@bp.get("/nutrition/foods/barcode")
@require_mobile_auth
@food_display_locale.read_locale
def nutrition_food_barcode():
    code = request.args.get("code", "").strip()
    if not code.isascii() or not code.isdigit() or not normalize_barcode(code):
        return mobile_error("INVALID_BARCODE", "Invalid barcode.", 400, False)
    try:
        food = mobile_food_discovery.barcode_lookup(code)
    except Exception as error:
        return _discovery_failure(error)
    if not food:
        return mobile_error("FOOD_NOT_FOUND", "Food was not found.", 404, False)
    return jsonify({"food": dict(food, **food_display_locale.name_fields(
        food["name"], g.food_display_locale))})


@bp.post("/nutrition/logs")
@require_mobile_auth
@food_display_locale.read_locale
def nutrition_log_food():
    key = meal_idempotency.read_idempotency_key()
    if key is None:
        return mobile_error(
            "INVALID_IDEMPOTENCY_KEY", "A valid Idempotency-Key is required.",
            400, False)
    try:
        command = mobile_log_food.parse_command(request.get_json(silent=True))
        entry, created = mobile_log_food.log_food(g.mobile_user.id, key, command)
    except mobile_log_food.InvalidLogFoodCommand:
        return mobile_error(
            "INVALID_LOG_FOOD_COMMAND", "Invalid LogFood command.", 400, False)
    except mobile_log_food.IdempotencyConflict:
        return mobile_error(
            "IDEMPOTENCY_CONFLICT",
            "The Idempotency-Key belongs to a different command.", 409, False)
    except UnsupportedPortionConversion:
        return _unsupported_portion()
    except mobile_log_food.ProviderFoodNotFound:
        return mobile_error("FOOD_NOT_FOUND", "Food was not found.", 404, False)
    except mobile_log_food.ProviderPersistenceHeld:
        # D-B2 hold. Existing code: the shipped client maps it to its
        # provider-unavailable log copy; not retryable (retry cannot succeed).
        return mobile_error(
            "FOOD_PROVIDER_UNAVAILABLE",
            "Logging this food is unavailable. Add it manually instead.", 503, False)
    except Exception as error:
        try:
            db.session.rollback()
        except Exception:
            pass
        current_app.logger.error(
            "mobile_nutrition event=log_food_failed error_type=%s request_id=%s",
            type(error).__name__, current_request_id())
        return mobile_error(
            "NUTRITION_TEMPORARILY_UNAVAILABLE",
            "Nutrition data is temporarily unavailable.", 503, True)
    response = jsonify({
        "meal": mobile_log_food.response_meal(
            entry, current_app.config["SECRET_KEY"], g.mobile_user.id,
            locale=g.food_display_locale)
    })
    response.status_code = 201 if created else 200
    return response


@bp.post("/nutrition/menu/log")
@require_mobile_auth
def nutrition_menu_log():
    from app.services.mobile_log_food.menu_confirmation import parse_menu_confirmation
    from app.services.mobile_menu import InvalidItemProof, ItemProofExpired

    key = meal_idempotency.read_idempotency_key()
    if key is None:
        return mobile_error("INVALID_IDEMPOTENCY_KEY",
                            "A valid Idempotency-Key is required.", 400, False)
    try:
        if request.mimetype != "application/json":
            raise mobile_log_food.InvalidLogFoodCommand()
        user_id = g.mobile_user.id
        command = parse_menu_confirmation(
            request.get_json(silent=True), current_app.config["SECRET_KEY"], user_id)
        entry, created = mobile_log_food.log_food(user_id, key, command)
        response = jsonify({"meal": mobile_log_food.response_meal(
            entry, current_app.config["SECRET_KEY"], user_id)})
        response.status_code = 201 if created else 200
        return response
    except mobile_log_food.InvalidLogFoodCommand:
        return mobile_error("INVALID_MENU_LOG_COMMAND", "Invalid menu confirmation.", 400, False)
    except ItemProofExpired:
        db.session.rollback()
        return mobile_error("MENU_ITEM_EXPIRED", "Menu confirmation has expired.", 410, False)
    except InvalidItemProof:
        return mobile_error("INVALID_MENU_ITEM_PROOF", "Invalid menu confirmation proof.", 400, False)
    except mobile_log_food.IdempotencyConflict:
        return mobile_error("IDEMPOTENCY_CONFLICT",
                            "The Idempotency-Key belongs to a different command.", 409, False)
    except Exception as error:
        try:
            db.session.rollback()
        except Exception:
            pass
        current_app.logger.error(
            "mobile_nutrition event=menu_log_failed error_type=%s request_id=%s",
            type(error).__name__, current_request_id())
        return mobile_error("NUTRITION_TEMPORARILY_UNAVAILABLE",
                            "Nutrition data is temporarily unavailable.", 503, True)


def _mutation_precondition():
    try:
        return mobile_diary_mutation.parse_if_match(
            request.headers.get("If-Match")), None
    except mobile_diary_mutation.MissingPrecondition:
        return None, mobile_error(
            "DIARY_PRECONDITION_REQUIRED",
            "An If-Match precondition is required.", 428, False)
    except mobile_diary_mutation.InvalidPrecondition:
        return None, mobile_error(
            "INVALID_DIARY_PRECONDITION",
            "The If-Match precondition is invalid.", 400, False)


def _mutation_error(code, message, status):
    try:
        db.session.rollback()
    except Exception:
        pass
    return mobile_error(code, message, status, False)


def _unsupported_portion():
    return _mutation_error("UNSUPPORTED_PORTION_CONVERSION",
                           "This serving has no supported gram conversion.", 422)


@bp.patch("/nutrition/logs/<entry_token>")
@require_mobile_auth
@food_display_locale.read_locale
def nutrition_set_log_slot(entry_token):
    revision, error_response = _mutation_precondition()
    if error_response is not None:
        return error_response
    try:
        command = mobile_diary_mutation.parse_mutation_command(
            request.get_json(silent=True))
        mutate = (mobile_diary_mutation.set_portion
                  if isinstance(command, mobile_diary_mutation.SetPortionCommand)
                  else mobile_diary_mutation.set_slot)
        meal = mutate(
            g.mobile_user.id,
            day_key(),
            entry_token,
            revision,
            command,
            current_app.config["SECRET_KEY"],
        )
    except UnsupportedPortionConversion:
        return _unsupported_portion()
    except mobile_diary_mutation.DiaryPortionNotEditable:
        return _mutation_error("DIARY_PORTION_NOT_EDITABLE",
                               "This meal has no editable provider portion.", 422)
    except mobile_log_food.ProviderFoodNotFound:
        return _mutation_error("FOOD_NOT_FOUND", "Food was not found.", 404)
    except mobile_log_food.ProviderPersistenceHeld:
        return _mutation_error("FOOD_PROVIDER_UNAVAILABLE",
                               "Editing this food is unavailable.", 503)
    except mobile_diary_mutation.InvalidDiaryMutation:
        return _mutation_error(
            "INVALID_DIARY_MUTATION", "Invalid diary mutation.", 400)
    except mobile_diary_mutation.EntryNotFound:
        return _mutation_error(
            "DIARY_ENTRY_NOT_FOUND", "Diary entry was not found.", 404)
    except mobile_diary_mutation.StaleDiaryEntry:
        return _mutation_error(
            "STALE_DIARY_ENTRY", "Diary entry has changed.", 412)
    except Exception as error:
        try:
            db.session.rollback()
        except Exception:
            pass
        current_app.logger.error(
            "mobile_nutrition event=diary_mutation_failed error_type=%s "
            "request_id=%s", type(error).__name__, current_request_id())
        return mobile_error(
            "NUTRITION_TEMPORARILY_UNAVAILABLE",
            "Nutrition data is temporarily unavailable.", 503, True)
    return jsonify({"meal": meal})


@bp.delete("/nutrition/logs/<entry_token>")
@require_mobile_auth
def nutrition_delete_log(entry_token):
    revision, error_response = _mutation_precondition()
    if error_response is not None:
        return error_response
    if request.get_data(cache=True):
        return _mutation_error(
            "INVALID_DIARY_MUTATION", "Invalid diary mutation.", 400)
    try:
        mobile_diary_mutation.delete_entry(
            g.mobile_user.id,
            day_key(),
            entry_token,
            revision,
            current_app.config["SECRET_KEY"],
        )
    except mobile_diary_mutation.EntryNotFound:
        return _mutation_error(
            "DIARY_ENTRY_NOT_FOUND", "Diary entry was not found.", 404)
    except mobile_diary_mutation.StaleDiaryEntry:
        return _mutation_error(
            "STALE_DIARY_ENTRY", "Diary entry has changed.", 412)
    except mobile_diary_mutation.SummarizedDiaryEntry:
        return _mutation_error(
            "DIARY_ENTRY_SUMMARIZED",
            "This entry is now part of the day total and cannot be deleted.", 409)
    except Exception as error:
        try:
            db.session.rollback()
        except Exception:
            pass
        current_app.logger.error(
            "mobile_nutrition event=diary_delete_failed error_type=%s "
            "request_id=%s", type(error).__name__, current_request_id())
        return mobile_error(
            "NUTRITION_TEMPORARILY_UNAVAILABLE",
            "Nutrition data is temporarily unavailable.", 503, True)
    return "", 204
