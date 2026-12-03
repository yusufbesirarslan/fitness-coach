"""DynamoDB independent journal head for the analytics restore fence (INACTIVE).

Launch MVP (#547 IMPLEMENTATION-02 FD-5). Implements ``fence.HeadStore``:

* ``read`` is a strongly consistent ``GetItem`` of the head item and refuses a
  missing or malformed head (never creates one).
* ``reserve`` is ONE ``TransactWriteItems``: a conditional update of the head
  (the exact expected device/inode/seq/mac) plus a conditional put of the exact
  new record (``attribute_not_exists``), so the head and its record move
  atomically or not at all. A failed condition returns False (head moved);
  any other fault raises (``journal_head_unavailable``, fail closed).
* Records are kept so continuity can be re-attested by the custody controller
  and so a lost journal file can only be recovered from independently held
  bytes under operator custody (``recover_lines``, never called by the app).
* ``purge_through`` deletes record items superseded by a custody checkpoint
  (the purge that ``custody.Evidence.purge_seq`` attests).

Provisioning (``provision``) runs once, with an empty journal, under the
separately authorized FD-12 GO. Table requirements: encryption at rest (AWS
default), deletion protection ON, point-in-time recovery OFF (a PITR copy
would keep purged references beyond the custody ceiling), no streams, no
global replicas. ``describe_requirements`` reads them back.
"""
import json
from dataclasses import asdict
from datetime import datetime

from app.services.product_analytics import fence

HEAD_SK = "head"
RECORD_PREFIX = "rec#"


def _record_sk(seq):
    return f"{RECORD_PREFIX}{seq:012d}"


class DynamoHeadStore:
    def __init__(self, table, journal_id, client):
        if not isinstance(table, str) or not table or not isinstance(journal_id, str):
            raise ValueError("head store binding")
        self.table = table
        self.journal_id = journal_id
        self._client = client

    def _key(self, sk):
        return {"pk": {"S": self.journal_id}, "sk": {"S": sk}}

    def read(self):
        item = self._client.get_item(TableName=self.table, Key=self._key(HEAD_SK),
                                     ConsistentRead=True).get("Item")
        if not item:
            raise fence.AuthorityUnavailable("journal_head_missing")
        try:
            return fence.JournalHead(int(item["device"]["N"]), int(item["inode"]["N"]),
                                     int(item["seq"]["N"]), item["mac"]["S"])
        except (KeyError, TypeError, ValueError):
            raise fence.AuthorityUnavailable("journal_head_corrupt") from None

    @staticmethod
    def _values(prefix, head):
        return {f":{prefix}d": {"N": str(head.device)}, f":{prefix}i": {"N": str(head.inode)},
                f":{prefix}s": {"N": str(head.seq)}, f":{prefix}m": {"S": head.mac}}

    def reserve(self, expected, replacement, record):
        if not isinstance(record, (bytes, bytearray)) or replacement.seq != expected.seq + 1:
            return False
        values = {**self._values("e", expected), **self._values("n", replacement)}
        try:
            self._client.transact_write_items(TransactItems=[
                {"Update": {
                    "TableName": self.table, "Key": self._key(HEAD_SK),
                    "ConditionExpression": "device = :ed AND inode = :ei AND seq = :es "
                                           "AND mac = :em",
                    "UpdateExpression": "SET device = :nd, inode = :ni, seq = :ns, mac = :nm",
                    "ExpressionAttributeValues": values}},
                {"Put": {
                    "TableName": self.table,
                    "Item": {**self._key(_record_sk(replacement.seq)),
                             "record": {"B": bytes(record)}, "seq": {"N": str(replacement.seq)}},
                    "ConditionExpression": "attribute_not_exists(sk)"}},
            ])
        except Exception as error:      # botocore ClientError without importing botocore
            response = getattr(error, "response", None) or {}
            if response.get("Error", {}).get("Code") == "TransactionCanceledException":
                reasons = [r.get("Code") for r in response.get("CancellationReasons", [])]
                if "ConditionalCheckFailed" in reasons:
                    return False
            raise
        return True

    # ── continuity, custody and recovery (operator / controller only) ──────

    def records(self, *, through):
        """Records with seq <= ``through`` still held, ascending: [(seq, bytes)]."""
        items, start = [], None
        while True:
            kwargs = {"TableName": self.table, "ConsistentRead": True,
                      "KeyConditionExpression": "pk = :pk AND begins_with(sk, :rec)",
                      "ExpressionAttributeValues": {":pk": {"S": self.journal_id},
                                                    ":rec": {"S": RECORD_PREFIX}}}
            if start:
                kwargs["ExclusiveStartKey"] = start
            page = self._client.query(**kwargs)
            for item in page.get("Items", []):
                seq = int(item["seq"]["N"])
                if seq <= through:
                    items.append((seq, bytes(item["record"]["B"])))
            start = page.get("LastEvaluatedKey")
            if not start:
                return sorted(items)

    def purge_through(self, seq, at):
        """Delete record items with seq < ``seq`` (superseded by the custody
        checkpoint at ``seq``) and durably record WHEN, once. Returns the
        recorded purge time (the first one, never moved later)."""
        stale = [s for s, _ in self.records(through=seq - 1)]
        for index in range(0, len(stale), 25):
            self._client.batch_write_item(RequestItems={self.table: [
                {"DeleteRequest": {"Key": self._key(_record_sk(s))}}
                for s in stale[index:index + 25]]})
        if self.records(through=seq - 1):
            raise fence.AuthorityUnavailable("journal_purge_incomplete")
        try:
            self._client.put_item(
                TableName=self.table,
                Item={**self._key(f"purge#{seq:012d}"), "at": {"S": at.isoformat()}},
                ConditionExpression="attribute_not_exists(sk)")
        except Exception as error:
            code = (getattr(error, "response", None) or {}).get("Error", {}).get("Code")
            if code != "ConditionalCheckFailedException":
                raise
        return self.purge_receipt(seq)

    def purge_receipt(self, seq):
        item = self._client.get_item(TableName=self.table, Key=self._key(f"purge#{seq:012d}"),
                                     ConsistentRead=True).get("Item")
        return datetime.fromisoformat(item["at"]["S"]) if item else None

    def recover_lines(self):
        """The independently held journal image (operator recovery only): the
        latest custody checkpoint (or record 1) and every later record."""
        head = self.read()
        held = self.records(through=head.seq)
        start = next((index for index in range(len(held) - 1, -1, -1)
                      if json.loads(held[index][1]).get("kind") == "custody_checkpoint"), 0)
        image = held[start:]
        expected = list(range(image[0][0] if image else 1, head.seq + 1))
        if [seq for seq, _ in image] != expected or (start == 0 and image and image[0][0] != 1):
            raise fence.AuthorityUnavailable("journal_recovery_gap")
        return [raw for _, raw in image]

    def provision(self, empty_head):
        """Create the empty head exactly once (FD-12 GO only)."""
        if empty_head.seq != 0 or empty_head.mac != "":
            raise ValueError("provision needs an empty head for an empty journal")
        self._client.put_item(
            TableName=self.table,
            Item={**self._key(HEAD_SK), **{k: ({"S": v} if k == "mac" else {"N": str(v)})
                                           for k, v in asdict(empty_head).items()}},
            ConditionExpression="attribute_not_exists(sk)")


def describe_requirements(dynamodb_client, table):
    """Read-back of the table properties the binding depends on (no writes)."""
    described = dynamodb_client.describe_table(TableName=table)["Table"]
    backups = dynamodb_client.describe_continuous_backups(TableName=table)[
        "ContinuousBackupsDescription"]
    sse = described.get("SSEDescription") or {}
    return {
        "status": described.get("TableStatus"),
        "deletion_protection": described.get("DeletionProtectionEnabled") is True,
        "encryption": sse.get("Status", "AWS_OWNED_DEFAULT"),
        "pitr": backups.get("PointInTimeRecoveryDescription", {}).get(
            "PointInTimeRecoveryStatus"),
        "stream": bool(described.get("StreamSpecification", {}).get("StreamEnabled")),
        "replicas": len(described.get("Replicas", [])),
        "billing": described.get("BillingModeSummary", {}).get("BillingMode"),
    }
