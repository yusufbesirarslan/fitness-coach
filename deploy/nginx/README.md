# nginx route control plane (R6-02A)

This directory is the repository authority for how nginx selects the ONE web
backend that receives new traffic. Production now has the R6-02 control plane
installed and active. **R6-02B is COMPLETE as of 2026-10-09.** nginx indirection
is active and the production route state remains `legacy`.

No production traffic has yet been served by blue or green. After PR #424
merges, normal deploy engineering uses the symbolic route helper, but R6-03A
is not production-validated yet. The first real production blue/green cutover
remains separately controlled by the pending R6-03B.

## Topology

Current production topology (R6-02B complete, 2026-10-09):

    Internet
     -> nginx
     -> proxy_pass http://axisai_web
     -> /etc/nginx/axisai/active-web-upstream.conf
     -> server 127.0.0.1:5000
     -> legacy main-project web

The named upstream includes exactly one backend:

    upstream axisai_web { include /etc/nginx/axisai/active-web-upstream.conf; }
    active-web-upstream.conf = exactly one of
        server 127.0.0.1:5000;   legacy  (main-project web, docker-compose.yml)
        server 127.0.0.1:5001;   blue    (R6-01B slot axisai-web-blue)
        server 127.0.0.1:5002;   green   (R6-01B slot axisai-web-green)

Blue and green are never both in rotation. R6 selects a backend after health
verification; it does not rely on nginx passive failure detection (a
single-server upstream is never marked unavailable).

## Authorities

| Concern | Authority |
| --- | --- |
| slot names, Compose projects, service `web`, ports, memory, lifecycle | R6-01B: `scripts/web_slot_runtime.py`, `docker-compose.web-slot.yml`, `deploy/compose/web-slot-*.yml` |
| route state -> loopback port | `deploy/nginx/web-slots.conf`, installed as `/etc/axisai/web-slots.conf` |
| which backend gets new traffic | `/etc/nginx/axisai/active-web-upstream.conf` (initial bytes: `deploy/nginx/active-web-upstream.conf`) |
| reading / changing the route | `scripts/axisai_switch_web_slot.py`, installed as `/usr/local/sbin/axisai-switch-web-slot` |
| one-time site migration (R6-02B) | `scripts/axisai_nginx_bootstrap.py` |

`tests/test_r6_nginx_slot_contract.py` parses the mapping with the helper's own
parser and requires it to equal `{legacy: docker-compose.yml web port,
**web_slot_runtime.SLOT_PORTS}`, and `SLOT_PORTS` to equal what the Compose
overlays publish. Moving any one of them alone fails CI.

Installed files (all `root:root`, created by the bootstrap):

| Path | Mode |
| --- | --- |
| `/etc/axisai/`, `/etc/nginx/axisai/` | `0755` |
| `/etc/axisai/web-slots.conf` | `0644` |
| `/etc/nginx/axisai/active-web-upstream.conf` | `0644` |
| `/usr/local/sbin/axisai-switch-web-slot` | `0755` |
| `/run/axisai-web-route.lock` | `0600` (created on first use) |
| `/run/axisai-web-route.pending` | `0644` (exists only during / after an interrupted switch) |

## The helper

    sudo /usr/local/sbin/axisai-switch-web-slot status
    sudo /usr/local/sbin/axisai-switch-web-slot switch legacy|blue|green

Nothing else is accepted: no ports, hosts, paths, flags, case variants, extra
arguments or "restore previous". Rejected input exits 64 before any file, lock
or process is touched, and is never echoed. Paths, the nginx commands
(`/usr/sbin/nginx -t -q`, `/usr/bin/systemctl reload nginx`), the 30 s command
timeout and the environment (`PATH=/usr/sbin:/usr/bin:/sbin:/bin`, `LC_ALL=C`)
are constants; `shell=False`; the script runs under `python3 -I`, so no
`PYTHON*` variable or user site can alter it. The mapping is parsed data.

**Output.** Exactly one `key=value` line on stdout, human detail on stderr.
R6-03 parses the line and the exit code, never nginx text.

    op=status state=legacy backend=127.0.0.1:5000 result=ok
    op=switch from=legacy to=blue backend=127.0.0.1:5001 result=switched changed=yes

| Exit | `result=` | Meaning |
| --- | --- | --- |
| 0 | `ok` / `switched` / `already-active` / `converged` | done; for a switch, nginx was reloaded (or nothing needed changing) |
| 10 | `current-nginx-invalid` | live config failed `nginx -t` (or timed out) **before** any change; nothing written |
| 11 | `candidate-nginx-invalid` | candidate failed `nginx -t`; previous include restored and validated; no reload |
| 12 | `reload-failed` | reload refused; previous include restored, validated and reloaded once |
| 13 | `convergence-failed` | restore or known-good reload failed; **MANUAL ACTION** on stderr; state stays `unknown` |
| 14 | `state-unknown` | include not canonical/mapped, live site not migrated, or an interrupted switch |
| 64 | `usage` | anything but the two operations |
| 74 | `io-error` | a write failed before any reload; include unchanged (restored if a rename had happened) |
| 75 | `lock-busy` | another route operation holds the lock; nothing done, no waiting |
| 77 | `not-root` | not run as root |
| 78 | `untrusted-config` | mapping/include/site/lock fails the trust or format contract |

**Trust contract** for the mapping, include, live site and lock: a regular
file (opened `O_NOFOLLOW`, `O_NONBLOCK`), exactly one link, owned by root, not
group/world-writable, size-bounded (4 KiB / 64 B / 256 KiB), and every
directory from `/` down is a real root-owned directory that is not
group/world-writable. The mapping must define exactly `legacy`, `blue`,
`green` once each as `127.0.0.1:<1024-65535>` with distinct ports; the include
must be exactly `server 127.0.0.1:<mapped port>;\n`.

**Switch sequence.**

1. Exclusive non-blocking `flock` on `/run/axisai-web-route.lock` (busy: 75).
2. Trusted mapping; live site classified as `migrated`; include parsed to a
   state.
3. `nginx -t` on the CURRENT configuration. Invalid: exit 10, nothing written.
   This is what makes "previous" a genuinely known-good state.
4. Target already active: exit 0 `already-active`, no write, no reload.
5. Write the pending marker (`from=<state> to=<state>`).
6. Atomically install the candidate include: exclusive same-directory temp
   file, `fsync`, `rename`, directory `fsync`. nginx never reads an empty,
   partial or two-server include.
7. `nginx -t`. Failure: restore the previous include, `nginx -t` it, no
   reload, exit 11 (13 if the restore does not validate).
8. `systemctl reload nginx` (graceful SIGHUP). Failure: restore the previous
   include, `nginx -t`, one reload, exit 12 (13 if either step fails). No
   loop.
9. Read the include back through the canonical parser, clear the marker,
   exit 0 `switched`.

**Interrupted switches.** If the helper dies between steps 5 and 9 (SIGKILL, a
caller timeout), the on-disk include may differ from what nginx runs. The
marker makes `status` report `unknown` (exit 14) instead of guessing. A later
`switch <state>` still works (it reports `from=unknown`) and establishes a
verified state; `switch` to the state already on disk reloads it
(`converged`). `/run` is cleared on reboot, which is correct: nginx then
starts from the on-disk include.

## Rollback model

Rollback is not a separate operation and there is no stored "previous" for a
caller to restore. The caller reads `status` before switching and, if
post-switch verification fails, runs `switch <that state>`:

    before=$(sudo axisai-switch-web-slot status)      # state=legacy
    sudo axisai-switch-web-slot switch blue           # first cutover
    # public/mobile verification fails
    sudo axisai-switch-web-slot switch legacy         # same validated path back

Why not `restore-previous`: a stored previous is stateful (two switches or an
operator in between silently change what "previous" means, and a double
restore toggles), and its bytes would be a second routing authority. Explicit
symbolic states are idempotent, re-validated by the same mapping, and make the
first cutover's way back (`legacy`) a first-class state rather than a backup
file.

## Responsibilities and the switch race (for R6-03)

The helper switches safely between trusted symbolic targets. It does **not**
check application health. R6-03 MUST, immediately before `switch`:
container healthy, `/app/BUILD_REVISION` exact, deep-health revision exact,
mobile API candidate functional (`web_slot_runtime.py verify`). And
immediately after: public/mobile verification, then `switch <previous>` on
failure. The window between "candidate verified" and "switch" is bounded but
not zero; a candidate could fail inside it. That is mitigated by the
immediate pre-switch verify, the atomic graceful switch, the immediate
post-switch verify and the fast symbolic rollback, not by a service mesh. When
`legacy` is the rollback target, R6-03 must also verify the legacy web first.

R6-03 must also take the production deploy lock before the route lock; this
helper's lock is deliberately separate from it.

## Graceful reload

`systemctl reload nginx` runs `nginx -s reload` (production `ExecReload`,
audited). The master validates and loads the new configuration, starts new
workers, and tells the old workers to stop accepting and finish what they
have. CI job `r6-nginx-integration` proves on a real nginx:

- new connections after a switch reach the new backend, and a switch back
  to `legacy` moves them back;
- a slow response already streaming from the old backend completes
  byte-for-byte after the switch, while new requests already reach the new
  backend, and the old worker generation stays alive until it finishes, then
  exits.

Not proven there: WebSocket upgrades kept across a reload (the app serves
none today) and behaviour beyond `worker_shutdown_timeout` (unset in
production, so old workers wait for in-flight requests).

## Privilege model

The `ubuntu` deploy user has passwordless sudo. Root-owned helper, mapping and
include are therefore defense-in-depth, blast-radius reduction and interface
narrowing (the deploy transaction asks for a state name, not a backend), **not
a security boundary** against `ubuntu`. R6-02 does not change sudoers or IAM.

## R6-02B runbook (one-time production bootstrap)

Completed in production on 2026-10-09. The original procedure below is retained
as historical reference; execution requires separate explicit approval while
production is up (it is stopped 23:00-06:00Z).

1. The deploy checkout must be the exact merged revision:
   `runuser -u ubuntu -- git -C /home/ubuntu/fitness-coach rev-parse HEAD`
   equals the approved SHA, and the three artifact paths are unmodified
   (`runuser -u ubuntu -- git diff --quiet <sha> -- scripts/axisai_switch_web_slot.py scripts/axisai_nginx_bootstrap.py deploy/nginx`).
   Never run `git status` as root there (it rewrites `.git/index` ownership).
2. Read-only: `sudo /usr/bin/python3 -I scripts/axisai_nginx_bootstrap.py check`
   must print `topology=legacy-direct` and the site sha256 must equal the
   audited `dba21170…6a575591bfc31e298773f3f735ab2e5e5486a`. Stale R6-01 Stage A
   files show as `differs`; they are replaced from the repository.
3. `sudo /usr/bin/python3 -I scripts/axisai_nginx_bootstrap.py apply`:
   - refuses unless the site is enabled exactly once and is `legacy-direct`
     (`migrated` + matching artifacts is a no-op; drift or `partial`/`unknown`
     fails closed);
   - `nginx -t` on the current config;
   - proves Certbot's own nginx parser sees identical virtual hosts before and
     after (renewals re-parse this site);
   - writes a root-only backup `/root/axisai-r6-02b/fitx.pre-r6-02b.<UTC>`
     (`0600`, plus `.sha256`) and reads it back;
   - installs the three repository artifacts (the include is not referenced
     yet, so this cannot move traffic);
   - atomically replaces the site, `nginx -t`, graceful reload;
   - verifies the site classifies as `migrated`, `status` is `legacy`, and 5
     public `/health` samples are all 200;
   - any failure after the site write restores the exact backup bytes,
     validates and reloads them once; failure of that prints MANUAL ACTION
     with the backup path.
4. Afterwards `sudo axisai-switch-web-slot status` must print `state=legacy`.

Manual rollback of the migration (only if needed later):

    sudo install -o root -g root -m 0644 /root/axisai-r6-02b/fitx.pre-r6-02b.<UTC> /etc/nginx/sites-available/.fitx.restore
    sudo mv -f /etc/nginx/sites-available/.fitx.restore /etc/nginx/sites-available/fitx
    sudo nginx -t && sudo systemctl reload nginx

Live Certbot drift from `nginx.conf` (hard-coded `Connection "upgrade"`,
fatsecret layout, comments) is deliberately preserved; the bootstrap edits one
argument and inserts one block, and verifies that nothing else changed.
`nginx.conf` is the intended shape for a fresh host and is never copied over
the live site by any deploy.

## Access log (PRIV-LOG-01)

**Problem (source evidence, not a confirmed incident).** Neither `nginx.conf`
nor the audited live site (`tests/fixtures/r6_nginx/fitx.live-2026-10-08.conf`)
declared an `access_log`, so every server inherited the distribution's
http-level `access_log /var/log/nginx/access.log;`. Its built-in `combined`
format logs `$request`: the whole request line, query string included, next to
the client IP. One mobile food search therefore wrote the search words up to
three times: `GET /api/v1/nutrition/foods/search?q=…` from the user's IP, the
backend's hairpin `GET /fatsecret/rest/server.api?…&search_expression=…`, and
the same request again on the `:3000` FatSecret proxy server. Barcode lookups
(`?code=`) behaved the same way. The CloudWatch agent ships that file to
`/axisai/nginx/access`. Flask and Gunicorn were already query-free: the request
log records the route template and Gunicorn's access log is off.

**Change.** `nginx.conf` defines `log_format axisai_access` plus two maps
between the `BEGIN/END axisai access log (PRIV-LOG-01)` markers, and the server
logs with it. The format keeps the `combined` field order for existing parsers,
but the request line is `$request_method <path without query> $server_protocol`
and the Referer has its query and fragment removed. It appends `rt`
(request time), `uct`/`uht`/`urt` (upstream connect, header and response time),
`us` (upstream status), `ua` (upstream address, so the active slot is visible),
`lr` (`$limit_req_status`: PASSED/REJECTED/…), `rid` (nginx `$request_id`) and
`host`. No `$request`, `$request_uri`, `$args`, `$arg_*`, raw `$http_referer`,
`$remote_user`, cookie or authorization variable appears. The file, the
CloudWatch group and its retention are unchanged.

`scripts/axisai_nginx_log_privacy.py` is a read-only check. It requires the
reviewed definitions byte-for-byte (parsed), `off` or `axisai_access` on every
`access_log` inside a server, and a server-level `access_log` in **every** HTTP
server, because a server without one silently inherits `combined`. It runs in
CI against the template and the live fixture, and on the real nginx through
`nginx -T` (`tests/test_priv_log_01_nginx_*.py`, `tests/test_priv_log_01_hf01*.py`).

The checker follows nginx's own identity rules (PRIV-LOG-01-HF01). Variable
names, named regex captures and `access_log` format names are
case-insensitive in nginx, so `$AXISAI_LOG_PATH` is `$axisai_log_path`, and a
`log_format AXISAI_ACCESS` defined first would win the `axisai_access`
lookup. Any write or capture of a protected variable in any spelling, and any
second definition of a protected map or of `axisai_access`, is a violation.
Include globs follow glob(3): a wildcard never matches a leading-dot file, and
bracket/escape glob syntax fails closed.

By default it also proves **provenance on the host**. A text dump cannot prove
itself complete or authentic: a comment can imitate the `# configuration file`
marker, and a dump cut at a file boundary still reads as consistent. So every
file section must equal the file on disk, plus the newline `nginx -T` appends,
and every include glob must match the same files on disk. `--catalog-only`
skips this for off-host analysis and prints `provenance=catalog-only`. That
output is **never deployment evidence**.

The one output line is
`result=ok|violation servers=N access_logs=N warnings=N provenance=host-verified|catalog-only|standalone`.
Exit 1 is a violation. Exit 2 (`error:`) is unparsable input or unproven
provenance, and is also a stop. A `warning:` line is informational. Its only
class is a query-bearing `log_format` that no server can use, because every
server must log with `axisai_access` or `off`. Review it, but it is not a
gate. Anything that can change what a server logs is a violation.

**Live rollout (NOT performed by PRIV-LOG-01; needs separate explicit
approval).** The live site is Certbot-owned and never copied from the repo, so
this is a hand edit, like the CSP migration:

1. Take the existing deploy lock for this separately authorized maintenance
   window. Coordinate with route operators to prevent concurrent switches;
   the status helper acquires its own route lock, so do not hold that lock
   externally while invoking it. Use the approved exact merged
   checkout; record its SHA and checker/reference SHA-256. Record UTC start,
   master PID and worker PIDs. Record read-only `axisai-switch-web-slot status`
   and the existing web-slot runtime `verify` output/revisions for the active
   route; do not run a switch or slot deployment. Keep these as the baseline.
2. In a root-only evidence directory (`0700`, files `0600`), back up all of
   `/etc/nginx` including symlinks and hash every regular configuration file,
   especially `sites-available/fitx`, `fatsecret-proxy` and the route include.
   Save `sudo nginx -T` stdout and stderr separately, requiring exit zero,
   plus SHA-256 of the dump. Record enabled-site symlink targets. These are
   configuration snapshots, not public artifacts; never print secrets or
   publish raw dumps. Record device/inode and byte offsets of **every enabled
   access-log destination** (including the loopback proxy), before traffic.
3. In `fitx`: paste the marked block from the merged `nginx.conf` at http level,
   before the first `server {`. Add
   `access_log /var/log/nginx/access.log axisai_access;` to **both** servers
   (TLS and Certbot HTTP redirect). In `fatsecret-proxy`, add `access_log off;`.
   Preserve every other directive, TLS/Certbot include, route, auth forwarding
   and collection path. Review the diff against the backup.
4. Run `sudo nginx -t` and require success **before reload**. Capture a fresh
   full `sudo nginx -T` with a checked exit status (do not hide failure behind
   a pipeline), then immediately, on the same host and with no concurrent
   config edits, run
   `sudo python3 -I scripts/axisai_nginx_log_privacy.py <candidate-dump>`
   (default host verification; never `--catalog-only` here) and require exit
   zero and a line starting `result=ok` and ending `provenance=host-verified`.
   Any `error:` or `violation:` stops the change. Explain every `warning:`
   in the evidence. It expands HTTP/server/location/nested includes
   and audits protected map/capture variables. A single site file is not a
   complete effective-configuration proof. Absolute include globs may be
   empty; only a successful complete dump is valid evidence. Relative includes,
   unresolved contexts and unsupported variable writers fail closed: stop for
   review rather than remove checks. Confirm read-only route/slot state and
   include hash still equal the baseline.
5. Only under the separate deployment authorization, record reload time and
   run `sudo systemctl reload nginx`, checking its exit status. Require
   `systemctl is-active nginx`, an unchanged live master PID and a new worker
   generation. Inspect the journal/error log around the reload for parsing,
   certificate, upstream and worker-start failures. A successful signal alone
   does not prove adoption: old workers may still serve existing connections.
6. Capture and hash a second successful `nginx -T` after reload; rerun the
   full host-verified privacy checker and compare with the validated candidate.
   This checks on-disk config; the new-worker evidence and fresh-connection requests below
   establish that it is active. Repeat read-only route status and web-slot
   runtime verification. Require the same route, active slot and revisions,
   and compare public health and authenticated synthetic nutrition responses
   to the authorized baseline. Do not expose authentication headers in evidence.
7. Use fresh connections with a unique, **synthetic-only** run marker. Send
   TLS GETs for `/api/v1/nutrition/foods/search?q=<synthetic-marker>` and
   `/api/v1/nutrition/foods/barcode?code=<synthetic-test-barcode>`, with a
   synthetic Referer containing a distinct query marker and fragment marker.
   Use only a disposable authorized test account if authentication is required.
   Exercise the HTTP redirect with the same synthetic query; verify its status
   and unchanged Location forwarding. Exercise the TLS
   `/fatsecret/rest/server.api?method=foods.search&search_expression=<synthetic-marker>&format=json`
   path and, locally where authorized, the loopback `:3000` proxy path. Verify
   expected statuses and unchanged request forwarding using the approved
   provider smoke method, without recording provider credentials. Any provider
   failure must be distinguished from a route/reload failure. Do not create a
   burst or intentionally induce production errors for this access-log check.
8. Inspect only newly generated access records after the saved offsets; handle
   rotation by inode and inspect both relevant files, rather than silently
   treating an empty tail as success. Require actual records for TLS search,
   barcode, redirect and public FatSecret path, matched by time, method, path,
   status and unique synthetic User-Agent; the proxy declared `off` must emit
   none. Parse the complete `axisai_access` format: method and query-free path,
   Referer without query/fragment, status, bytes, timing, upstream status/address,
   rate-limit status, nginx request id and host must survive. Require **all**
   synthetic search/barcode/Referer query/fragment markers and credential
   markers absent from records (including URL-encoded variants). A missing `?`
   alone is insufficient; percent-encoding or a variable overwrite can hide
   it. Unexpected formats, destinations or absent expected records fail the
   verification. Keep synthetic evidence and redact unrelated live records.
9. Monitor health, 4xx/5xx, upstream failures, latency, rate-limit behavior,
   worker generation and log format/collection during the approved observation
   window. Roll back on reload/adoption failure, checker failure, any access-log
   canary, missing diagnostic fields, route/slot/revision drift, broken TLS or
   Certbot parsing, or a sustained regression against agreed pre-change health
   thresholds. Record the operator's final decision and evidence hashes.

Rollback under the same authorization: restore the exact changed configuration
files and symlinks from the root-only backup, verify their hashes, `nginx -t`,
then reload and verify worker adoption, route/slot state and baseline behavior.
The previous access-log query exposure returns on rollback; record it and
escalate the privacy follow-up. If syntax/reload fails, stop automated changes
and escalate with the backup location. Never change route selection, retention,
AWS resources or historical logs as part of this procedure.

These canaries verify **access logs**. They do not close R1: errors caused by
normal traffic can still carry raw request queries into the nginx error log and
CloudWatch. The disposable integration test deliberately proves the rate-limit
error-log exposure; do not reproduce it with real user traffic. R1 remains a
separate P1 external-beta readiness follow-up; food-search logging privacy and
APP_PRIVACY_R8 are not fully closed. CI also checks Certbot's parser sees the
same virtual hosts after the edit.

**Residual risks (not closed by this change).**

- **R1, error log.** nginx appends `request: "<request line>"` to every error-log
  entry written for a request, and that cannot be configured. Upstream
  connect/timeout failures (502/504), `limit_req` rejections, oversized bodies
  and similar errors can still write query text to
  `/var/log/nginx/error.log` (`/axisai/nginx/error`, 30 d). This is pinned by
  `test_rate_limiting_still_applies_and_rejections_stay_observable`.
  Follow-ups are an owner decision: send the backend's FatSecret calls as a POST
  body (this removes the term from the hairpin's request line in both logs), or
  mask or shorten retention on `/axisai/nginx/error`.
  **F5 (year-end release A):** closed for user-typed Food Search text without a
  host change. The native search takes typed text only in a POST body
  (`POST /api/v1/nutrition/foods/search {"q"}`) and refuses `GET ?q=` with 400,
  so the request line nginx writes is `POST /api/v1/nutrition/foods/search
  HTTP/1.1`; under FD-3 vocabulary-only egress the hairpin's
  `search_expression` is only ever an AxisAI vocabulary term. Pinned on real
  nginx (limit_req rejections and upstream connect failures) by
  `test_f5_body_search_keeps_typed_text_out_of_both_logs_under_errors`. A
  hand-crafted `GET ?q=` from a non-app client is still written if it trips an
  nginx error (the app answers it 400 otherwise); earlier entries age out under
  the existing 30 d retention.
- **R2, path segments.** Concrete paths are still logged as before. nginx
  cannot template routes the way the app log does. **One exception (FatSecret
  privacy hardening, #547 c7240107959 F2, source only):** the
  `$axisai_log_path` map's first regex entry logs every
  `/api/v1/nutrition/foods/fatsecret/<anything>` request as the constant
  `/api/v1/nutrition/foods/fatsecret/:food_id/servings`. It is caseless (`~*`),
  tolerates repeated `/`, and accepts each prefix character literal or
  percent-encoded (`%66atsecret`, `%2f`), because gunicorn decodes the path
  and Flask routes it. The pattern is derived by a rule that
  `tests/test_priv_log_01_nginx_access_log.py` re-derives and compares.
  Method, status, bytes, timing, upstream, `lr`, `rid` and `host` are kept.
  Residual: spellings the backend never routes (double encoding such as
  `%2566`, dot segments, a different prefix) keep their literal path, like any
  unauthenticated path; and the R1 error-log line still carries the raw
  request line. The live site needs the updated block pasted in the next
  separately authorized maintenance window, with the host-verified checker
  readback above; nothing on any host changed with this source edit.
- **R3, correlation.** `rid` is nginx's own id. The app's 16-hex request id is
  not echoed in a response header, so correlate by time, path and `ua`.
- **R5, encoded Referer path.** The Referer map drops the query and fragment at
  the first literal `?` or `#`. Percent-encoded text in the Referer **path**
  (for example `/page%3Fq=…`) is kept, as with R2. It is path metadata, not a
  parsed query string. Full path sanitization is out of scope for HF01.
- **Checker limits.** The checker reasons about the parsed effective
  configuration that one `nginx -T` reports on one host. It cannot see the
  RUNNING master, which adopts disk config only on reload (steps 5–6). It
  cannot see a config edit made between the dump and the check (TOCTOU), or
  nginx semantics other than those tested. HF01 tested local Homebrew nginx
  1.31.6 and CI's distribution nginx. Production 1.28.3 was not run.
  Embedded Lua/JS/Perl and dynamic modules still fail closed pending a module
  audit.
- **R4, existing copies.** This source change does not alter what is already
  stored: the live files, rotated copies on the host and `/axisai/nginx/access`
  keep query strings until they expire or are purged. Production nginx
  format, logrotate and log-group retention are unverified (LEGAL-PRIV-01 F-06).

## Answer of a refused renewal

`limit_req` (30 requests a second per address, burst 60) refuses with nginx's own
503 page. A mobile client cannot read that page as an answer to
`POST /api/v1/auth/refresh`. For exactly that request the refusal is now a 429
with `Retry-After: 2` and the app's error form (`axisai-renewal-limit.json`,
`code` `AUTH_RATE_LIMITED`). The limit, every other path and method, and every
answer of the app server (its own 429 and 5xx included) are unchanged.

The shape is deliberate. The route helper accepts `axisai_web` only in
`location /`, and the ingress admission of a deploy refuses other `return`
codes, so a separate location with its own `proxy_pass` or `return 429` would
stop every deploy. The edit therefore sets `error_page` in an `if` inside
`location /` and serves a static file from `/etc/nginx/axisai/`. Both guards
accept it unchanged (`tests/test_nginx_renewal_answer.py`); the behaviour is
proven on a real nginx (`tests/test_nginx_renewal_answer_integration.py`).

A deploy never installs this. It needs its own approval and no running deploy:

1. `sudo /usr/bin/python3 -I scripts/axisai_nginx_renewal_answer.py check`
   prints the site's sha256 and must say `edit=possible`.
2. `... apply <that sha256>` takes the route lock, runs `nginx -t`, writes a
   root-only backup to `/root/axisai-renewal-answer/`, installs both files,
   runs `nginx -t` again and reloads gracefully. A failure puts the previous
   file back and reloads it.
3. `sudo axisai-switch-web-slot status` must still name the active slot.
4. Way back: `... undo <backup path>` (refuses if the site was edited since).

The answer file stays after an undo; nothing refers to it then.

## Historical pre-R6-02B production audit snapshot (read-only, 2026-10-08 18:41Z)

This snapshot predates the completed 2026-10-09 bootstrap and does not describe
the current nginx topology.

- host and containers at `9e21be5`; nginx 1.28.3 active, `nginx -t` ok;
  `ExecReload=/usr/sbin/nginx -g 'daemon on; master_process on;' -s reload`.
- `sites-enabled/default -> sites-available/fitx` (root, 0644, sha256
  `dba21170…`), plus `fatsecret-proxy`. Effective config: one
  `proxy_pass http://127.0.0.1:5000;`, zero `axisai_web` or include references.
- Inert R6-01 Stage A files exist and are NOT authoritative: include
  `server 127.0.0.1:5000;\n` (sha256 `63c61cdd…`, same bytes as this
  repository's include), mapping without `legacy` (`3f0e3176…`, differs), old
  helper (`ed3a0ccc…`, differs). R6-02B subsequently replaced the differing ones.
- `/usr/bin/python3` 3.14.4, certbot 4.0.0 (apt, `certbot_nginx` importable).
