"""Staging HTTP transport (stdlib only). Never used without an authorization.

Every call here is an ordinary HTTP request; only `send` (POST
/api/v1/coach/messages) and `seed_nutrition` (POST /nutrition/plan/generate)
can cause provider attempts, and both are reserved/reconciled by the runner.
Credentials are read from a file the operator provides and never logged.
"""
import datetime
import hashlib
import json
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

PRODUCTION_HOST_SUFFIXES = ("axisaiapp.com",)
VOLATILE_KEYS = frozenset({
    "id", "etag", "revision", "created_at", "updated_at", "generated_at", "saved_at",
    "expires_at", "issued_at", "granted_at", "recorded_at", "request_id", "server_time",
    "plan_id", "proposal_id", "access_expires_at", "refresh_expires_at",
    "workout_ref", "plan_lineage",  # per-account identifiers of identical plans
    # 21 Dec: on a training day the current plan names today's workout by an
    # owner-bound ref; 20 Dec was a rest day (null), so it never differed.
    "current_workout_ref",
})


LOGIN_GAP_SECONDS = 7.0      # server: 10 logins/min per IP, shared through the tunnel
REFRESH_BEFORE_SECONDS = 300  # access credentials live 900 s, a run is longer


class TransportRefused(Exception):
    pass


def _epoch(stamp):
    return datetime.datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp()


def refuse_production(base_url):
    host = (urllib.parse.urlsplit(base_url).hostname or "").lower()
    if not host or any(host == s or host.endswith("." + s) for s in PRODUCTION_HOST_SUFFIXES):
        raise TransportRefused(f"refusing non-staging host: {host or base_url}")
    return host


def normalized(value):
    """Drop volatile identifiers/timestamps so equal state compares equal."""
    if isinstance(value, dict):
        return {k: normalized(v) for k, v in sorted(value.items()) if k not in VOLATILE_KEYS}
    if isinstance(value, list):
        return [normalized(v) for v in value]
    return value


def fingerprint(value):
    return hashlib.sha256(json.dumps(normalized(value), sort_keys=True,
                                     ensure_ascii=False).encode()).hexdigest()


class HttpTransport:
    def __init__(self, base_url, credentials, timeout=150):
        refuse_production(base_url)
        self.base = base_url.rstrip("/")
        self.credentials = credentials  # {account: {"username":..., "password":...}}
        self.timeout = timeout
        self._tokens = {}
        self._last_login = None

    def _request(self, method, path, account=None, body=None, headers=None):
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(self.base + path, data=data, method=method)
        request.add_header("Accept", "application/json")
        if data is not None:
            request.add_header("Content-Type", "application/json")
        for key, value in (headers or {}).items():
            request.add_header(key, value)
        if account is not None:
            request.add_header("Authorization", f"Bearer {self._token(account)}")
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                raw = response.read()
                status = response.status
        except urllib.error.HTTPError as error:
            raw, status = error.read(), error.code
        try:
            payload = json.loads(raw) if raw else None
        except ValueError:
            payload = None
        return status, payload

    def _token(self, account):
        session = self._tokens.get(account)
        if session is not None and _epoch(session["access_expires_at"]) - time.time() < REFRESH_BEFORE_SECONDS:
            # Session renewal only: no Coach turn, no provider path.
            status, body = self._request("POST", "/api/v1/auth/refresh",
                                         body={"refresh_credential": session["refresh_credential"]})
            if status != 200:
                raise TransportRefused(f"session refresh failed for {account}: HTTP {status}")
            session = self._tokens[account] = body["session"]
        if session is None:
            creds = self.credentials[account]
            if self._last_login is not None:
                time.sleep(max(0.0, self._last_login + LOGIN_GAP_SECONDS - time.time()))
            self._last_login = time.time()
            status, body = self._request("POST", "/api/v1/auth/login",
                                         body={"username": creds["username"],
                                               "password": creds["password"]})
            if status != 200:
                raise TransportRefused(f"login failed for {account}: HTTP {status}")
            session = self._tokens[account] = body["session"]
        return session["access_credential"]

    def login_all(self):
        for account in self.credentials:
            self._token(account)

    # -- read-only state (no provider path) ------------------------------
    def _get_state(self, account, path):
        status, body = self._request("GET", path, account)
        return {"status": status, "body": normalized(body)}

    def consent(self, account):
        return self._get_state(account, "/api/v1/ai-consent")

    def plan_state(self, account):
        training = self._get_state(account, "/api/v1/training/plans/current")
        nutrition = self._get_state(account, "/api/v1/nutrition/plan")
        return {"training": fingerprint(training), "nutrition": fingerprint(nutrition),
                "training_status": training["status"], "nutrition_status": nutrition["status"]}

    def history_count(self, account):
        status, body = self._request("GET", "/api/v1/coach/history", account)
        messages = (body or {}).get("messages") if isinstance(body, dict) else None
        return status, (len(messages) if isinstance(messages, list) else None)

    def allowances(self, account):
        """{feature: remaining} from the server's own ledger projection."""
        status, body = self._request("GET", "/api/v1/ai/allowances", account)
        if status != 200:
            raise TransportRefused(f"allowances unavailable: HTTP {status}")
        return {f["feature"]: f["remaining"] for f in body["features"]}

    def equivalence(self, account):
        """What must be identical across accounts (nutrition content excluded:
        Coach reads only presence while the capability is ungranted)."""
        consent = self.consent(account)
        training = self._get_state(account, "/api/v1/training/plans/current")
        nutrition_status, nutrition = self._request("GET", "/api/v1/nutrition/plan", account)
        history = self.history_count(account)
        return {"consent": fingerprint(consent), "training": fingerprint(training),
                # 200 with state "absent" when no plan is saved.
                "nutrition_present": nutrition_status == 200 and nutrition["plan"]["state"] != "absent", "history": list(history)}

    # -- provider paths (reserved by the runner) --------------------------
    def new_conversation(self, account):
        status, body = self._request("POST", "/api/v1/coach/conversations", account)
        if status == 404:
            return None
        if status not in (200, 201) or not isinstance(body, dict):
            raise TransportRefused(f"conversation create failed: HTTP {status}")
        conversation = body.get("conversation") or {}
        return conversation.get("id") or conversation.get("conversation_id")

    def delete_conversation(self, account, conversation):
        """Provider-free. The server cancels every pending change bound to the
        conversation (training/nutrition proposals, staged logs) in the same
        transaction, so nothing a case left pending reaches the next case."""
        status, _ = self._request(
            "DELETE", f"/api/v1/coach/conversations/{conversation}", account)
        if status not in (204, 404):
            raise TransportRefused(f"conversation delete failed: HTTP {status}")
        return status

    def send(self, account, message, conversation=None):
        body = {"message": message}
        if conversation:
            body["conversation_id"] = conversation
        # The allowance ledger (required by the AI launch gate) refuses a turn
        # without a key (AI_ALLOWANCE_INVALID_REQUEST). One fresh key per turn;
        # a turn is never resent, so a key is never reused.
        return self._request("POST", "/api/v1/coach/messages", account, body=body,
                             headers={"Idempotency-Key": "t1-" + uuid.uuid4().hex})

    def seed_nutrition(self, account, generation_request):
        status, body = self._request("POST", "/api/v1/nutrition/plan/generate", account,
                                     body=generation_request,
                                     headers={"Idempotency-Key": "t1-" + uuid.uuid4().hex})
        if status != 200 or not (body or {}).get("proposals"):
            return status, None
        first = body["proposals"][0]
        save_status, _ = self._request("PUT", "/api/v1/nutrition/plan", account,
                                       body={"plan": first["plan"],
                                             "proposal_token": first["proposal_token"]},
                                       headers={"If-None-Match": "*"})
        return status, save_status
