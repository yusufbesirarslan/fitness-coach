import runpy
from pathlib import Path

import pytest
from gunicorn.arbiter import Arbiter
from gunicorn.config import Config


CONFIG = Path(__file__).resolve().parents[1] / "gunicorn.conf.py"


def _load_config(monkeypatch, **environment):
    monkeypatch.delenv("FITX_WEB_WORKERS", raising=False)
    monkeypatch.delenv("FITX_WEB_THREADS", raising=False)
    for name, value in environment.items():
        monkeypatch.setenv(name, value)
    return runpy.run_path(str(CONFIG))


def test_gunicorn_config_uses_safe_worker_and_thread_defaults(monkeypatch):
    config = _load_config(monkeypatch)

    assert config["workers"] == 1
    assert config["threads"] == 8


def test_gunicorn_config_accepts_positive_worker_and_thread_overrides(monkeypatch):
    config = _load_config(
        monkeypatch,
        FITX_WEB_WORKERS="3",
        FITX_WEB_THREADS="6",
    )

    assert config["workers"] == 3
    assert config["threads"] == 6


def test_gunicorn_uses_application_request_logs_and_keeps_error_log(monkeypatch):
    config = _load_config(monkeypatch)

    assert config["accesslog"] is None
    assert config["errorlog"] == "-"


@pytest.mark.parametrize("value", ["0", "invalid"])
def test_gunicorn_config_falls_back_for_non_positive_or_invalid_values(
    monkeypatch, value
):
    config = _load_config(
        monkeypatch,
        FITX_WEB_WORKERS=value,
        FITX_WEB_THREADS=value,
    )

    assert config["workers"] == 1
    assert config["threads"] == 8


def _gunicorn_config(config):
    # Same load rule gunicorn applies to a --config file: only known settings.
    cfg = Config()
    for name, value in config.items():
        if name in cfg.settings:
            cfg.set(name.lower(), value)
    return cfg


def test_gunicorn_control_socket_is_disabled(monkeypatch):
    config = _load_config(monkeypatch)

    assert config["control_socket_disable"] is True
    assert _gunicorn_config(config).control_socket_disable is True


def test_pinned_gunicorn_creates_no_control_socket_under_home(
    monkeypatch, tmp_path
):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("XDG_RUNTIME_DIR", raising=False)
    cfg = _gunicorn_config(_load_config(monkeypatch))

    class _Log:
        def debug(self, *args, **kwargs):
            pass

        exception = warning = info = error = debug

    arbiter = Arbiter.__new__(Arbiter)
    arbiter.cfg = cfg
    arbiter.log = _Log()
    arbiter._control_server = None
    arbiter._start_control_server()

    assert arbiter._control_server is None
    assert not (tmp_path / ".gunicorn").exists()
