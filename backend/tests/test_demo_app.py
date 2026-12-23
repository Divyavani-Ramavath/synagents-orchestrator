"""Phase 7: the demo app stops promptly when Docker asks it to.

Found on the running stack: `docker stop synagents-demo-v2` took the full
10-second grace period and ended with exit code 137 (SIGKILL), because Python
running as PID 1 ignores SIGTERM unless it installs a handler. Every
deployment, rollback and restart was 10 seconds slower because of it.

The demo app (demo/app/app.py) is loaded here from its file. SIGTERM itself
cannot be sent this way on Windows, so the handler is called directly; the
real `docker stop` was also timed on the running stack (see TEST_REPORT.md).
"""

import importlib.util
import signal
from pathlib import Path

import pytest

APP = Path(__file__).resolve().parents[2] / "demo" / "app" / "app.py"


@pytest.fixture
def demo_app():
    spec = importlib.util.spec_from_file_location("demo_app_under_test", APP)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)  # defines things only; the server starts in __main__
    return module


def test_the_sigterm_handler_stops_the_fault_and_exits_cleanly(demo_app, monkeypatch):
    stopped = []
    monkeypatch.setattr(demo_app, "stop_fault", lambda: stopped.append(True) or True)

    with pytest.raises(SystemExit) as exit_info:
        demo_app.on_sigterm(signal.SIGTERM, None)

    assert exit_info.value.code == 0  # a clean exit, not 137
    assert stopped == [True]  # the SIMULATED FAULT's busy processes are ended first


def test_the_handler_is_installed_when_the_app_starts():
    source = APP.read_text(encoding="utf-8")
    main = source[source.index('if __name__ == "__main__":'):]
    assert "signal.signal(signal.SIGTERM, on_sigterm)" in main


def test_a_fault_worker_does_not_inherit_the_sigterm_handler(demo_app, monkeypatch):
    """Found in Phase 7: after the handler above was added, "stop the fault" no
    longer stopped it. The busy workers are forked from the app, so they
    inherited on_sigterm and swallowed the SIGTERM that terminate() sends; the
    CPU load ran on for its full 10 minutes and the incident never resolved.
    Each worker must put SIGTERM back to the default before it starts burning."""
    calls = []
    monkeypatch.setattr(demo_app.signal, "signal", lambda sig, handler: calls.append((sig, handler)))

    demo_app._busy_loop(0)

    assert (signal.SIGTERM, signal.SIG_DFL) in calls
