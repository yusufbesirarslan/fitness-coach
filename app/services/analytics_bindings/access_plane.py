"""Private, MFA-gated access plane for founder analytics reports (INACTIVE).

Launch MVP (#547 IMPLEMENTATION-02 FD-6). ``reporting.ACCESS_PLANE`` callable.

The founder opens a Session Manager session on the production host with the
fixed ``AxisAI-AnalyticsReport`` document and pastes ONE proof line on stdin
(never a command parameter, so it is not stored in SSM history or CloudTrail
request parameters). The proof holds two SigV4 query-presigned URLs made by
the founder's own MFA role session (``scripts/analytics_report_proof.py``):

1. ``identity``: STS ``GetCallerIdentity``. Proves WHICH role session signed.
   It does not prove authorization (GetCallerIdentity ignores IAM policy).
2. ``gate``: SNS ``GetTopicAttributes`` on the alert topic. The reporter
   role's ONLY allow for it requires ``aws:MultiFactorAuthPresent`` and
   ``aws:MultiFactorAuthAge <= 3600``; "revoke active sessions" denies it.
   IAM evaluates it LIVE on every call, so MFA and revocation are enforced at
   the moment of each check, not inferred from role configuration or tags.

Both are re-fetched on every call (``reporting`` calls the plane before the
audit and again immediately before output). The attested session lasts only
as long as the presigned window (<= ``MAX_PROOF_AGE``, far below 60 min).
No raw report data leaves the terminal: output streams to the founder's
session (Session Manager logging must stay OFF for this document; readback).
"""
import re
import urllib.parse
import urllib.request
from datetime import datetime, timedelta

from app.services.product_analytics.reporting import AccessContext

MAX_PROOF_AGE = timedelta(minutes=5)
CLOCK_SKEW = timedelta(seconds=60)
TIMEOUT_SECONDS = 5
_ARN = re.compile(r"<Arn>([^<]{1,300})</Arn>")


class ProofRefused(RuntimeError):
    pass


def _https_get(url):
    request = urllib.request.Request(url, method="GET")
    with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:  # noqa: S310
        return response.status, response.read(65536).decode("utf-8", "replace")


class StsAccessPlane:
    def __init__(self, *, account, region, role_name, principals, gate_topic_arn,
                 fetch=_https_get, clock=datetime.utcnow):
        self._account = account
        self._region = region
        self._role = role_name
        self._principals = dict(principals)       # role session name -> founder label
        self._topic = gate_topic_arn
        self._fetch = fetch
        self._clock = clock
        self._proof = None

    def load(self, line):
        """Accept one proof line (JSON object with ``identity`` and ``gate``)."""
        import json
        try:
            data = json.loads(line)
        except (TypeError, ValueError):
            raise ProofRefused("proof_unreadable") from None
        if type(data) is not dict or set(data) != {"identity", "gate"}:
            raise ProofRefused("proof_shape")
        identity = self._parse(data["identity"], "sts", {"Action": "GetCallerIdentity"})
        gate = self._parse(data["gate"], "sns", {"Action": "GetTopicAttributes",
                                                 "TopicArn": self._topic})
        if identity["token"] != gate["token"]:
            raise ProofRefused("proof_sessions_differ")
        self._proof = (data["identity"], data["gate"], identity)

    def _parse(self, url, service, required):
        if not isinstance(url, str) or len(url) > 4096:
            raise ProofRefused("proof_url")
        parts = urllib.parse.urlsplit(url)
        if (parts.scheme != "https" or parts.netloc != f"{service}.{self._region}.amazonaws.com"
                or parts.path not in ("", "/") or parts.fragment):
            raise ProofRefused("proof_endpoint")
        pairs = urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
        if len({key for key, _ in pairs}) != len(pairs):
            raise ProofRefused("proof_duplicate_parameter")
        query = dict(pairs)
        for key, value in required.items():
            if query.get(key) != value:
                raise ProofRefused("proof_action")
        try:
            signed = datetime.strptime(query["X-Amz-Date"], "%Y%m%dT%H%M%SZ")
            expires = int(query["X-Amz-Expires"])
            token = query["X-Amz-Security-Token"]
        except (KeyError, ValueError):
            raise ProofRefused("proof_signature") from None
        credential = query.get("X-Amz-Credential", "")
        if (f"/{self._region}/{service}/aws4_request" not in credential
                or query.get("X-Amz-Algorithm") != "AWS4-HMAC-SHA256"
                or not 0 < expires <= MAX_PROOF_AGE.total_seconds() or len(token) < 16):
            raise ProofRefused("proof_signature")
        return {"signed": signed, "expires": signed + timedelta(seconds=expires), "token": token}

    def __call__(self):
        if self._proof is None:
            raise ProofRefused("proof_missing")
        identity_url, gate_url, meta = self._proof
        now = self._clock()
        if not meta["signed"] - CLOCK_SKEW <= now < meta["expires"]:
            raise ProofRefused("proof_expired")
        status, body = self._fetch(identity_url)
        match = _ARN.search(body) if status == 200 else None
        if match is None:
            raise ProofRefused("identity_unverified")
        prefix = f"arn:aws:sts::{self._account}:assumed-role/{self._role}/"
        arn = match.group(1)
        session = arn[len(prefix):] if arn.startswith(prefix) else None
        if session not in self._principals:
            raise ProofRefused("identity_not_reporter")
        gate_status, _ = self._fetch(gate_url)
        return AccessContext(principal=self._principals[session], session_token=meta["token"],
                             mfa=gate_status == 200, issued_at=meta["signed"],
                             expires_at=meta["expires"])
