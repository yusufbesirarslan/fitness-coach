"""Launch-MVP binding adapters (#547 IMPLEMENTATION-02 FD-4/FD-5/FD-6): INACTIVE.

In-memory fakes only (no AWS, no network). Qualifies the DynamoDB head store
through the real ``fence.FileAuthority``, the policy custody controller
(receipt validation, live backup-bound enforcement, coverage, compaction and
attested purge), the STS/SNS MFA access plane through the real ``reporting``
order, and the OFF-by-default binding switch.
"""
import json
import urllib.parse
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from app.services.analytics_bindings import evidence, launch
from app.services.analytics_bindings.access_plane import ProofRefused, StsAccessPlane
from app.services.analytics_bindings.custody_policy import (EvidenceRefused,
                                                            PolicyCustodyController,
                                                            parse_receipt)
from app.services.analytics_bindings.head_store import DynamoHeadStore
from app.services.product_analytics import custody, fence, pipeline, reporting

ACCOUNT, REGION = "852128326881", "eu-central-1"
PROTECTED = launch.PROTECTED_SNAPSHOTS
EPOCH = datetime(2026, 12, 10, 9, 0, 0)


class Conflict(Exception):
    def __init__(self, code, reasons=None):
        super().__init__(code)
        self.response = {"Error": {"Code": code},
                         "CancellationReasons": [{"Code": r} for r in (reasons or [])]}


class FakeDynamo:
    """Just enough DynamoDB semantics for the head store."""

    def __init__(self):
        self.items = {}
        self.fail = None

    def _k(self, key):
        return key["pk"]["S"], key["sk"]["S"]

    def get_item(self, TableName, Key, ConsistentRead):
        assert ConsistentRead is True
        if self.fail:
            raise self.fail
        item = self.items.get(self._k(Key))
        return {"Item": dict(item)} if item else {}

    def put_item(self, TableName, Item, ConditionExpression=None):
        key = self._k(Item)
        if ConditionExpression == "attribute_not_exists(sk)" and key in self.items:
            raise Conflict("ConditionalCheckFailedException")
        self.items[key] = dict(Item)

    def transact_write_items(self, TransactItems):
        update, put = TransactItems[0]["Update"], TransactItems[1]["Put"]
        values = update["ExpressionAttributeValues"]
        head = self.items.get(self._k(update["Key"]))
        ok_head = head is not None and all(
            head[field] == values[f":e{letter}"]
            for field, letter in (("device", "d"), ("inode", "i"), ("seq", "s"), ("mac", "m")))
        ok_put = self._k(put["Item"]) not in self.items
        if not (ok_head and ok_put):
            raise Conflict("TransactionCanceledException",
                           ["ConditionalCheckFailed" if not ok_head else "None",
                            "ConditionalCheckFailed" if not ok_put else "None"])
        head.update({field: values[f":n{letter}"]
                     for field, letter in (("device", "d"), ("inode", "i"), ("seq", "s"),
                                           ("mac", "m"))})
        self.items[self._k(put["Item"])] = dict(put["Item"])

    def query(self, TableName, ConsistentRead, KeyConditionExpression, ExpressionAttributeValues,
              ExclusiveStartKey=None):
        pk, prefix = ExpressionAttributeValues[":pk"]["S"], ExpressionAttributeValues[":rec"]["S"]
        return {"Items": [dict(v) for (p, s), v in sorted(self.items.items())
                          if p == pk and s.startswith(prefix)]}

    def batch_write_item(self, RequestItems):
        for requests in RequestItems.values():
            for request in requests:
                self.items.pop(self._k(request["DeleteRequest"]["Key"]), None)


@pytest.fixture
def clock(monkeypatch):
    state = SimpleNamespace(now=EPOCH + timedelta(days=1))
    monkeypatch.setattr(custody, "utcnow", lambda: state.now)
    return state


def _receipt(observed, routes, **overrides):
    body = {"schema": 1, "observed_at": observed.isoformat() + "Z",
            "capture_epoch": EPOCH.isoformat() + "Z", "account": ACCOUNT,
            "region": REGION, "instances": list(launch.RDS_INSTANCES), "routes": routes,
            "unknown_routes": 0, "protected_excluded": list(PROTECTED)}
    body.update(overrides)
    return json.dumps(body)


def _route(kind, ident, at):
    return {"kind": kind, "id": ident, "content_at": at.isoformat() + "Z"}


@pytest.fixture
def bound(app, tmp_path, monkeypatch, clock):
    """Real FileAuthority + DynamoDB head store fake + policy controller."""
    dynamo = FakeDynamo()
    heads = DynamoHeadStore("axisai-prod-analytics-head", "prod-journal-v1", dynamo)
    path = tmp_path / "journal.jsonl"
    path.touch()
    info = path.stat()
    heads.provision(fence.JournalHead(info.st_dev, info.st_ino, 0, ""))
    state = SimpleNamespace(receipt=_receipt(clock.now, [
        _route("automated_pitr", "database-1-dr", EPOCH - timedelta(days=6)),
        _route("manual_snapshot", "predeploy-new", EPOCH + timedelta(hours=1))]))
    controller = PolicyCustodyController(
        head_store=heads, read_receipt=lambda: state.receipt, account=ACCOUNT, region=REGION,
        instances=launch.RDS_INSTANCES, capture_epoch=EPOCH, protected=PROTECTED,
        live_target="live-target", clock=lambda: clock.now)
    monkeypatch.setattr(fence, "HEAD_STORE", heads)
    monkeypatch.setattr(fence, "CUSTODY_CONTROLLER", controller)
    monkeypatch.setattr(fence, "EXTERNAL_AUTHORITY_PATH", str(path))
    authority = fence.FileAuthority(str(path), heads, controller)
    return SimpleNamespace(dynamo=dynamo, heads=heads, controller=controller, state=state,
                           authority=authority, path=path)


def _checkpoint(authority, state="closed", epoch=1, expect=None):
    return authority.append_checkpoint(expect_epoch=expect, target="live-target", epoch=epoch,
                                       state=state, notice=None, watermark=0)


# ── head store ──────────────────────────────────────────────────────────────


def test_the_head_moves_only_by_exact_compare_and_set_with_its_record(app, bound):
    head = bound.heads.read()
    nxt = fence.JournalHead(head.device, head.inode, 1, "m1")
    assert bound.heads.reserve(head, nxt, b"record-1\n") is True
    assert bound.heads.reserve(head, fence.JournalHead(head.device, head.inode, 1, "x"),
                               b"r") is False                    # stale expectation
    assert bound.heads.read() == nxt
    assert bound.heads.records(through=5) == [(1, b"record-1\n")]
    bound.dynamo.fail = Conflict("ProvisionedThroughputExceededException")
    with pytest.raises(Conflict):
        bound.heads.read()


def test_a_missing_head_is_never_created_by_the_app(app):
    heads = DynamoHeadStore("t", "j", FakeDynamo())
    with pytest.raises(fence.AuthorityUnavailable, match="journal_head_missing"):
        heads.read()


def test_the_file_authority_runs_on_the_dynamo_head_and_detects_divergence(app, bound):
    _checkpoint(bound.authority)
    bound.authority.append_restriction("withdrawn", "a" * 64, EPOCH + timedelta(hours=2))
    state = bound.authority.read()
    assert state.max_seq == 2 and len(state.restrictions) == 1
    assert [seq for seq, _ in bound.heads.records(through=9)] == [1, 2]
    assert bound.heads.recover_lines() == bound.path.read_bytes().splitlines(keepends=True)
    with open(bound.path, "ab") as handle:            # an unreserved append
        handle.write(bound.path.read_bytes().splitlines(keepends=True)[-1])
    with pytest.raises(fence.AuthorityUnavailable):
        bound.authority.read()


# ── policy custody controller ──────────────────────────────────────────────


@pytest.mark.parametrize("change, code", [
    ({"unknown_routes": 1}, "receipt_unknown_routes"),
    ({"protected_excluded": list(PROTECTED[:7])}, "receipt_protected_mismatch"),
    ({"account": "000000000000"}, "receipt_scope"),
    ({"instances": ["database-1-dr"]}, "receipt_scope"),
    ({"schema": 2}, "receipt_shape"),
    ({"unknown_routes": False}, "receipt_unknown_routes"),
    ({"capture_epoch": "2026-12-09T09:00:00Z"}, "receipt_epoch_mismatch"),
])
def test_receipts_outside_scope_refuse_evidence(change, code):
    with pytest.raises(EvidenceRefused, match=code):
        parse_receipt(_receipt(EPOCH, [], **change), account=ACCOUNT, region=REGION,
                      instances=launch.RDS_INSTANCES, capture_epoch=EPOCH, protected=PROTECTED)


def test_a_protected_snapshot_listed_as_a_route_refuses_evidence():
    with pytest.raises(EvidenceRefused, match="receipt_protected_listed"):
        parse_receipt(_receipt(EPOCH, [_route("manual_snapshot", PROTECTED[0], EPOCH)]),
                      account=ACCOUNT, region=REGION, instances=launch.RDS_INSTANCES,
                      capture_epoch=EPOCH, protected=PROTECTED)


def test_pre_activation_copies_are_excluded_and_the_floor_starts_at_the_epoch(app, bound, clock):
    _checkpoint(bound.authority)
    evidence = bound.controller.evidence(bound.heads.read())
    assert evidence.recovery_floor == EPOCH          # the -6 d PITR point predates capture
    assert bound.authority.read(target="live-target", opening=True).max_seq == 1


def test_a_stale_receipt_or_an_overaged_copy_closes_custody(app, bound, clock):
    _checkpoint(bound.authority)
    clock.now = EPOCH + timedelta(days=30)
    bound.state.receipt = _receipt(clock.now - timedelta(hours=37), [])
    with pytest.raises(fence.AuthorityUnavailable, match="custody_evidence_unavailable"):
        bound.authority.read(target="live-target")
    # The backup bound is enforced live: a copy older than RESTORE_TAIL refuses.
    bound.state.receipt = _receipt(clock.now, [
        _route("manual_snapshot", "predeploy-late", EPOCH + timedelta(days=1))])
    with pytest.raises(fence.AuthorityUnavailable, match="custody_evidence_invalid"):
        bound.authority.read(target="live-target")


def test_only_the_bound_live_target_is_safe_and_no_recovery_is_approved(app, bound):
    assert bound.controller.target_safe("live-target", floor=EPOCH, now=EPOCH, opening=True)
    assert not bound.controller.target_safe("other", floor=EPOCH, now=EPOCH, opening=True)
    assert bound.controller.consume(object(), epoch=1, until=EPOCH) is False


def test_covered_references_compact_purge_and_stay_attested(app, bound, clock):
    _checkpoint(bound.authority)
    for hours in (2, 3):
        bound.authority.append_restriction("withdrawn", f"{hours:064x}",
                                           EPOCH + timedelta(hours=hours))
    clock.now = EPOCH + timedelta(days=20)
    bound.state.receipt = _receipt(clock.now, [
        _route("manual_snapshot", "predeploy-a", EPOCH + timedelta(days=8)),
        _route("automated_pitr", "database-1-dr", clock.now - timedelta(days=7))])
    late = bound.authority.append_restriction("withdrawn", "f" * 64,
                                              clock.now - timedelta(hours=1))
    evidence = bound.controller.evidence(bound.heads.read())
    assert evidence.recovery_floor == EPOCH + timedelta(days=8)
    assert evidence.covered_through == 3 and late == 4
    assert bound.authority.compact() == {"retired": 0}         # younger than COMPACT_AFTER
    clock.now = EPOCH + timedelta(days=29)
    bound.state.receipt = _receipt(clock.now, [
        _route("manual_snapshot", "predeploy-b", EPOCH + timedelta(days=16))])
    result = bound.authority.compact()
    assert result["retired"] == 2 and result["deadline_breached"] is False
    state = bound.authority.read(target="live-target")         # purge attested here
    assert [r.seq for r in state.restrictions] == [4]
    assert [seq for seq, _ in bound.heads.records(through=99)] == [5]
    purged = bound.heads.purge_receipt(5)
    clock.now += timedelta(days=5)                             # past purge_by: still attested
    bound.state.receipt = _receipt(clock.now, [])
    assert bound.controller.evidence(bound.heads.read()).purged_at == purged
    bound.authority.read(target="live-target")


def test_the_worker_pass_compacts_at_most_hourly(app, bound, clock, monkeypatch):
    calls = []
    monkeypatch.setattr(fence.FileAuthority, "compact",
                        lambda self: calls.append(1) or {"retired": 0})
    monkeypatch.setitem(pipeline._last_compaction, "at", None)
    stats = {}
    pipeline._compact_custody(EPOCH, stats)
    pipeline._compact_custody(EPOCH + timedelta(minutes=30), stats)
    pipeline._compact_custody(EPOCH + timedelta(minutes=61), stats)
    assert len(calls) == 2 and stats["custody_retired"] == 0


# ── access plane ────────────────────────────────────────────────────────────


NOW = datetime(2026, 12, 10, 10, 0, 0)
TOKEN = "IQoJb3JpZ2luX2VjEXAMPLESESSIONTOKEN"


def _url(service, action, *, expires=300, signed=NOW, token=TOKEN, host=None, **extra):
    query = {"Action": action, "Version": "2011-06-15", "X-Amz-Algorithm": "AWS4-HMAC-SHA256",
             "X-Amz-Credential": f"ASIAEXAMPLE/20261210/{REGION}/{service}/aws4_request",
             "X-Amz-Date": signed.strftime("%Y%m%dT%H%M%SZ"), "X-Amz-Expires": str(expires),
             "X-Amz-SignedHeaders": "host", "X-Amz-Security-Token": token,
             "X-Amz-Signature": "0" * 64, **extra}
    return f"https://{host or f'{service}.{REGION}.amazonaws.com'}/?" + urllib.parse.urlencode(query)


def _proof(**kw):
    identity = kw.pop("identity", _url("sts", "GetCallerIdentity"))
    gate = kw.pop("gate", _url("sns", "GetTopicAttributes", TopicArn=launch.GATE_TOPIC_ARN))
    return json.dumps({"identity": identity, "gate": gate})


def _plane(session="axisai-yusuf-dev", gate_status=200, now=NOW):
    calls = []

    def fetch(url):
        calls.append(urllib.parse.urlsplit(url).netloc)
        if url.startswith("https://sts."):
            arn = f"arn:aws:sts::{ACCOUNT}:assumed-role/{launch.REPORTER_ROLE}/{session}"
            return 200, f"<GetCallerIdentityResult><Arn>{arn}</Arn></GetCallerIdentityResult>"
        return gate_status, "<GetTopicAttributesResponse/>"
    plane = StsAccessPlane(account=ACCOUNT, region=REGION, role_name=launch.REPORTER_ROLE,
                           principals=launch.REPORT_PRINCIPALS,
                           gate_topic_arn=launch.GATE_TOPIC_ARN, fetch=fetch,
                           clock=lambda: now)
    return plane, calls


def test_a_live_mfa_gated_session_yields_the_founder_context():
    plane, calls = _plane()
    plane.load(_proof())
    context = plane()
    assert context.principal == "yusuf" and context.mfa is True
    assert context.expires_at - context.issued_at == timedelta(minutes=5)
    assert plane() == context and calls == [f"sts.{REGION}.amazonaws.com",
                                            f"sns.{REGION}.amazonaws.com"] * 2


def test_a_revoked_or_non_mfa_session_is_refused_by_reporting(app, monkeypatch):
    plane, _ = _plane(gate_status=403)
    plane.load(_proof())
    assert plane().mfa is False
    monkeypatch.setattr(reporting, "ACCESS_PLANE", plane)
    monkeypatch.setattr(reporting, "AUTHORIZED_PRINCIPALS", frozenset({"yusuf"}))
    with pytest.raises(reporting.ReportingRefused, match="mfa_missing|session_not_live"):
        reporting.report("overview", None, now=NOW)


@pytest.mark.parametrize("proof, code", [
    (_proof(identity=_url("sts", "GetCallerIdentity", expires=900)), "proof_signature"),
    (_proof(identity=_url("sts", "GetCallerIdentity", host="sts.amazonaws.com")),
     "proof_endpoint"),
    (_proof(identity=_url("sts", "AssumeRole")), "proof_action"),
    (_proof(gate=_url("sns", "GetTopicAttributes", TopicArn="arn:aws:sns:x")), "proof_action"),
    (_proof(gate=_url("sns", "GetTopicAttributes", TopicArn=launch.GATE_TOPIC_ARN,
                      token="OTHER-SESSION-TOKEN-000")), "proof_sessions_differ"),
    ("not json", "proof_unreadable"),
    (_proof(identity=_url("sts", "GetCallerIdentity") + "&Action=AssumeRole"),
     "proof_duplicate_parameter"),
])
def test_malformed_proofs_are_refused(proof, code):
    plane, _ = _plane()
    with pytest.raises(ProofRefused, match=code):
        plane.load(proof)


def test_another_role_session_or_an_expired_proof_is_refused():
    plane, _ = _plane(session="someone-else")
    plane.load(_proof())
    with pytest.raises(ProofRefused, match="identity_not_reporter"):
        plane()
    plane, _ = _plane(now=NOW + timedelta(minutes=6))
    plane.load(_proof())
    with pytest.raises(ProofRefused, match="proof_expired"):
        plane()


# ── binding switch ──────────────────────────────────────────────────────────


def test_the_switch_is_off_and_binds_nothing(app):
    assert launch.LAUNCH_BINDINGS_ENABLED is False
    assert launch.CAPTURE_EPOCH is None and launch.LIVE_TARGET_REF is None
    assert launch.apply(app) is False
    assert fence.HEAD_STORE is None and fence.CUSTODY_CONTROLLER is None
    assert reporting.ACCESS_PLANE is None


def test_an_incomplete_switch_binds_nothing_and_says_what_is_missing(app, monkeypatch, caplog):
    monkeypatch.setattr(launch, "LAUNCH_BINDINGS_ENABLED", True)
    assert launch.apply(app) is False
    assert "missing=CAPTURE_EPOCH,LIVE_TARGET_REF" in caplog.text
    assert fence.HEAD_STORE is None


def test_a_complete_switch_binds_the_adapters_but_not_the_policy_values(app, monkeypatch):
    from app.services.product_analytics import queries, settings
    for name, value in (("LAUNCH_BINDINGS_ENABLED", True), ("JOURNAL_PATH", "/x/journal.jsonl"),
                        ("CAPTURE_EPOCH", EPOCH), ("LIVE_TARGET_REF", "live-target"),
                        ("EVIDENCE_BUCKET", "existing-media-bucket")):
        monkeypatch.setattr(launch, name, value)
    for module, name in ((fence, "HEAD_STORE"), (fence, "CUSTODY_CONTROLLER"),
                         (fence, "EXTERNAL_AUTHORITY_PATH"), (reporting, "ACCESS_PLANE"),
                         (reporting, "AUTHORIZED_PRINCIPALS"),
                         (queries, "REPORT_DATABASE_ROLE"), (pipeline, "PASS_HOOKS")):
        value = getattr(module, name)
        monkeypatch.setattr(module, name, list(value) if isinstance(value, list) else value)
    monkeypatch.setattr(evidence, "SINK", None)
    fake = SimpleNamespace(client=lambda service, region_name: SimpleNamespace(service=service))
    assert launch.apply(app, boto3_module=fake) is True
    assert isinstance(fence.HEAD_STORE, DynamoHeadStore)
    assert reporting.AUTHORIZED_PRINCIPALS == frozenset({"yusuf"})
    assert queries.REPORT_DATABASE_ROLE == "axisai_analytics_reader"
    assert settings.BACKUP_EXPIRY is None              # bound only after C5/C6 + lifecycle
    assert isinstance(evidence.SINK, evidence.S3EvidenceSink) and len(pipeline.PASS_HOOKS) == 1


# ── FD-9 statutory evidence outside the rollback boundary ───────────────────


class FakeS3:
    def __init__(self):
        self.objects = {}

    def list_objects_v2(self, Bucket, Prefix, ContinuationToken=None):
        return {"Contents": [{"Key": k} for k in sorted(self.objects) if k.startswith(Prefix)],
                "IsTruncated": False}

    def get_object(self, Bucket, Key):
        return {"Body": SimpleNamespace(read=lambda: self.objects[Key])}

    def put_object(self, Bucket, Key, Body, ContentType, ServerSideEncryption, IfNoneMatch):
        assert ServerSideEncryption == "AES256" and IfNoneMatch == "*"
        if Key in self.objects:
            raise Conflict("PreconditionFailed")
        self.objects[Key] = Body

    def delete_object(self, Bucket, Key):
        self.objects.pop(Key)


def _receipt_row(subject, status="verified", days_ago=0):
    from app.extensions import db
    from app.models import ProductAnalyticsErasure
    at = datetime.utcnow() - timedelta(days=days_ago)
    row = ProductAnalyticsErasure(subject=subject, reason="withdrawn", status=status,
                                  attempts=0, requested_at=at, next_attempt_at=at,
                                  last_outcome="local_deleted", completed_at=at)
    db.session.add(row)
    db.session.commit()
    return row


def test_evidence_exports_chain_post_deletion_and_daily(app):
    import uuid
    s3 = FakeS3()
    sink = evidence.S3EvidenceSink("existing-media-bucket", s3)
    now = datetime.utcnow()
    subject = str(uuid.uuid4())
    _receipt_row(subject)
    _receipt_row(str(uuid.uuid4()), status="pending")          # not terminal: not exported
    first = evidence.export_once(sink, now)
    assert first == {"written": True, "seq": 1, "records": 1, "holds": 0}
    assert evidence.export_once(sink, now) == {"written": False}        # nothing new
    daily = evidence.export_once(sink, now + timedelta(days=1), force=True)
    assert daily["seq"] == 2 and daily["records"] == 0
    bodies = [json.loads(s3.objects[k]) for k in sorted(s3.objects)]
    assert bodies[1]["prev"] == bodies[0]["digest"]
    blob = json.dumps(bodies)
    assert subject not in blob and "user_id" not in blob
    record = bodies[0]["records"][0]
    assert record["kind"] == "analytics_erasure" and len(record["subject_ref"]) == 64
    assert record["retain_until"][:4] == str(now.year + 3)


def test_a_tampered_chain_refuses(app):
    import uuid
    s3 = FakeS3()
    sink = evidence.S3EvidenceSink("b", s3)
    _receipt_row(str(uuid.uuid4()))
    evidence.export_once(sink, datetime.utcnow())
    s3.objects[sorted(s3.objects)[-1]] = b'{"seq": 3, "digest": "0", "cursor": {}}'
    with pytest.raises(evidence.EvidenceRefused, match="evidence_chain_broken"):
        evidence.export_once(sink, datetime.utcnow())


def test_purged_or_rewound_receipts_never_stall_the_export(app):
    """Review P2-1: receipt retention (or a restore) removing every receipt
    must not stop statutory export; the cursor is a time watermark."""
    import uuid
    from app.extensions import db
    from app.models import ProductAnalyticsErasure
    s3 = FakeS3()
    sink = evidence.S3EvidenceSink("b", s3)
    now = datetime.utcnow()
    for _ in range(3):
        _receipt_row(str(uuid.uuid4()))
    assert evidence.export_once(sink, now)["records"] == 3
    ProductAnalyticsErasure.query.delete()             # retention purged them all
    db.session.commit()
    later = now + timedelta(days=3)
    fresh = str(uuid.uuid4())
    _receipt_row(fresh)                                  # may reuse a low id
    result = evidence.export_once(sink, later)
    assert result["written"] is True and result["records"] == 1


def test_late_and_out_of_order_records_are_exported_exactly_once(app):
    """Review P2-2: a lower-id receipt that becomes terminal after a higher
    one, and same-second records, are inside the overlap and exported once."""
    import uuid
    from app.extensions import db
    s3 = FakeS3()
    sink = evidence.S3EvidenceSink("b", s3)
    now = datetime.utcnow().replace(microsecond=0)
    late = _receipt_row(str(uuid.uuid4()), status="pending")       # lower id
    _receipt_row(str(uuid.uuid4()))                                 # higher id, terminal
    assert evidence.export_once(sink, now)["records"] == 1
    late.status, late.completed_at = "verified", now               # same second
    db.session.commit()
    assert evidence.export_once(sink, now)["records"] == 1          # the late one
    assert evidence.export_once(sink, now) == {"written": False}    # never repeated
    exported = [r for k in sorted(s3.objects)
                for r in json.loads(s3.objects[k])["records"]]
    assert len({r["subject_ref"] for r in exported}) == len(exported) == 2


def test_purging_waits_for_retention_and_any_active_hold(app, make_user):
    from app.extensions import db
    from app.health_consent_models import HealthLegalHold
    s3 = FakeS3()
    sink = evidence.S3EvidenceSink("b", s3)
    now = datetime.utcnow()
    evidence.export_once(sink, now, force=True)                    # empty, 30-day retention
    evidence.export_once(sink, now + timedelta(days=1), force=True)
    owner = make_user("evidence-hold")
    db.session.add(HealthLegalHold(owner_id=owner.id, categories=["body_metrics"],
                                   matter_ref="matter-1", created_at=now,
                                   review_at=now + timedelta(days=90)))
    db.session.commit()
    later = now + timedelta(days=40)
    assert evidence.purge_expired(sink, later) == 0                  # a hold freezes purging
    snapshot = evidence.export_once(sink, later, force=True)
    assert snapshot["holds"] == 1
    HealthLegalHold.query.update({"released_at": later})
    db.session.commit()
    assert evidence.purge_expired(sink, later) == 2                  # never the latest
    assert len(s3.objects) == 1


def test_the_pass_hook_logs_a_fixed_code_and_never_raises(app, caplog, monkeypatch):
    class Broken:
        prefix = "x/"

        def keys(self):
            raise RuntimeError("s3 down")
    monkeypatch.setattr(evidence, "SINK", Broken())
    monkeypatch.setitem(evidence._state, "last_run", None)
    from flask import current_app
    result = evidence.run_if_due(datetime.utcnow(), logger=current_app.logger)
    assert result == {"failed": "RuntimeError"}
    assert "event=evidence_export_failed code=RuntimeError" in caplog.text


def test_capture_decisions_do_not_re_read_aws_on_every_call(app, bound, clock):
    reads = {"receipt": 0, "records": 0}
    original_read, original_records = bound.controller._read_receipt, bound.heads.records

    def counting_receipt():
        reads["receipt"] += 1
        return original_read()

    def counting_records(**kwargs):
        reads["records"] += 1
        return original_records(**kwargs)
    bound.controller._read_receipt = counting_receipt
    bound.heads.records = counting_records
    _checkpoint(bound.authority)
    reads.update(receipt=0, records=0)
    for _ in range(20):
        bound.authority.read(target="live-target", opening=True)
    assert reads == {"receipt": 1, "records": 1}      # same head, receipt cached 60 s
    clock.now += timedelta(seconds=61)
    bound.authority.read(target="live-target", opening=True)
    assert reads["receipt"] == 2
    bound.authority.append_restriction("withdrawn", "e" * 64, clock.now)
    bound.authority.read(target="live-target", opening=True)
    assert reads["records"] >= 2                      # the head moved: re-read


def test_the_founder_proof_helper_produces_what_the_access_plane_accepts():
    import importlib.util
    from pathlib import Path

    import boto3
    spec = importlib.util.spec_from_file_location(
        "analytics_report_proof",
        Path(__file__).resolve().parents[1] / "scripts/analytics_report_proof.py")
    helper = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(helper)
    session = boto3.session.Session(aws_access_key_id="ASIAEXAMPLEEXAMPLE00",
                                    aws_secret_access_key="x" * 40,
                                    aws_session_token="FwoGZXIvYXdzEXAMPLETOKEN0123456789",
                                    region_name=REGION)
    line = json.dumps(helper.proof(session))                   # offline: signing only
    plane, _ = _plane(now=datetime.utcnow())
    plane.load(line)
    context = plane()
    assert context.principal == "yusuf" and context.mfa is True
    assert helper.TOPIC == launch.GATE_TOPIC_ARN


def test_more_receipts_than_any_page_in_one_second_are_all_exported(app):
    """Review NEW-P2-1: many receipts completing together are never stalled."""
    import uuid
    from app.extensions import db
    from app.models import ProductAnalyticsErasure
    s3 = FakeS3()
    sink = evidence.S3EvidenceSink("b", s3)
    now = datetime.utcnow().replace(microsecond=0)
    for _ in range(40):
        db.session.add(ProductAnalyticsErasure(
            subject=str(uuid.uuid4()), reason="rotated", status="not_required", attempts=0,
            requested_at=now, next_attempt_at=now, last_outcome="never_exposed",
            completed_at=now))
    db.session.commit()
    assert evidence.export_once(sink, now)["records"] == 40
    assert evidence.export_once(sink, now, force=True)["records"] == 0


def test_the_operational_overlay_binds_only_the_fd12_values():
    """FD-12 packet a0e4c24c §5 item 2: the journal path and evidence bucket are
    bound; the switch, the capture epoch and the live target stay unset."""
    assert launch.JOURNAL_PATH == "/var/lib/axisai/analytics-authority/journal.jsonl"
    assert launch.EVIDENCE_BUCKET == "fitx-user-bucket-2026"
    assert launch.LAUNCH_BINDINGS_ENABLED is False
    assert launch.CAPTURE_EPOCH is None and launch.LIVE_TARGET_REF is None
    assert launch.missing() == ["CAPTURE_EPOCH", "LIVE_TARGET_REF"]
