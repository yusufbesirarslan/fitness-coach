"""Launch-MVP analytics bindings: one code switch, OFF (#547 IMPLEMENTATION-02).

``apply`` binds the infrastructure adapters into the fence and reporting only
when ``LAUNCH_BINDINGS_ENABLED`` is True AND every value below is set. There
is no env, config or request channel: turning it on is the reviewed binding
overlay that follows the founder's FD-12 provisioning GO and the D-day
readback (``docs/product-analytics-v2/LAUNCH_MVP_BINDINGS.md``).

The three POLICY values live in their own modules, each bound by a reviewed
source change carrying its evidence reference. The operational binding overlay
(FD-12 packet a0e4c24c §5, #547 c7413339660) binds ``settings.ADMIN_AUDIT_
RETENTION`` (59 days, FD-7) and ``fence.APPROVED_NOTICE`` (notice v2, L-3).
``settings.BACKUP_EXPIRY`` stays ``None``: its 14-day candidate is bound only
after C5/C6 at the overlay head and the first lifecycle run under the
activation GO. While it is None capture stays closed even with the adapters
bound.

Year-end activation A (founder D4, 2026-12-07): ``LAUNCH_BINDINGS_ENABLED`` is
True and ``CAPTURE_EPOCH`` is 2026-12-09T18:00:00Z. ``LIVE_TARGET_REF`` (H1 host
read) and ``settings.BACKUP_EXPIRY`` (fresh C5/C6 receipt) are bound before
the seal; until then ``apply`` logs ``bindings_incomplete`` and binds nothing,
and ``tests/test_year_end_activation_seal.py`` fails (fail closed).
"""
from datetime import datetime

LAUNCH_BINDINGS_ENABLED = True

ACCOUNT = "852128326881"
REGION = "eu-central-1"
#: Journal location: the LUKS2 filesystem mounted by
#: ``deploy/host/axisai-analytics-journal.service`` (FD-12 D-1, B10), outside the
#: RDS rollback domain. Its unmounted directory is ``root 0000``, so a failed
#: unlock leaves the journal unwritable and the fence closed.
JOURNAL_PATH = "/var/lib/axisai/analytics-authority/journal.jsonl"
HEAD_TABLE = "axisai-prod-analytics-head"
JOURNAL_ID = "prod-journal-v1"
INVENTORY_PARAMETER = "/axisai/analytics/copy-inventory"
#: Recovery routes in scope (production source + predecessor), from the
#: accepted execution manifest.
RDS_INSTANCES = ("database-1-dr", "database-1")
PROTECTED_SNAPSHOTS = (
    "predeploy-1931ccb401d63cafce99adf5b62868a17b66e25b-d4d3ee1f2c4d4240a0fe8b5062b8bbfa",
    "predeploy-2b58ef295406691626a1dd3f5407d511edcd1203-646984007ede4a8198a8a3b3a4a1bfef",
    "predeploy-6b3a77129cc49f4a3914b6e83b46467739823458-3bcf5f9ab660443b98f1e66735ef9529",
    "predeploy-94a3f170bff544d68b3e7f656a92ba896b097b37-00345cba301e4049b7fd788afcbc249f",
    "predeploy-94a3f170bff544d68b3e7f656a92ba896b097b37-38f5faf7d7e84a889465c9a361b83409",
    "predeploy-c51f142247341c79db979a70ed53461a19bfb3df-c575658c18db4d9ca2fb4caa2e5b9293",
    "predeploy-5ca8f0eb2dc8592bffad27880c01b8631efc7e0b-99c81ef61bcb4a6a8dfab2b2da79c187",
    "predeploy-e7bfa139b470d6e7ecef1a7ba2caf307a203a3cc-09fe8abe133645cfb713f6e2a068f7dc",
)
#: The activation instant (UTC, naive). Copies whose content predates it hold
#: no analytics rows. Founder D4: 2026-12-09T18:00:00Z, after the activation
#: deploy completes; the flag is read at container start, so a later deploy
#: captures nothing before its own worker starts.
CAPTURE_EPOCH = datetime(2026, 12, 9, 18, 0, 0)
#: ``fence.target_ref()`` of the approved live database, read on the host.
#: Founder H1 host read 2026-12-08T12:41:13Z at serving head 286a74dd, after
#: watch2 (h_out.txt sha256 c5f1bda1, #547 c7519823814).
LIVE_TARGET_REF = "cc59cae1d7f89ff6d888a8be8a337982cbfd26e580442c9b3c140177d9bbadf1"
REPORTER_ROLE = "axisai-prod-analytics-reporter"
#: Role session name (forced to the IAM user name by the trust policy) -> label.
REPORT_PRINCIPALS = {"axisai-yusuf-dev": "yusuf"}
GATE_TOPIC_ARN = f"arn:aws:sns:{REGION}:{ACCOUNT}:axisai-prod-analytics-alerts"
REPORT_DATABASE_ROLE = "axisai_analytics_reader"
#: FD-9: the app's EXISTING encrypted S3 bucket (``S3_BUCKET_NAME``), one
#: dedicated prefix. Part A A12 (12-04): SSE-S3 with bucket key, SSE-C blocked,
#: all public-access blocks on, versioning never enabled, prefix empty.
EVIDENCE_BUCKET = "fitx-user-bucket-2026"


def missing():
    """Names of unset required values (empty = complete)."""
    required = {"JOURNAL_PATH": JOURNAL_PATH, "CAPTURE_EPOCH": CAPTURE_EPOCH,
                "LIVE_TARGET_REF": LIVE_TARGET_REF, "EVIDENCE_BUCKET": EVIDENCE_BUCKET}
    out = [name for name, value in required.items() if value is None]
    if CAPTURE_EPOCH is not None and type(CAPTURE_EPOCH) is not datetime:
        out.append("CAPTURE_EPOCH")
    return out


def apply(app, *, boto3_module=None):
    """Bind the adapters (no-op while OFF or incomplete; never raises)."""
    if not LAUNCH_BINDINGS_ENABLED:
        return False
    absent = missing()
    if absent:
        app.logger.error("product_analytics event=bindings_incomplete missing=%s",
                         ",".join(sorted(absent)))
        return False
    try:
        if boto3_module is None:
            import boto3 as boto3_module
        from app.services.analytics_bindings.access_plane import StsAccessPlane
        from app.services.analytics_bindings.custody_policy import PolicyCustodyController
        from app.services.analytics_bindings.head_store import DynamoHeadStore
        from app.services.product_analytics import fence, queries, reporting
        heads = DynamoHeadStore(HEAD_TABLE, JOURNAL_ID,
                                boto3_module.client("dynamodb", region_name=REGION))
        ssm = boto3_module.client("ssm", region_name=REGION)
        controller = PolicyCustodyController(
            head_store=heads,
            read_receipt=lambda: ssm.get_parameter(Name=INVENTORY_PARAMETER)["Parameter"]["Value"],
            account=ACCOUNT, region=REGION, instances=RDS_INSTANCES,
            capture_epoch=CAPTURE_EPOCH, protected=PROTECTED_SNAPSHOTS,
            live_target=LIVE_TARGET_REF)
        fence.HEAD_STORE = heads
        fence.CUSTODY_CONTROLLER = controller
        fence.EXTERNAL_AUTHORITY_PATH = JOURNAL_PATH
        reporting.ACCESS_PLANE = StsAccessPlane(
            account=ACCOUNT, region=REGION, role_name=REPORTER_ROLE,
            principals=REPORT_PRINCIPALS, gate_topic_arn=GATE_TOPIC_ARN)
        reporting.AUTHORIZED_PRINCIPALS = frozenset(REPORT_PRINCIPALS.values())
        queries.REPORT_DATABASE_ROLE = REPORT_DATABASE_ROLE
        from app.services.analytics_bindings import evidence
        from app.services.product_analytics import pipeline
        evidence.SINK = evidence.S3EvidenceSink(
            EVIDENCE_BUCKET, boto3_module.client("s3", region_name=REGION))
        hook = lambda now, stats, logger: stats.update(  # noqa: E731
            {"evidence": evidence.run_if_due(now, logger=logger)})
        pipeline.PASS_HOOKS[:] = [hook]
        return True
    except Exception as error:      # fail closed: nothing half-bound
        app.logger.error("product_analytics event=bindings_failed error_type=%s",
                         type(error).__name__)
        from app.services.product_analytics import fence, reporting
        fence.HEAD_STORE = fence.CUSTODY_CONTROLLER = fence.EXTERNAL_AUTHORITY_PATH = None
        reporting.ACCESS_PLANE = None
        reporting.AUTHORIZED_PRINCIPALS = frozenset()
        return False
