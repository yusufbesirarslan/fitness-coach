#!/usr/bin/env python3
"""Print the bound analytics capture epoch (UTC, ISO 8601) from launch.py.

The scheduled custody-receipt job reads the epoch from the reviewed source so
the receipt can never carry a different epoch than the one the custody
controller is bound to (a mismatch would be refused, fail closed, but would
also close capture). Loads launch.py by path: no app import, no network.
"""
import importlib.util
import sys
from datetime import datetime, timezone
from pathlib import Path

PATH = Path(__file__).resolve().parent.parent / "app/services/analytics_bindings/launch.py"


def bound_epoch(path=PATH):
    spec = importlib.util.spec_from_file_location("analytics_launch_bindings", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    epoch = module.CAPTURE_EPOCH
    if type(epoch) is not datetime:
        raise SystemExit("no bound capture epoch")
    if epoch.tzinfo is not None:
        epoch = epoch.astimezone(timezone.utc).replace(tzinfo=None)
    return epoch


if __name__ == "__main__":
    print(bound_epoch().isoformat())
    sys.exit(0)
