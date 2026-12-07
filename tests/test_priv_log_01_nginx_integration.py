"""PRIV-LOG-01 live proof on a disposable, unprivileged nginx (CI job r6-nginx-integration).

Runs only with FITX_R6_NGINX_IT=1, on the R6 harness: the exact audited live
Certbot site (tests/fixtures/r6_nginx), migrated as production is since R6-02B,
under an http{} block whose ``access_log`` uses the built-in ``combined``
format exactly like the distribution nginx.conf on the host. The same synthetic
requests go through the site before and after the reviewed edit
(tests/priv_log_support.patch_site); only synthetic canaries are used.
"""
import http.client
import os
import re
from urllib.parse import quote

import pytest

from test_r6_nginx_integration import (  # noqa: F401  (module skips itself without FITX_R6_NGINX_IT=1)
    HOST, LIVE, _ctx, backends, boot, free_port, nginx, request, sw, wait_for)
import axisai_nginx_log_privacy as privacy  # noqa: E402  (scripts/ is on sys.path via the harness)
from priv_log_support import TEMPLATE, patch_site  # noqa: E402

MIGRATED = boot.transform(LIVE, sw.INCLUDE_PATH, 5000)
SEARCH = "PRIVLOG01-search tavuk göğsü"
PROVIDER = "PRIVLOG01-provider yulaf"
BARCODE = "8690000000017"
TOKEN = "PRIVLOG01-token"
REFERER = "https://axisaiapp.com/nutrition?PRIVLOG01-referer"
LINE = re.compile(
    r'^(?P<ip>\S+) - - \[[^\]]+\] "(?P<method>\S+) (?P<path>\S+) (?P<proto>\S+)" '
    r'(?P<status>\d{3}) (?P<bytes>\d+) "(?P<referer>[^"]*)" "(?P<ua>[^"]*)" '
    r'rt=(?P<rt>[\d.]+) uct=(?P<uct>\S+) uht=(?P<uht>\S+) urt=(?P<urt>\S+) '
    r'us=(?P<us>\S+) ua=(?P<upstream>\S+) lr=(?P<lr>\S+) rid=(?P<rid>[0-9a-f]{32}) host=(?P<host>\S+)$')


def runnable(ngx, site):
    """The site's real log path, pointed at the harness's own access log file."""
    return site.replace(b"/var/log/nginx/access.log", str(ngx.tmp / "var" / "access.log").encode())


def access_log(ngx):
    path = ngx.tmp / "var" / "access.log"
    return path.read_bytes() if path.exists() else b""


def exercise(ngx):
    """One food search, one barcode lookup, the backend's hairpin FatSecret
    call and a plain-HTTP search caught by Certbot's redirect server."""
    seen = []
    for path, headers in (
        ("/api/v1/nutrition/foods/search?q=" + quote(SEARCH),
         {"Authorization": "Bearer " + TOKEN, "Referer": REFERER}),
        ("/api/v1/nutrition/foods/barcode?code=" + BARCODE, {"Authorization": "Bearer " + TOKEN}),
        ("/fatsecret/rest/server.api?method=foods.search&search_expression=" + quote(PROVIDER)
         + "&format=json", {"Authorization": "Bearer " + TOKEN}),
    ):
        status, hdrs, body = request(ngx, path=path, headers=headers)
        seen.append((path, status, hdrs.get("x-backend"), body))
    status, hdrs, _ = request(ngx, path="/api/v1/nutrition/foods/search?q=" + quote(SEARCH), tls=False)
    seen.append(("http", status, hdrs.get("location"), None))
    return seen


def run_site(ngx, site):
    ngx.write_site(runnable(ngx, site))
    dump = ngx.dump()
    offset = len(access_log(ngx))
    ngx.start()
    seen = exercise(ngx)
    ngx.stop()
    return seen, access_log(ngx)[offset:].decode("utf-8", "replace"), dump


def test_query_text_leaves_the_access_log_and_nothing_else_changes(nginx):
    ngx = nginx
    ngx.write_include(ngx.ports["legacy"])

    seen_before, log_before, dump_before = run_site(ngx, MIGRATED)
    # synthetic leak reproduction on the audited live site: every query reaches the log
    for canary in (quote(SEARCH), quote(PROVIDER), "code=" + BARCODE, "PRIVLOG01-referer"):
        assert canary in log_before, canary
    assert privacy.check(dump_before, TEMPLATE)[0]                 # checker flags it too

    seen_after, log_after, dump_after = run_site(ngx, patch_site(MIGRATED))
    assert privacy.check(dump_after, TEMPLATE)[0] == []

    # responses, routing, forwarded query and auth headers are unchanged
    assert seen_after == seen_before
    assert [s[1:3] for s in seen_after] == [
        (200, "legacy"), (200, "legacy"), (200, "fatsecret"), (301, f"https://{HOST}" + seen_after[0][0])]

    for forbidden in ("PRIVLOG01", BARCODE, "search_expression", "q=", "code=", "Bearer", "?"):
        assert forbidden not in log_after, forbidden
    lines = [LINE.match(line) for line in log_after.splitlines()]
    assert len(lines) == 4 and all(lines), log_after
    search, barcode, provider, redirect = (m.groupdict() for m in lines)
    legacy, fatsecret = f"127.0.0.1:{ngx.ports['legacy']}", f"127.0.0.1:{ngx.ports['fatsecret']}"
    assert (search["method"], search["path"], search["proto"], search["status"]) == (
        "GET", "/api/v1/nutrition/foods/search", "HTTP/1.1", "200")
    assert (search["us"], search["upstream"], search["lr"], search["host"], search["ip"]) == (
        "200", legacy, "PASSED", HOST, "127.0.0.1")
    assert search["referer"] == "https://axisaiapp.com/nutrition"
    assert float(search["rt"]) >= 0 and search["urt"] != "-" and search["uct"] != "-"
    assert (barcode["path"], barcode["status"], barcode["upstream"]) == (
        "/api/v1/nutrition/foods/barcode", "200", legacy)
    assert (provider["path"], provider["status"], provider["us"], provider["upstream"], provider["lr"]) == (
        "/fatsecret/rest/server.api", "200", "200", fatsecret, "-")
    assert (redirect["path"], redirect["status"], redirect["us"]) == (
        "/api/v1/nutrition/foods/search", "301", "-")
    assert len({m["rid"] for m in (search, barcode, provider, redirect)}) == 4


def test_rate_limiting_still_applies_and_rejections_stay_observable(nginx):
    ngx = nginx
    ngx.write_include(ngx.ports["legacy"])
    ngx.write_site(runnable(ngx, patch_site(MIGRATED)))
    ngx.start()
    err_offset = ngx.err.stat().st_size if ngx.err.exists() else 0
    offset = len(access_log(ngx))
    path = "/api/v1/nutrition/foods/search?q=" + quote("PRIVLOG01-burst")
    statuses = []
    conn = http.client.HTTPSConnection("127.0.0.1", ngx.ports["https"], context=_ctx(), timeout=15)
    try:
        while statuses.count(503) < 5 and len(statuses) < 1000:
            conn.request("GET", path, headers={"Host": HOST})
            resp = conn.getresponse()
            resp.read()
            statuses.append(resp.status)
    finally:
        conn.close()
    ngx.stop()
    assert statuses.count(503) >= 5 and statuses[0] == 200, statuses[:5]

    log = access_log(ngx)[offset:].decode()
    assert "PRIVLOG01" not in log and "q=" not in log
    rows = [LINE.match(line).groupdict() for line in log.splitlines()]
    assert len(rows) == len(statuses)
    rejected = [r for r in rows if r["lr"] == "REJECTED"]
    assert len(rejected) == statuses.count(503)
    assert {(r["status"], r["us"], r["path"]) for r in rejected} == {
        ("503", "-", "/api/v1/nutrition/foods/search")}
    # RESIDUAL R1 (deploy/nginx/README.md "Access log"): nginx appends the raw
    # request line to every error-log entry and that cannot be configured, so a
    # rejected GET with a query still writes it to error.log. Pinned so the
    # documentation stays true; if this starts failing, update the README.
    # F5 closes this for Food Search by moving typed text into a POST body (the
    # app refuses GET ?q=); see test_f5_body_search_keeps_typed_text_out_of_both_logs_under_errors.
    assert quote("PRIVLOG01-burst") in ngx.err.read_bytes()[err_offset:].decode("utf-8", "replace")


@pytest.mark.skipif(os.environ.get("FITX_R6_CERTBOT_GATE") != "1", reason="needs certbot-nginx (CI job)")
def test_certbot_parser_sees_identical_vhosts_after_the_access_log_edit(tmp_path):
    root = tmp_path / "nginx"
    (root / "sites-available").mkdir(parents=True)
    (root / "sites-enabled").mkdir()
    (root / "nginx.conf").write_text(f"events {{}}\nhttp {{\n    include {root}/sites-enabled/*;\n}}\n")
    site = root / "sites-available" / "fitx"
    site.write_bytes(MIGRATED)
    (root / "sites-enabled" / "default").symlink_to(site)
    (tmp_path / "backup").mkdir()
    bcfg = boot.BootConfig(sw=sw.Config(site_path=str(site)), sites_enabled=str(root / "sites-enabled"),
                           nginx_root=str(root), backup_dir=str(tmp_path / "backup"))
    boot.certbot_gate(patch_site(MIGRATED), bcfg)    # renewals parse the edited site identically
    assert any(ssl_on and HOST in names for names, ssl_on, _a, _f in boot._vhost_signature(str(root)))


@pytest.mark.parametrize('writer', ['include-log', 'set-path', 'include-set', 'capture'])
def test_r1_real_nginx_adversarial_leaks_are_rejected(nginx, writer):
    """Syntax-valid nginx, actual emitted access records, and the full dump.

    The old checker accepted include-log and set-path; every mutation must
    now be rejected. Only synthetic verification traffic reaches loopback.
    """
    ngx = nginx
    ngx.write_include(ngx.ports['legacy'])
    leak = ngx.tmp / 'var' / 'leak.log'
    snippet = ngx.root / 'unsafe.conf'
    inner = ngx.root / 'nested.conf'
    if writer == 'include-log':
        inner.write_text(f'access_log {leak} combined;\n')
        snippet.write_text(f'include {inner};\n')
        directive = f'include {snippet};'
    elif writer == 'include-set':
        snippet.write_text('set $axisai_log_path $request_uri;\n')
        directive = f'include {snippet};'
    elif writer == 'capture':
        directive = 'if ($request_uri ~ "(?<axisai_lp>.+)") { set $axisai_log_path $axisai_lp; }'
    else:
        directive = 'set $axisai_log_path $request_uri;'
    site = patch_site(MIGRATED).replace(b'    location / {\n',
                                      f'    location / {{\n        {directive}\n'.encode(), 1)
    ngx.write_site(runnable(ngx, site))
    dump = ngx.dump()  # also proves nginx -t succeeds
    assert privacy.check(dump, TEMPLATE)[0], writer
    ngx.start()
    try:
        assert request(ngx, path='/api/v1/nutrition/foods/search?q=SYNTHETIC_R1_CANARY')[0] == 200
    finally:
        ngx.stop()
    records = leak.read_bytes() if writer == 'include-log' else access_log(ngx)
    assert b'SYNTHETIC_R1_CANARY' in records, 'adversarial configuration must actually leak'


DETAIL = "/api/v1/nutrition/foods/fatsecret/:food_id/servings"
DETAIL_TARGETS = [
    "/api/v1/nutrition/foods/fatsecret/35755/servings",
    "/api/v1/nutrition/foods/fatsecret/PRIVLOG01-detail%20name/servings",
    "/api/v1/nutrition/foods/fatsecret/PRIVLOG01-detail%40mail.co/servings?q=PRIVLOG01-q",
    "/API/V1/Nutrition/Foods/FatSecret/PRIVLOG01-case/servings",
    "//api//v1/nutrition/foods/fatsecret/PRIVLOG01-slash/servings",
    "/api/v1/nutrition/foods/%66atsecret/PRIVLOG01-encoded/servings",
    "/api%2Fv1/nutrition/foods/fatsecre%74/PRIVLOG01-encoded2/servings",
    # absolute-form request line: nginx's $request_uri is the path part
    f"https://{HOST}/api/v1/nutrition/foods/fatsecret/PRIVLOG01-absolute/servings",
]


def test_fatsecret_detail_segment_is_masked_and_diagnostics_kept(nginx):
    """#547 c7240107959 F2 (source only): the caller's detail segment never
    reaches the access log; forwarding, status, latency, upstream, limit and
    request-id fields are unchanged, and unrelated routes keep their path."""
    ngx = nginx
    ngx.write_include(ngx.ports["legacy"])
    ngx.write_site(runnable(ngx, patch_site(MIGRATED)))
    assert privacy.check(ngx.dump(), TEMPLATE)[0] == []
    offset = len(access_log(ngx))
    ngx.start()
    try:
        seen = [request(ngx, path=target, headers={"Authorization": "Bearer " + TOKEN})[0]
                for target in DETAIL_TARGETS]
        other = request(ngx, path="/api/v1/nutrition/diary/today")[0]
    finally:
        ngx.stop()
    log = access_log(ngx)[offset:].decode("utf-8", "replace")
    for forbidden in ("PRIVLOG01", "35755", "Bearer", "?", "%"):
        assert forbidden not in log, forbidden
    rows = [LINE.match(line) for line in log.splitlines()]
    assert len(rows) == len(DETAIL_TARGETS) + 1 and all(rows), log
    detail, unrelated = [m.groupdict() for m in rows[:-1]], rows[-1].groupdict()
    assert {r["path"] for r in detail} == {DETAIL}
    assert [int(r["status"]) for r in detail] == seen
    for row in detail:
        assert (row["method"], row["proto"], row["host"], row["lr"]) == ("GET", "HTTP/1.1", HOST, "PASSED")
        assert row["us"] != "-" and row["upstream"] != "-" and float(row["rt"]) >= 0
    assert len({r["rid"] for r in detail}) == len(DETAIL_TARGETS)
    assert unrelated["path"] == "/api/v1/nutrition/diary/today" and int(unrelated["status"]) == other


def _post_search(ngx, marker, until_status, limit=1000):
    """POST the F5 body search (the shipped-client transport) until ``until_status`` is seen 5 times."""
    import json as _json
    body = _json.dumps({"q": marker}).encode()
    statuses = []
    conn = http.client.HTTPSConnection("127.0.0.1", ngx.ports["https"], context=_ctx(), timeout=15)
    try:
        while statuses.count(until_status) < 5 and len(statuses) < limit:
            conn.request("POST", "/api/v1/nutrition/foods/search", body=body,
                         headers={"Host": HOST, "Content-Type": "application/json",
                                  "Authorization": "Bearer " + TOKEN})
            resp = conn.getresponse()
            resp.read()
            statuses.append(resp.status)
    finally:
        conn.close()
    return statuses


def test_f5_body_search_keeps_typed_text_out_of_both_logs_under_errors(nginx):
    """F5: typed Food Search text travels only in the POST body, so the error-log
    request line (R1, not configurable) and the access log carry no query text,
    while rate limiting and upstream failures stay observable in both logs.
    Synthetic markers only."""
    ngx = nginx
    marker = "PRIVLOG01-F5 tavuk göğsü ahmet"
    ngx.write_include(ngx.ports["legacy"])
    ngx.write_site(runnable(ngx, patch_site(MIGRATED)))
    ngx.start()
    err_offset = ngx.err.stat().st_size if ngx.err.exists() else 0
    offset = len(access_log(ngx))
    limited = _post_search(ngx, marker, 503)          # limit_req rejections (error-level lines)
    ngx.stop()
    closed = free_port()                               # nothing listens: every upstream connect fails
    ngx.write_include(closed)
    ngx.start()
    failed = _post_search(ngx, marker, 502, limit=5)  # upstream connect() failures (error-level lines)
    ngx.stop()
    assert limited.count(503) >= 5 and limited[0] == 200, limited[:5]
    assert failed == [502] * 5, failed

    err = ngx.err.read_bytes()[err_offset:].decode("utf-8", "replace")
    log = access_log(ngx)[offset:].decode("utf-8", "replace")
    for text in (err, log):
        assert "PRIVLOG01-F5" not in text and quote("PRIVLOG01-F5") not in text
        assert "ahmet" not in text and "q=" not in text
    # Diagnostics kept: both error classes are still written, with the query-free request line.
    assert err.count("limiting requests") >= 5
    assert err.count("connect() failed") >= 5
    assert err.count('request: "POST /api/v1/nutrition/foods/search HTTP/1.1"') >= 10
    rows = [LINE.match(line).groupdict() for line in log.splitlines()]
    assert len(rows) == len(limited) + len(failed)
    assert {(r["method"], r["path"]) for r in rows} == {("POST", "/api/v1/nutrition/foods/search")}
    assert sum(r["lr"] == "REJECTED" for r in rows) == limited.count(503)
    assert sum(r["status"] == "502" for r in rows) == 5
