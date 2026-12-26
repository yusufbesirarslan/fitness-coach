#!/usr/bin/env python3
"""Give a renewal refused by nginx's request limit the app's own 429 answer.

`limit_req` answers 503 with an HTML page. A mobile client cannot read that
page, so a refused `POST /api/v1/auth/refresh` looks like a broken server. This
adds three small blocks to the live, Certbot-owned site file; the limit itself,
every other path and every answer of the app server stay as they are.

    check                 read-only facts about the live site
    apply <site sha256>   back up, edit, `nginx -t`, graceful reload
    undo <backup path>    put exactly that backup back

Runs as root with the standard library only. Any failure after the first write
restores the previous bytes. No proxy_pass and no `return` is added on purpose:
the route helper accepts axisai_web in `location /` only, and the ingress
admission of a deploy refuses other `return` codes (deploy/nginx/README.md).
"""
import contextlib
import dataclasses
import fcntl
import hashlib
import os
import re
import stat
import subprocess
import sys
import time

ANSWER = (b'{"error": {"code": "AUTH_RATE_LIMITED", "message": "Too many requests.", '
          b'"retryable": true, "request_id": "front-server"}}\n')
NAME = "axisai-renewal-limit.json"
ZONE = b"limit_req_zone $binary_remote_addr zone=perip:10m rate=30r/s;\n"
LIMIT = b"        limit_req zone=perip burst=60 nodelay;\n"
LOCATION = b"    location / {\n"
MAP = rb"""
# BEGIN axisai renewal limit answer
map "$request_method:$uri" $axisai_renewal {
    default 0;
    "~^POST:/api/v1/auth/refresh$" 1;
}
# END axisai renewal limit answer
"""
CHOICE = b"""        # Only the ANSWER of a refused renewal; the limit above is unchanged.
        if ($axisai_renewal) {
            error_page 503 =429 /axisai-renewal-limit.json;
        }
"""
SERVE = b"""    # Refused renewals only (see $axisai_renewal). add_header does not inherit.
    location = /axisai-renewal-limit.json {
        internal;
        root %s;
        types { }
        default_type application/json;
        add_header Strict-Transport-Security "max-age=63072000; includeSubDomains" always;
        add_header X-Frame-Options          "DENY" always;
        add_header X-Content-Type-Options   "nosniff" always;
        add_header Referrer-Policy          "strict-origin-when-cross-origin" always;
        add_header Cache-Control            "no-store" always;
        add_header Retry-After              2 always;
    }

"""


class Refused(Exception):
    pass


@dataclasses.dataclass(frozen=True)
class Config:
    site: str = "/etc/nginx/sites-available/fitx"
    answers: str = "/etc/nginx/axisai"
    backups: str = "/root/axisai-renewal-answer"
    lock: str = "/run/axisai-web-route.lock"
    pending: str = "/run/axisai-web-route.pending"
    test: tuple = ("/usr/sbin/nginx", "-t", "-q")
    dump: tuple = ("/usr/sbin/nginx", "-T", "-q")
    reload: tuple = ("/usr/bin/systemctl", "reload", "nginx")
    uid: int = 0


def transform(site, answers="/etc/nginx/axisai"):
    """The edited site; refuses anything but one untouched copy of each anchor."""
    if b"axisai_renewal" in site or NAME.encode() in site:
        raise Refused("the edit is already there")
    at = site.find(LIMIT)
    location = site.rfind(LOCATION, 0, at)
    if (site.count(ZONE) != 1 or site.count(LIMIT) != 1 or location < 0
            or b"\n    }\n" in site[location:at]):
        raise Refused("the live site does not have the expected limit lines")
    end = at + len(LIMIT)
    out = (site[:location] + SERVE % answers.encode() + site[location:end]
           + CHOICE + site[end:])
    return out.replace(ZONE, ZONE + MAP, 1)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def read(path, cfg):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != cfg.uid
                or info.st_nlink != 1 or info.st_mode & 0o022):
            raise Refused("untrusted file")
        return handle.read()


def write(path, data, mode):
    """Atomic: nginx never reads a partial file."""
    temporary = os.path.join(os.path.dirname(path), ".%s.new" % os.path.basename(path))
    with contextlib.suppress(FileNotFoundError):
        os.unlink(temporary)
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as handle:
        handle.write(data)
        handle.flush()
        os.fchmod(fd, mode)
        os.fsync(fd)
    os.replace(temporary, path)
    folder = os.open(os.path.dirname(path), os.O_RDONLY)
    try:
        os.fsync(folder)
    finally:
        os.close(folder)


def works(argv):
    return subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL, timeout=60).returncode == 0


@contextlib.contextmanager
def route_lock(cfg):
    """The route helper's own lock: never edit while a deploy switches slots."""
    fd = os.open(cfg.lock, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise Refused("a route switch is running") from None
        if os.path.lexists(cfg.pending):
            raise Refused("a route switch was interrupted")
        yield
    finally:
        os.close(fd)


def install(cfg, new, old):
    """Write `new`, test, reload; on any failure put `old` back."""
    try:
        write(cfg.site, new, 0o644)
        if not works(cfg.test):
            raise Refused("nginx -t refused the new file")
        if not works(cfg.reload):
            raise Refused("reload failed")
    except BaseException as exc:
        write(cfg.site, old, 0o644)
        ok = works(cfg.test) and works(cfg.reload)
        raise Refused("%s; previous file %s" % (
            exc if isinstance(exc, Refused) else type(exc).__name__,
            "is back and loaded" if ok else "is back but NOT loaded: act by hand")) from None


def check(cfg):
    site = read(cfg.site, cfg)
    dump = subprocess.run(cfg.dump, stdin=subprocess.DEVNULL, capture_output=True, timeout=60)
    if dump.returncode:
        raise Refused("nginx -t refuses the current files")
    active = b"\n".join(re.sub(rb"(^|\s)#.*$", b"", line) for line in dump.stdout.splitlines())
    try:
        transform(site, cfg.answers)
        edit = "possible"
    except Refused as exc:
        edit = "no (%s)" % exc
    app = re.findall(rb"proxy_pass\s+http://axisai_web;", active)
    forwarded = re.findall(rb"proxy_set_header\s+X-Forwarded-For\s+([^;]+);", active)
    print("site_sha256=%s" % digest(site))
    print("edit=%s" % edit)
    print("limit_lines=%d zones=%d" % (site.count(LIMIT), site.count(ZONE)))
    print("app_proxies=%d real_address_passed_on=%s address_replaced_by_header=%s" % (
        len(app), "yes" if app and set(forwarded) == {b"$proxy_add_x_forwarded_for"} else "NO",
        "YES" if re.search(rb"\b(real_ip_header|set_real_ip_from|proxy_protocol)\b", active) else "no"))


def apply(cfg, expected):
    with route_lock(cfg):
        old = read(cfg.site, cfg)
        if digest(old) != expected:
            raise Refused("the live site is not the file that was checked")
        new = transform(old, cfg.answers)
        if not works(cfg.test):
            raise Refused("nginx -t refuses the current files; nothing changed")
        os.makedirs(cfg.backups, mode=0o700, exist_ok=True)
        backup = os.path.join(cfg.backups, "fitx.%s" % time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()))
        write(backup, old, 0o600)
        if read(backup, cfg) != old:
            raise Refused("backup differs; nothing changed")
        write(os.path.join(cfg.answers, NAME), ANSWER, 0o644)
        install(cfg, new, old)
    print("APPLIED backup=%s old=%s new=%s" % (backup, digest(old), digest(new)))


def undo(cfg, backup):
    if os.path.dirname(os.path.abspath(backup)) != cfg.backups:
        raise Refused("not one of this tool's backups")
    with route_lock(cfg):
        old = read(backup, cfg)
        now = read(cfg.site, cfg)
        if now != transform(old, cfg.answers):
            raise Refused("the live site was changed after apply; undo by hand")
        install(cfg, old, now)
    print("UNDONE site_sha256=%s" % digest(old))


def main(argv, cfg=Config()):
    try:
        if argv == ["check"]:
            check(cfg)
        elif len(argv) == 2 and argv[0] == "apply":
            apply(cfg, argv[1])
        elif len(argv) == 2 and argv[0] == "undo":
            undo(cfg, argv[1])
        else:
            raise Refused("use: check | apply <site sha256> | undo <backup path>")
    except (Refused, OSError, subprocess.SubprocessError) as exc:
        print("REFUSED %s" % (exc if isinstance(exc, Refused) else type(exc).__name__))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
