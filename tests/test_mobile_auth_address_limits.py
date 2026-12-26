"""Many people share one internet address (mobile carriers, gyms).

The sign-in limits per address must let them through, while password guessing
stays bounded per username and per address.
"""
import time
from types import SimpleNamespace

import pytest

from app.blueprints import (
    mobile_api, mobile_password_recovery, mobile_registration,
)
from app.extensions import limiter
from app.services import mobile_auth, mobile_credentials

SHARED = {"REMOTE_ADDR": "192.0.2.10"}
OTHER = {"REMOTE_ADDR": "192.0.2.11"}


@pytest.fixture
def limits(app, monkeypatch):
    """Real limits; the sign-in service itself is not under test."""
    monkeypatch.setattr(mobile_api, "login_throttle_available", lambda: True)
    refused = mobile_auth.MobileAuthFailure(
        "AUTH_INVALID_CREDENTIALS", 401, False, "test")

    def login(username, password):
        if password != "right":
            raise refused
        raise mobile_auth.MobileAuthFailure(
            "AUTH_TEMPORARILY_UNAVAILABLE", 503, True, "test")

    monkeypatch.setattr(mobile_auth, "login", login)
    monkeypatch.setattr(
        mobile_auth, "refresh",
        lambda credential: (_ for _ in ()).throw(refused))
    # Limits that count refused sign-ins only are charged after the response, by a
    # hook that init_app installs. The shared test app starts with limits off.
    was_enabled = app.config["RATELIMIT_ENABLED"]
    app.config["RATELIMIT_ENABLED"] = True
    limiter.enabled = True
    limiter.init_app(app)
    limiter.reset()
    yield app.config
    limiter.reset()
    limiter.enabled = was_enabled
    app.config["RATELIMIT_ENABLED"] = was_enabled


def _refresh(client, credential, address=SHARED):
    return client.post("/api/v1/auth/refresh", environ_base=address,
                       json={"refresh_credential": credential})


def _login(client, username, password="wrong", address=SHARED):
    return client.post("/api/v1/auth/login", environ_base=address,
                       json={"username": username, "password": password})


def _codes(calls):
    return [call.status_code for call in calls]


def test_many_people_behind_one_address_can_renew(raw_client, limits):
    new = mobile_credentials.generate_credential
    assert 429 not in _codes(_refresh(raw_client, new()) for _ in range(120))


def test_one_sign_in_keeps_its_own_low_renewal_limit(raw_client, limits):
    mine = mobile_credentials.generate_credential()
    codes = _codes(_refresh(raw_client, mine) for _ in range(31))
    assert 429 not in codes[:30] and codes[30] == 429
    # From another address it is the same sign-in; a neighbour is unaffected.
    assert _refresh(raw_client, mine, OTHER).status_code == 429
    neighbour = mobile_credentials.generate_credential()
    assert _refresh(raw_client, neighbour).status_code != 429


def test_unreadable_credentials_never_use_up_a_neighbours_renewals(
        raw_client, limits):
    codes = _codes(_refresh(raw_client, "not-a-credential") for _ in range(31))
    assert codes[30] == 429
    neighbour = mobile_credentials.generate_credential()
    assert _refresh(raw_client, neighbour).status_code != 429


def test_the_renewal_limit_per_address_still_exists(raw_client, limits):
    limits["MOBILE_AUTH_REFRESH_IP_RATELIMIT"] = "2 per minute"
    new = mobile_credentials.generate_credential
    assert _codes(_refresh(raw_client, new()) for _ in range(3))[2] == 429
    assert _refresh(raw_client, new(), OTHER).status_code != 429


def test_many_people_behind_one_address_can_sign_in(raw_client, limits):
    codes = _codes(
        _login(raw_client, f"user{n}", "right") for n in range(61))
    assert 429 not in codes[:60] and codes[60] == 429


def test_guessing_one_password_stays_limited_per_username(raw_client, limits):
    codes = _codes(
        _login(raw_client, "victim", address={"REMOTE_ADDR": f"198.51.100.{n}"})
        for n in range(16))
    assert codes == [401] * 15 + [429]
    assert _login(raw_client, " VICTIM ", "right", OTHER).status_code == 429


def test_guessing_many_usernames_stays_limited_per_address(raw_client, limits):
    codes = _codes(_login(raw_client, f"user{n}") for n in range(31))
    assert codes == [401] * 30 + [429]


def test_accepted_sign_ins_do_not_use_up_the_limit_for_refused_ones(
        raw_client, limits):
    limits["MOBILE_AUTH_LOGIN_IP_FAILURE_RATELIMIT"] = "2 per minute"
    for n in range(5):
        assert _login(raw_client, f"user{n}", "right").status_code != 429
    assert _codes(_login(raw_client, f"other{n}") for n in range(3)) == [
        401, 401, 429]


@pytest.mark.parametrize("passed, left", [(0, 3600), (600, 3000), (3590, 10)])
def test_too_many_requests_names_the_time_that_is_left(
        raw_client, limits, monkeypatch, passed, left):
    import time as clock

    limits["MOBILE_AUTH_REFRESH_IP_RATELIMIT"] = "1 per hour"
    new = mobile_credentials.generate_credential
    started = clock.time()
    _refresh(raw_client, new())
    monkeypatch.setattr(mobile_api.time, "time", lambda: started + passed)
    response = _refresh(raw_client, new())
    assert response.status_code == 429
    assert response.json["error"]["code"] == "AUTH_RATE_LIMITED"
    assert left - 2 <= int(response.headers["Retry-After"]) <= min(3600, left + 2)


def test_the_full_window_is_named_when_the_limit_store_fails(
        raw_client, limits, monkeypatch):
    limits["MOBILE_AUTH_REFRESH_IP_RATELIMIT"] = "1 per hour"
    new = mobile_credentials.generate_credential
    _refresh(raw_client, new())

    def broken(*_args):
        raise ConnectionError("limit store unavailable")

    monkeypatch.setattr(limiter.limiter, "get_window_stats", broken)
    response = _refresh(raw_client, new())
    assert response.status_code == 429
    assert response.headers["Retry-After"] == "3600"


def test_the_longest_full_window_is_named(raw_client, limits):
    """Minute and hour used up: a minute of waiting would only be refused again."""
    limits["MOBILE_AUTH_REFRESH_IP_RATELIMIT"] = "2 per minute; 2 per hour"
    new = mobile_credentials.generate_credential
    for _ in range(2):
        assert _refresh(raw_client, new()).status_code == 401
    response = _refresh(raw_client, new())
    assert response.status_code == 429
    assert 3590 <= int(response.headers["Retry-After"]) <= 3600


def test_a_window_with_room_does_not_lengthen_the_wait(raw_client, limits):
    limits["MOBILE_AUTH_REFRESH_IP_RATELIMIT"] = "2 per minute; 50 per hour"
    new = mobile_credentials.generate_credential
    for _ in range(2):
        _refresh(raw_client, new())
    assert int(_refresh(raw_client, new()).headers["Retry-After"]) <= 60


def test_equal_values_for_the_two_address_limits_stay_separate(raw_client, limits):
    limits["MOBILE_AUTH_LOGIN_IP_RATELIMIT"] = "10 per minute"
    limits["MOBILE_AUTH_LOGIN_IP_FAILURE_RATELIMIT"] = "10 per minute"
    codes = _codes(_login(raw_client, f"user{n}") for n in range(11))
    assert codes == [401] * 10 + [429]


def test_accepted_sign_ins_never_lock_a_username(raw_client, limits):
    codes = _codes(_login(raw_client, "often", "right", {
        "REMOTE_ADDR": f"198.51.100.{n}"}) for n in range(20))
    assert 429 not in codes


def test_an_overlong_username_is_refused_and_never_stored(
        app, raw_client, limits, monkeypatch):
    monkeypatch.setattr(mobile_auth, "login", lambda *_: pytest.fail("called"))
    assert _login(raw_client, "x" * 255).status_code == 400
    with app.test_request_context(json={"username": "x" * 255}):
        assert len(mobile_api._login_username_key()) < 64


@pytest.mark.parametrize("field, key", [
    ("username", lambda: mobile_api._login_username_key()),
    ("username", lambda: mobile_registration._verify_username_key()),
    ("username", lambda: mobile_registration._resend_username_key()),
    ("email", lambda: mobile_registration._register_email_key()),
    ("identifier", lambda: mobile_password_recovery._forgot_identifier_key()),
    ("identifier", lambda: mobile_password_recovery._reset_identifier_key()),
])
def test_a_broken_character_still_gives_a_key_redis_can_store(app, field, key):
    """Else the limiter takes the error for an outage and starts empty counters."""
    body = '{"%s": "a\\ud800"}' % field
    with app.test_request_context(
            data=body, method="POST", content_type="application/json"):
        assert key().encode("utf-8")
        assert key() != mobile_api.get_remote_address()


def test_the_wait_is_never_shorter_than_one_second(
        raw_client, limits, monkeypatch):
    limits["MOBILE_AUTH_REFRESH_IP_RATELIMIT"] = "1 per hour"
    new = mobile_credentials.generate_credential
    _refresh(raw_client, new())
    # Only the handler's clock is ahead; the limit store still refuses.
    ahead = SimpleNamespace(time=lambda: time.time() + 3700)
    monkeypatch.setattr(mobile_api, "time", ahead)
    assert _refresh(raw_client, new()).headers["Retry-After"] == "1"


def test_the_first_window_is_named_when_the_others_cannot_be_read(
        raw_client, limits, monkeypatch):
    limits["MOBILE_AUTH_REFRESH_IP_RATELIMIT"] = "1 per minute; 9 per hour"
    new = mobile_credentials.generate_credential
    _refresh(raw_client, new())

    real = limiter.limiter.get_window_stats
    reads = []

    def second_read_fails(*args):
        reads.append(args)
        if len(reads) > 1:
            raise ConnectionError("limit store unavailable")
        return real(*args)

    monkeypatch.setattr(limiter.limiter, "get_window_stats", second_read_fails)
    halfway = SimpleNamespace(time=lambda: time.time() + 30)
    monkeypatch.setattr(mobile_api, "time", halfway)
    assert 25 <= int(_refresh(raw_client, new()).headers["Retry-After"]) <= 31
