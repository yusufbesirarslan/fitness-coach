"""Refused renewals on a real, disposable nginx (CI job r6-nginx-integration).

The site is the audited live Certbot site, before and after the edit, on the R6
harness. "Phones" follow the mobile client's rule: an unreadable renewal answer
is repeated once at once, and two unreadable answers lose the sign-in.
"""
import concurrent.futures as futures
import dataclasses
import http.client
import json
import os
import random
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from test_r6_nginx_integration import (  # noqa: F401  (module skips itself without FITX_R6_NGINX_IT=1)
    HOST, LIVE, _ctx, backends, boot, nginx, request, runnable_site, sw)
import axisai_nginx_renewal_answer as edit  # noqa: E402  (scripts/ is on sys.path via the harness)

MIGRATED = boot.transform(LIVE, sw.INCLUDE_PATH, 5000)
REFRESH = "/api/v1/auth/refresh"
SECURITY = ("strict-transport-security", "x-frame-options", "x-content-type-options",
            "referrer-policy")


class App:
    """Answers like the app server, including its own errors; counts what arrives."""

    def __init__(self):
        self.seen = []
        app = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):
                pass

            def _answer(self):
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                app.seen.append((self.command, self.path, body, sorted(
                    (k.lower(), v) for k, v in self.headers.items())))
                status = int(self.headers.get("X-Want") or 200)
                payload = b'{"from": "app", "status": %d}' % status
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("X-App", "yes")
                if status in (429, 503):
                    self.send_header("Retry-After", "41")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(payload)

            do_GET = do_POST = do_HEAD = do_PUT = do_DELETE = _answer

        class Server(ThreadingHTTPServer):
            daemon_threads, request_queue_size = True, 256

        self.server = Server(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()


@pytest.fixture
def app():
    made = App()
    yield made
    made.server.shutdown()
    made.server.server_close()


@pytest.fixture
def start(nginx, app):
    def run(site, answers=True):
        nginx.conf.write_text(nginx.conf.read_text().replace(
            "worker_connections 128", "worker_connections 1024"))
        nginx.write_include(app.port)
        nginx.write_site(site)
        folder = nginx.root / "axisai"
        if answers:
            (folder / edit.NAME).write_bytes(edit.ANSWER)
        nginx.start()
        return nginx
    run.folder = str(nginx.root / "axisai")
    return run


class Client:
    def __init__(self, ngx):
        self.conn = http.client.HTTPSConnection(
            "127.0.0.1", ngx.ports["https"], context=_ctx(), timeout=20)
        self.conn.connect()

    def ask(self, method, path, **headers):
        body = b'{"refresh_credential": "x"}' if method in ("POST", "PUT") else None
        self.conn.request(method, path, body=body, headers={"Host": HOST, **headers})
        answer = self.conn.getresponse()
        return answer.status, {k.lower(): v for k, v in answer.getheaders()}, answer.read()


def refused(ngx, method, path):
    """The first refusal of `path`, with the address's budget used up by others."""
    clients = [Client(ngx) for _ in range(6)]
    stop = threading.Event()

    def flood(client):
        while not stop.is_set():
            client.ask("GET", "/flood")

    with futures.ThreadPoolExecutor(5) as pool:
        jobs = [pool.submit(flood, c) for c in clients[1:]]
        try:
            for _ in range(2000):
                answer = clients[0].ask(method, path)
                if "x-app" not in answer[1]:
                    return answer
        finally:
            stop.set()
            for job in jobs:
                job.result()
    raise AssertionError("never refused")


def page(answer):
    """Everything of today's refusal except the date."""
    status, headers, body = answer
    return status, {k: v for k, v in headers.items() if k != "date"}, body


def test_a_refused_renewal_gets_the_apps_form(start):
    ngx = start(edit.transform(MIGRATED, start.folder))
    status, headers, body = refused(ngx, "POST", REFRESH)
    assert (status, body) == (429, edit.ANSWER)
    assert headers["content-type"] == "application/json"
    assert headers["retry-after"] == "2" and headers["cache-control"] == "no-store"
    plain = request(ngx, path="/")[1]
    assert all(headers[name] == plain[name] for name in SECURITY)
    time.sleep(2.2)
    assert Client(ngx).ask("POST", REFRESH)[0] == 200


@pytest.mark.parametrize("method,path", [
    ("POST", "/api/v1/auth/login"),
    ("GET", "/api/v1/account/me"),
    ("POST", REFRESH + "/"),
    ("POST", "/API/v1/auth/refresh"),
    ("GET", REFRESH),
    ("GET", "/"),
])
def test_every_other_refusal_is_todays_page(nginx, app, start, method, path):
    ngx = start(MIGRATED)
    before = page(refused(ngx, method, path))
    ngx.write_site(edit.transform(MIGRATED, start.folder))
    assert edit.works(ngx.reload_argv)
    time.sleep(2.5)
    assert page(refused(ngx, "POST", REFRESH))[0] == 429
    after = page(refused(ngx, method, path))
    assert before == after and before[0] == 503 and b"503 Service Temporarily" in before[2]


def test_app_answers_and_forwarded_requests_are_unchanged(app, start):
    def exchange(ngx):
        app.seen.clear()
        answers = []
        for want in (200, 400, 401, 429, 500, 502, 503, 504):
            for method, path in (("POST", REFRESH), ("POST", REFRESH + "?a=1"), ("GET", "/x")):
                answers.append(page(Client(ngx).ask(
                    method, path, **{"X-Want": str(want), "X-Forwarded-For": "203.0.113.9"})))
                time.sleep(0.05)
        return answers, list(app.seen)

    ngx = start(MIGRATED)
    before = exchange(ngx)
    ngx.write_site(edit.transform(MIGRATED, start.folder))
    assert edit.works(ngx.reload_argv)
    time.sleep(1)
    assert exchange(ngx) == before
    assert [a[0] for a in before[0][::3]] == [200, 400, 401, 429, 500, 502, 503, 504]
    assert all(dict(r[3])["x-forwarded-for"] == "203.0.113.9, 127.0.0.1" for r in before[1])
    assert Client(ngx).ask("GET", "/" + edit.NAME)[0] == 404


def test_the_limit_itself_is_unchanged(app, start):
    """Same zone, 30 a second and 60 extra, shared by renewals and everything else."""
    def let_through(ngx):
        clients = [Client(ngx) for _ in range(30)]
        app.seen.clear()
        begin = time.monotonic()
        with futures.ThreadPoolExecutor(30) as pool:
            list(pool.map(lambda pair: [pair[1].ask(*(("POST", REFRESH) if (pair[0] + i) % 2
                                                      else ("GET", "/x"))) for i in range(6)],
                          enumerate(clients)))
        return len(app.seen), time.monotonic() - begin

    ngx = start(edit.transform(MIGRATED, start.folder))
    passed, seconds = let_through(ngx)
    assert 61 <= passed <= 61 + 30 * seconds + 2 < 180


def phones(ngx, count, seed):
    """`count` phones open the app within one second behind one address: a renewal,
    the account, ten more reads. Returns (signed out, renewals refused)."""
    rng = random.Random(seed)
    delays = [rng.random() for _ in range(count)]
    clients = [[Client(ngx) for _ in range(3)] for _ in range(count)]
    begin = time.monotonic() + 0.2

    def readable(answer):
        try:
            return "error" in json.loads(answer[2]) or answer[0] == 200
        except ValueError:
            return False

    def phone(index):
        time.sleep(max(0, begin + delays[index] - time.monotonic()))
        lines, denied = clients[index], 0
        for _ in range(2):
            answer = lines[0].ask("POST", REFRESH)
            denied += "x-app" not in answer[1]
            if readable(answer):
                break
        else:
            return True, denied
        lines[0].ask("GET", "/api/v1/account/me")
        with futures.ThreadPoolExecutor(3) as pool:
            list(pool.map(lambda line: [line.ask("GET", "/read") for _ in range(4)], lines))
        return False, denied

    with futures.ThreadPoolExecutor(count) as pool:
        results = list(pool.map(phone, range(count)))
    time.sleep(2.5)
    return sum(out for out, _ in results), sum(denied for _, denied in results)


def test_thirty_phones_behind_one_address(start):
    ngx = start(MIGRATED)
    today = [phones(ngx, 30, seed) for seed in range(3)]
    ngx.write_site(edit.transform(MIGRATED, start.folder))
    assert edit.works(ngx.reload_argv)
    time.sleep(1)
    now = [phones(ngx, 30, seed) for seed in range(3)]
    print("30 phones (signed out, renewals refused): today %s, with the answer %s" % (today, now))
    assert sum(out for out, _ in today) > 0
    assert sum(out for out, _ in now) == 0 and sum(denied for _, denied in now) > 0


# --- the host script --------------------------------------------------------------

@pytest.fixture
def host(nginx, start):
    ngx = start(MIGRATED, answers=False)
    return ngx, edit.Config(
        site=str(ngx.site), answers=start.folder, backups=str(ngx.tmp / "backups"),
        lock=str(ngx.tmp / "run/route.lock"), pending=str(ngx.tmp / "run/route.pending"),
        test=ngx.test_argv, dump=ngx.base + ("-T", "-q"), reload=ngx.reload_argv, uid=os.geteuid())


def run(cfg, capsys, *argv):
    code = edit.main(list(argv), cfg)
    return code, dict(p.split("=", 1) for p in capsys.readouterr().out.split() if "=" in p)


def test_check_apply_reload_and_undo(host, capsys):
    ngx, cfg = host
    before = ngx.site.read_bytes()
    code, facts = run(cfg, capsys, "check")
    assert code == 0 and facts["edit"] == "possible" and ngx.site.read_bytes() == before
    assert (facts["app_proxies"], facts["real_address_passed_on"],
            facts["address_replaced_by_header"]) == ("1", "yes", "no")
    code, done = run(cfg, capsys, "apply", facts["site_sha256"])
    assert code == 0 and (ngx.tmp / "backups").stat().st_mode & 0o777 == 0o700
    time.sleep(1)
    assert refused(ngx, "POST", REFRESH)[0] == 429
    assert run(cfg, capsys, "check")[1]["edit"].startswith("no")
    assert run(cfg, capsys, "apply", facts["site_sha256"])[0] == 1
    assert run(cfg, capsys, "undo", done["backup"])[0] == 0
    assert ngx.site.read_bytes() == before
    time.sleep(2.5)
    assert refused(ngx, "POST", REFRESH)[0] == 503


@pytest.mark.parametrize("broken", ["test", "reload"])
def test_a_failed_step_puts_the_old_file_back(host, capsys, broken):
    ngx, cfg = host
    before = ngx.site.read_bytes()
    # Fails only while the edited file is in place.
    fail = ("/bin/sh", "-c", "! grep -q axisai_renewal %s" % ngx.site)
    code, _ = run(dataclasses.replace(cfg, **{broken: fail}), capsys, "apply", edit.digest(before))
    assert code == 1 and ngx.site.read_bytes() == before
    assert request(ngx, path="/x")[0] == 200


def test_refuses_other_bytes_a_running_switch_and_a_later_change(host, capsys):
    import fcntl
    ngx, cfg = host
    before = ngx.site.read_bytes()
    assert run(cfg, capsys, "apply", "0" * 64)[0] == 1
    with open(cfg.lock, "w") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        assert run(cfg, capsys, "apply", edit.digest(before))[0] == 1
    open(cfg.pending, "w").close()
    assert run(cfg, capsys, "apply", edit.digest(before))[0] == 1
    os.unlink(cfg.pending)
    assert ngx.site.read_bytes() == before
    done = run(cfg, capsys, "apply", edit.digest(before))[1]
    changed = ngx.site.read_bytes() + b"# later\n"
    ngx.site.write_bytes(changed)
    assert run(cfg, capsys, "undo", done["backup"])[0] == 1 and ngx.site.read_bytes() == changed


@pytest.mark.skipif(os.environ.get("FITX_R6_CERTBOT_GATE") != "1", reason="needs certbot-nginx (CI job)")
def test_certbot_still_sees_the_same_hosts(nginx, tmp_path):
    before = runnable_site(MIGRATED, nginx.ports, nginx.cert, nginx.key, nginx.options, nginx.include)
    nginx.site.write_bytes(before)
    backup = tmp_path / "certbot-backup"
    backup.mkdir()
    boot.certbot_gate(edit.transform(before), boot.BootConfig(
        sw=sw.Config(site_path=str(nginx.site)), sites_enabled=str(nginx.root / "sites-enabled"),
        nginx_root=str(nginx.root), backup_dir=str(backup)))
