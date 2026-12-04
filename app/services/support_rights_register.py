"""Validate an offline export of the existing founder-operated rights register.

An export is read from a restricted channel. It is never written to the
application's database, queue or logs. The founder attests the coverage against
the source register and existing account-deletion audit before exporting it.
"""
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import re

OPERATION = re.compile(r"[0-9a-f]{32}")
DIGEST = re.compile(r"[0-9a-f]{64}")
REFERENCE = re.compile(r"S-[0-9A-F]{8}")


@dataclass(frozen=True)
class Entry:
    operation_ref: str
    completed_at: datetime | None
    kind: str
    target: int | str | None
    references: tuple[str, ...]
    mailbox_digest: str | None
    mailbox_state: str
    registered_at: datetime | None = None


def _matches(pattern, value):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def utc(value):
    if not isinstance(value, str):
        raise ValueError
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.utcoffset() is None:
        raise ValueError
    return parsed.astimezone(timezone.utc).replace(tzinfo=None)


def read_queued(stream, operation_ref, kind, target=None):
    """Read the pre-recorded request in the private operator channel."""
    try:
        data = json.load(stream)
        if (not isinstance(data, dict)
                or set(data) != {"operation_ref", "kind", "target", "state"}
                or data["operation_ref"] != operation_ref
                or data["kind"] != kind or data["state"] != "queued"
                or (kind != "mailbox" and (type(data["target"]) is not type(target)
                                           or data["target"] != target))
                or (kind == "mailbox" and (not isinstance(data["target"], str)
                                           or not data["target"].strip()
                                           or "\n" in data["target"] or "\r" in data["target"]))):
            raise ValueError
    except (TypeError, ValueError) as error:
        raise ValueError("a matching queued rights-register entry is required") from error
    return data["target"]


def read_mailbox_verification(stream, operation_ref):
    """Use the founder's recorded sweep verification before deleting a locator."""
    try:
        data = json.load(stream)
        if (not isinstance(data, dict)
                or set(data) != {"operation_ref", "mailbox_state", "mailbox_verified_at"}
                or data["operation_ref"] != operation_ref
                or data["mailbox_state"] != "verified"
                or utc(data["mailbox_verified_at"]) > datetime.utcnow()):
            raise ValueError
    except (TypeError, ValueError) as error:
        raise ValueError("a matching verified mailbox sweep from the rights register is required") from error
    return data["mailbox_verified_at"]


def _entry(data, end):
    if not isinstance(data, dict) or set(data) != {
        "operation_ref", "completed_at", "kind", "target", "references",
        "mailbox_digest", "mailbox_state", "database_state", "registered_at",
    }:
        raise ValueError
    when = utc(data["completed_at"]) if data["completed_at"] is not None else None
    registered_at = None
    kind, target = data["kind"], data["target"]
    refs = data["references"]
    digest, state = data["mailbox_digest"], data["mailbox_state"]
    if kind == "mailbox":
        registered_at = utc(data["registered_at"])
        timing_valid = registered_at <= end and when is None and data["database_state"] == "not_applicable"
    else:
        timing_valid = (data["registered_at"] is None and when is not None and when <= end
                        and data["database_state"] in ("completed", "verified"))
    if (not _matches(OPERATION, data["operation_ref"]) or not timing_valid
            or not isinstance(refs, list) or not all(_matches(REFERENCE, ref) for ref in refs)
            or sorted(set(refs)) != refs
            or (digest is not None and not _matches(DIGEST, digest))
            or state not in ("pending", "verified", "not_applicable")):
        raise ValueError
    if kind == "message":
        valid = _matches(REFERENCE, target) and refs == [target]
    elif kind == "support_account":
        valid = type(target) is int and target > 0
    elif kind == "deleted_account":
        valid = _matches(DIGEST, target) or (type(target) is int and target > 0)
    else:
        valid = kind == "mailbox" and target is None and not refs and digest is not None
    if (not valid or (state == "pending" and not (refs or digest))
            or (state == "not_applicable" and (refs or digest))):
        raise ValueError
    return Entry(data["operation_ref"], when, kind, target, tuple(refs), digest, state, registered_at)


def read_verified_account(stream, identity):
    """Authorize suppression of a duplicate locator on offline full-account replay."""
    try:
        data = json.load(stream)
        entry = _entry(data, datetime.utcnow())
        if (entry.kind != "deleted_account" or entry.target != identity
                or data["database_state"] != "verified"):
            raise ValueError
    except (TypeError, ValueError) as error:
        raise ValueError("a verified full-account register entry is required") from error
    return entry


def read_export(stream, restore_point, quiesced_at):
    """Require independently reconciled coverage of the entire restore gap."""
    try:
        data = json.load(stream)
        if not isinstance(data, dict) or set(data) != {
            "version", "coverage_from", "coverage_through", "verified_complete", "entries",
        }:
            raise ValueError
        start, end = utc(data["coverage_from"]), utc(data["coverage_through"])
        if (type(data["version"]) is not int or data["version"] != 1
                or data["verified_complete"] is not True
                or not start <= restore_point <= quiesced_at <= end <= datetime.utcnow()
                or not isinstance(data["entries"], list)):
            raise ValueError
        entries = [_entry(item, end) for item in data["entries"]]
        if len({entry.operation_ref for entry in entries}) != len(entries):
            raise ValueError
    except (TypeError, ValueError) as error:
        raise ValueError("rights register coverage is incomplete or invalid") from error
    return entries
