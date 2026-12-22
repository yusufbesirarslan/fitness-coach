#!/usr/bin/env python3
"""Analytics copy inventory + predeploy snapshot lifecycle (#547 IMPLEMENTATION-02).

FD-4 (founder policy preserved, NOT replaced): a twelve-day repair window and
verified expiry by day 14 for ELIGIBLE NEW manual snapshots; seven-day PITR;
the eight protected historical snapshots untouched.

Default is READ ONLY (dry run): prints the inventory receipt and the planned
deletions. ``--publish`` writes the receipt to the one SSM parameter the
custody controller reads, but only when the run has no failing finding: any
unknown route, overdue copy, missing protected snapshot, Support-only unknown
route or inventory error publishes a refusal instead (fail closed); ``--apply`` deletes eligible snapshots. Both need
the separately approved FD-12 GO and the ``axisai-prod-snapshot-pruner`` role
(GitHub OIDC), whose policy explicitly denies the eight protected snapshots.

Eligible for deletion = ALL of: manual, of a bound instance, identifier
``predeploy-<sha40>-<hex32>`` (only the release gate creates these), created
at or after the earlier of the capture and Support epochs, age >= 12 days, not protected, status
``available``. Anything else is never deleted. A bearing manual snapshot
older than 14 days after the run is a FAILURE (exit 3): the controller
then sees a floor beyond policy and the fence closes.

Unknown routes (counted, never guessed): shared/public snapshots of bound
instances, snapshot exports, cross-region automated-backup replication, AWS
Backup recovery points, unclassified manual snapshots after the epoch. Any
unknown route makes the controller refuse evidence (fail closed).

AWS Backup lists every native RDS snapshot as a recovery point of its
instance (F-PA04-1, Part A 12-04: 15 + 5 points, all native, vault null). A
point is that SAME native snapshot only by exact identity and provenance
(``_native_point``); a null vault alone proves nothing. Anything else, and
any ``awsbackup`` snapshot type, is an unknown route. Snapshots are listed
before recovery points, so a snapshot created in between is unknown (fail
closed). Read-only calls stay within the lifecycle role's InventoryRead.

Support coverage (Support founder receipt 10, "Backup dependencies"): the
same lifecycle covers Support-bearing copies, from no later than the first
possible Support write, including copies OUTSIDE (before) a later Analytics
epoch. ``--support-epoch`` defaults to 2026-12-04: migration 61e59cfd56b0 had
not run anywhere by then, so no Support row can be older. Eligibility and the
14-day failure use the earlier of the two epochs. Unknown routes that only
Support data can be in (content between the Support and Analytics epochs)
are reported as ``support_unknown`` and fail the run, but stay out of the
Analytics receipt, whose keys and meaning are unchanged. All eight protected
snapshots must predate the Support epoch (``protected_support_bearing``
otherwise) and stay untouched.
"""
import argparse
import json
import re
import sys
from datetime import datetime, timedelta, timezone

ACCOUNT = "852128326881"
REGION = "eu-central-1"
INSTANCES = ("database-1-dr", "database-1")
PARAMETER = "/axisai/analytics/copy-inventory"
#: No activation can predate this implementation; an earlier (mistyped)
#: epoch would make existing pre-activation rollback snapshots deletable.
MIN_EPOCH = datetime(2026, 12, 4)
#: Migration 61e59cfd56b0 (support_message) had not run anywhere on this
#: date, so it bounds the first possible Support write from below.
SUPPORT_MIN_EPOCH = datetime(2026, 12, 4)
REPAIR_WINDOW = timedelta(days=12)
EXPIRY_DEADLINE = timedelta(days=14)
PREDEPLOY = re.compile(r"predeploy-[0-9a-f]{40}-[0-9a-f]{32}")
PROTECTED = (
    "predeploy-1931ccb401d63cafce99adf5b62868a17b66e25b-d4d3ee1f2c4d4240a0fe8b5062b8bbfa",
    "predeploy-2b58ef295406691626a1dd3f5407d511edcd1203-646984007ede4a8198a8a3b3a4a1bfef",
    "predeploy-6b3a77129cc49f4a3914b6e83b46467739823458-3bcf5f9ab660443b98f1e66735ef9529",
    "predeploy-94a3f170bff544d68b3e7f656a92ba896b097b37-00345cba301e4049b7fd788afcbc249f",
    "predeploy-94a3f170bff544d68b3e7f656a92ba896b097b37-38f5faf7d7e84a889465c9a361b83409",
    "predeploy-c51f142247341c79db979a70ed53461a19bfb3df-c575658c18db4d9ca2fb4caa2e5b9293",
    "predeploy-5ca8f0eb2dc8592bffad27880c01b8631efc7e0b-99c81ef61bcb4a6a8dfab2b2da79c187",
    "predeploy-e7bfa139b470d6e7ecef1a7ba2caf307a203a3cc-09fe8abe133645cfb713f6e2a068f7dc",
)


def _z(moment):
    return moment.astimezone(timezone.utc).replace(tzinfo=None).isoformat(timespec="seconds") + "Z"


def _pages(client, operation, key, **kwargs):
    paginator = client.get_paginator(operation)
    for page in paginator.paginate(**kwargs):
        yield from page.get(key, [])


def _content_time(snap):
    """A copy's content is as old as its ORIGINAL snapshot, not the copy."""
    return snap.get("OriginalSnapshotCreateTime") or snap.get("SnapshotCreateTime")


#: Provenance fields that only AWS Backup-created (or composite/child) points carry.
_BACKUP_PROVENANCE = ("BackupVaultName", "CreatedBy", "ParentRecoveryPointArn",
                      "CompositeMemberIdentifier")


def _native_point(point, native_arns):
    """True only for the exact native snapshot of THIS instance (F-PA04-1).

    ``native_arns`` maps the ``DBSnapshotArn`` of every manual or automated
    snapshot that ``describe_db_snapshots`` returned for the same instance in
    this account and region (protected ones included) to its identifier.
    """
    arn = point.get("RecoveryPointArn")
    ident = native_arns.get(arn) if isinstance(arn, str) else None
    if ident is None or ident.startswith("awsbackup:"):
        return False
    return not any(point.get(field) for field in _BACKUP_PROVENANCE)


def _naive(moment):
    return moment.astimezone(timezone.utc).replace(tzinfo=None)


def inventory(rds, backup, *, epoch, now, other_regions=(), support_epoch=None):
    routes, unknown, eligible, overdue, protected_seen = [], [], [], [], set()
    support_unknown, protected_support = [], []
    bearing = min(epoch, support_epoch) if support_epoch is not None else epoch

    def _unknown(entry, content):
        """Time-gated unknown route: Analytics (and Support) from the capture
        epoch, Support only between the two epochs, nothing before both."""
        if content is None or content >= epoch:
            unknown.append(entry)
        elif content >= bearing:
            support_unknown.append(entry)

    for instance in INSTANCES:
        arn = f"arn:aws:rds:{REGION}:{ACCOUNT}:db:{instance}"
        try:
            described = rds.describe_db_instances(DBInstanceIdentifier=instance)["DBInstances"]
        except Exception as error:      # deleted instance: only retained backups remain
            if "DBInstanceNotFound" not in type(error).__name__ + str(error):
                raise
            described = []
        for item in described:
            if item.get("DBInstanceAutomatedBackupsReplications"):
                unknown.append(f"cross_region_backup:{instance}")
            if item.get("BackupRetentionPeriod", 0) > 7:
                unknown.append(f"retention_above_policy:{instance}")
        for backup_item in _pages(rds, "describe_db_instance_automated_backups",
                                  "DBInstanceAutomatedBackups", DBInstanceIdentifier=instance):
            window = backup_item.get("RestoreWindow") or {}
            if window.get("EarliestTime"):
                routes.append({"kind": "automated_pitr", "id": instance,
                               "content_at": _z(window["EarliestTime"])})
        native_arns = {}
        for kind, api_type in (("automated_snapshot", "automated"), ("manual_snapshot", "manual")):
            for snap in _pages(rds, "describe_db_snapshots", "DBSnapshots",
                               DBInstanceIdentifier=instance, SnapshotType=api_type):
                ident = snap["DBSnapshotIdentifier"]
                created = _content_time(snap)
                if (snap.get("DBSnapshotArn") == f"arn:aws:rds:{REGION}:{ACCOUNT}:snapshot:{ident}"
                        and snap.get("DBInstanceIdentifier") == instance):
                    native_arns[snap["DBSnapshotArn"]] = ident
                if ident in PROTECTED:
                    protected_seen.add(ident)
                    if (support_epoch is not None and created is not None
                            and _naive(created) >= support_epoch):
                        protected_support.append(ident)
                    continue
                if created is None:
                    unknown.append(f"snapshot_without_time:{ident}")
                    continue
                routes.append({"kind": kind, "id": ident, "content_at": _z(created)})
                naive = _naive(created)
                if kind == "manual_snapshot" and naive >= bearing:
                    if not PREDEPLOY.fullmatch(ident):
                        _unknown(f"unclassified_manual:{ident}", naive)
                        continue
                    attrs = rds.describe_db_snapshot_attributes(DBSnapshotIdentifier=ident)
                    for attr in attrs["DBSnapshotAttributesResult"]["DBSnapshotAttributes"]:
                        if attr["AttributeName"] == "restore" and attr.get("AttributeValues"):
                            _unknown(f"shared:{ident}", naive)
                    age = now - snap["SnapshotCreateTime"].astimezone(timezone.utc).replace(tzinfo=None)
                    if age >= REPAIR_WINDOW and snap.get("Status") == "available":
                        eligible.append(ident)
                    if age >= EXPIRY_DEADLINE:
                        overdue.append(ident)
        for shared in _pages(rds, "describe_db_snapshots", "DBSnapshots",
                             DBInstanceIdentifier=instance, SnapshotType="public"):
            unknown.append(f"public:{shared['DBSnapshotIdentifier']}")
        for made in _pages(rds, "describe_db_snapshots", "DBSnapshots",
                           DBInstanceIdentifier=instance, SnapshotType="awsbackup"):
            unknown.append(f"awsbackup_snapshot:{made['DBSnapshotIdentifier']}")
        if backup is not None:
            for point in _pages(backup, "list_recovery_points_by_resource", "RecoveryPoints",
                                ResourceArn=arn):
                if not _native_point(point, native_arns):
                    unknown.append(f"aws_backup:{str(point.get('RecoveryPointArn', '?'))[-12:]}")
    # Any export started at or after the epoch is an unknown route, whatever
    # its source is called (its source snapshot may already be gone).
    for task in _pages(rds, "describe_export_tasks", "ExportTasks"):
        created = task.get("TaskStartTime")
        _unknown(f"export:{task.get('ExportTaskIdentifier', '?')}",
                 None if created is None else _naive(created))
    # Cross-region copies of a bound instance: every other region is read,
    # including AWS Backup copies (``awsbackup``) whose source point expired.
    for region, client in other_regions:
        for instance in INSTANCES:
            for api_type in ("manual", "automated", "awsbackup"):
                for snap in _pages(client, "describe_db_snapshots", "DBSnapshots",
                                   DBInstanceIdentifier=instance, SnapshotType=api_type):
                    if snap["DBSnapshotIdentifier"] in PROTECTED:
                        continue
                    content = _content_time(snap)
                    _unknown(f"cross_region_copy:{region}:{snap['DBSnapshotIdentifier']}",
                             None if content is None else _naive(content))
    receipt = {"schema": 1, "observed_at": _z(now.replace(tzinfo=timezone.utc)),
               "capture_epoch": _z(epoch.replace(tzinfo=timezone.utc)),
               "account": ACCOUNT, "region": REGION, "instances": list(INSTANCES),
               "routes": sorted(routes, key=lambda r: (r["content_at"], r["id"])),
               "unknown_routes": len(unknown), "protected_excluded": sorted(PROTECTED)}
    findings = {"unknown": sorted(unknown), "eligible": sorted(eligible),
                "overdue": sorted(overdue),
                "protected_missing": sorted(set(PROTECTED) - protected_seen)}
    if support_epoch is not None:
        findings.update({"support_epoch": _z(support_epoch.replace(tzinfo=timezone.utc)),
                         "support_unknown": sorted(support_unknown),
                         "protected_support_bearing": sorted(protected_support)})
    return receipt, findings


def apply_deletions(rds, eligible):
    deleted = []
    for ident in eligible:
        if ident in PROTECTED or not PREDEPLOY.fullmatch(ident):
            raise SystemExit("refusing a non-eligible snapshot")      # defence in depth
        rds.delete_db_snapshot(DBSnapshotIdentifier=ident)
        deleted.append(ident)
    return deleted


REFUSAL_REASONS = ("unknown_routes", "overdue", "protected_missing", "support_unknown",
                   "protected_support_bearing", "inventory_error")


def refusal_reasons(findings):
    """Every finding that makes the run fail also refuses the receipt."""
    return [reason for reason, key in (
        ("unknown_routes", "unknown"), ("overdue", "overdue"),
        ("protected_missing", "protected_missing"), ("support_unknown", "support_unknown"),
        ("protected_support_bearing", "protected_support_bearing")) if findings.get(key)]


def _publish_refusal(session, now, reasons):
    """Overwrite the receipt with a refusal the custody controller cannot parse
    (its keys are not the receipt keys), so no earlier receipt keeps capture open."""
    refusal = {"schema": 1, "refused": sorted(reasons),
               "observed_at": _z(now.replace(tzinfo=timezone.utc))}
    session.client("ssm").put_parameter(Name=PARAMETER, Value=json.dumps(refusal, sort_keys=True),
                                        Type="String", Overwrite=True, Tier="Standard")


def main(argv=None, *, session=None, now=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--capture-epoch", required=True,
                        help="UTC activation instant, e.g. 2026-12-10T09:00:00")
    parser.add_argument("--support-epoch", default=SUPPORT_MIN_EPOCH.isoformat(),
                        help="UTC time production migration 61e59cfd56b0 ran (no later than "
                             "the first Support write); default 2026-12-04T00:00:00")
    parser.add_argument("--apply", action="store_true", help="delete eligible snapshots")
    parser.add_argument("--publish", action="store_true", help="write the SSM receipt")
    args = parser.parse_args(argv)
    epoch = datetime.fromisoformat(args.capture_epoch)
    if epoch.tzinfo is not None:
        epoch = epoch.astimezone(timezone.utc).replace(tzinfo=None)
    now_check = now or datetime.utcnow()
    if not MIN_EPOCH <= epoch <= now_check:
        raise SystemExit("capture epoch outside [2026-12-04, now]: refusing")
    support_epoch = datetime.fromisoformat(args.support_epoch)
    if support_epoch.tzinfo is not None:
        support_epoch = support_epoch.astimezone(timezone.utc).replace(tzinfo=None)
    if not SUPPORT_MIN_EPOCH <= support_epoch <= now_check:
        raise SystemExit("support epoch outside [2026-12-04, now]: refusing")
    if session is None:
        import boto3
        session = boto3.session.Session(region_name=REGION)
    identity = session.client("sts").get_caller_identity()
    if identity.get("Account") != ACCOUNT:
        raise SystemExit("wrong account")
    rds = session.client("rds")
    backup = session.client("backup")
    now = now or datetime.utcnow()
    try:
        regions = [r["RegionName"] for r in session.client("ec2").describe_regions()["Regions"]
                   if r["RegionName"] != REGION]
        others = [(r, session.client("rds", region_name=r)) for r in regions]
        receipt, findings = inventory(rds, backup, epoch=epoch, now=now, other_regions=others,
                                      support_epoch=support_epoch)
        deleted = apply_deletions(rds, findings["eligible"]) if args.apply else []
        if deleted:
            receipt, findings = inventory(rds, backup, epoch=epoch, now=now, other_regions=others,
                                          support_epoch=support_epoch)
    except Exception:
        # An incomplete inventory never leaves an earlier valid receipt standing.
        if args.publish:
            _publish_refusal(session, now, ["inventory_error"])
        raise
    if args.publish:
        reasons = refusal_reasons(findings)
        if reasons:
            # Founder 12-22: never publish a successful receipt when verification
            # fails or coverage is incomplete. The refusal fails the controller's
            # shape check, so evidence is refused at once (fail closed).
            _publish_refusal(session, now, reasons)
        else:
            session.client("ssm").put_parameter(
                Name=PARAMETER, Value=json.dumps(receipt, sort_keys=True),
                Type="String", Overwrite=True, Tier="Standard")
    print(json.dumps({"receipt": receipt, "findings": findings, "deleted": deleted,
                      "mode": {"apply": args.apply, "publish": args.publish}},
                     sort_keys=True, indent=1))
    if findings["protected_missing"]:
        return 4
    if (findings["overdue"] or findings["unknown"] or findings["support_unknown"]
            or findings["protected_support_bearing"]):
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
