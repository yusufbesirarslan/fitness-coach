"""Disposable independent-head adapter for analytics tests only."""

import fcntl
import json
import os
from dataclasses import asdict
from pathlib import Path

from app.services.product_analytics import fence


class SyntheticHeadStore:
    def __init__(self, path):
        self.path = Path(path)

    def read(self):
        return fence.JournalHead(**json.loads(self.path.read_text())["head"])

    def _write(self, head, record=b""):
        temp = self.path.with_suffix(".writing")
        with temp.open("w") as handle:
            json.dump({"head": asdict(head), "record": record.decode("utf-8")}, handle)
            handle.flush()
            os.fsync(handle.fileno())
        temp.replace(self.path)
        fd = os.open(self.path.parent, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    def reserve(self, expected, replacement, record):
        with self.path.with_suffix(".lock").open("a") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            if self.read() != expected:
                return False
            self._write(replacement, record)
            return True


def bind_synthetic_head(monkeypatch, journal, witness):
    journal = Path(journal)
    journal.touch(exist_ok=False)
    info = journal.stat()
    store = SyntheticHeadStore(witness)
    store.path.parent.mkdir(exist_ok=True)
    store._write(fence.JournalHead(info.st_dev, info.st_ino, 0, ""))
    # Preserve the accepted QA-05 head-only regression fixture. Correction-06
    # scenarios explicitly bind the synthetic custody controller as well.
    monkeypatch.setattr(fence, "_custody_bound", lambda: True)
    monkeypatch.setattr(fence, "HEAD_STORE", store)
    monkeypatch.setattr(fence, "EXTERNAL_AUTHORITY_PATH", str(journal))
    return store
