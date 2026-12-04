"""FD-12 D-1 host journal: unit, unlock script and worker mount (#547 overlay).

Text-level pins of the reviewed host artefacts (FD-12 packet a0e4c24c §5 items
3-4). Nothing here runs cryptsetup, systemd or AWS.
"""
import os
import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
HOST = ROOT / "deploy/host"
MOUNT = "/var/lib/axisai/analytics-authority"


def test_the_unit_unlocks_before_docker_without_making_docker_depend_on_it():
    unit = (HOST / "axisai-analytics-journal.service").read_text()
    assert "Before=docker.service" in unit
    assert "Type=oneshot" in unit and "RemainAfterExit=yes" in unit
    assert "ExecStart=/usr/local/sbin/axisai-analytics-journal-unlock" in unit
    # A failed unlock must leave the app running with the fence closed.
    assert not re.search(r"^(Requires|RequiredBy|BindsTo|PartOf)=", unit, re.M)
    assert "WantedBy=multi-user.target" in unit


def test_the_unlock_pipes_the_key_and_never_prints_or_stores_it():
    script = (HOST / "axisai-analytics-journal-unlock").read_text()
    assert os.access(HOST / "axisai-analytics-journal-unlock", os.X_OK)
    assert script.startswith("#!/bin/sh\nset -eu\n")
    assert "--key-file=-" in script and "| cryptsetup open --type luks2" in script
    assert "--name /axisai/analytics/journal-key --with-decryption" in script
    for leak in ("echo", "printf", "tee", "set -x", "> ", ">>", "KEY="):
        assert leak not in script, leak
    assert f'mount -o nodev,nosuid,noexec "/dev/mapper/$N" "$M"' in script
    assert f"M={MOUNT};" in script
    assert re.findall(r"\bssm [a-z-]+", script) == ["ssm get-parameter"]


def test_the_worker_binds_the_journal_read_write_at_the_launch_path():
    from app.services.analytics_bindings import launch
    compose = yaml.safe_load((ROOT / "docker-compose.yml").read_text())
    assert compose["services"]["worker"]["volumes"] == [f"{MOUNT}:{MOUNT}"]
    assert "volumes" not in compose["services"]["web"]
    assert Path(launch.JOURNAL_PATH).parent == Path(MOUNT)
