"""Refused renewals get the app's 429 form: source shape and the deploy guards."""
import hashlib
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import axisai_nginx_bootstrap as boot  # noqa: E402
import axisai_nginx_renewal_answer as edit  # noqa: E402
import r6_ingress_admission as ingress  # noqa: E402

LIVE = (ROOT / "tests/fixtures/r6_nginx/fitx.live-2026-10-08.conf").read_bytes()
MIGRATED = boot.transform(LIVE, boot.sw.INCLUDE_PATH, 5000)


def test_answer_has_exactly_the_apps_error_form():
    assert (ROOT / "deploy/nginx" / edit.NAME).read_bytes() == edit.ANSWER
    error = json.loads(edit.ANSWER)["error"]
    assert error.pop("message") and error.pop("request_id")
    assert error == {"code": "AUTH_RATE_LIMITED", "retryable": True}


def test_the_edit_only_inserts_and_the_template_has_the_same_blocks():
    edited, rest = edit.transform(MIGRATED), MIGRATED
    serve = edit.SERVE % b"/etc/nginx/axisai"
    for block in (edit.MAP, edit.CHOICE, serve):
        assert edited.count(block) == 1
        edited = edited.replace(block, b"")
        assert (ROOT / "nginx.conf").read_bytes().count(block) == 1
    assert edited == rest
    assert b"proxy_pass" not in edit.MAP + edit.CHOICE + serve


@pytest.mark.parametrize("site", [
    edit.transform(MIGRATED),
    MIGRATED.replace(b"burst=60", b"burst=30"),
    MIGRATED.replace(b"rate=30r/s", b"rate=10r/s"),
    MIGRATED + MIGRATED,
    MIGRATED.replace(edit.LIMIT, b"    }\n" + edit.LIMIT),
], ids=["twice", "other-burst", "other-rate", "two-sites", "outside-location"])
def test_an_unexpected_site_is_refused(site):
    with pytest.raises(edit.Refused):
        edit.transform(site)


def admission(monkeypatch, site):
    """The deploy's own ingress check on the edited site (as in test_r6_adult_ingress)."""
    files = {
        "/etc/nginx/nginx.conf": b"events {} http { include /etc/nginx/sites-enabled/*; }",
        "/etc/nginx/axisai/active-web-upstream.conf": b"server 127.0.0.1:5001;\n",
        "/etc/nginx/sites-enabled/default": site,
        "/etc/letsencrypt/options-ssl-nginx.conf": b"ssl_session_timeout 1d;\n",
    }
    monkeypatch.setattr(ingress, "run", lambda argv, seconds=10: b"".join(
        b"# configuration file " + name.encode() + b":\n" + data + b"\n"
        for name, data in files.items()))
    monkeypatch.setattr(ingress, "trusted_file", lambda path: (
        files[path], hashlib.sha256(files[path]).hexdigest()))
    monkeypatch.setattr(ingress.glob, "glob", lambda pattern: (
        ["/etc/nginx/sites-enabled/default"] if pattern.endswith("sites-enabled/*")
        else [pattern] if pattern in files else []))
    monkeypatch.setattr(ingress.os.path, "lexists", lambda path: False)
    return ingress.configuration("blue")[1]


def topology(site):
    return boot.sw.classify_site(site, boot.sw.INCLUDE_PATH, 5000).kind


def test_the_next_deploy_still_accepts_the_edited_site(monkeypatch):
    edited = edit.transform(MIGRATED)
    assert topology(edited) == boot.sw.TOPOLOGY_MIGRATED
    assert admission(monkeypatch, edited) == {80, 443}


def test_why_the_answer_is_a_file_inside_the_existing_location(monkeypatch):
    """The obvious form (own location, `return 429`) would block every deploy."""
    own = edit.LOCATION.replace(b"/", b"= /api/v1/auth/refresh", 1)
    naive = MIGRATED.replace(edit.LOCATION, own + b"        proxy_pass http://axisai_web;\n    }\n"
                             + edit.LOCATION)
    assert topology(naive) == boot.sw.TOPOLOGY_PARTIAL
    answer = MIGRATED.replace(
        edit.LOCATION, b"    location @busy { return 429 '{}'; }\n" + edit.LOCATION)
    with pytest.raises(ingress.Hold):
        admission(monkeypatch, answer)
