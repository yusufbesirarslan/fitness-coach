"""Analytics copy inventory + predeploy lifecycle script (#547 IMPLEMENTATION-02 FD-4).

Fake RDS only. Pins: the eight protected snapshots are never routes and never
deleted, only post-epoch ``predeploy-*`` manual snapshots past the 12-day
repair window are eligible, an eligible snapshot older than 14 days is a
failure, unknown routes are counted, and the receipt is exactly what the
custody controller accepts.
"""
import importlib.util
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.services.analytics_bindings import launch
from app.services.analytics_bindings.custody_policy import parse_receipt

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("analytics_backup_inventory",
                                               ROOT / "scripts/analytics_backup_inventory.py")
inv = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(inv)

EPOCH = datetime(2026, 12, 10, 9, 0, 0)
NOW = EPOCH + timedelta(days=20)
UTC = timezone.utc


def _snap(ident, instance, created, kind="manual", status="available", original=None):
    snap = {"DBSnapshotIdentifier": ident, "DBInstanceIdentifier": instance,
            "DBSnapshotArn": f"arn:aws:rds:eu-central-1:852128326881:snapshot:{ident}",
            "SnapshotCreateTime": created.replace(tzinfo=UTC), "SnapshotType": kind,
            "Status": status}
    if original is not None:
        snap["OriginalSnapshotCreateTime"] = original.replace(tzinfo=UTC)
    return snap


def predeploy(n):
    return f"predeploy-{n:040x}-{n:032x}"


class FakeRds:
    def __init__(self, snapshots, retention=7, replications=None, exports=None, shared=()):
        self.snapshots = snapshots
        self.retention = retention
        self.replications = replications or []
        self.exports = exports or []
        self.shared = set(shared)
        self.deleted = []

    def describe_db_instances(self, DBInstanceIdentifier):
        return {"DBInstances": [{"BackupRetentionPeriod": self.retention,
                                 "DBInstanceAutomatedBackupsReplications": self.replications}]}

    def describe_db_snapshot_attributes(self, DBSnapshotIdentifier):
        values = ["123456789012"] if DBSnapshotIdentifier in self.shared else []
        return {"DBSnapshotAttributesResult": {"DBSnapshotAttributes": [
            {"AttributeName": "restore", "AttributeValues": values}]}}

    def delete_db_snapshot(self, DBSnapshotIdentifier):
        self.deleted.append(DBSnapshotIdentifier)
        self.snapshots = [s for s in self.snapshots
                          if s["DBSnapshotIdentifier"] != DBSnapshotIdentifier]

    def get_paginator(self, operation):
        def paginate(**kwargs):
            if operation == "describe_db_instance_automated_backups":
                return [{"DBInstanceAutomatedBackups": [{"RestoreWindow": {
                    "EarliestTime": (NOW - timedelta(days=7)).replace(tzinfo=UTC)}}]}]
            if operation == "describe_db_snapshots":
                return [{"DBSnapshots": [
                    s for s in self.snapshots
                    if s["DBInstanceIdentifier"] == kwargs["DBInstanceIdentifier"]
                    and s["SnapshotType"] == kwargs["SnapshotType"]]}]
            if operation == "describe_export_tasks":
                return [{"ExportTasks": self.exports}]
            raise AssertionError(operation)
        return SimpleNamespace(paginate=paginate)


def _protected():
    return [_snap(ident, "database-1-dr" if i < 6 else "database-1",
                  datetime(2026, 11, 1) + timedelta(hours=i))
            for i, ident in enumerate(inv.PROTECTED)]


def test_only_post_epoch_predeploy_snapshots_past_the_repair_window_are_eligible():
    rds = FakeRds(_protected() + [
        _snap(predeploy(1), "database-1-dr", EPOCH - timedelta(days=3)),   # pre-epoch
        _snap(predeploy(2), "database-1-dr", NOW - timedelta(days=13)),    # eligible
        _snap(predeploy(3), "database-1-dr", NOW - timedelta(days=5)),     # in repair window
        _snap("rds:database-1-dr-2026-12-29", "database-1-dr", NOW - timedelta(days=1),
              kind="automated"),
    ])
    receipt, findings = inv.inventory(rds, None, epoch=EPOCH, now=NOW)
    assert findings == {"unknown": [], "eligible": [predeploy(2)], "overdue": [],
                        "protected_missing": []}
    ids = {r["id"] for r in receipt["routes"]}
    assert not ids & set(inv.PROTECTED)
    assert receipt["protected_excluded"] == sorted(inv.PROTECTED)
    assert inv.apply_deletions(rds, findings["eligible"]) == [predeploy(2)]
    assert rds.deleted == [predeploy(2)]


def test_the_receipt_is_accepted_by_the_custody_controller():
    rds = FakeRds(_protected() + [_snap(predeploy(4), "database-1-dr", EPOCH + timedelta(days=2))])
    receipt, _ = inv.inventory(rds, None, epoch=EPOCH, now=NOW)
    parsed = parse_receipt(json.dumps(receipt), account=launch.ACCOUNT, region=launch.REGION,
                           instances=launch.RDS_INSTANCES, capture_epoch=EPOCH,
                           protected=launch.PROTECTED_SNAPSHOTS)
    assert parsed.oldest_bearing == EPOCH + timedelta(days=2)
    assert inv.PROTECTED == launch.PROTECTED_SNAPSHOTS


def test_overdue_unknown_and_missing_protected_snapshots_fail_the_run(monkeypatch):
    rds = FakeRds(_protected()[1:] + [
        _snap(predeploy(5), "database-1-dr", NOW - timedelta(days=15), status="creating"),
        _snap("manual-by-hand", "database-1-dr", NOW - timedelta(days=1)),
        _snap(predeploy(6), "database-1-dr", NOW - timedelta(days=2)),
    ], retention=9, replications=[{"x": 1}],
        exports=[{"SourceArn": "arn:aws:rds:eu-central-1:852128326881:snapshot:predeploy-x",
                  "TaskStartTime": NOW.replace(tzinfo=UTC), "ExportTaskIdentifier": "e1"}],
        shared={predeploy(6)})
    _, findings = inv.inventory(rds, None, epoch=EPOCH, now=NOW)
    assert findings["overdue"] == [predeploy(5)]
    assert findings["protected_missing"] == [inv.PROTECTED[0]]
    assert set(findings["unknown"]) >= {f"unclassified_manual:manual-by-hand",
                                        f"shared:{predeploy(6)}", "export:e1",
                                        "cross_region_backup:database-1-dr",
                                        "retention_above_policy:database-1-dr"}
    assert findings["eligible"] == []                 # 'creating' is never deleted


def test_deletion_refuses_anything_but_an_eligible_predeploy_identifier():
    with pytest.raises(SystemExit):
        inv.apply_deletions(FakeRds([]), [inv.PROTECTED[0]])
    with pytest.raises(SystemExit):
        inv.apply_deletions(FakeRds([]), ["rds:database-1-dr-2026-12-29"])


def test_the_default_run_is_read_only(capsys):
    calls = []

    class Session:
        def client(self, name, region_name=None):
            if name == "rds" and region_name == "eu-west-1":
                return FakeRds([])
            if name == "sts":
                return SimpleNamespace(get_caller_identity=lambda: {"Account": inv.ACCOUNT})
            if name == "rds":
                rds = FakeRds(_protected() + [_snap(predeploy(2), "database-1-dr",
                                                    NOW - timedelta(days=13))])
                rds.delete_db_snapshot = lambda **k: calls.append(("delete", k))
                return rds
            if name == "backup":
                return None
            if name == "ec2":
                return SimpleNamespace(describe_regions=lambda: {"Regions": [
                    {"RegionName": "eu-central-1"}, {"RegionName": "eu-west-1"}]})
            if name == "ssm":
                return SimpleNamespace(put_parameter=lambda **k: calls.append(("ssm", k)))
            raise AssertionError(name)
    assert inv.main(["--capture-epoch", EPOCH.isoformat()], session=Session(), now=NOW) == 0
    assert calls == []
    out = json.loads(capsys.readouterr().out)
    assert out["findings"]["eligible"] == [predeploy(2)] and out["deleted"] == []


def test_unknown_routes_cover_any_post_epoch_export_and_cross_region_copies():
    """Review P2-3."""
    rds = FakeRds(_protected(), exports=[
        {"SourceArn": "arn:aws:rds:eu-central-1:852128326881:snapshot:ops-copy",
         "TaskStartTime": (EPOCH + timedelta(days=1)).replace(tzinfo=UTC),
         "ExportTaskIdentifier": "e2"}])
    other = FakeRds([_snap("copied-elsewhere", "database-1-dr", NOW - timedelta(days=1),
                           original=EPOCH + timedelta(days=2))])
    _, findings = inv.inventory(rds, None, epoch=EPOCH, now=NOW,
                                other_regions=[("eu-west-1", other)])
    assert "export:e2" in findings["unknown"]
    assert "cross_region_copy:eu-west-1:copied-elsewhere" in findings["unknown"]


def test_a_copy_is_as_old_as_its_original_content():
    rds = FakeRds(_protected() + [_snap(predeploy(7), "database-1-dr",
                                        NOW - timedelta(days=13),
                                        original=EPOCH - timedelta(days=30))])
    receipt, findings = inv.inventory(rds, None, epoch=EPOCH, now=NOW)
    assert findings["eligible"] == []                  # pre-epoch content: not ours to delete
    assert [r["content_at"] for r in receipt["routes"] if r["id"] == predeploy(7)] == [
        (EPOCH - timedelta(days=30)).isoformat() + "Z"]


def test_the_epoch_is_bounded_and_carried_in_the_receipt():
    """Review P2-4."""
    with pytest.raises(SystemExit, match="capture epoch"):
        inv.main(["--capture-epoch", "2026-11-01T00:00:00"], session=SimpleNamespace(), now=NOW)
    with pytest.raises(SystemExit, match="capture epoch"):
        inv.main(["--capture-epoch", (NOW + timedelta(days=1)).isoformat()],
                 session=SimpleNamespace(), now=NOW)
    receipt, _ = inv.inventory(FakeRds(_protected()), None, epoch=EPOCH, now=NOW)
    assert receipt["capture_epoch"] == EPOCH.isoformat() + "Z"


# ── F-PA04-1: AWS Backup lists native snapshots as recovery points ──────────


class FakeBackup:
    """``list_recovery_points_by_resource`` as AWS returns it for RDS."""

    def __init__(self, points, on_list=None):
        self.points = points          # {instance: [point, ...]}
        self.on_list = on_list
        self.calls = []

    def get_paginator(self, operation):
        assert operation == "list_recovery_points_by_resource", operation

        def paginate(ResourceArn):
            self.calls.append(ResourceArn)
            if self.on_list is not None:
                self.on_list(ResourceArn)
            instance = ResourceArn.rsplit(":", 1)[1]
            return [{"RecoveryPoints": [dict(p) for p in self.points.get(instance, [])]}]
        return SimpleNamespace(paginate=paginate)


def _native(snap):
    """A native snapshot point exactly as Part A observed it (vault null)."""
    return {"RecoveryPointArn": snap["DBSnapshotArn"], "Status": "COMPLETED",
            "CreationDate": snap["SnapshotCreateTime"], "ResourceName": snap["DBInstanceIdentifier"]}


def _evidence_shape():
    """12-04 Part A: 15 + 5 points, every one a native snapshot, vault null.

    The protected snapshots are among them, so their ARNs must be collected
    before the protected ``continue``.
    """
    snaps = _protected()
    for day in range(8):
        snaps.append(_snap(f"rds:database-1-dr-2026-12-{day + 1:02d}-03-10", "database-1-dr",
                           datetime(2026, 12, 1 + day, 3, 10), kind="automated"))
    snaps.append(_snap(predeploy(7), "database-1-dr", EPOCH - timedelta(days=1)))
    snaps.append(_snap(f"rds:database-1-2026-11-0{1}-03-10", "database-1",
                       datetime(2026, 11, 1, 3, 10), kind="automated"))
    snaps.append(_snap("database-1-final", "database-1", datetime(2026, 10, 1)))
    snaps.append(_snap(predeploy(8), "database-1", EPOCH - timedelta(days=2)))
    points = {}
    for snap in snaps:
        points.setdefault(snap["DBInstanceIdentifier"], []).append(_native(snap))
    assert (len(points["database-1-dr"]), len(points["database-1"])) == (15, 5)
    return snaps, points


def test_the_part_a_evidence_shape_is_all_native_and_has_no_unknown_route():
    snaps, points = _evidence_shape()
    backup = FakeBackup(points)
    receipt, findings = inv.inventory(FakeRds(snaps), backup, epoch=EPOCH, now=NOW)
    assert findings == {"unknown": [], "eligible": [], "overdue": [], "protected_missing": []}
    assert receipt["unknown_routes"] == 0
    assert receipt["protected_excluded"] == sorted(inv.PROTECTED)
    assert backup.calls == [f"arn:aws:rds:eu-central-1:852128326881:db:{i}" for i in inv.INSTANCES]


def _foreign_arn_points(snaps, dr):
    """Each entry: a point (listed for database-1-dr) or (instance, point)."""
    return [
        dict(_native(dr), BackupVaultName="Default"),
        {"RecoveryPointArn": "arn:aws:rds:eu-central-1:852128326881:snapshot:awsbackup:job-0f1e",
         "Status": "COMPLETED"},
        {"RecoveryPointArn": "arn:aws:rds:eu-central-1:852128326881:snapshot:not-inventoried",
         "Status": "COMPLETED"},
        ("database-1", _native(dr)),    # a database-1-dr snapshot listed for database-1
        dict(_native(dr), CreatedBy={"BackupPlanId": "plan"}),
        dict(_native(dr), ParentRecoveryPointArn="arn:aws:backup:eu-central-1:852128326881:p"),
        dict(_native(dr), CompositeMemberIdentifier="member"),
        {"Status": "COMPLETED"},                            # no ARN at all
    ]


@pytest.mark.parametrize("index", range(8))
def test_each_non_native_recovery_point_is_an_unknown_route(index):
    snaps, _ = _evidence_shape()
    dr = next(s for s in snaps if s["DBInstanceIdentifier"] == "database-1-dr"
              and s["SnapshotType"] == "automated")
    point = _foreign_arn_points(snaps, dr)[index]
    instance, point = point if isinstance(point, tuple) else ("database-1-dr", point)
    backup = FakeBackup({instance: [point]})
    receipt, findings = inv.inventory(FakeRds(snaps), backup, epoch=EPOCH, now=NOW)
    assert len(findings["unknown"]) == 1 and findings["unknown"][0].startswith("aws_backup:")
    assert receipt["unknown_routes"] == 1


def test_an_awsbackup_snapshot_identifier_or_type_is_never_native():
    snaps, _ = _evidence_shape()
    made = _snap("awsbackup:job-1234", "database-1-dr", NOW - timedelta(days=1))
    listed_as_manual = dict(made)                           # even if listed as manual
    by_type = dict(made, DBSnapshotIdentifier="awsbackup:job-5678", SnapshotType="awsbackup",
                   DBSnapshotArn="arn:aws:rds:eu-central-1:852128326881:snapshot:awsbackup:job-5678")
    backup = FakeBackup({"database-1-dr": [_native(listed_as_manual)]})
    _, findings = inv.inventory(FakeRds(snaps + [listed_as_manual, by_type]), backup,
                                epoch=EPOCH, now=NOW)
    assert "awsbackup_snapshot:awsbackup:job-5678" in findings["unknown"]
    assert "unclassified_manual:awsbackup:job-1234" in findings["unknown"]
    assert any(u.startswith("aws_backup:") for u in findings["unknown"])


def test_a_snapshot_created_between_the_two_listings_fails_closed():
    snaps, points = _evidence_shape()
    rds = FakeRds(snaps)
    late = _snap(predeploy(9), "database-1-dr", NOW - timedelta(minutes=1))

    def snapshot_appears(resource_arn):                     # after describe, before list
        if resource_arn.endswith(":database-1-dr") and late not in rds.snapshots:
            rds.snapshots.append(late)
            points["database-1-dr"].append(_native(late))

    _, findings = inv.inventory(rds, FakeBackup(points, on_list=snapshot_appears),
                                epoch=EPOCH, now=NOW)
    assert findings["unknown"] == [f"aws_backup:{late['DBSnapshotArn'][-12:]}"]


@pytest.mark.parametrize("arn", [
    "arn:aws:rds:eu-central-1:123456789012:snapshot:{ident}",       # another account
    "arn:aws:rds:eu-west-1:852128326881:snapshot:{ident}",          # another region
    "arn:aws:rds:eu-central-1:852128326881:snapshot:other-{ident}", # another identity
])
def test_a_snapshot_arn_outside_this_account_region_or_identity_is_never_native(arn):
    """Review P3-1: the ARN must be this account's, this region's, this snapshot's."""
    snaps, _ = _evidence_shape()
    odd = _snap("rds:database-1-dr-2026-12-09-03-10", "database-1-dr",
                datetime(2026, 12, 9, 3, 10), kind="automated")
    odd["DBSnapshotArn"] = arn.format(ident=odd["DBSnapshotIdentifier"])
    backup = FakeBackup({"database-1-dr": [_native(odd)]})
    _, findings = inv.inventory(FakeRds(snaps + [odd]), backup, epoch=EPOCH, now=NOW)
    assert findings["unknown"] == [f"aws_backup:{odd['DBSnapshotArn'][-12:]}"]


def test_a_cross_region_aws_backup_copy_is_an_unknown_route():
    """Review P3-3: an awsbackup copy in another region whose source expired."""
    other = FakeRds([_snap("awsbackup:copyjob-0a1b", "database-1-dr", NOW - timedelta(days=1),
                           kind="awsbackup")])
    _, findings = inv.inventory(FakeRds(_protected()), None, epoch=EPOCH, now=NOW,
                                other_regions=[("eu-west-1", other)])
    assert findings["unknown"] == ["cross_region_copy:eu-west-1:awsbackup:copyjob-0a1b"]


# ── Support coverage (Support founder receipt 10, "Backup dependencies") ──

SUPPORT_EPOCH = datetime(2026, 12, 4)


def test_support_bearing_snapshots_before_a_later_analytics_epoch_follow_the_same_bound():
    """Copies between the Support epoch and a later Analytics epoch hold
    Support rows, not Analytics ones: deleted after 12 days, a failure after 14,
    and their unknown routes fail the run outside the Analytics receipt."""
    late_epoch = datetime(2026, 12, 28, 9, 0)
    now = late_epoch + timedelta(days=1)
    rds = FakeRds(_protected() + [
        _snap(predeploy(11), "database-1-dr", datetime(2026, 12, 3)),         # before both
        _snap(predeploy(12), "database-1-dr", now - timedelta(days=13)),      # Support-bearing
        _snap(predeploy(13), "database-1", now - timedelta(days=16)),         # Support, overdue
        _snap("manual-support-era", "database-1", datetime(2026, 12, 6)),
        _snap("manual-before-support", "database-1", datetime(2026, 12, 1)),
    ], exports=[{"TaskStartTime": datetime(2026, 12, 7).replace(tzinfo=UTC),
                 "ExportTaskIdentifier": "e-support"}])
    west = FakeRds([_snap("copy-support", "database-1-dr", now - timedelta(days=1),
                          original=datetime(2026, 12, 8))])
    receipt, findings = inv.inventory(rds, None, epoch=late_epoch, now=now,
                                      other_regions=[("eu-west-1", west)],
                                      support_epoch=SUPPORT_EPOCH)
    assert findings["eligible"] == [predeploy(12), predeploy(13)]
    assert findings["overdue"] == [predeploy(13)]
    assert findings["support_unknown"] == ["cross_region_copy:eu-west-1:copy-support",
                                           "export:e-support",
                                           "unclassified_manual:manual-support-era"]
    assert findings["unknown"] == [] and findings["protected_support_bearing"] == []
    assert findings["support_epoch"] == "2026-12-04T00:00:00Z"
    # The Analytics receipt keeps its exact keys and meaning.
    assert receipt["unknown_routes"] == 0
    parse_receipt(json.dumps(receipt), account=launch.ACCOUNT, region=launch.REGION,
                  instances=launch.RDS_INSTANCES, capture_epoch=late_epoch,
                  protected=launch.PROTECTED_SNAPSHOTS)
    # Without Support coverage the same copies were invisible to the lifecycle.
    _, analytics_only = inv.inventory(rds, None, epoch=late_epoch, now=now,
                                      other_regions=[("eu-west-1", west)])
    assert analytics_only["eligible"] == [] and "support_unknown" not in analytics_only


def test_the_protected_eight_must_predate_the_support_epoch_and_stay_untouched():
    snaps, points = _evidence_shape()
    _, findings = inv.inventory(FakeRds(snaps), FakeBackup(points), epoch=EPOCH, now=NOW,
                                support_epoch=SUPPORT_EPOCH)
    assert findings["protected_support_bearing"] == [] and findings["protected_missing"] == []
    assert not set(findings["eligible"]) & set(inv.PROTECTED)
    late = [_snap(inv.PROTECTED[0], "database-1-dr", datetime(2026, 12, 5))] + _protected()[1:]
    _, findings = inv.inventory(FakeRds(late), None, epoch=EPOCH, now=NOW,
                                support_epoch=SUPPORT_EPOCH)
    assert findings["protected_support_bearing"] == [inv.PROTECTED[0]]
    assert inv.PROTECTED[0] not in findings["eligible"]


def _session(rds):
    class Session:
        def client(self, name, region_name=None):
            if name == "rds" and region_name is not None:
                return FakeRds([])
            if name == "sts":
                return SimpleNamespace(get_caller_identity=lambda: {"Account": inv.ACCOUNT})
            if name == "rds":
                return rds
            if name == "backup":
                return None
            if name == "ec2":
                return SimpleNamespace(describe_regions=lambda: {"Regions": [
                    {"RegionName": "eu-central-1"}, {"RegionName": "eu-west-1"}]})
            raise AssertionError(name)
    return Session()


def test_the_cli_covers_support_from_2026_12_04_by_default_and_fails_on_its_findings(capsys):
    assert inv.SUPPORT_MIN_EPOCH == SUPPORT_EPOCH == inv.MIN_EPOCH
    rds = FakeRds(_protected() + [_snap("manual-support-era", "database-1",
                                        datetime(2026, 12, 6))])
    assert inv.main(["--capture-epoch", EPOCH.isoformat()], session=_session(rds), now=NOW) == 3
    out = json.loads(capsys.readouterr().out)
    assert out["findings"]["support_unknown"] == ["unclassified_manual:manual-support-era"]
    assert out["receipt"]["unknown_routes"] == 0
    # A later, recorded Support epoch narrows coverage; an earlier one is refused.
    assert inv.main(["--capture-epoch", EPOCH.isoformat(), "--support-epoch",
                     "2026-12-07T00:00:00Z"], session=_session(rds), now=NOW) == 0
    late = [_snap(inv.PROTECTED[0], "database-1-dr", datetime(2026, 12, 5))] + _protected()[1:]
    assert inv.main(["--capture-epoch", EPOCH.isoformat()],
                    session=_session(FakeRds(late)), now=NOW) == 3
    for bad in ("2026-12-03T23:59:59", (NOW + timedelta(days=1)).isoformat()):
        with pytest.raises(SystemExit):
            inv.main(["--capture-epoch", EPOCH.isoformat(), "--support-epoch", bad],
                     session=SimpleNamespace(), now=NOW)


# ── Founder 12-22 (L3): publish only an accurate, fully verified receipt ─────

def _publishing_session(rds, *, regions_error=None):
    writes = []
    base = _session(rds)

    class Session:
        def client(self, name, region_name=None):
            if name == "ssm":
                return SimpleNamespace(put_parameter=lambda **k: writes.append(k))
            if name == "ec2" and regions_error is not None:
                def fail():
                    raise regions_error
                return SimpleNamespace(describe_regions=fail)
            return base.client(name, region_name=region_name)
    return Session(), writes


def _parse(value):
    return parse_receipt(value, account=launch.ACCOUNT, region=launch.REGION,
                         instances=launch.RDS_INSTANCES, capture_epoch=EPOCH,
                         protected=launch.PROTECTED_SNAPSHOTS)


def test_a_clean_run_publishes_the_receipt_the_controller_accepts(capsys):
    fresh = NOW - timedelta(days=10)          # bearing, inside the 14-day bound
    rds = FakeRds(_protected() + [_snap(predeploy(4), "database-1-dr", fresh)])
    rds.delete_db_snapshot = lambda **k: pytest.fail("publish must never delete")
    session, writes = _publishing_session(rds)
    assert inv.main(["--capture-epoch", EPOCH.isoformat(), "--publish"],
                    session=session, now=NOW) == 0
    assert [w["Name"] for w in writes] == [inv.PARAMETER]
    assert _parse(writes[0]["Value"]).oldest_bearing == fresh


@pytest.mark.parametrize("snapshots, reason", [
    (lambda: _protected() + [_snap("manual-after-epoch", "database-1", EPOCH + timedelta(days=1))],
     "unknown_routes"),
    (lambda: _protected() + [_snap(predeploy(5), "database-1-dr", NOW - timedelta(days=15))],
     "overdue"),
    (lambda: _protected()[1:], "protected_missing"),
    (lambda: _protected() + [_snap("manual-support-era", "database-1", datetime(2026, 12, 6))],
     "support_unknown"),
])
def test_a_failing_run_publishes_a_refusal_the_controller_rejects(capsys, snapshots, reason):
    session, writes = _publishing_session(FakeRds(snapshots()))
    assert inv.main(["--capture-epoch", EPOCH.isoformat(), "--publish"],
                    session=session, now=NOW) in (3, 4)
    assert len(writes) == 1 and writes[0]["Name"] == inv.PARAMETER
    refusal = json.loads(writes[0]["Value"])
    assert reason in refusal["refused"]
    with pytest.raises(Exception):
        _parse(writes[0]["Value"])


def test_an_incomplete_inventory_publishes_a_refusal_and_still_fails():
    session, writes = _publishing_session(FakeRds(_protected()),
                                          regions_error=RuntimeError("describe_regions"))
    with pytest.raises(RuntimeError):
        inv.main(["--capture-epoch", EPOCH.isoformat(), "--publish"], session=session, now=NOW)
    assert [json.loads(w["Value"])["refused"] for w in writes] == [["inventory_error"]]
    with pytest.raises(Exception):
        _parse(writes[0]["Value"])


def test_every_failing_finding_has_a_refusal_reason():
    for key, reason in (("unknown", "unknown_routes"), ("overdue", "overdue"),
                        ("protected_missing", "protected_missing"),
                        ("support_unknown", "support_unknown"),
                        ("protected_support_bearing", "protected_support_bearing")):
        assert inv.refusal_reasons({key: ["x"]}) == [reason]
    assert inv.refusal_reasons({"unknown": [], "eligible": ["predeploy-x"]}) == []


def _workflow():
    import yaml
    doc = yaml.safe_load(Path(".github/workflows/analytics-backup-lifecycle.yml").read_text())
    return doc, doc.get("on", doc.get(True))


def test_the_scheduled_receipt_job_can_only_inventory_and_publish():
    doc, on = _workflow()
    assert on["schedule"] == [{"cron": "17 5,17 * * *"}]          # 12 h < RECEIPT_MAX_AGE 36 h
    job = doc["jobs"]["receipt"]
    assert job["environment"] == "analytics-receipt"
    assert "refs/heads/main" in job["if"] and "ANALYTICS_BACKUP_LIFECYCLE_ENABLED" in job["if"]
    creds = [s for s in job["steps"] if "configure-aws-credentials" in s.get("uses", "")]
    assert [c["with"]["role-to-assume"] for c in creds] == ["${{ vars.ANALYTICS_RECEIPT_ROLE_ARN }}"]
    script = "\n".join(s.get("run", "") for s in job["steps"])
    assert "--publish" in script and "--apply" not in script and "publish-apply" not in script
    assert "analytics_bound_capture_epoch.py" in script and "ANALYTICS_CAPTURE_EPOCH" not in script


def test_deletion_stays_a_manually_reviewed_dispatch():
    doc, on = _workflow()
    job = doc["jobs"]["lifecycle"]
    assert job["environment"] == "analytics-lifecycle"
    assert "github.event_name == 'workflow_dispatch'" in job["if"] and "inputs.mode != 'receipt'" in job["if"]
    assert "schedule" not in job["if"]
    assert on["workflow_dispatch"]["inputs"]["mode"]["default"] == "dry-run"


def test_the_receipt_job_reads_the_bound_epoch_from_source():
    spec = importlib.util.spec_from_file_location(
        "analytics_bound_capture_epoch", Path("scripts/analytics_bound_capture_epoch.py"))
    helper = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(helper)
    # A fresh load of the reviewed source (other tests may rebind the imported module).
    source = importlib.util.spec_from_file_location(
        "launch_source_copy", Path("app/services/analytics_bindings/launch.py"))
    bound = importlib.util.module_from_spec(source)
    source.loader.exec_module(bound)
    epoch = bound.CAPTURE_EPOCH
    if epoch.tzinfo is not None:
        epoch = epoch.astimezone(timezone.utc).replace(tzinfo=None)
    assert helper.bound_epoch() == epoch == datetime(2026, 12, 9, 18, 0)
